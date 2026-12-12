import json
from chaathans import continuity
from chaathans.store import Store
from test_core_api import Runtime, client, post, eventually


def test_new_and_stale_binding_transfer_only_missing_completed_chat_turns(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        chat = post(http, "/chats")

        def send(text, model, effort=None):
            run = post(
                http,
                f"/chats/{chat['id']}/messages",
                {"content": text, "model": model, **({"effort": effort} if effort else {})},
            )["run"]
            return eventually(
                lambda: (
                    r if (r := http.get("/api/runs/" + run["id"]).json())["status"] == "completed" else None
                )
            )

        first = send("gold fixture", "one")
        second = send("teal fixture", "two")
        assert second["handoff"]["turn_ids"] == [first["id"]] and "gold fixture" in runtime.prompts[-1]
        third = send("return old binding", "one")
        assert third["handoff"]["turn_ids"] == [second["id"]]
        assert "teal fixture" in runtime.prompts[-1] and "gold fixture" not in runtime.prompts[-1]
        fourth = send("ordinary followup", "one")
        assert not fourth["handoff"] and "teal fixture" not in runtime.prompts[-1]
        effort = send("new effort", "one", "high")
        assert effort["handoff"]["turn_ids"] == [first["id"], second["id"], third["id"], fourth["id"]]


def test_model_picker_records_change_before_next_message_and_keeps_its_place(tmp_path):
    with client(tmp_path / "data", Runtime()) as http:
        chat = post(http, "/chats", {"provider": "test", "model": "one"})
        path = "/api/chats/" + chat["id"]
        post(http, f"/chats/{chat['id']}/messages", {"content": "First request"})
        first = eventually(lambda: d if (d := http.get(path).json())["runs"][0]["status"] == "completed" else None)
        changes = {"model": "two", "effort": "high"}
        assert http.patch(path, json=changes).is_success
        early = http.get(path).json()
        marker, = early["timeline"]
        assert marker["after_message_id"] == first["messages"][-1]["id"]
        assert (marker["model"], marker["effort"]) == ("two", "high")
        assert http.patch(path, json=changes).is_success
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "Another request"})["run"]
        assert run["model_change_id"] == marker["id"]
        detail = eventually(lambda: d if (d := http.get(path).json())["runs"][-1]["status"] == "completed" else None)
        assert detail["timeline"] == [marker] and detail["runs"][-1]["handoff"]
        assert all(m.get("mode") != "model_change" for m in detail["messages"])


def test_handoff_filters_future_queued_turns_reviewers_helpers_and_private_chats(tmp_path):
    store = Store(tmp_path)
    try:

        def turn(chat, origin="user", status="completed", **extra):
            return store.add(
                "run", chat_id=chat, origin=origin, status=status, message_id="m", provider="test", **extra
            )

        def message(run, content, role="user"):
            return store.add("message", chat_id=run["chat_id"], run_id=run["id"], role=role, content=content)

        old = turn("one")
        message(old, "prior instruction")
        for excluded in [
            turn("two"),
            turn("one", "watch", source_run_id="sensor"),
            turn("one", "review", review_of=old["id"]),
            turn("one", "helper", helper_of=old["id"]),
            turn("one", status="queued"),
        ]:
            message(excluded, "excluded-before")
        current = turn("one")
        later = turn("one")
        message(later, "late request")
        message(old, "late reply " + "X" * 20000, "assistant")
        result = continuity.excerpts(store, current, "any", None)
        assert len(result) == 1 and result[0]["run_id"] == old["id"]
        text = json.dumps(result)
        assert (
            "prior instruction" in text
            and "late reply" in text
            and "excluded-before" not in text
            and "late request" not in text
        )
        assert len(text) < 2200 and result[0]["messages"][-1]["truncated"]
        for origin in ("watch", "helper", "review"):
            assert not continuity.excerpts(store, {**current, "origin": origin}, "binding", None)
    finally:
        store.close()


def test_archive_keeps_owner_history_and_refuses_active_work_or_unresolved_decisions(tmp_path):
    with client(tmp_path / "data") as http:
        chat = post(http, "/chats", {"title": "Delivery conversation"})
        path = "/api/chats/" + chat["id"]
        run = post(http, "/chats/" + chat["id"] + "/messages", {"content": "ask me"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "waiting")
        assert http.patch(path, json={"archived": True}).status_code == 409
        post(http, "/runs/" + run["id"] + "/answer", {"colour": "blue"})
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        db = http.app.state.host.store
        approval = db.add(
            "approval", title="Fixture review", chat_id=chat["id"], run_id=run["id"], status="pending"
        )
        assert http.patch(path, json={"archived": True}).status_code == 409
        db.update("approval", approval["id"], status="rejected")
        reminder = db.add("visual_reminder", chat_id=chat["id"], status="scheduled")
        assert http.patch(path, json={"archived": True}).status_code == 409
        db.update("visual_reminder", reminder["id"], status="cancelled")
        before = http.get(path).json()
        assert http.patch(path, json={"archived": True}).json()["archived_at"]
        assert http.post(path + "/messages", json={"content": "not sent"}).status_code == 409
        assert http.get(path).json()["messages"] == before["messages"]
        assert http.patch(path, json={"archived": False}).json()["archived_at"] is None
        assert http.get(path).json()["runs"] == before["runs"]
