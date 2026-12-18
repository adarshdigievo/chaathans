"""Freeze the writer's source tree and prepare a private input directory for each reviewer."""

import gzip
import hashlib
import json
import re
import tempfile
from pathlib import Path

from . import acp_workspace, artifacts, pr_review_source
from .store import Problem


def source_root(session_directory):
    directory = Path(session_directory)
    work = directory / "workspace"
    if (directory / "nested-source").is_file():
        source = work / "source"
        if source.is_symlink() or not source.is_dir() or source.resolve() != work.resolve() / "source":
            raise ValueError("The private source directory changed.")
        return source
    return work


def freeze(directory, cwd, session_directory, files=None, *, pr_fixture=None):
    from . import experiment_workspace

    if pr_fixture:
        original = json.loads(artifacts.read(directory, pr_fixture))
        base = save(directory, original, "Committed PR source before the writer's edits.", verified_pr=True)
        private = Path(session_directory) / "workspace"
        if experiment_workspace.private_workspace(private, session_directory, cwd):
            private = source_root(session_directory)
            candidate = acp_workspace.snapshot(private, committed=True)
            # Preserve committed paths which the generic workspace walker skips.
            for name, item in original.items():
                if name not in candidate and not acp_workspace.confirmed_removal(private, name):
                    candidate[name] = item
            result = save(directory, candidate, "Writer's private tree after the turn.", verified_pr=True)
            result["base_digest"] = base["digest"]
            return result
        return base
    private = Path(session_directory) / "workspace"
    if experiment_workspace.private_workspace(private, session_directory, cwd):
        # A writer working on a disposable copy can have changes absent from the checkout.
        files = acp_workspace.snapshot(private, review=True)
    elif files is None:
        files = acp_workspace.snapshot(cwd, review=True)
    return save(directory, files, "Eligible text files in the writer workspace at turn completion.")


