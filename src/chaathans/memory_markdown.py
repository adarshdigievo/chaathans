"""Portable Markdown for active owner memories. SQLite owns identity, scope and revisions."""

import hashlib
import hmac
import json
import re
from collections import defaultdict
from uuid import NAMESPACE_URL, uuid5

from pydantic import Field, StrictBool, ValidationError

from . import memory
from .models import Input, MemoryCreate, Short
from .store import Problem

FORMAT = "<!-- chaathans:memories v1 -->"
SCOPE = "<!-- scope "
RULE = "<!-- rule "
RULE_FIELDS = ("kind", "condition", "workflows", "keywords", "skills", "prepare_pr_fixes")
HEADING = re.compile(r"([\\`*_{}\[\]()<>#!|])")


class MarkdownImport(Input):
    markdown: str
    apply: StrictBool = False
    scope_map: dict[str, Short] = Field(default_factory=dict)
    preview_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def fields_for(row):
    """Include defaults in comparisons so an export can clear a condition or selector."""
    fields = MemoryCreate.model_validate({k: row[k] for k in ("content", *RULE_FIELDS) if k in row}).model_dump(
        include={"content", *RULE_FIELDS})
    fields["content"] = fields["content"].replace("\r\n", "\n").replace("\r", "\n")
    return memory._selectors(fields)


def marker(prefix, data):
    # A condition can contain the closing characters of an HTML comment.
    encoded = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return prefix + encoded + " -->"


def export_markdown(store):
    groups = defaultdict(list)
    for row in store.items("memory"):
        if row.get("active", True):
            kind = memory.memory_scope(row)
            groups[(kind, row.get(kind + "_id"))].append(row)
    lines = ["# Chaathans memories", "", FORMAT, "",
             "Edit the quoted instructions. Keep the scope and rule comments with their text.",
             "Omitting an entry leaves its saved memory intact.", ""]
    for (kind, target), rows in groups.items():
        label = "Workspace"
        if target:
            owner = store.get(kind, target)
            label = owner.get("name" if kind == "project" else "title") or kind.title()
        title = " ".join(label.splitlines())
        lines.extend(["## " + ("" if kind == "global" else kind.title() + " · ")
                      + HEADING.sub(r"\\\1", title), marker(SCOPE, {"kind": kind, "id": target, "label": label}), ""])
        for row in rows:
            fields = fields_for(row)
            meta = {"id": row["id"], "base": digest(fields)}
            meta.update({k: fields[k] for k in RULE_FIELDS if fields[k]})
            lines.append(marker(RULE, meta))
            lines.extend("> " + line if line else ">" for line in fields["content"].split("\n"))
            lines.append("")
    return {"filename": "chaathans-memories.md", "markdown": "\n".join(lines) + "\n"}


