"""Offline worker. Inputs come from bounded, private snapshots created by the host."""

import difflib
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.validators import validator_for
from referencing import Registry


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def schema_changes(old, new, path="$"):
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    changes = []
    if old.get("type") != new.get("type") and "type" in new:
        changes.append(f"{path}: type changed to {new['type']!r}.")
    for name in sorted(set(new.get("required", [])) - set(old.get("required", []))):
        changes.append(f"{path}: added required property {name!r}.")
    old_props, new_props = old.get("properties", {}), new.get("properties", {})
    for name in sorted(old_props.keys() - new_props.keys()):
        changes.append(f"{path}: removed declared property {name!r}.")
    for name in sorted(old_props.keys() & new_props.keys()):
        changes.extend(schema_changes(old_props[name], new_props[name], f"{path}.{name}"))
    if "const" in new and ("const" not in old or old["const"] != new["const"]):
        changes.append(f"{path}: the required constant changed to {new['const']!r}.")
    old_defs, new_defs = (
        old.get("$defs", old.get("definitions", {})),
        new.get("$defs", new.get("definitions", {})),
    )
    for name in sorted(old_defs.keys() - new_defs.keys()):
        changes.append(f"{path}: removed named definition {name!r}.")
    for name in sorted(old_defs.keys() & new_defs.keys()):
        changes.extend(schema_changes(old_defs[name], new_defs[name], f"{path}.{name}"))
    if "enum" in new and (not old.get("enum") or any(x not in new["enum"] for x in old["enum"])):
        changes.append(f"{path}: accepted enum values narrowed.")
    if "items" in old and "items" in new:
        changes.extend(schema_changes(old["items"], new["items"], f"{path}[]"))
    return changes


def schema_validator(schema):
    cls = validator_for(schema, default=None) if "$schema" in schema else Draft202012Validator
    if cls is None:
        raise ValueError("The schema names a dialect this worker cannot validate.")
    cls.check_schema(schema)
    return cls(schema, registry=Registry())


def example_schema(schema, sample):
    defs_key = "$defs" if "$defs" in schema else "definitions"
    defs = schema.get(defs_key, {})
    if not defs or schema.keys() - {defs_key, "$id", "$schema", "title", "description", "$comment"}:
        return schema, None
    method = sample.get("method") if isinstance(sample, dict) else None
    choices = []
    for name, definition in defs.items():
        if not isinstance(definition, dict):
            continue
        field = definition.get("properties", {}).get("method", {})
        if method and (field.get("const") == method or field.get("enum") == [method]):
            choices.append(name)
    if len(choices) != 1:
        raise ValueError(
            "The schema is a collection of definitions. The example needs a method matching one declared request."
        )
    name = choices[0]
    pointer = name.replace("~", "~0").replace("/", "~1")
    return {**schema, "$ref": f"#/{defs_key}/{pointer}"}, name


def validate(schema, sample):
    # An empty explicit registry disallows fetching arbitrary remote references.
    errors = schema_validator(schema).iter_errors(sample)
    return [f"{err.json_path}: {err.message}"[:1200] for _, err in zip(range(12), errors)]


def compare(folder):
    before, after = (folder / name for name in ("before", "after"))
    lines = list(
        difflib.unified_diff(
            before.read_text().splitlines(),
            after.read_text().splitlines(),
            fromfile="previous",
            tofile="current",
            lineterm="",
        )
    )
    evidence = [{"kind": "diff", "title": "Source changes", "content": "\n".join(lines)[:24000]}]
    result = {"evidence": evidence, "outcome": "inconclusive", "draft": None}
    if (folder / "sample").exists():
        result["example_check"] = {"outcome": "untested", "detail": "This check compares OpenAPI operations. It does not validate a request body."}
    try:
        old, new = load(before), load(after)
        if not isinstance(old, dict) or not isinstance(new, dict):
            raise ValueError("A specification must contain a JSON object.")
        if "openapi" in new or "swagger" in new:
            verbs = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}

            def operations(spec):
                return {
                    (verb, path)
                    for path, obj in spec.get("paths", {}).items()
                    for verb in obj
                    if verb in verbs
                }

            missing = sorted(operations(old) - operations(new))
            issues = [f"Removed {verb.upper()} {path}" for verb, path in missing]
            check = f"Checked {len(operations(old))} previously declared HTTP operations."
            result["outcome"] = "changed" if issues else "passed"
        elif any(key in new for key in ("$schema", "type", "properties", "required", "enum", "$defs")):
            schema_validator(old)
            schema_validator(new)
            issues = schema_changes(old, new)
            check = "Compared named definitions, declared types, properties, required fields, constants, enum values and array items."
            result["outcome"] = "changed" if issues else "passed"
            if (folder / "sample").exists():
                sample = load(folder / "sample")
                previous_schema, previous_name = example_schema(old, sample)
                current_schema, current_name = example_schema(new, sample)
                old_errors, new_errors = (
                    validate(previous_schema, sample),
                    validate(current_schema, sample),
                )
                result["example_check"] = {
                    "outcome": "failed" if new_errors else "passed",
                    "detail": "\n".join(new_errors) or "The example satisfies the current JSON Schema.",
                }
                if current_name or previous_name:
                    evidence.append(
                        {
                            "kind": "source",
                            "title": "Example definitions",
                            "content": f"Previous: {previous_name or 'root'}\nCurrent: {current_name or 'root'}",
                        }
                    )
                evidence.append(
                    {
                        "kind": "check",
                        "title": "Project example",
                        "content": "Previous schema: "
                        + ("; ".join(old_errors) or "passed")
                        + "\nCurrent schema: "
                        + ("; ".join(new_errors) or "passed"),
                    }
                )
                if new_errors:
                    result["outcome"] = "failed"
                    if isinstance(sample, dict):
                        candidate = dict(sample)
                        defaults = new.get("properties", {})
                        for key in new.get("required", []):
                            if key not in candidate and "default" in defaults.get(key, {}):
                                candidate[key] = defaults[key]["default"]
                        if candidate != sample and not validate(current_schema, candidate):
                            result["draft"] = json.dumps(candidate, indent=2, ensure_ascii=False) + "\n"
                        if result["draft"]:
                            evidence.append(
                                {
                                    "kind": "check",
                                    "title": "Draft example",
                                    "content": "The saved draft passes the current JSON Schema.",
                                }
                            )
        else:
            raise ValueError("No OpenAPI operations or JSON Schema keywords were recognized.")
        evidence.append(
            {
                "kind": "check",
                "title": "Compatibility check",
                "content": check
                + "\n"
                + ("\n".join(issues[:200]) or "No changes found within this check's coverage."),
            }
        )
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        result["outcome"] = "inconclusive"
        if "example_check" in result and result["example_check"]["outcome"] == "untested":
            result["example_check"]["detail"] = str(exc)[:2000]
        evidence.append({"kind": "check", "title": "Compatibility check", "content": str(exc)[:2000]})
    return result


def main(directory):
    try:
        print(json.dumps(compare(Path(directory))))
    except Exception as exc:
        print(
            json.dumps(
                {
                    "outcome": "inconclusive",
                    "draft": None,
                    "evidence": [
                        {"kind": "check", "title": "Compatibility check", "content": str(exc)[:2000]}
                    ],
                }
            )
        )


if __name__ == "__main__":
    main(sys.argv[1])
