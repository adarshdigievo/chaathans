"""Preserve verified Git file contents for writers and independent reviewers."""

import base64
import hashlib
import re


def display_path(name):
    if isinstance(name, str) and name and len(name) <= 1000 and name.isprintable():
        return name
    return "[invalid filename]"


def repository_path(name):
    if not isinstance(name, str) or display_path(name) != name:
        return False
    parts = name.split("/")
    if len(parts) > 24 or any(
        not part or len(part) > 200 or part.casefold() in {".", "..", ".git"} or part.endswith((".", " "))
        or "\\" in part or ":" in part
        or re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", part, re.I)
        for part in parts
    ):
        return False
    return True


def source_path(name):
    return repository_path(name)


def record(name, raw):
    try:
        text = raw.decode("utf8")
    except UnicodeError:
        return None, "non-UTF-8 file"
    if "\0" in text:
        return None, "binary file"
    return {"text": text, "sha256": hashlib.sha256(raw).hexdigest()}, ""


def file_bytes(item):
    if "text" in item:
        return item["text"].encode("utf-8")
    return base64.b64decode(item["base64"], validate=True)


def tree_record(name, raw):
    item, _ = record(name, raw)
    return item or {"base64": base64.b64encode(raw).decode("ascii"), "sha256": hashlib.sha256(raw).hexdigest()}


def original_records(files):
    """Discard legacy masked entries whose text differs from the original Git blob."""
    return {name: item for name, item in files.items()
            if source_path(name) and not item.get("redacted")
            and hashlib.sha256(file_bytes(item)).hexdigest() == item["sha256"]}


def project(source, captured, changed, *, executables=None):
    """Read only a host-created tree of regular files. Prioritize changed paths over context."""
    files = original_records(captured)
    notes = []
    staged = {p.relative_to(source).as_posix(): p for p in source.rglob("*") if p.is_file()}
    for name in dict.fromkeys([*sorted(changed), *sorted(staged)]):
        path = staged.get(name)
        executable = name in executables if executables is not None else path and path.stat().st_mode & 0o100
        if not source_path(name):
            reason = "invalid repository path"
        elif path is None:
            reason = "available from pinned file capture" if name in files else "absent at this head or excluded during staging"
        elif name in files:
            if executable:
                files[name] = {**files[name], "executable": True}
            reason = "available"
        else:
            item = tree_record(name, path.read_bytes())
            if executable:
                item["executable"] = True
            files[name] = item
            reason = "available"
        if name in changed or reason != "available":
            notes.append(f"{display_path(name)} — {reason}")
    return files, notes
