"""Transactional host state and replayable activity."""

import json
import os
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def project_initiative(level, role):
    if level == "no":
        return "no"
    return "low" if (role or "").strip().casefold() == "contributor" else level


def project_policy(item, level):
    initiative = project_initiative(level, item.get("role"))
    mode = item.get("local_experiments", "inherit")
    return {**item, "initiative": initiative, "local_experiments": mode,
            "experiments_enabled": level != "no" and (mode == "on" or (mode == "inherit" and initiative == "high"))}


class Problem(Exception):
    def __init__(self, status, message, *, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def lock_workspace(handle):
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def backup_database(db, directory):
    folder = directory / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    destination = folder / f"workspace-v{version}-{uuid4().hex}.sqlite3"
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    os.close(descriptor)
    target = sqlite3.connect(destination)
    try:
        db.backup(target)
    except BaseException:
        target.close()
        destination.unlink(missing_ok=True)
        raise
    target.close()
    return destination


class Store:
    @property
    def storage_version(self):
        # The first saved worktree binding can change this during a session.
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def __init__(self, directory, *, wait_for_desktop_shutdown=False):
        self.file_leases = Counter()
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = (self.directory / "host.lock").open("a+b")
        self.desktop_stopping = self.directory / ".desktop-host-stopping"
        # After a desktop crash the previous host may still be closing its
        # providers. Only that host can release the real operating-system lock.
        deadline = time.monotonic() + 15
        while True:
            try:
                lock_workspace(self.lock)
                break
            except OSError as exc:
                if not wait_for_desktop_shutdown or not self.desktop_stopping.exists() or time.monotonic() >= deadline:
                    self.lock.close()
                    raise RuntimeError("Another Chaathans host owns this data directory.") from exc
                time.sleep(0.1)
        self.desktop_stopping.unlink(missing_ok=True)
        # CPython's statement cache can mix rows when readers share a connection
        # across threads (python/cpython#118172). Each cursor needs its own statement.
        self.db = sqlite3.connect(
            self.directory / "workspace.sqlite3", isolation_level=None,
            check_same_thread=False, cached_statements=0,
        )
        version = self.storage_version
        if version not in (0, 1, 2):
            self.close()
            raise RuntimeError("This workspace requires a newer Chaathans host.")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS objects (
                seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, id TEXT NOT NULL,
                data TEXT NOT NULL CHECK(json_valid(data)), UNIQUE(kind,id)
            );
            CREATE INDEX IF NOT EXISTS chat_items ON objects(kind,json_extract(data,'$.chat_id'));
            CREATE INDEX IF NOT EXISTS due_watches ON objects(kind, json_extract(data,'$.next_check_at'), seq)
            WHERE kind='watch' AND json_extract(data,'$.enabled') AND json_extract(data,'$.workspace_removed_at') IS NULL;
            CREATE INDEX IF NOT EXISTS project_items ON objects(kind,json_extract(data,'$.project_id'));
            CREATE INDEX IF NOT EXISTS status_items ON objects(kind,json_extract(data,'$.status'))
            WHERE json_extract(data,'$.status') IS NOT NULL;
            CREATE INDEX IF NOT EXISTS active_memory_scope ON objects(
                json_extract(data,'$.project_id'), json_extract(data,'$.chat_id')
            ) WHERE kind='memory' AND json_extract(data,'$.active')=1
                    AND json_extract(data,'$.workspace_removed_at') IS NULL;
            CREATE TABLE IF NOT EXISTS memory_versions (
                memory_id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(memory_id,revision)
            ) WITHOUT ROWID;
            CREATE TRIGGER IF NOT EXISTS delete_memory_versions AFTER DELETE ON objects WHEN old.kind='memory' BEGIN
                DELETE FROM memory_versions WHERE memory_id=old.id;
            END;
            CREATE INDEX IF NOT EXISTS session_file_drafts ON objects(
                json_extract(data,'$.project_id'), json_extract(data,'$.session_key'), json_extract(data,'$.path')
            ) WHERE kind='approval' AND json_extract(data,'$.kind')='file_edit';
            CREATE INDEX IF NOT EXISTS project_folders ON objects(json_extract(data,'$.path')) WHERE kind='project';
            CREATE INDEX IF NOT EXISTS workspace_replies ON objects(seq)
            WHERE kind='message' AND json_extract(data,'$.role')='assistant' AND NOT coalesce(json_extract(data,'$.imported'),0);
            CREATE INDEX IF NOT EXISTS completed_user_work ON objects(json_extract(data,'$.finished_at'))
            WHERE kind='run' AND json_extract(data,'$.origin')='user' AND json_extract(data,'$.status')='completed';
            CREATE INDEX IF NOT EXISTS experiment_reports ON objects(json_extract(data,'$.finished_at'))
            WHERE kind='run' AND json_extract(data,'$.experiment')=1;
            CREATE INDEX IF NOT EXISTS github_task_refresh ON objects(coalesce(json_extract(data,'$.github_checked_at'),''))
            WHERE kind='run' AND json_extract(data,'$.provider')='github-inbox' AND json_extract(data,'$.github_resolved') IS NULL;
            CREATE INDEX IF NOT EXISTS due_review_checks ON objects(json_extract(data,'$.next_at'))
            WHERE kind='review_check';
            CREATE INDEX IF NOT EXISTS due_goals ON objects(kind,json_extract(data,'$.next_run_at'))
            WHERE kind='goal' AND json_extract(data,'$.status')='active' AND json_extract(data,'$.workspace_removed_at') IS NULL;
            CREATE INDEX IF NOT EXISTS bounded_run_deadlines ON objects(json_extract(data,'$.ends_at'))
            WHERE kind='run' AND json_extract(data,'$.status') IN ('queued','running','waiting')
              AND NOT coalesce(json_extract(data,'$.stop_requested'),0) AND json_extract(data,'$.ends_at') IS NOT NULL;
            CREATE INDEX IF NOT EXISTS bounded_reviews ON objects(json_extract(data,'$.review_of'))
            WHERE kind='run' AND json_extract(data,'$.auto_review')=1 AND json_extract(data,'$.ends_at') IS NOT NULL;
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, run_id TEXT NOT NULL, data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS run_events ON events(run_id,seq);
            CREATE INDEX IF NOT EXISTS user_permission_decisions ON events(run_id,seq)
            WHERE json_extract(data,'$.type')='permission' AND json_type(data,'$.decision') IS NOT NULL;
            CREATE TABLE IF NOT EXISTS snapshots (
                watch_id TEXT PRIMARY KEY, body BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_images (
                run_id TEXT NOT NULL, digest TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(run_id,digest)
            );
            CREATE TABLE IF NOT EXISTS chat_images (
                chat_id TEXT NOT NULL, digest TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(chat_id,digest)
            );
            CREATE TABLE IF NOT EXISTS chat_files (
                chat_id TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
                mime TEXT NOT NULL, size INTEGER NOT NULL, digest TEXT NOT NULL, data BLOB NOT NULL,
                PRIMARY KEY(chat_id,id)
            );
            CREATE TRIGGER IF NOT EXISTS cleanup_chat_files AFTER DELETE ON objects
            WHEN old.kind='chat' BEGIN DELETE FROM chat_files WHERE chat_id=old.id; END;
            CREATE TRIGGER IF NOT EXISTS move_chat_memories AFTER UPDATE OF data ON objects
            WHEN new.kind='chat' AND json_extract(old.data,'$.project_id') IS NOT json_extract(new.data,'$.project_id')
            BEGIN
                UPDATE objects SET data=json_set(json_remove(data,'$.workspace_removed_at'),
                    '$.project_id',json_extract(new.data,'$.project_id'))
                WHERE kind='memory' AND json_extract(data,'$.chat_id')=new.id;
            END;
            CREATE TABLE IF NOT EXISTS released_chat_images (
                chat_id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(chat_id,digest)
            );
            CREATE TRIGGER IF NOT EXISTS cleanup_released_images AFTER DELETE ON chat_images
            BEGIN DELETE FROM released_chat_images WHERE chat_id=old.chat_id AND digest=old.digest; END;
            CREATE INDEX IF NOT EXISTS due_reminders ON objects(json_extract(data,'$.due_at'))
            WHERE kind='visual_reminder' AND json_extract(data,'$.status')='scheduled';
            CREATE UNIQUE INDEX IF NOT EXISTS imported_native_session ON objects(
                json_extract(data,'$.native_import.provider'), json_extract(data,'$.native_import.account'),
                json_extract(data,'$.native_import.session_id'))
            WHERE kind='chat' AND json_extract(data,'$.native_import.session_id') IS NOT NULL;
            CREATE TRIGGER IF NOT EXISTS cleanup_chat_images AFTER DELETE ON objects
            WHEN old.kind='chat' BEGIN
              DELETE FROM chat_images WHERE chat_id=old.id;
              DELETE FROM objects WHERE kind='visual_reminder' AND json_extract(data,'$.chat_id')=old.id;
            END;
            CREATE TRIGGER IF NOT EXISTS cleanup_run_images AFTER DELETE ON objects
            WHEN old.kind='run' BEGIN DELETE FROM run_images WHERE run_id=old.id; END;
            CREATE TABLE IF NOT EXISTS settings (id TEXT PRIMARY KEY, data TEXT NOT NULL);
        """)
        # Earlier worktree builds could save bindings in version 1. Older
        # hosts ignore them when dispatching, approving or restarting previews.
        if version < 2 and self.db.execute("""
            SELECT 1 FROM objects WHERE
                (kind IN ('chat','run','approval','preview') AND json_extract(data,'$.worktree.path') IS NOT NULL)
                OR (kind='preview' AND json_extract(data,'$.pr_followup.path') IS NOT NULL)
            LIMIT 1
        """).fetchone():
            self.db.execute("PRAGMA user_version=2")
        elif version == 0:
            self.db.execute("PRAGMA user_version=1")
        from . import experiment_results, notebook_pages
        from .copilot_history import repair_retry_failures
        from .message_search import install

        notebook_pages.install(self.db)
        self.uses_fts5 = install(self.db)
        repair_retry_failures(self)
        experiment_results.backfill_verdicts(self.db)

        # Recognize legacy reassessments in parent order for this connection only.
        # Keep the historical provider and every revision's poll state intact.
        self.db.execute("CREATE TEMP TABLE github_reassessments(id TEXT PRIMARY KEY)")
        reassessments = self.db.execute("""
            SELECT id, data FROM objects WHERE kind='run' AND json_extract(data,'$.reassessment_of') IS NOT NULL
              AND json_extract(data,'$.provider') IS NULL AND json_extract(data,'$.origin')='watch'
              AND json_extract(data,'$.github_work')='feedback_fix' AND json_extract(data,'$.remote_kind')='pr'
            ORDER BY seq
        """).fetchall()
        for identifier, data in reassessments:
            child = json.loads(data)
            parent = self.db.execute("SELECT data FROM objects WHERE kind='run' AND id=?",
                                     (child["reassessment_of"],)).fetchone()
            source = json.loads(parent[0]) if parent else {}
            if self.github_source(source) and all(
                child.get(k) and child[k] == source.get(k)
                for k in ("watch_id", "project_id", "chat_id", "repository", "subject_number", "remote_kind")
            ):
                self.db.execute("INSERT INTO github_reassessments VALUES (?)", (identifier,))
        self.db.execute("""
            CREATE TEMP VIEW github_task_sources AS
            SELECT id,seq,data FROM objects WHERE kind='run' AND json_extract(data,'$.provider')='github-inbox'
            UNION ALL
            SELECT s.id,s.seq,s.data FROM github_reassessments r JOIN objects s ON s.id=r.id
            WHERE s.kind='run' AND json_extract(s.data,'$.provider') IS NULL
        """)

        # Removing an automatic experiment watch was the original per-project opt-out.
        self.db.execute("""
            UPDATE objects SET data=json_set(data,'$.local_experiments','off')
            WHERE kind='project' AND json_type(data,'$.local_experiments') IS NULL
              AND EXISTS (SELECT 1 FROM settings WHERE id='idle-dismissed:' || objects.id AND data='true')
        """)

        # Older chat rules retained the project they were saved in after a move.
        # Keep their IDs, content, active state, and source attribution intact.
        self.db.execute("""
            UPDATE objects AS rule SET data=json_patch(
                json_set(rule.data,'$.project_id',json_extract(chat.data,'$.project_id')),
                json_object('workspace_removed_at',json_extract(project.data,'$.workspace_removed_at')))
            FROM objects AS chat LEFT JOIN objects AS project
                ON project.kind='project' AND project.id=json_extract(chat.data,'$.project_id')
            WHERE rule.kind='memory' AND chat.kind='chat' AND chat.id=json_extract(rule.data,'$.chat_id')
                AND json_extract(rule.data,'$.project_id') IS NOT json_extract(chat.data,'$.project_id')
        """)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.rollback()
            raise
        else:
            self.db.commit()

    def _write_object(self, collection, changes, sql, params):
        # The first checkout binding and its compatibility guard must commit
        # together, including when the caller already owns the transaction.
        bound = (collection in {"chat", "run", "approval", "preview"} and changes.get("worktree")
                 or collection == "preview" and changes.get("pr_followup"))
        if not bound or self.storage_version == 2:
            self.db.execute(sql, params)
            return
        with nullcontext() if self.db.in_transaction else self.transaction():
            self.db.execute(sql, params)
            self.db.execute("PRAGMA user_version=2")

    def add(self, collection, *, identifier=None, created_at=None, updated_at=None, **fields):
        if collection == "project":
            from .models import DEFAULT_PROJECT_ROLE

            fields["role_source"] = "explicit" if fields.get("role") else "default"
            fields["role"] = fields.get("role") or DEFAULT_PROJECT_ROLE
        stamp = created_at or now()
        item = dict(id=identifier or uuid4().hex, created_at=stamp, updated_at=updated_at or stamp, **fields)
        self._write_object(
            collection, fields, "INSERT INTO objects(kind,id,data) VALUES(?,?,?)", (collection, item["id"], json.dumps(item))
        )
        if collection == "project":
            return project_policy(item, self.setting("preferences", {}).get("initiative", "medium"))
        return item

    def get(self, kind, identifier):
        row = self.db.execute(
            "SELECT data FROM objects WHERE kind=? AND id=?", (kind, identifier)
        ).fetchone()
        if row is None:
            raise Problem(404, f"{kind.capitalize()} was not found.")
        item = json.loads(row[0])
        if item.get("workspace_removed_at"):
            raise Problem(410, "This project was removed. Reopen its folder to use it again.")
        if kind == "project":
            return project_policy(item, self.setting("preferences", {}).get("initiative", "medium"))
        return item

    def items(self, kind, **filters):
        sql = "SELECT data FROM objects WHERE kind=?"
        params = [kind]
        if kind in {"project", "watch", "memory", "extension", "adapter", "cue", "suggestion", "goal"}:
            sql += " AND json_extract(data,'$.workspace_removed_at') IS NULL"
        for key, value in filters.items():
            if key not in {"project_id", "chat_id", "status", "run_id", "goal_id", "review_of", "helper_of", "request_id"}:
                raise ValueError(key)
            sql += f" AND json_extract(data,'$.{key}') IS ?"
            params.append(value)
        items = [json.loads(row[0]) for row in self.db.execute(sql + " ORDER BY seq", params)]
        if kind == "project":
            level = self.setting("preferences", {}).get("initiative", "medium")
            return [project_policy(item, level) for item in items]
        return items

    def due_watches(self, stamp):
        rows = self.db.execute("""
            SELECT data FROM objects
            WHERE kind='watch' AND json_extract(data,'$.enabled') AND json_extract(data,'$.workspace_removed_at') IS NULL
              AND json_extract(data,'$.next_check_at') <= ?
            ORDER BY json_extract(data,'$.next_check_at'), seq
        """, (stamp,))
        return (json.loads(row[0]) for row in rows)

    def memory_summaries(self):
        rows = self.db.execute("""
            SELECT id, json_extract(data,'$.project_id'), json_extract(data,'$.chat_id'),
                   COALESCE(json_extract(data,'$.revision'),1), COALESCE(json_extract(data,'$.active'),1)
            FROM objects WHERE kind='memory' AND json_extract(data,'$.workspace_removed_at') IS NULL ORDER BY seq
        """)
        return [{"id": identifier, "project_id": project, "chat_id": chat, "revision": revision, "active": bool(active)}
                for identifier, project, chat, revision, active in rows]

    def recent_responses(self):
        # Experiments and unsuccessful scheduled reports can lack a final agent message.
        rows = self.db.execute("""
            WITH delivered_responses(message_id, chat_id, preview, delivered, experiment_id, result_id,
                                     ordinal, run_id, supersedes) AS (
            SELECT m.id, c.id, substr(trim(json_extract(m.data,'$.content')),1,200),
                   coalesce(json_extract(r.data,'$.finished_at'),json_extract(m.data,'$.created_at')) AS delivered,
                   NULL AS experiment_id,
                   CASE WHEN json_extract(r.data,'$.schedule_owner_chat_id')=c.id THEN r.id END AS result_id,
                   m.seq AS ordinal, r.id, json_extract(r.data,'$.revision_of')
            FROM objects AS m
            JOIN objects AS c ON c.kind='chat' AND c.id=json_extract(m.data,'$.chat_id')
            LEFT JOIN objects AS r ON r.kind='run' AND r.id=json_extract(m.data,'$.run_id')
            WHERE m.kind='message' AND json_extract(m.data,'$.role')='assistant' AND NOT coalesce(json_extract(m.data,'$.imported'),0)
              AND NOT coalesce(json_extract(c.data,'$.archived'),0)
              AND (json_extract(m.data,'$.run_id') IS NULL OR json_extract(r.data,'$.status')='completed')
              AND NOT coalesce(json_extract(r.data,'$.experiment'),0) AND json_extract(r.data,'$.proactive_outdated') IS NULL
              AND (json_extract(r.data,'$.final_message_id') IS NULL OR json_extract(r.data,'$.final_message_id')=m.id)
              AND length(trim(json_extract(m.data,'$.content')))>0
              AND NOT (coalesce(json_extract(r.data,'$.auto_review'),0)
                AND NOT coalesce(json_extract(r.data,'$.owner_requested'),0)
                AND EXISTS (
                    SELECT 1 FROM objects writer WHERE writer.kind='run' AND writer.id=json_extract(r.data,'$.review_of')
                      AND json_extract(writer.data,'$.chat_id')=c.id AND json_extract(writer.data,'$.origin')='watch'))
            UNION ALL
            SELECT coalesce(m.id,r.id), c.id,
                   substr(coalesce(nullif(trim(json_extract(m.data,'$.content')),''),
                                   nullif(json_extract(r.data,'$.summary'),''),json_extract(r.data,'$.title')),1,200),
                   json_extract(r.data,'$.finished_at'),
                   CASE WHEN json_extract(r.data,'$.experiment')=1 THEN r.id END,
                   CASE WHEN json_extract(r.data,'$.schedule_owner_chat_id')=c.id THEN r.id END, coalesce(m.seq,r.seq),
                   -- Live and repaired Copilot failures both preserve the original.
                   -- An ordinary failed revision still replaces the draft.
                   r.id, CASE WHEN json_extract(r.data,'$.provider')='copilot'
                               AND json_extract(r.data,'$.status')='failed'
                               AND json_extract(r.data,'$.stop_reason')='provider_error'
                              THEN NULL ELSE json_extract(r.data,'$.revision_of') END
            FROM objects AS r
            JOIN objects AS c ON c.kind='chat' AND c.id=json_extract(r.data,'$.chat_id')
            LEFT JOIN objects AS m ON m.kind='message' AND json_extract(r.data,'$.status')='completed'
              AND m.id=coalesce(json_extract(r.data,'$.final_message_id'), (
                  SELECT last.id FROM objects AS last WHERE last.kind='message'
                    AND json_extract(last.data,'$.chat_id')=c.id AND json_extract(last.data,'$.run_id')=r.id
                    AND json_extract(last.data,'$.role')='assistant' ORDER BY last.seq DESC LIMIT 1))
            WHERE r.kind='run' AND json_extract(r.data,'$.proactive_outdated') IS NULL
              AND (
                (json_extract(r.data,'$.tonight_id') IS NOT NULL AND json_extract(r.data,'$.status') IN ('cancelled','failed','interrupted','blocked'))
              OR ((json_extract(r.data,'$.experiment')=1 OR
                (json_extract(r.data,'$.schedule_owner_chat_id')=c.id
                 AND NOT coalesce(json_extract(r.data,'$.manual_trigger'),0) AND json_extract(r.data,'$.status')!='completed'))
                AND json_extract(r.data,'$.status') IN ('completed','failed','interrupted','blocked')))
              AND json_extract(r.data,'$.finished_at') IS NOT NULL
              AND json_extract(r.data,'$.retry_run_id') IS NULL AND NOT coalesce(json_extract(c.data,'$.archived'),0)
            )
            SELECT message_id, chat_id, preview, delivered, experiment_id, result_id, ordinal
            FROM delivered_responses AS response
            WHERE NOT EXISTS (
                SELECT 1 FROM delivered_responses AS revision
                WHERE revision.supersedes IS NOT NULL AND revision.supersedes=response.run_id
                  AND revision.chat_id=response.chat_id)
            ORDER BY delivered DESC,ordinal DESC LIMIT 30
        """)
        return [dict(id=msg, chat_id=chat, preview=preview, at=stamp,
                     **({"experiment_run_id": experiment} if experiment else {}),
                     **({"result_run_id": result} if result else {}))
                for msg, chat, preview, stamp, experiment, result, _ in rows]

    def run_summaries(self, chat_id=None):
        # Keep large evidence and source excerpts in SQLite until the run is opened.
        sql = """SELECT json_set(json_remove(data, '$.context', '$.assignment', '$.notebook_result', '$.memory_refs'),
                   '$.evidence_count', coalesce(json_array_length(data,'$.evidence'),0),
                   '$.evidence', json('[]')) FROM objects WHERE kind='run'"""
        args = ()
        if chat_id is not None:
            sql += " AND json_extract(data,'$.chat_id')=?"
            args = (chat_id,)
        return [json.loads(row[0]) for row in self.db.execute(sql + " ORDER BY seq", args)]

    def update(self, collection, identifier, *, touch=True, **changes):
        item = self.get(collection, identifier)
        item.update(changes)
        navigation_only = collection in {"project", "chat"} and changes and changes.keys() <= {"top_pinned", "sidebar_pinned", "sidebar_hidden"}
        if touch and not navigation_only:
            item["updated_at"] = now()
        if collection == "project":
            item.pop("initiative", None)
            item.pop("experiments_enabled", None)
            if "role" in changes:
                item["role_source"] = "explicit"
        self._write_object(
            collection, changes, "UPDATE objects SET data=? WHERE kind=? AND id=?", (json.dumps(item), collection, identifier)
        )
        return self.get(collection, identifier) if collection == "project" else item

    def remove(self, kind, identifier):
        self.get(kind, identifier)
        self.db.execute("DELETE FROM objects WHERE kind=? AND id=?", (kind, identifier))

    def event(self, run_id, event):
        cursor = self.db.execute(
            "INSERT INTO events(run_id,data) VALUES(?,?)", (run_id, json.dumps(dict(event, at=now())))
        )
        return cursor.lastrowid

    def events(self, run_id, after=0, limit=500):
        rows = self.db.execute(
            "SELECT seq,data FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
            (run_id, after, limit),
        )
        return [dict(json.loads(body), seq=seq) for seq, body in rows]

    def event_page(self, run_id, after, view, limit=500):
        # A high-water mark lets quiet views skip past deltas without polling them again.
        end = self.db.execute("SELECT max(seq) FROM events WHERE run_id=?", (run_id,)).fetchone()[0] or 0
        operator = {"activity": "!=", "tools": "="}[view]
        kind = "tool" if view == "tools" else "delta"
        rows = self.db.execute(
            f"""SELECT seq,data FROM events WHERE run_id=? AND seq>? AND seq<=?
                AND json_extract(data,'$.type') {operator} ? ORDER BY seq LIMIT ?""",
            (run_id, after, end, kind, limit + 1),
        ).fetchall()
        more = len(rows) > limit
        events = [dict(json.loads(body), seq=seq) for seq, body in rows[:limit]]
        return {"events": events, "next": events[-1]["seq"] if more else max(after, end), "has_more": more}

    def setting(self, key, default):
        row = self.db.execute("SELECT data FROM settings WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))

    def snapshot(self, identifier):
        return self.db.execute("SELECT body FROM snapshots WHERE watch_id=?", (identifier,)).fetchone()[0]

    def set_snapshot(self, identifier, body):
        self.db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?)", (identifier, body))

    def backup(self):
        return backup_database(self.db, self.directory)

    def github_source(self, sensor):
        return sensor.get("provider") == "github-inbox" or (
            sensor.get("provider") is None and self.db.execute(
                "SELECT 1 FROM github_reassessments WHERE id=?", (sensor.get("id"),)
            ).fetchone() is not None
        )

    def close(self):
        self.db.close()
        self.lock.close()