def metadata(line, prefix):
    if not line.endswith(" -->"):
        raise ValueError("The metadata comment is incomplete.")

    def distinct_keys(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("A metadata field appears more than once.")
        return values

    result = json.loads(line[len(prefix):-4], object_pairs_hook=distinct_keys)
    if not isinstance(result, dict):
        raise ValueError("The metadata must be an object.")
    return result


def parse_markdown(document):
    normalized = document.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if FORMAT not in lines[:5]:
        if (any(line.startswith("<!-- chaathans:memories") for line in lines)
                or any(line.startswith((RULE, SCOPE)) for line in lines)
                or lines[0].strip() == "# Chaathans memories"):
            raise Problem(422, "This Chaathans Markdown export needs its version 1 header.")
        try:
            fields = fields_for({"content": normalized, "kind": "note"})
        except ValidationError as exc:
            raise Problem(422, "A Markdown note needs between 1 and 64,000 characters.") from exc
        return {"document": {"kind": "unassigned", "label": "Markdown document"}}, [("document", None, None, fields)]
    scopes, rows, ids = {}, [], set()
    scope = None
    line_number = 0
    try:
        while line_number < len(lines):
            line = lines[line_number]
            line_number += 1
            if line.startswith(SCOPE):
                info = metadata(line, SCOPE)
                kind, target, label = info.get("kind"), info.get("id"), info.get("label")
                if (set(info) != {"kind", "id", "label"} or kind not in ("global", "project", "chat")
                        or not isinstance(label, str) or not label.strip()
                        or (kind == "global" and target is not None)
                        or (kind != "global" and (not isinstance(target, str) or not 0 < len(target) <= 240))):
                    raise ValueError("The scope needs its original kind, ID and label.")
                scope = kind if kind == "global" else kind + ":" + target
                if scope in scopes:
                    raise ValueError("A scope section is repeated.")
                scopes[scope] = info
            elif line.startswith(RULE):
                if scope is None:
                    raise ValueError("Put the rule under a memory scope.")
                info = metadata(line, RULE)
                identifier, base = info.pop("id", None), info.pop("base", None)
                if (identifier is None) != (base is None):
                    raise ValueError("Keep both the memory ID and its base, or omit both for a new rule.")
                if identifier is not None:
                    if (not isinstance(identifier, str) or not re.fullmatch("[a-f0-9]{32}", identifier)
                            or not isinstance(base, str) or not re.fullmatch("[a-f0-9]{64}", base)):
                        raise ValueError("The memory ID or base is invalid.")
                    if identifier in ids:
                        raise ValueError("A memory ID appears more than once.")
                    ids.add(identifier)
                if set(info) - set(RULE_FIELDS):
                    raise ValueError("The rule contains an unknown field.")
                if "prepare_pr_fixes" in info and type(info["prepare_pr_fixes"]) is not bool:
                    raise ValueError("Use true or false for the local PR repair option.")
                body = []
                while line_number < len(lines):
                    entry = lines[line_number]
                    if entry == ">":
                        body.append("")
                    elif entry.startswith("> "):
                        body.append(entry[2:])
                    else:
                        break
                    line_number += 1
                rows.append((scope, identifier, base, fields_for({**info, "content": "\n".join(body)})))
            elif line.startswith("## ") and line_number < len(lines) and lines[line_number].startswith(SCOPE):
                continue
            elif line.strip() and (scope or line.startswith(("<!--", ">"))) and line != FORMAT:
                raise ValueError("Put the memory text in quoted lines starting with '> '.")
    except (TypeError, ValueError, ValidationError, RecursionError) as error:
        detail = "Check the memory text, kind and task conditions." if isinstance(error, ValidationError) else str(error)
        raise Problem(422, f"Memory Markdown line {line_number}: {detail}") from error
    return scopes, rows


def target_for(store, source, supplied):
    kind = source["kind"]
    if kind == "unassigned":
        if not supplied:
            return None, None
        if supplied == "global":
            return "global", None
        kind, separator, supplied = supplied.partition(":")
        if not separator or not supplied or kind not in ("chat", "project"):
            raise Problem(422, "Choose a workspace, project or chat for this Markdown note.")
    if kind == "global":
        if supplied is not None:
            raise Problem(422, "A workspace rule keeps its workspace scope.")
        return "global", None
    try:
        return kind, store.get(kind, supplied or source["id"])["id"]
    except Problem as exc:
        if exc.status in (404, 410):
            if supplied:
                raise Problem(422, "Choose an existing destination " + kind + ".") from exc
            return kind, None
        raise


def import_markdown(store, request):
    scopes, entries = parse_markdown(request.markdown)
    if request.scope_map.keys() - scopes.keys():
        raise Problem(422, "A destination mapping does not belong to this file.")
    with memory._transaction(store):
        destinations = {key: target_for(store, source, request.scope_map.get(key)) for key, source in scopes.items()}
        ready = all(kind == "global" or target is not None for kind, target in destinations.values())
        scope_summary = [{"key": key, "kind": item["kind"], "label": item["label"],
                          "target_id": request.scope_map.get(key) if item["kind"] == "unassigned" else destinations[key][1]}
                         for key, item in scopes.items()]
        counts = {"created": 0, "updated": 0, "unchanged": 0}
        plan, state, seen = [], [], set()
        for key, identifier, base, fields in entries:
            kind, target = destinations[key]
            if kind != "global" and target is None:
                continue
            if not identifier:
                identifier = uuid5(NAMESPACE_URL, "chaathans:memory:" + digest([kind, target, fields])).hex
            if identifier in seen:
                raise Problem(422, "The file contains the same memory twice.")
            seen.add(identifier)
            try:
                current = store.get("memory", identifier)
            except Problem as exc:
                if exc.status != 404:
                    raise
                current = None
            revision = current.get("revision", 1) if current else None
            if current is None:
                action = "created"
            else:
                if memory.memory_scope(current) != kind or current.get(kind + "_id") != target:
                    raise Problem(409, "A memory belongs to another scope. Export its current version first.")
                stored = fields_for(current)
                if fields == stored or base == digest(fields):
                    # Another rule may be edited in this file while the owner independently
                    # changes or retires this one in the app. Preserve the owner's newer state.
                    action = "unchanged"
                elif not current.get("active", True):
                    raise Problem(409, "A memory was retired. Export the current memories before applying edits.")
                elif base == digest(stored):
                    action = "updated"
                else:
                    raise Problem(409, "A memory changed after export. Export it again before applying edits.")
            counts[action] += 1
            state.append((identifier, revision, action))
            plan.append((action, identifier, revision, kind, target, fields))
        token = digest([digest(request.markdown), scope_summary, state])
        if request.apply:
            if not ready:
                raise Problem(422, "Choose a destination for every project and chat in the file.")
            if not request.preview_token or ((counts["created"] or counts["updated"])
                                            and not hmac.compare_digest(request.preview_token, token)):
                raise Problem(409, "The import preview has changed. Preview the file again.")
            for action, identifier, revision, kind, target, fields in plan:
                if action == "created":
                    scoped = {} if kind == "global" else {kind + "_id": target}
                    memory.create_memory(store, {**scoped, **fields, "source": "Imported from Markdown"},
                                         identifier=identifier, deduplicate=False)
                elif action == "updated":
                    memory.revise_memory(store, identifier, fields, expected_revision=revision)
        return {**counts, "scopes": scope_summary, "ready": ready, "preview_token": token,
                "policy_count": sum(fields["prepare_pr_fixes"] for _, _, _, fields in entries)}
