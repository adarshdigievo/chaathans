"""Recover activity dates discarded by older native chat imports."""

import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from .native_dates import copilot_last_message, history_activity, native_timestamp


def _legacy_placeholder(imported_at, stamp):
    # Store.add used now() after the chat was inserted when replay supplied no timestamp.
    # Old now() always used UTC, millisecond precision, and an explicit +00:00 offset.
    return (isinstance(stamp, str) and isinstance(imported_at, str)
            and re.fullmatch(r".*\.\d{3}\+00:00", stamp) is not None
            and stamp >= imported_at)


def mark_unknown_message_time(chat, message):
    source = chat.get("native_import") or {}
    if (source.get("legacy_message_times") and message.get("imported")
            and (_legacy_placeholder(source["imported_at"], message.get("created_at"))
                 or not native_timestamp(message.get("created_at")))):
        message["native_time_unknown"] = True


def _snapshot_time(value, cutoff):
    stamp = native_timestamp(value)
    if stamp and datetime.fromisoformat(stamp) <= datetime.fromisoformat(cutoff):
        return stamp
    return None


@contextmanager
def _reader(path):
    try:
        connection = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)
    except (OSError, sqlite3.Error):
        yield None
        return
    with closing(connection):
        try:
            # One snapshot per index. A busy native agent should delay startup only once.
            connection.execute("BEGIN")
            connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
        except sqlite3.Error:
            yield None
        else:
            yield connection


def _rows(db, sql, args):
    if db is None:
        return []
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.Error:
        # A different native schema, a locked index, or an uninstalled provider is optional.
        return []


def _versioned_db(root, kind):
    versions = [(int(match[1]), path) for path in root.glob(f"{kind}_*.sqlite")
                if (match := re.fullmatch(rf"{kind}_(\d+)\.sqlite", path.name))]
    return max(versions)[1] if versions else root / (kind + ".sqlite")


def _codex_dates(chats):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    root = Path(os.environ.get("CODEX_SQLITE_HOME") or home).expanduser()
    sessions = json.dumps(list({c["native_import"]["session_id"] for c in chats}))
    with _reader(_versioned_db(root, "state")) as db:
        rows = _rows(db, """SELECT id,cwd,created_at,updated_at FROM threads
                            WHERE id IN (SELECT value FROM json_each(?))""", (sessions,))
    # The desktop catalog can survive compaction of the app-server's own thread index.
    with _reader(home / "sqlite" / "codex.db") as db:
        rows += _rows(db, """SELECT thread_id,cwd,source_created_at,source_updated_at FROM local_thread_catalog
                             WHERE host_id='local' AND thread_id IN (SELECT value FROM json_each(?))""", (sessions,))
    metadata = {(sid, cwd): (start, end) for sid, cwd, start, end in reversed(rows)}
    times = {}
    with _reader(_versioned_db(root, "thread_history")) as db:
        for chat in chats:
            source = chat["native_import"]
            key = source["session_id"], source.get("cwd")
            if key not in metadata:
                continue
            start, end = metadata[key]
            cutoff = source.get("imported_at") or chat["created_at"]
            # A thread can continue in Codex after import. The indexed rollout order gives
            # the last conversation item available at the snapshot boundary.
            cutoff_ms = round(datetime.fromisoformat(cutoff).timestamp() * 1000)
            last = _rows(db, """SELECT coalesce(completed_at_ms,started_at_ms,created_at_ms)
                FROM thread_items WHERE thread_id=? AND item_type IN ('userMessage','agentMessage')
                  AND coalesce(completed_at_ms,started_at_ms,created_at_ms) BETWEEN 1 AND ?
                ORDER BY rollout_ordinal DESC LIMIT 1""", (key[0], cutoff_ms))
            item_at = _snapshot_time(last[0][0], cutoff) if last else None
            times[chat["id"]] = _snapshot_time(start, cutoff), item_at or _snapshot_time(end, cutoff)
    return times


