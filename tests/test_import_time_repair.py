import json
import sqlite3
from datetime import datetime
from uuid import uuid4

from chaathans.native_date_repair import mark_unknown_message_time, repair_native_dates
from chaathans.store import Store

IMPORTED = "2026-11-22T12:00:00.102+00:00"
PLACEHOLDER = "2026-11-22T12:00:00.103+00:00"
FIRST = "2026-11-02T09:00:00Z"
LAST = "2026-11-03T10:00:00Z"
LOCAL = "2026-11-23T10:00:00Z"


def imported(store, provider, folder="/project", sid=None):
    return store.add("chat", title="Imported", archived=False, sidebar_pinned=True, project_id=None,
                     created_at=IMPORTED, native_import={"cwd":folder, "provider":provider,
                     "session_id":sid or str(uuid4()), "account":"fixture" })


def unix(stamp):
    return int(datetime.fromisoformat(stamp).timestamp())


def test_repair_uses_stored_message_times_and_keeps_later_local_activity(tmp_path):
    store = Store(tmp_path)
    try:
        chat = imported(store, "claude")
        original = store.add("message", imported=True, chat_id=chat["id"], created_at=LAST, content="history")
        absent = store.add("message", imported=True, chat_id=chat["id"], created_at=PLACEHOLDER, content="undated")
        local = store.add("message", chat_id=chat["id"], created_at=LOCAL, content="follow-up")
        store.add("run", chat_id=chat["id"], created_at=LOCAL, finished_at="2026-11-23T10:00:02Z")
        store.update("chat", chat["id"], archived=True)  # a workspace edit is not a reply
        untouched = store.add("chat", title="Regular")
        repair_native_dates(store)
        fixed = store.get("chat",chat["id"])
        assert fixed["native_import"]["imported_at"] == IMPORTED
        assert fixed["native_import"]["last_activity_at"] == fixed["created_at"] == LAST
        assert fixed["updated_at"] == "2026-11-23T10:00:02Z"
        assert fixed["archived"] and fixed["sidebar_pinned"]
        assert store.get("chat", untouched["id"]) == untouched
        assert store.get("message", absent["id"]) == absent
        for entry in (original, local, absent):
            mark_unknown_message_time(fixed, entry)
        assert absent["native_time_unknown"] is True
        assert "native_time_unknown" not in original and "native_time_unknown" not in local
        current = {"native_import":{"imported_at":IMPORTED,"last_activity_at":LAST}}
        known = {"imported":True,"created_at":IMPORTED}
        mark_unknown_message_time(current, known)
        assert "native_time_unknown" not in known
        before = store.db.total_changes
        repair_native_dates(store)
        assert store.db.total_changes == before
    finally:
        store.close()


def test_codex_migration_prefers_last_message_present_at_import_and_retries_missing_sources(tmp_path, monkeypatch):
    root = tmp_path/"codex"
    root.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(root))
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(root))
    store = Store(tmp_path/"workspace")
    try:
        chat = imported(store, "codex")
        sid = chat["native_import"]["session_id"]
        other = imported(store, "codex", "/different")
        for row in (chat, other):
            store.add("message", imported=True, chat_id=row["id"], created_at=PLACEHOLDER)
        repair_native_dates(store)
        assert store.get("chat", chat["id"])["native_import"]["last_activity_at"] is None
        before = store.db.total_changes
        repair_native_dates(store)
        assert store.db.total_changes == before
        with sqlite3.connect(root/"state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id,cwd,created_at,updated_at)")
            db.execute("INSERT INTO threads VALUES(?,?,?,?)", (sid,"/project",unix(FIRST),unix(LOCAL)))
            db.execute("INSERT INTO threads VALUES(?,?,?,?)", (other["native_import"]["session_id"],"/project",unix(FIRST),unix(LAST)))
        with sqlite3.connect(root/"thread_history_1.sqlite") as db:
            db.execute("CREATE TABLE thread_items(thread_id,item_type,rollout_ordinal,created_at_ms,started_at_ms,completed_at_ms)")
            for i,stamp in enumerate((FIRST, LAST, LOCAL)):
                ms = unix(stamp)*1000
                db.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)",(sid,"agentMessage",i,ms-10,ms-10,ms))
        repair_native_dates(store)
        fixed = store.get("chat",chat["id"])
        assert fixed["updated_at"] == fixed["native_import"]["last_activity_at"] == LAST
        assert fixed["created_at"] == FIRST
        assert store.get("chat",other["id"])["native_import"]["last_activity_at"] is None
    finally:
        store.close()


def test_copilot_prefers_verified_conversation_event_and_falls_back_to_turn_date(tmp_path, monkeypatch):
    root = tmp_path/"copilot"
    root.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(root))
    store = Store(tmp_path/"workspace")
    try:
        indexed, event_only = imported(store, "copilot"), imported(store, "copilot")
        with sqlite3.connect(root/"session-store.db") as db:
            db.execute("CREATE TABLE sessions(id,cwd,created_at,updated_at)")
            db.execute("CREATE TABLE turns(session_id,timestamp)")
            for row in (indexed,event_only):
                sid = row["native_import"]["session_id"]
                db.execute("INSERT INTO sessions VALUES(?,?,?,?)", (sid,"/project","2026-11-02 09:00:00",LOCAL))
                store.add("message", imported=True, chat_id=row["id"], created_at=PLACEHOLDER)
            sid = indexed["native_import"]["session_id"]
            db.executemany("INSERT INTO turns VALUES(?,?)", [(sid,"2026-11-03 10:00:00"),(sid,LOCAL)])
            db.execute("INSERT INTO turns VALUES(?,?)", (event_only["native_import"]["session_id"],FIRST))
        path = root/"session-state"/event_only["native_import"]["session_id"]/"events.jsonl"
        path.parent.mkdir(parents=True)
        events = [{"type":"session.start","data":{"sessionId":event_only["native_import"]["session_id"],"context":{"cwd":"/project"}}}]
        events.extend({"type":kind,"timestamp":stamp,"data":{"content":"text"}} for kind,stamp in
                      (("user.message",LAST),("tool.execution",LAST),("assistant.message",LOCAL)))
        path.write_text("\n".join(json.dumps(event) for event in events))
        repair_native_dates(store)
        for row in (indexed, event_only):
            repaired = store.get("chat",row["id"])
            assert repaired["created_at"] == FIRST and repaired["updated_at"] == LAST
    finally:
        store.close()


def test_busy_native_database_defers_recovery_until_it_can_take_one_snapshot(tmp_path):
    from chaathans.native_date_repair import _reader

    path = tmp_path / "locked.sqlite"
    with sqlite3.connect(path) as writer:
        writer.execute("CREATE TABLE sessions(id)")
        writer.execute("BEGIN EXCLUSIVE")
        with _reader(path) as locked:
            assert locked is None
        writer.rollback()
        with _reader(path) as unlocked:
            assert unlocked.in_transaction
            assert unlocked.execute("SELECT count(*) FROM sessions").fetchone() == (0,)