def save(directory, files, provenance, *, verified_pr=False):
    body = json.dumps(files,
                      ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    result = {"digest": artifacts.save(directory, gzip.compress(body, compresslevel=1, mtime=0)),
              "directory": "source/", "files": len(files), "scope": provenance}
    if verified_pr:
        result["verified_pr"] = True
    else:
        result["scope"] += " Local runtime state, linked, binary and oversized files are excluded."
    return result


def legacy_reference(store, writer):
    """A retried historical review may consult today's sources, explicitly marked as such."""
    from .orchestration import source_record

    if writer.get("source_run_id"):
        sensor = source_record(store, writer)
        fixture = sensor.get("source_fixture")
        if not fixture:
            return None
        files = json.loads(artifacts.read(store.directory, fixture))
        from .orchestration import verified_pr_fixture
        return save(store.directory, files, "Original captured source supplied to the background writer, before its changes.",
                    verified_pr=bool(verified_pr_fixture(store, writer)))
    if writer.get("pr_followup") or writer.get("worktree"):
        # The local binding may have moved to another PR since that turn.
        return None
    if writer.get("project_id"):
        root = Path(store.get("project", writer["project_id"])["path"])
    else:
        root = store.directory / "chat-workspaces" / writer["chat_id"]
    if root.is_dir():
        return save(store.directory, acp_workspace.snapshot(root, review=True),
                    "Current reference captured when this review was requested. The writer's historical workspace "
                    "was not frozen; these files may have changed since that turn.")


def prepared_workspace(work, directory):
    from . import experiment_workspace

    work = experiment_workspace.system_path(work)
    return (work == experiment_workspace.system_path(directory) / "workspace" and work.is_dir()
            and work.resolve(strict=True) == work)


def packet_files(directory, digest):
    payload = artifacts.read(directory, digest)
    files = {"review.json": {"text": payload.decode("utf-8")}}
    try:
        packet = json.loads(payload)
    except ValueError:
        packet = None  # Older evidence packets may be plain text.
    source = packet.get("writer_source") if isinstance(packet, dict) else None
    if source and source.get("digest"):
        entries = json.loads(gzip.decompress(artifacts.read(directory, source["digest"])))
        valid_path = pr_review_source.source_path if source.get("verified_pr") else acp_workspace.source_path
        def add_tree(prefix, entries):
            for path, value in entries.items():
                record = {"text": value} if isinstance(value, str) else value
                if not valid_path(path) or not isinstance(record, dict):
                    raise Problem(409, "The saved review source contains an invalid entry.")
                raw = pr_review_source.file_bytes(record)
                if record.get("sha256") and hashlib.sha256(raw).hexdigest() != record["sha256"]:
                    raise Problem(409, "The saved review source changed.")
                files[prefix + path] = record
        add_tree("source/", entries)
        if source.get("base_digest") and source["base_digest"] != source["digest"]:
            add_tree("base/", json.loads(gzip.decompress(artifacts.read(directory, source["base_digest"]))))
    return files, bool(source and source.get("verified_pr"))


def display_name(path):
    if pr_review_source.repository_path(path) and not acp_workspace.SECRET.search(path):
        return path
    return "[invalid path]"


def read_page(files, args):
    """Read only the captured records. Never resolve a model-supplied path on disk."""
    def visible(name):
        prefix, _, relative = name.partition("/")
        return (name == "review.json" or prefix in ("source", "base") and acp_workspace.source_path(relative))

    path = args.get("path")
    if path is None and "path" not in args:
        offset = args.get("offset", 0)
        if type(offset) is not int or offset < 0 or set(args) - {"offset"}:
            return {"error": "Choose a nonnegative file list offset."}
        names = sorted(name for name in files if display_name(name) == name and visible(name) and "text" in files[name])
        page = names[offset:offset + 60]
        return {"paths": page, "next": {"offset": offset + len(page)} if offset + len(page) < len(names) else None}

    line, column = args.get("line", 1), args.get("column", 0)
    if (set(args) - {"path", "line", "column"} or not pr_review_source.repository_path(path)
            or display_name(path) != path or not visible(path) or path not in files or "text" not in files[path]):
        return {"error": "That text file is unavailable in the frozen review snapshot."}
    if type(line) is not int or type(column) is not int or line < 1 or column < 0:
        return {"error": "Use a one-based line and a nonnegative column."}
    body = files[path]["text"]
    if "PRIVATE KEY-----" in body:
        # Mask the full block, even when a page starts in its middle.
        body = re.sub(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
                      lambda m: "[redacted]" + "\n[redacted]" * m.group().count("\n"), body, flags=re.S)
    lines = body.splitlines() or [""]
    if line > len(lines):
        return {"error": "Line is outside this frozen file."}
    result = []
    remaining = 8000
    for index in range(line - 1, min(line + 79, len(lines))):
        value = "[redacted]" if acp_workspace.SECRET.search(lines[index]) else lines[index]
        start = column if index == line - 1 else 0
        if start > len(value):
            return {"error": "Column is outside this frozen line."}
        fragment = value[start:start + remaining]
        result.append(fragment)
        remaining -= len(fragment) + 1
        if start + len(fragment) < len(value):
            following = {"path": path, "line": index + 1, "column": start + len(fragment)}
            break
        following = {"path": path, "line": index + 2} if index + 1 < len(lines) else None
        if remaining <= 0:
            break
    return {"path": path, "line": line, "column": column, "end_line": index + 1,
            "text": "\n".join(result), "next": following}


def install_inputs(session_directory, files, *, writable=False, repository=False):
    """Install host-owned inputs in the actual worker directory before its CLI starts."""
    work = session_directory / "workspace"
    if work.exists() or work.is_symlink():
        if not prepared_workspace(work, session_directory):
            raise Problem(409, "The review workspace has changed. Retry the review in a new session.")
        return work
    with tempfile.TemporaryDirectory(dir=session_directory) as temporary:
        staging = Path(temporary) / "workspace"
        staging.mkdir(mode=0o700)
        target = staging
        # Work on the whole revision beneath a neutral launch directory when it
        # contains project-level agent or MCP configuration.
        active = {".codex", ".claude", ".copilot", ".mcp.json", ".cursor", ".agents", ".github/hooks", ".gemini", ".agent"}
        if repository and any(path == name or path.startswith(name + "/") for path in files for name in active):
            target = staging / "source"
            target.mkdir(mode=0o700)
            (session_directory / "nested-source").touch(mode=0o600)
        acp_workspace.materialize(files, target, writable=writable)
        staging.rename(work)
    return work


def prepare(directory, session_directory, digest):
    files, _ = packet_files(directory, digest)
    return install_inputs(session_directory, files)
