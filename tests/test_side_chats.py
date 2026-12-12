from concurrent.futures import ThreadPoolExecutor

import pytest

from test_core_api import Runtime, client, eventually, post, project


@pytest.mark.parametrize("has_project", [False, True])
def test_side_chat_is_independent_during_parent_run_and_reopens_after_restart(tmp_path, has_project):
    runtime = Runtime()
    with client(tmp_path / "state", runtime) as http:
        pid = project(http, tmp_path)["id"] if has_project else None
        parent = post(http, "/chats", {"title": "Main", "project_id": pid, "provider": "test", "model": "first"})
        path = f"/chats/{parent['id']}"
        main_run = post(http, path + "/messages", {"content": "Project code word Amber. wait here"})["run"]["id"]
        eventually(lambda: runtime.calls)
        with ThreadPoolExecutor(max_workers=3) as pool:
            opened = list(pool.map(lambda _: post(http, path + "/side-chat"), range(3)))
        side = opened[0]
        assert all(s["id"] == side["id"] for s in opened)
        assert side["id"] != parent["id"] and side["parent_chat_id"] == parent["id"]
        assert (side["project_id"], side["provider"], side["model"]) == (pid, "test", "first")
        child_path = f"/chats/{side['id']}"
        assert http.post("/api" + child_path + "/side-chat").status_code == 409
        first = post(http, child_path + "/messages", {"content": "What was the code word?"})["run"]
        eventually(lambda: http.get("/api/runs/" + first["id"]).json()["status"] == "completed")
        assert "Project code word Amber" in runtime.prompts[1]
        assert first["context_chat_ids"] == [parent["id"]]
        assert http.get("/api/runs/" + main_run).json()["status"] == "running"
        assert [m["content"] for m in http.get("/api" + path).json()["messages"] if m["role"] == "user"] == ["Project code word Amber. wait here"]
        runtime.release = True
        eventually(lambda: http.get("/api/runs/" + main_run).json()["status"] == "completed")
    with client(tmp_path / "state", Runtime()) as http:
        assert post(http, path + "/side-chat")["id"] == side["id"]
        second = post(http, child_path + "/messages", {"content": "Independent follow-up"})["run"]
        assert second["context_chat_ids"] == []
        assert len([m for m in http.get("/api" + child_path).json()["messages"] if m["role"] == "user"]) == 2


def test_move_detaches_parent_context_and_archived_children_can_be_replaced(tmp_path):
    with client(tmp_path / "state") as http:
        parent = post(http, "/chats", {"title": "Original"})
        path = f"/chats/{parent['id']}"
        detached = post(http, path + "/side-chat")
        pid = project(http, tmp_path)["id"]
        http.patch("/api" + path, json={"project_id": pid}).raise_for_status()
        child_path = f"/chats/{detached['id']}"
        assert not http.get("/api" + child_path).json().get("parent_chat_id")
        run = post(http, child_path + "/messages", {"content": "Who am I?"})["run"]
        assert run["context_chat_ids"] == [] and run["project_id"] is None
        current = post(http, path + "/side-chat")
        assert current["project_id"] == pid and current["id"] != detached["id"]
        http.patch("/api/chats/" + current["id"], json={"archived": True}).raise_for_status()
        replacement = post(http, path + "/side-chat")
        assert replacement["id"] != current["id"]
        restored = http.patch("/api/chats/" + current["id"], json={"archived": False}).json()
        assert not restored.get("parent_chat_id")
        assert post(http, path + "/side-chat")["id"] == replacement["id"]
        http.patch("/api" + path, json={"archived": True}).raise_for_status()
        assert http.post("/api" + path + "/side-chat").status_code == 409


def test_side_conversation_is_searchable_by_owner_but_never_interrupts_other_agent_context(tmp_path):
    from chaathans import message_search, orchestration

    with client(tmp_path / "state") as http:
        pid = project(http, tmp_path)["id"]
        parent = post(http, "/chats", {"title": "Main chat", "project_id": pid})["id"]
        side = post(http, f"/chats/{parent}/side-chat")["id"]
        post(http, f"/chats/{side}/messages", {"content": "Marzipan is the side question."})
        store = http.app.state.host.store
        query = {"query": "Marzipan", "include_current_chat": True}
        owner_run = {"origin": "user", "provider": "codex", "project_id": pid}
        assert not orchestration.search_project_chats(store, {**owner_run, "chat_id": parent}, query)["matches"]
        assert [m["chat_id"] for m in orchestration.search_project_chats(store, {**owner_run, "chat_id": side}, query)["matches"]] == [side]
        assert [m["chat_id"] for m in message_search.search(store, "Marzipan")] == [side]
