"""Remove a project from the workspace without losing its history or touching disk."""

import json
from contextlib import nullcontext
from datetime import datetime

from .chat_lifecycle import ACTIVE, OUTSTANDING
from .preview_services import ACTIVE_STATES as PREVIEW_ACTIVE
from .native_dates import native_timestamp
from .store import Problem, now


class ProjectAlreadyOpen(Problem):
    def __init__(self, project):
        super().__init__(409, "This project folder is already open.")
        self.project = project


def by_folder(store, path):
    row = store.db.execute(
        "SELECT data FROM objects WHERE kind='project' AND json_extract(data,'$.path')=?", (str(path),)
    ).fetchone()
    return json.loads(row[0]) if row else None


def removed_names(store):
    return [
        {"id": identifier, "name": name}
        for identifier, name in store.db.execute("""
            SELECT id,json_extract(data,'$.name') FROM objects WHERE kind='project'
            AND json_extract(data,'$.workspace_removed_at') IS NOT NULL ORDER BY seq
        """)
    ]


def remove(host, project_id):
    store = host.store
    store.get("project", project_id)
    for watch in store.items("watch", project_id=project_id):
        lock = host.watches.locks.get(watch["id"])
        task = host.watch_tasks.get(watch["id"])
        if (lock and lock.locked()) or (task and not task.done()):
            raise Problem(409, "Wait for the current watch check to finish, then remove this project.")
    with store.transaction():
        # Old runs can retain their project even when the user moved the chat.
        # An occupied chat moved into this project can retain its original run IDs.
        blocker = store.db.execute("""
            SELECT kind, coalesce(json_extract(data,'$.title'),kind) FROM objects
            WHERE (json_extract(data,'$.project_id')=? OR json_extract(data,'$.chat_id') IN (
                SELECT id FROM objects WHERE kind='chat' AND json_extract(data,'$.project_id')=?
            )) AND (
                (kind='preview' AND json_extract(data,'$.status') IN (SELECT value FROM json_each(?))) OR
                (kind='run' AND json_extract(data,'$.status') IN (SELECT value FROM json_each(?))) OR
                (kind='approval' AND json_extract(data,'$.status') IN (SELECT value FROM json_each(?))) OR
                (kind='visual_reminder' AND json_extract(data,'$.status')='scheduled') OR
                (kind='tonight' AND json_extract(data,'$.status') IN ('scheduled','queued')) OR
                (kind='goal' AND json_extract(data,'$.status')='active')
            ) ORDER BY seq LIMIT 1
        """, (project_id, project_id, json.dumps(sorted(PREVIEW_ACTIVE)), json.dumps(sorted(ACTIVE)), json.dumps(sorted(OUTSTANDING)))).fetchone()
        if blocker:
            action = {"preview":"Stop the preview in its chat", "run":"Finish or stop the run in its chat", "approval":"Resolve the approval in Needs you",
                      "visual_reminder":"Cancel the reminder in its chat or wait for delivery",
                      "tonight":"Finish or cancel the Tonight plan", "goal":"Pause or finish the active goal"}[blocker[0]]
            raise Problem(409, f"{action} before removing the project: {blocker[1]}")
        stamp = now()
        store.db.execute("""
            UPDATE objects SET data=json_set(data,'$.archived',json('true'),'$.archived_by_project',?,
                '$.archived_at',?,'$.updated_at',CASE WHEN json_extract(data,'$.native_import') IS NULL
                    THEN ? ELSE json_extract(data,'$.updated_at') END)
                WHERE kind='chat' AND json_extract(data,'$.project_id')=?
                AND NOT coalesce(json_extract(data,'$.archived'),0)
        """, (project_id, stamp, stamp, project_id))
        store.db.execute("""
            UPDATE objects SET data=json_set(data,'$.enabled',json('false')) WHERE kind='watch'
                AND json_extract(data,'$.project_id')=?
        """, (project_id,))
        store.db.execute("""
            UPDATE objects SET data=json_set(data,'$.workspace_removed_at',?, '$.updated_at',?)
            WHERE (kind='project' AND id=?) OR
                (kind IN ('watch','extension','adapter','cue','memory','suggestion','goal') AND json_extract(data,'$.project_id')=?)
        """, (stamp, stamp, project_id, project_id))
    host.wake.set()
    return {"id":project_id, "removed_at":stamp}


def reopen(store, project):
    identifier = project["id"]
    with nullcontext() if store.db.in_transaction else store.transaction():
        stamp = now()
        store.db.execute("""
            UPDATE objects SET data=json_set(json_remove(data,'$.workspace_removed_at'),'$.updated_at',?)
            WHERE json_extract(data,'$.workspace_removed_at') IS NOT NULL AND (
                (kind='project' AND id=?) OR json_extract(data,'$.project_id')=?
            )
        """, (stamp, identifier, identifier))
        # Older versions copied the archive time into the sidebar's activity field.
        # Recover only rows that still carry that exact marker and their import provenance.
        clobbered = store.db.execute("""
            SELECT id, coalesce(json_extract(data,'$.native_import.last_activity_at'),
                                json_extract(data,'$.native_import.imported_at'))
            FROM objects WHERE kind='chat' AND json_extract(data,'$.archived_by_project')=?
            AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.native_import') IS NOT NULL
            AND json_extract(data,'$.updated_at')=json_extract(data,'$.archived_at')
        """, (identifier, identifier)).fetchall()
        for chat_id, native_activity in clobbered:
            records = store.db.execute("""
                SELECT ?
                UNION ALL SELECT json_extract(data,'$.created_at') FROM objects WHERE kind='message'
                        AND json_extract(data,'$.chat_id')=? AND NOT coalesce(json_extract(data,'$.imported'),0)
                UNION ALL SELECT coalesce(json_extract(data,'$.finished_at'),json_extract(data,'$.started_at'),
                        json_extract(data,'$.created_at')) FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
            """, (native_activity, chat_id, chat_id))
            latest = max(filter(None, (native_timestamp(value) for (value,) in records)),
                         key=datetime.fromisoformat, default=None)
            if latest:
                store.update("chat", chat_id, touch=False, updated_at=latest)
        store.db.execute("""
            UPDATE objects SET data=json_set(json_remove(data,'$.archived_by_project','$.archived_at'),'$.archived',json('false'),
                '$.updated_at',CASE WHEN json_extract(data,'$.native_import') IS NULL
                    THEN ? ELSE json_extract(data,'$.updated_at') END)
                WHERE kind='chat' AND json_extract(data,'$.project_id')=?
                AND json_extract(data,'$.archived_by_project')=?
        """, (stamp, identifier, identifier))
    return store.get("project", identifier)
