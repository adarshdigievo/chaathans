"""Read-only host directory navigation and signed-in GitHub repository suggestions."""

import heapq
import os
import re
from pathlib import Path
from urllib.parse import urlencode

from .github_inbox import gh_json
from .github_source import REPOSITORY, SourceError
from .store import Problem


def selectable(path, service_dir):
    return not (
        path in (Path(path.anchor), Path.home().resolve())
        or service_dir.is_relative_to(path)
        or path.is_relative_to(service_dir)
    )


def existing_folders(paths, service_dir):
    found, errors = {}, []
    for raw in dict.fromkeys(paths):
        try:
            folder = Path(raw).expanduser()
            if not folder.is_absolute():
                raise Problem(422, "Enter an absolute folder path or start with ~.")
            folder = folder.resolve(strict=True)
            if not folder.is_dir() or not selectable(folder, service_dir):
                raise Problem(422, "Choose a project folder separate from the home and service directories.")
            found[folder] = (folder / ".git").exists()
        except Problem as exc:
            errors.append({"path": raw, "detail": str(exc)})
        except (OSError, RuntimeError, ValueError):
            errors.append({"path": raw, "detail": "Choose an existing folder you can read."})
    return found, errors


def folders(location, service_dir):
    try:
        path = Path(location or "~").expanduser()
        if not path.is_absolute():
            raise Problem(422, "Enter an absolute folder path or start with ~.")
        path = path.resolve(strict=True)
        if path.is_relative_to(service_dir):
            raise Problem(403, "The Chaathans data folder is private.")
        with os.scandir(path) as entries:
            def visible():
                for entry in entries:
                    try:
                        if entry.name.startswith(".") or not entry.is_dir():
                            continue
                        child = Path(entry.path)
                        # The listed parent is canonical. Only links need another filesystem walk.
                        if entry.is_symlink():
                            child = child.resolve(strict=True)
                        if child.is_relative_to(service_dir):
                            continue
                        yield entry.name
                    except (OSError, RuntimeError):
                        continue
            names = heapq.nsmallest(201, visible(), key=lambda name: (name.casefold(), name))
    except PermissionError as exc:
        raise Problem(403, "Permission denied. Choose a folder you can read.") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise Problem(422, "Folder unavailable. Enter a readable folder path.") from exc
    return {
        "path": str(path),
        "parent": str(path.parent) if path != path.parent else None,
        "selectable": selectable(path, service_dir),
        "entries": [{"name": name, "path": str(path / name)} for name in names[:200]],
        "truncated": len(names) > 200,
    }


def repositories(query):
    term = re.sub(r"\s*/\s*", "/", query.strip())
    if term and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_.-]*)?", term):
        return []
    if term:
        owner, slash, name = term.partition("/")
        search = f"user:{owner} {name} in:name" if slash else f"{owner} in:name"
        endpoint = "search/repositories?" + urlencode({"q": search, "per_page": 12})
    else:
        endpoint = "user/repos?sort=pushed&per_page=12"
    try:
        payload, _ = gh_json(endpoint)
    except SourceError as exc:
        raise Problem(503, "GitHub suggestions are unavailable. Check gh auth status or enter a repository manually.") from exc
    rows = payload.get("items", []) if isinstance(payload, dict) else payload
    return [
        {"name": row["full_name"], "private": bool(row.get("private"))}
        for row in (rows or [])[:12]
        if isinstance(row, dict) and isinstance(row.get("full_name"), str)
        and REPOSITORY.fullmatch(row["full_name"])
    ]