def _copilot_dates(chats):
    root = Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser()
    times = {}
    with _reader(root / "session-store.db") as db:
        for chat in chats:
            source = chat["native_import"]
            session_id = source["session_id"]
            metadata = _rows(db, "SELECT created_at,updated_at FROM sessions WHERE id=? AND cwd IS ?",
                             (session_id, source.get("cwd")))
            cutoff = source.get("imported_at") or chat["created_at"]
            last = copilot_last_message(root, session_id, cutoff, cwd=source.get("cwd"))
            if not metadata:
                if last:
                    times[chat["id"]] = None, last
                continue
            if not last:
                turns = _rows(db, """SELECT timestamp FROM turns WHERE session_id=?
                              AND julianday(timestamp)<=julianday(?) ORDER BY julianday(timestamp) DESC LIMIT 1""",
                              (session_id, cutoff))
                last = _copilot_sql_time(turns[0][0], cutoff) if turns else None
            start, end = metadata[0]
            times[chat["id"]] = _copilot_sql_time(start, cutoff), last or _copilot_sql_time(end, cutoff)
    return times


def _copilot_sql_time(value, cutoff):
    # The session store's SQLite datetime('now') defaults contain UTC without an offset.
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        value += "Z"
    return _snapshot_time(value, cutoff)


def repair_native_dates(store):
    candidates = [json.loads(raw) for (raw,) in store.db.execute("""
        SELECT c.data FROM objects c WHERE c.kind='chat' AND json_type(c.data,'$.native_import.session_id')='text'
        -- Comparing the two JSON ids lets SQLite use both columns of the chat_items expression index.
        AND EXISTS (SELECT 1 FROM objects m WHERE m.kind='message' AND json_extract(m.data,'$.chat_id')=json_extract(c.data,'$.id')
                    AND json_extract(m.data,'$.imported')=1)
        AND (json_type(data,'$.native_import.imported_at') IS NULL OR
             (json_extract(data,'$.native_import.legacy_message_times') AND json_extract(data,'$.native_import.last_activity_at') IS NULL
              AND json_extract(data,'$.native_import.provider') IN ('copilot','codex')))""")]
    if not candidates:
        return
    dates = {}
    for provider, reader in (("copilot", _copilot_dates), ("codex", _codex_dates)):
        chats = [c for c in candidates if c["native_import"].get("provider") == provider
                 and not c["native_import"].get("scope_project_id")
                 and native_timestamp(c["native_import"].get("imported_at") or c["created_at"])]
        if chats:
            dates.update(reader(chats))

    with store.transaction():
        for chat in candidates:
            source = chat["native_import"]
            imported_at = source.get("imported_at") or chat["created_at"]
            messages = store.db.execute("""SELECT json_extract(data,'$.imported'),json_extract(data,'$.created_at')
                FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=? ORDER BY seq""", (chat["id"],))
            native, local = [], []
            for imported, stamp in messages:
                if imported:
                    native.append(None if _legacy_placeholder(imported_at, stamp) else native_timestamp(stamp))
                elif date := native_timestamp(stamp):
                    local.append(date)
            for (stamp,) in store.db.execute("""SELECT coalesce(json_extract(data,'$.finished_at'),json_extract(data,'$.started_at'),
                json_extract(data,'$.created_at')) FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?""", (chat["id"],)):
                if date := native_timestamp(stamp):
                    local.append(date)
            start, session_at = dates.get(chat["id"], (None, None))
            activity = history_activity(native, session_at, last_message_dated=bool(native and native[-1]))
            start = min(filter(None, (start, *native, activity)), key=datetime.fromisoformat, default=imported_at)
            updated = max(filter(None, (activity, *local)), key=datetime.fromisoformat, default=imported_at)
            if (source.get("legacy_message_times") and source.get("last_activity_at") == activity
                    and chat["created_at"] == start and chat["updated_at"] == updated):
                continue
            store.db.execute("""UPDATE objects SET data=json_set(data,'$.native_import.imported_at',?,
                '$.native_import.last_activity_at',?,'$.native_import.legacy_message_times',json('true'),
                '$.created_at',?,'$.updated_at',?) WHERE kind='chat' AND id=?""",
                             (imported_at, activity, start, updated, chat["id"]))
