"""Inspect portable entry points in a selected plugin folder without loading foreign code."""

import hashlib
import json
import os
import stat
import re

import yaml
from pathlib import Path

from pydantic import Field

from . import extension_catalog
from .models import Input, LocalPath, Short
from .store import Problem


class Migration(Input):
    path: LocalPath
    project_id: Short | None = None
    revision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class AdaptFeature(Migration):
    feature: str = Field(min_length=1, max_length=1600)
    source_file: str | None = Field(default=None, min_length=1, max_length=500)


def selected_source(root, relative):
    """Read one explicitly selected source file from the plugin tree."""
    from .acp_workspace import SECRET

    path = Path(relative)
    suffixes = {".c", ".cc", ".cpp", ".h", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".css",
                ".html", ".vue", ".svelte", ".py", ".go", ".rs", ".lua", ".rb", ".java", ".kt", ".swift", ".md"}
    if path.is_absolute() or path.suffix.lower() not in suffixes or any(part.startswith(".") for part in path.parts):
        raise Problem(422, "Choose a relative source file inside the selected plugin.")
    local = root / path
    if any((root / part).is_symlink() for part in [*path.parents, path]) or not local.resolve().is_relative_to(root):
        raise Problem(422, "Choose a regular source file inside the selected plugin.")
    try:
        fd = os.open(local, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 160000:
                raise Problem(422, "Choose a regular source file of at most 160 KB.")
            value = stream.read(160001).decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise Problem(422, "Cannot read the selected source file as UTF-8.") from exc
    if SECRET.search(value):
        raise Problem(422, "Choose a source file without credentials.")
    return {"file": path.as_posix(), "excerpt": value[:8000], "truncated": len(value) > 8000}



def adaptation_draft(request):
    from .acp_workspace import SECRET

    _, entries, revision = inventory(request.path)
    if revision != request.revision:
        raise Problem(409, "The plugin changed. Inspect it again before preparing the draft.")
    root = Path(request.path).resolve()
    excerpts = {}
    for names in (("README.md", "README.rst", "README.txt", "README"), ("LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING")):
        for name in names:
            path = root / name
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                continue
            try:
                value = extension_catalog.text_file(path, root)
            except Problem:
                continue
            if not SECRET.search(value):
                excerpts[name] = value[:4000]
                break
    source = {"plugin":root.name,"entries":[entry["path"] for entry in entries][:40],"documentation":excerpts}
    if request.source_file:
        source["selected_source"] = selected_source(root, request.source_file)
    scope = "project" if request.project_id else "global"
    return (f"Build a {scope} Chaathans extension with this behavior: {request.feature.strip()}\n\n"
            "Inspect Chaathans' interface capabilities and propose an implementation for local review. "
            "Use the source documentation below as reference material. Preserve applicable attribution and license notices when adapting source. "
            "Do not run or modify the source plugin.\n\n" + json.dumps(source, indent=2, ensure_ascii=False))


def inventory(raw):
    selected = Path(raw).expanduser()
    if not selected.is_absolute() or not selected.is_dir() or selected.is_symlink():
        raise Problem(422, "Choose an absolute plugin or skill folder.")
    root = selected.resolve()
    if root in (Path.home(), Path(root.anchor)):
        raise Problem(422, "Choose the individual plugin folder.")
    rows, entries = [], []

    def inspect(path):
        label = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            entries.append(
                {
                    "path": label,
                    "status": "skipped",
                    "detail": "Choose a regular, unlinked file.",
                }
            )
            return
        try:
            fd = os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
            )
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or not path.resolve().is_relative_to(root)
                ):
                    raise ValueError("Ineligible file")
                body = stream.read(160001)
                if len(body) > 160000:
                    raise ValueError("File too large")
                source = body.decode("utf-8")
            if path.name == "SKILL.md":
                name = path.parent.name
                if (
                    not extension_catalog.NAME.fullmatch(name)
                    or len(source) > 64000
                    or not source.strip()
                ):
                    raise Problem(
                        422,
                        "A portable skill needs a valid folder name and up to 64,000 characters.",
                    )
                source = source.replace("\r\n", "\n")
                if source.startswith("---\n"):
                    header = re.match(r"^---\n(.*?)\n---[ \t]*(?:\n|$)", source, re.S)
                    if not header or len(header[1]) > 12000:
                        raise ValueError("Malformed skill header")
                    fields = yaml.safe_load(header[1]) or {}
                    if not isinstance(fields, dict):
                        raise ValueError("Invalid skill metadata")
                    portable = {
                        k: v
                        for k, v in fields.items()
                        if k in ("name", "description", "license", "compatibility")
                        and isinstance(v, str)
                    }
                    for key in fields.keys() - portable.keys():
                        entries.append(
                            {
                                "path": f"{label}#{str(key)[:80]}",
                                "status": "skipped",
                                "detail": "Host metadata or hook declaration. Nested behavior was not inspected.",
                            }
                        )
                    source = (
                        "---\n"
                        + yaml.safe_dump(portable, sort_keys=False)
                        + "---\n"
                        + source[header.end() :]
                    )
                rows.append({"name": name, "kind": "skill", "instructions": source})
                entries.append(
                    {"path": label, "status": "portable", "detail": "skill · " + name}
                )
            else:
                config = json.loads(source)
                if not isinstance(config, dict):
                    raise ValueError("Invalid MCP manifest")
                definitions = config.get("mcpServers", config.get("servers", config))
                if not isinstance(definitions, dict) or len(definitions) > 32:
                    raise ValueError("Invalid MCP definitions")
                if not definitions:
                    entries.append(
                        {
                            "path": label,
                            "status": "skipped",
                            "detail": "No MCP definitions.",
                        }
                    )
                for name, definition in definitions.items():
                    try:
                        items = extension_catalog.servers({name: definition}, root)
                    except Problem as exc:
                        entries.append(
                            {
                                "path": label + "#" + name[:100],
                                "status": "skipped",
                                "detail": str(exc),
                            }
                        )
                        continue
                    rows.extend(items)
                    entries.append(
                        {"path": label, "status": "portable", "detail": "mcp · " + name}
                    )
        except Problem as exc:
            entries.append({"path": label, "status": "skipped", "detail": str(exc)})
        except (OSError, ValueError, TypeError, yaml.YAMLError):
            entries.append(
                {
                    "path": label,
                    "status": "skipped",
                    "detail": "Unreadable or invalid portable file.",
                }
            )

    def children(directory):
        values = []
        for p in directory.iterdir():
            if len(values) >= 128:
                raise Problem(
                    422,
                    "Choose a smaller individual plugin directory (up to 128 entries per folder).",
                )
            values.append(p)
        return sorted(values)

    for path in children(root):
        name = path.name
        if name in ("SKILL.md", ".mcp.json", "mcp.json"):
            inspect(path)
        elif name == "skills" and path.is_dir() and not path.is_symlink():
            for directory in children(path):
                entry = directory / "SKILL.md"
                if (
                    directory.is_dir()
                    and not directory.is_symlink()
                    and entry.is_file()
                ):
                    inspect(entry)
                else:
                    entries.append(
                        {
                            "path": directory.relative_to(root).as_posix(),
                            "status": "skipped",
                            "detail": "Missing a portable SKILL.md.",
                        }
                    )
        else:
            entries.append(
                {
                    "path": name,
                    "status": "skipped",
                    "detail": "Host-specific code, manifest or other file. Contents not imported.",
                }
            )
        if len(rows) > 96 or len(entries) > 256:
            raise Problem(422, "Choose a smaller individual plugin directory.")
    snapshot = json.dumps(
        [str(root), entries, rows], sort_keys=True, ensure_ascii=False
    )
    return rows, entries, hashlib.sha256(snapshot.encode()).hexdigest()


def register_routes(app, db):
    import asyncio

    @app.post("/api/portable-migration/draft")
    async def adapt(request: AdaptFeature):
        if request.project_id:
            db().get("project", request.project_id)
        return {"draft":await asyncio.to_thread(adaptation_draft,request)}

    @app.post("/api/portable-migration")
    async def migrate(request: Migration):
        if request.project_id:
            db().get("project", request.project_id)
        rows, entries, revision = await asyncio.to_thread(inventory, request.path)
        if request.revision is not None:
            if revision != request.revision:
                raise Problem(
                    409, "The plugin changed. Inspect it again before importing."
                )
            with db().transaction():
                for item in rows:
                    extension_catalog.register(
                        db(),
                        {**item, "project_id": request.project_id, "enabled": False},
                    )
        return {
            "entries": entries,
            "revision": revision,
            "portable": len(rows),
            "inspected": len(entries),
        }
