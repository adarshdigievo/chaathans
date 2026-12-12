import json
import sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from chaathans import native_history
from chaathans.store import Store
from test_core_api import client
from test_worktree_import_repair import imported_chat


@pytest.fixture
def scratch_root(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    config = {"darwin": home / "Library/Application Support", "win32": home / "AppData/Roaming"}.get(
        sys.platform, home / ".config"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("APPDATA", str(config))
    return config / "Claude/scratch-workspaces"


def project(store, folder):
    return store.add("project", name=folder.name, path=str(folder), mode="open", is_git=False)


def test_launch_moves_scratch_imports_to_one_offs_and_retires_the_empty_alias(tmp_path, scratch_root):
    data = tmp_path / "data"
    store = Store(data)
    folder = scratch_root / "account" / "session" / "scratch-date"
    alias = project(store, folder)
    chat = imported_chat(store, alias["id"], folder, "claude")
    message = store.add("message", role="assistant", content="Original reply", chat_id=chat["id"])
    nested = imported_chat(store, alias["id"], folder / "notes", "claude", destination="automatic")
    store.close()

    for _ in range(2):
        with client(data) as http:
            store = http.app.state.host.store
            assert store.items("project") == []
            assert http.get("/api/projects/" + alias["id"]).status_code == 410
            assert {c["id"] for c in store.items("chat", project_id=None)} == {chat["id"], nested["id"]}
            for old in [chat, nested]:
                updated = store.get("chat", old["id"])
                assert updated["updated_at"] == old["updated_at"]
                assert updated["native_import"]["cwd"] == old["native_import"]["cwd"]
                assert not updated["native_import"]["can_resume"]
            assert store.items("message", chat_id=chat["id"]) == [message]


@pytest.mark.parametrize("field", ["top_pinned", "sidebar_pinned"])
def test_regroup_keeps_a_pinned_generated_project(tmp_path, scratch_root, field):
    data = tmp_path / "data"
    store = Store(data)
    folder = scratch_root / "temporary"
    alias = project(store, folder)
    store.update("project", alias["id"], **{field:True})
    chat = imported_chat(store, alias["id"], folder, "claude")
    store.close()
    with client(data) as http:
        state = http.get("/api/state").json()
        assert state["projects"][0]["id"] == alias["id"] and state["projects"][0][field]
        assert next(c for c in state["chats"] if c["id"] == chat["id"])["project_id"] is None


def test_launch_preserves_deliberate_destinations_active_work_and_other_projects(tmp_path, scratch_root):
    data = tmp_path / "data"
    store = Store(data)
    folder = scratch_root / "scratch-active"
    alias = project(store, folder)
    repo = project(store, tmp_path / "projects" / "Claude/scratch-workspaces" / "my-project")
    automatic = imported_chat(store, alias["id"], folder, "claude", destination="automatic")
    busy = imported_chat(store, alias["id"], folder, "claude", destination="automatic")
    store.add("approval", chat_id=busy["id"], status="pending")
    checkout = folder / "real checkout"
    checkout.mkdir(parents=True)
    (checkout / ".git").write_text("gitdir: ../checkout-metadata\n")
    unchanged = [
        busy,
        imported_chat(store, alias["id"], checkout / "lib", "claude"),
        imported_chat(store, alias["id"], folder, "claude", destination="original"),
        imported_chat(store, alias["id"], folder, "claude", destination="project"),
        imported_chat(store, alias["id"], folder, "custom-scoped", scope_project_id=alias["id"]),
        imported_chat(store, alias["id"], tmp_path / "elsewhere", "claude"),
        imported_chat(store, repo["id"], Path(repo["path"]), "claude"),
        imported_chat(store, repo["id"], folder, "claude", destination="project"),
        store.add("chat", title="Created here", project_id=alias["id"], archived=False),
    ]
    store.close()

    with client(data) as http:
        store = http.app.state.host.store
        assert store.get("chat", automatic["id"])["project_id"] is None
        assert {p["id"] for p in store.items("project")} == {alias["id"], repo["id"]}
        assert [store.get("chat", row["id"]) for row in unchanged] == unchanged


def test_launch_checks_codex_projectless_status_per_chat(tmp_path, monkeypatch):
    home = tmp_path / "home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    root = home / "Documents" / "Codex"
    data = tmp_path / "data"
    store = Store(data)
    mixed = project(store, root / "2026-11-22" / "test-an-import")
    empty_after_repair = project(store, root / "2026-11-23-test-a-task")
    removed = project(store, root / "2026-11-23-old-task")
    manual_project = project(store, home / "src")

    def session(alias, provider="codex", **options):
        return imported_chat(store, alias["id"], Path(alias["path"]), provider, session_id=str(uuid4()), **options)

    moved = [session(mixed, destination="automatic"), session(empty_after_repair)]
    explicit = [session(mixed, destination="project"), session(mixed, destination="original")]
    scoped = session(mixed, scope_project_id=mixed["id"])
    busy = session(mixed)
    store.add("approval", chat_id=busy["id"], status="pending")
    assigned_by_codex = session(mixed)
    native_project = session(mixed, native_project_id="my-project")
    unlisted = session(mixed)
    elsewhere = imported_chat(store, manual_project["id"], Path(mixed["path"]), "codex", session_id=str(uuid4()))
    archived = session(removed)
    store.db.execute("UPDATE objects SET data=json_set(data, '$.workspace_removed_at','old') WHERE id=?", (removed["id"],))
    store.db.execute("UPDATE objects SET data=json_set(data, '$.archived', json('true'),'$.archived_by_project',?) WHERE id=?",
                     (removed["id"], archived["id"]))
    archived = store.get("chat", archived["id"])
    other_agent = imported_chat(store, mixed["id"], Path(mixed["path"]) / "notes", "claude",
                                session_id=moved[0]["native_import"]["session_id"])
    listed = [row["native_import"] for row in (*moved, *explicit, scoped, busy, assigned_by_codex, native_project, elsewhere, archived)]
    metadata = {
        "projectless-thread-ids": [row["session_id"] for row in listed],
        "electron-owner-value:thread-projectless-output-directories:test":
            {row["session_id"]: str(Path(row["cwd"]) / "outputs") for row in listed},
        "thread-project-assignments": {assigned_by_codex["native_import"]["session_id"]: "my-project"},
    }
    (codex_home / ".codex-global-state.json").write_text(json.dumps(metadata))
    store.close()

    read_state = Mock(wraps=native_history.codex_projectless_sessions)
    monkeypatch.setattr(native_history, "codex_projectless_sessions", read_state)
    with client(data) as http:
        store = http.app.state.host.store
        read_state.assert_called_once_with()
        for old in moved:
            chat = store.get("chat", old["id"])
            assert chat["project_id"] is None
            assert chat["updated_at"] == old["updated_at"]
            assert chat["native_import"]["cwd"] == old["native_import"]["cwd"]
        assert http.get("/api/projects/" + empty_after_repair["id"]).status_code == 410
        assert {p["id"] for p in store.items("project")} == {mixed["id"], manual_project["id"]}
        for old in [*explicit, scoped, busy, assigned_by_codex, native_project, unlisted, elsewhere, other_agent, archived]:
            assert store.get("chat", old["id"]) == old


def test_launch_skips_codex_state_when_all_folder_chats_are_other_providers(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    data = tmp_path / "data"
    store = Store(data)
    folder = tmp_path / "Documents/Codex/project"
    alias = project(store, folder)
    chat = imported_chat(store, alias["id"], folder, "claude")
    store.close()
    read_state = Mock(side_effect=AssertionError("Unrelated provider accessed the Codex registry"))
    monkeypatch.setattr(native_history, "codex_projectless_sessions", read_state)
    with client(data) as http:
        read_state.assert_not_called()
        assert http.app.state.host.store.get("chat", chat["id"]) == chat
