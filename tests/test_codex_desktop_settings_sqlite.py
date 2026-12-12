import json
import sqlite3
from contextlib import closing

from chaathans.codex_projectless import codex_projectless_sessions


def test_sqlite_is_authoritative_and_reads_only_thread_grouping_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(tmp_path))
    (tmp_path / ".codex-global-state.json").write_text(json.dumps({"projectless-thread-ids": ["stale"]}))
    output = tmp_path / "outputs"
    empty_workspace = {"revision": "r1", "project": None, "applied": None, "pending": None}
    database = tmp_path / ".codex-global-state.sqlite"
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA user_version=1")
        writer.execute("CREATE TABLE settings(scope TEXT, key TEXT, value TEXT, PRIMARY KEY (scope, key)) WITHOUT ROWID")
        writer.executemany("INSERT INTO settings VALUES(?, ?, ?)", [
            ("global", "projectless-thread-ids", json.dumps(["one-off", "assigned", "owner-assigned"])),
            ("global", "thread-project-assignments", json.dumps({"assigned": {"projectId": "p", "projectKind": "local"}})),
            ("global", "electron-owner-value:thread-projectless-output-directories:owner", json.dumps({"one-off": str(output)})),
            ("atom", "thread-workspace-state-v1:atom-chat", json.dumps(empty_workspace)),
            ("electron-owner-atoms:owner", "thread-workspace-state-v1:owner-chat", json.dumps(empty_workspace)),
            ("electron-owner-atoms:owner", "thread-workspace-state-v1:owner-assigned",
             json.dumps({**empty_workspace, "project": {"projectKind": "local", "projectId": "p"}})),
            ("electron-owner-atoms:owner", "unrelated-atom", "not valid JSON"),
            ("global", "other-setting", "not valid JSON"),
        ])
        writer.commit()
        assert codex_projectless_sessions() == {"one-off": output, "atom-chat": None, "owner-chat": None}
        writer.execute("UPDATE settings SET value='[]' WHERE key='projectless-thread-ids'")
        writer.commit()
        assert codex_projectless_sessions() == {"atom-chat": None, "owner-chat": None}


def test_damaged_authoritative_state_keeps_projects_and_ignores_stale_fallbacks(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(tmp_path))
    (tmp_path / ".codex-global-state.json.bak").write_text(json.dumps({"projectless-thread-ids": ["backup"]}))
    assert codex_projectless_sessions() == {"backup": None}
    (tmp_path / ".codex-global-state.json").write_text("damaged")
    assert codex_projectless_sessions() == {}
    (tmp_path / ".codex-global-state.json").write_text(json.dumps({"projectless-thread-ids": ["old"]}))
    (tmp_path / ".codex-global-state.sqlite").write_bytes(b"damaged")
    assert codex_projectless_sessions() == {}
