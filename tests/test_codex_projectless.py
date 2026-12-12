import json
import sqlite3
from pathlib import Path

import pytest

from chaathans.codex_projectless import codex_projectless_sessions, is_codex_projectless


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    return tmp_path / ".codex-global-state.json"


def test_generated_shapes_require_native_evidence_and_matching_output(desktop):
    root = Path.home() / "Documents" / "Codex"
    cwd = root / "2026-11-22" / "release-notes"
    desktop.write_text(json.dumps({
        "projectless-thread-ids": ["both", "legacy", "conflict", "assigned", "bad-hint"],
        "thread-project-assignments": {"assigned": {"projectId": "tools", "projectKind": "local"}},
        "electron-owner-value:thread-projectless-output-directories:one": {
            "both":str(cwd / "outputs"), "unmarked":str(cwd / "outputs"),
            "conflict":str(cwd / "outputs"), "bad-hint":"relative",
        },
        "electron-owner-value:thread-projectless-output-directories:two": {"conflict": str(root / "outputs")},
    }))
    marked = codex_projectless_sessions()
    assert is_codex_projectless(marked, "both", cwd)
    assert is_codex_projectless(marked, "legacy", root / "2026-11-22-quick-check")
    for other in (cwd / "nested", root / "my-library", Path.home() / "src" / cwd.name,
                  root / "2026-11-22" / "different", cwd / ".." / cwd.name):
        assert not is_codex_projectless(marked, "both", other)
    for thread in ("unmarked", "conflict", "assigned", "bad-hint"):
        assert not is_codex_projectless(marked, thread, cwd)


def test_desktop_and_app_server_project_assignments_override_stale_markers(desktop):
    home = desktop.parent
    desktop.write_text(json.dumps({
        "projectless-thread-ids":["keep", "new-assignment", "server", "catalog"],
        "electron-owner-atoms:owner": {
            "thread-workspace-state-v1:new-assignment":{"project": {"id":"tools"}},
        },
    }))
    (home / "sqlite").mkdir()
    for db, schema, row in (
        (home / "sqlite" / "codex.db", "local_thread_catalog(thread_id TEXT, project_id TEXT)", "catalog"),
        (home / "state_10.sqlite", "threads(id TEXT, project_id TEXT)", "server"),
    ):
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE " + schema)
            conn.execute("INSERT INTO " + schema.split("(")[0] + " VALUES (?, 'tools')", (row,))
    (home / "state_9.sqlite").touch()
    assert codex_projectless_sessions() == {"keep":None}
    with sqlite3.connect(home / "state_10.sqlite") as conn:
        conn.execute("INSERT INTO threads VALUES ('keep','new-project')")
    assert not codex_projectless_sessions()


def test_missing_damaged_and_replaced_metadata(desktop):
    assert not codex_projectless_sessions()
    desktop.write_text("not json")
    assert not codex_projectless_sessions()
    desktop.write_text(json.dumps({"projectless-thread-ids":["old"]}))
    assert codex_projectless_sessions() == {"old":None}
    replacement = desktop.with_suffix(".tmp")
    replacement.write_text(json.dumps({"projectless-thread-ids":["new"]}))
    replacement.replace(desktop)
    assert codex_projectless_sessions() == {"new":None}
    (desktop.parent / "state_5.sqlite").write_bytes(b"damaged")
    assert not codex_projectless_sessions()


def test_native_workspace_state_distinguishes_explicit_null_from_incomplete_record(desktop):
    desktop.write_text(json.dumps({
        "electron-persisted-atom-state": {
            "thread-workspace-state-v1:projectless":{
                "revision":"r1", "project":None, "applied":None, "pending":None,
            },
            "thread-workspace-state-v1:incomplete":{"project":None},
        },
    }))
    assert codex_projectless_sessions() == {"projectless":None}
