"""Identify Codex Desktop's generated work folders using its native thread metadata."""

import json
import os
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path


_GENERATED = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[/\-][a-z0-9][a-z0-9-]*")
_OUTPUTS = "thread-projectless-output-directories"


def _valid_workspace_location(value):
    if value is None:
        return True
    if not isinstance(value, dict) or not isinstance(value.get("cwd"), str):
        return False
    return all(isinstance(value.get(key), list) and all(isinstance(item, str) for item in value[key])
               for key in ("projectSources", "runtimeWorkspaceRoots"))


def _workspace_index(state):
    if not isinstance(state, dict):
        return {}
    ids = state.get("projectless-thread-ids", [])
    assigned = state.get("thread-project-assignments", {})
    if not isinstance(ids, list) or not isinstance(assigned, dict):
        return {}
    candidates = {key for key in ids if isinstance(key, str) and key}
    projects = set(assigned)
    for key, atoms in state.items():
        if key != "electron-persisted-atom-state" and not key.startswith("electron-owner-atoms:"):
            continue
        if not isinstance(atoms, dict):
            continue
        for name, workspace in atoms.items():
            if not name.startswith("thread-workspace-state-v1:") or not isinstance(workspace, dict):
                continue
            thread = name.removeprefix("thread-workspace-state-v1:")
            if (workspace.get("project", False) is None and isinstance(workspace.get("revision"), str)
                    and all(key in workspace and _valid_workspace_location(workspace[key]) for key in ("applied", "pending"))):
                candidates.add(thread)
            else:
                projects.add(thread)
    sessions = dict.fromkeys(candidates - projects)
    for key, directories in state.items():
        if key != _OUTPUTS and not key.startswith(f"electron-owner-value:{_OUTPUTS}:"):
            continue
        if not isinstance(directories, dict):
            continue
        for thread, value in directories.items():
            if thread not in sessions:
                continue
            if isinstance(value, str) and value and "\0" not in value:
                output = Path(value)
                if output.is_absolute() and (sessions[thread] is None or sessions[thread] == output):
                    sessions[thread] = output
                    continue
            # Owners with conflicting metadata cannot establish this thread's folder.
            del sessions[thread]
    return sessions


def _sqlite_settings(path):
    state = {}
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] > 1:
            return {}
        rows = db.execute("""
            SELECT scope, key, value FROM settings
            WHERE (scope = 'global' AND (key IN ('projectless-thread-ids', 'thread-project-assignments', ?)
                                         OR key GLOB ?))
               OR ((scope = 'atom' OR scope GLOB 'electron-owner-atoms:*') AND key GLOB 'thread-workspace-state-v1:*')
        """, (_OUTPUTS, f"electron-owner-value:{_OUTPUTS}:*"))
        for scope, key, raw in rows:
            if not isinstance(raw, str):
                raise ValueError("Invalid Codex Desktop setting")
            if scope == "global":
                state[key] = json.loads(raw)
            else:
                group = "electron-persisted-atom-state" if scope == "atom" else scope
                state.setdefault(group, {})[key] = json.loads(raw)
    return state


def _revision(path):
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


@lru_cache(maxsize=1)
def _desktop_index(path, revision, wal_revision=None):
    if path.suffix == ".sqlite":
        return _workspace_index(_sqlite_settings(path))
    return _workspace_index(json.loads(path.read_bytes()))


def _load_desktop_index(home):
    path = home / ".codex-global-state.sqlite"
    try:
        revision = _revision(path)
    except FileNotFoundError:
        path = home / ".codex-global-state.json"
        try:
            revision = _revision(path)
        except FileNotFoundError:
            path = home / ".codex-global-state.json.bak"
            revision = _revision(path)
        return _desktop_index(path, revision)
    try:
        wal = _revision(path.with_suffix(".sqlite-wal"))
    except FileNotFoundError:
        wal = None
    return _desktop_index(path, revision, wal)


def codex_projectless_sessions() -> dict[str, Path | None]:
    """Get positive native markers. A canonical app-server project assignment takes precedence."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    try:
        marked = _load_desktop_index(home).copy()
        if not marked:
            return {}
        sqlite_home = Path(os.environ.get("CODEX_SQLITE_HOME") or home).expanduser()
        versions = [(int(match[1]), db) for db in sqlite_home.glob("state_*.sqlite")
                    if (match := re.fullmatch(r"state_(\d+)\.sqlite", db.name))]
        databases = [(home / "sqlite" / "codex.db", "local_thread_catalog", "thread_id")]
        if versions:
            databases.append((max(versions)[1], "threads", "id"))
        for database, table, field in databases:
            if not database.is_file():
                continue
            with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as conn:
                if not any(col[1] == "project_id" for col in conn.execute(f"PRAGMA table_info({table})")):
                    continue
                for (assigned,) in conn.execute(
                    f"SELECT {field} FROM {table} WHERE {field} IN (SELECT value FROM json_each(?)) AND project_id IS NOT NULL",
                    (json.dumps(list(marked)),),
                ):
                    marked.pop(assigned, None)
        return marked
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        return {}


def is_codex_projectless(sessions: dict[str, Path | None], session_id: str, cwd: str | Path | None) -> bool:
    if session_id not in sessions or not isinstance(cwd, (str, Path)):
        return False
    try:
        folder = Path(cwd)
        relative = folder.relative_to(Path.home() / "Documents" / "Codex")
    except (ValueError, OSError, RuntimeError):
        return False
    # Match both generated folder layouts used by Codex Desktop. Nested checkouts have their own identity.
    if not _GENERATED.fullmatch(relative.as_posix()):
        return False
    output = sessions[session_id]
    return output is None or output == folder / "outputs"
