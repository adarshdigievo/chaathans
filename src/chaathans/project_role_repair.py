"""Recover the default role for projects opened by older native chat imports."""

import json
from datetime import datetime, timedelta
from pathlib import Path

from .models import DEFAULT_PROJECT_ROLE

_PROJECT_FIELDS = {"id", "name", "path", "mode", "is_git", "role", "created_at", "updated_at"}
_MARKER = "repaired-native-import-roles-v1"


def _same_import_tick(left, right):
    # The old importer stamped the folder and its import in successive clock reads.
    try:
        return abs(datetime.fromisoformat(left) - datetime.fromisoformat(right)) <= timedelta(milliseconds=1)
    except (TypeError, ValueError, OverflowError):
        return False


def _automatic_source(chat):
    source = chat.get("native_import")
    if (isinstance(source, dict) and isinstance(source.get("cwd"), str)
            and source.get("session_id") and source.get("provider") and not source.get("scope_project_id")
            and source.get("destination") in (None, "automatic", "original")):
        return source
    return {}


def _opened_by_import(store, seq, project, retired):
    directory = project["path"]
    next_chat = store.db.execute("SELECT data FROM objects WHERE seq=? AND kind='chat'", (seq + 1,)).fetchone()
    if next_chat:
        chat = json.loads(next_chat[0])
        source = _automatic_source(chat)
        if (chat.get("project_id") == project["id"] and source.get("cwd") == directory
                and _same_import_tick(project["created_at"], source.get("imported_at"))):
            return True

    # Regrouping moved previously imported chats in place and retired their exact
    # worktree alias as it created the main checkout. No new chat was inserted.
    older_chats = store.db.execute("""SELECT data FROM objects WHERE kind='chat'
        AND json_extract(data,'$.project_id')=? AND seq<? AND json_type(data,'$.native_import')='object'""",
        (project["id"], seq))
    for (data,) in older_chats:
        source = _automatic_source(json.loads(data))
        alias = retired.get(source.get("cwd"))
        if not alias or not _same_import_tick(project["created_at"], alias["workspace_removed_at"]):
            continue
        worktree = Path(alias["path"])
        if (worktree.is_absolute() and worktree.parent.parent.name == "copilot-worktrees"
                and worktree.parent.parent.parent / worktree.parent.name == Path(directory)
                and alias.get("created_at") == alias.get("updated_at")):
            return True
    return False


def repair_imported_roles(store):
    if store.setting(_MARKER, False):
        return
    with store.transaction():
        projects = [(seq, json.loads(data)) for seq, data in store.db.execute(
            "SELECT seq,data FROM objects WHERE kind='project' AND json_extract(data,'$.role_source') IS NULL"
        )]
        retired = {p["path"]: p for _, p in projects if p.get("workspace_removed_at") and p.get("path")}
        for seq, project in projects:
            if project.get("role"):
                if (project["role"] != "Maintainer" or set(project) - _PROJECT_FIELDS
                        or project.get("mode") != "open" or not project.get("path")
                        or project.get("name") != Path(project["path"]).name
                        or project.get("created_at") != project.get("updated_at")
                        or not _opened_by_import(store, seq, project, retired)):
                    continue
            store.db.execute("""UPDATE objects SET data=json_set(data,'$.role',?,'$.role_source','default')
                WHERE kind='project' AND id=?""", (DEFAULT_PROJECT_ROLE, project["id"]))
        store.set_setting(_MARKER, True)
