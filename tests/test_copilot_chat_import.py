import os

from chaathans.native_history import is_copilot_chat_folder
from chaathans.store import Store
from test_core_api import client, post
from test_native_history import HistoryRuntime
from test_worktree_import_repair import imported_chat


SESSION = "a759d7e2-497b-4c4c-ac45-4e780041313f"
LEAF = "animated-carnival-a759d7e2"


def test_only_the_owning_copilot_chat_folder_is_generated(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    root = tmp_path / "chats"
    folder = root / "2026-11-11" / LEAF
    assert is_copilot_chat_folder(folder, SESSION)  # Copilot can remove the directory later.
    for other in (root / "2026-02-30" / LEAF, root / LEAF, folder / "checkout",
                  tmp_path / "other" / "chats" / "2026-11-11" / LEAF):
        assert not is_copilot_chat_folder(other, SESSION)
    assert not is_copilot_chat_folder(folder, "aaaaaaaa-497b")
    folder.mkdir(parents=True)
    (folder / ".git").touch()
    assert not is_copilot_chat_folder(folder, SESSION)
    (folder / ".git").unlink()
    folder.rmdir()
    if os.name != "nt":
        folder.symlink_to(tmp_path, target_is_directory=True)
        assert not is_copilot_chat_folder(folder, SESSION)


def test_import_preview_and_replay_choose_one_off_unless_user_picks_project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    folder = tmp_path / "copilot" / "chats" / "2026-11-11" / LEAF
    folder.mkdir(parents=True)
    other = "aaaaaaaa-497b"

    class Runtime(HistoryRuntime):
        def providers(self):
            return [{"id":"copilot","available":True,"allowance_account":"owner"}]

        async def list_native_sessions(self, provider, cursor):
            return {"sessions":[{"id":sid, "cwd":str(folder)} for sid in (SESSION,other)]}

    for choose_project in (False, True):
        with client(tmp_path / f"data-{choose_project}", Runtime(folder)) as http:
            project = post(http, "/projects", {"path":str(folder)})
            endpoint = "/providers/copilot/sessions"
            matched, unrelated = http.get("/api" + endpoint).json()["sessions"]
            assert matched["project_path"] is None and matched["suggested_project_id"] is None
            assert unrelated["suggested_project_id"] == project["id"]
            payload = {"session_id":SESSION}
            if choose_project:
                payload["project_id"] = project["id"]
            saved = post(http, endpoint + "/import", payload)
            chat = http.get("/api/chats/" + saved["chat_id"]).json()
            assert chat["project_id"] == (project["id"] if choose_project else None)
            assert chat["native_import"]["cwd"] == str(folder)


def test_startup_regroups_only_automatic_copilot_imports_and_retires_empty_project(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    day = tmp_path / "copilot" / "chats" / "2026-11-11"
    data = tmp_path / "data"
    store = Store(data)
    def add(folder, git=False):
        return store.add("project", name=folder.name, path=str(folder), mode="open", is_git=git)

    folder = day / LEAF
    alias = add(folder)
    target = imported_chat(store, alias["id"], folder, session_id=SESSION)
    message = store.add("message", role="user", content="original transcript", chat_id=target["id"])
    other = day / "solid-spoon-12345678"
    retained = add(other)
    keep = [
        imported_chat(store, retained["id"], other, session_id="12345678-abcd", destination="original"),
        imported_chat(store, retained["id"], other, session_id="12345678-abce", destination="project"),
        imported_chat(store, retained["id"], other, "claude", session_id="12345678-aaaa"),
        imported_chat(store, retained["id"], other, session_id="deadbeef-abcd"),
    ]
    checkout = day / "my-checkout-feed1234"
    keep.append(imported_chat(store, add(checkout, git=True)["id"], checkout, session_id="feed1234-abcd"))
    store.close()
    for _ in range(2):
        with client(data) as http:
            store = http.app.state.host.store
            changed = store.get("chat", target["id"])
            assert changed["project_id"] is None and changed["updated_at"] == target["updated_at"]
            assert changed["native_import"]["cwd"] == str(folder) and not changed["native_import"]["can_resume"]
            assert store.items("message", chat_id=target["id"]) == [message]
            assert [store.get("chat", c["id"]) for c in keep] == keep
            assert http.get("/api/projects/" + alias["id"]).status_code == 410
