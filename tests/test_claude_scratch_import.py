from pathlib import Path

import pytest

from chaathans.native_history import is_claude_scratch_workspace
from test_core_api import client, post
from test_native_history import HistoryRuntime


def test_only_claude_app_data_scratch_folders_are_transient(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    roaming = tmp_path / "roaming profile"
    config = tmp_path / "xdg config"
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    for base in (tmp_path / "Library" / "Application Support", roaming, config):
        scratch = base / "Claude" / "scratch-workspaces"
        assert is_claude_scratch_workspace(scratch)
        assert is_claude_scratch_workspace(str(scratch / "account" / "session" / "nested"))
        assert not is_claude_scratch_workspace(base / "Claude" / "scratch-workspaces-archive")
        assert not is_claude_scratch_workspace(scratch / ".." / "a-real-project")
    assert not is_claude_scratch_workspace(tmp_path / "projects" / "Claude" / "scratch-workspaces")
    assert not is_claude_scratch_workspace("Claude/scratch-workspaces")


def test_scratch_import_stays_one_off_even_if_its_source_is_open_as_a_project(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "Library" / "Application Support" / "Claude" / "scratch-workspaces" / "scratch-chat"
    folder.mkdir(parents=True)
    runtime = HistoryRuntime(folder)
    prefix = "/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        project = post(http, "/projects", {"path":str(folder)})
        entry = http.get("/api" + prefix).json()["sessions"][0]
        assert entry["cwd"] == str(folder) and entry["project_path"] is None and entry["suggested_project_id"] is None
        saved = post(http, prefix + "/import", {"session_id":"one"})
        chat = http.get("/api/chats/" + saved["chat_id"]).json()
        assert chat["project_id"] is None
        assert chat["native_import"]["cwd"] == str(folder) and not saved["can_resume"]
        assert runtime.loaded == [("test", "one", str(folder))]
        assert [row["content"] for row in chat["messages"]] == ["Native user text", "Native response"]
        chosen = post(http, prefix + "/import", {"session_id":"two","project_id":project["id"]})
        chat = http.get("/api/chats/" + chosen["chat_id"]).json()
        assert chat["project_id"] == project["id"] and chosen["can_resume"]


def test_deleted_scratch_folder_discovered_during_replay_imports_without_creating_a_project(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "Library" / "Application Support" / "Claude" / "scratch-workspaces" / "removed"
    runtime = HistoryRuntime(folder)
    listing, replay = runtime.list_native_sessions, runtime.load_native_session

    async def list_without_folder(*args):
        page = await listing(*args)
        page["sessions"][0]["cwd"] = None
        return page

    async def replay_with_folder(*args):
        return {**await replay(*args), "cwd":str(folder)}

    runtime.list_native_sessions = list_without_folder
    runtime.load_native_session = replay_with_folder
    with client(tmp_path / "data", runtime) as http:
        saved = post(http, "/providers/test/sessions/import", {"session_id":"one"})
        chat = http.get("/api/chats/" + saved["chat_id"]).json()
        assert chat["project_id"] is None and chat["native_import"]["cwd"] == str(folder)
        assert not folder.exists() and not http.get("/api/state").json()["projects"]


def test_nested_checkout_under_scratch_is_imported_into_its_project(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    repo = tmp_path / "Library/Application Support/Claude/scratch-workspaces/conversation/tools"
    (repo / ".git").mkdir(parents=True)
    directory = repo / "src"
    directory.mkdir()
    with client(tmp_path / "data", HistoryRuntime(directory)) as http:
        project = post(http, "/projects", {"path": str(repo)})
        endpoint = "/providers/test/sessions"
        entry = http.get("/api" + endpoint).json()["sessions"][0]
        assert entry["suggested_project_id"] == project["id"]
        chat = post(http, endpoint + "/import", {"session_id": "one"})
        assert http.get("/api/chats/" + chat["chat_id"]).json()["project_id"] == project["id"]


def test_scratch_link_to_an_external_directory_is_not_a_generated_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    scratch = tmp_path / "Library/Application Support/Claude/scratch-workspaces"
    scratch.mkdir(parents=True)
    external = tmp_path / "other project"
    external.mkdir()
    try:
        (scratch / "linked").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks are unavailable on this host")
    assert not is_claude_scratch_workspace(scratch / "linked")
