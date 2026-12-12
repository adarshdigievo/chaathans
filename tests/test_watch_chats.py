from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_core_api import Runtime, client, post, project


def test_opening_a_watch_is_idempotent_and_records_future_findings_in_its_project(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "store", runtime) as http:
        owner = project(http, tmp_path)
        spec = Path(owner["path"], "schema.json")
        spec.write_text('{"type":"object"}')
        watch = post(http, "/watches", {"project_id":owner["id"], "path":spec.name, "name":"Schema changes"})
        url = "/watches/" + watch["id"]
        with ThreadPoolExecutor(max_workers=3) as callers:
            opened = list(callers.map(lambda _: post(http, url + "/chat"), range(3)))
        chat = opened[0]["chat"]
        assert {row["chat"]["id"] for row in opened} == {chat["id"]}
        assert all(row["run_id"] is None for row in opened)
        detail = http.get("/api/chats/" + chat["id"]).json()
        assert detail["project_id"] == owner["id"] and not detail["runs"] and not detail["messages"]
        assert not runtime.calls
        for revision in ("one","two"):
            spec.write_text('{"type":"object","title":"' + revision + '"}')
            result = post(http, url + "/check")
            receipt = post(http, url + "/chat")
            assert receipt["chat"]["id"] == chat["id"] == result["run"]["chat_id"]
            assert receipt["run_id"] == result["run"]["id"]


def test_watch_uses_a_new_project_conversation_when_previous_chat_is_unavailable(tmp_path):
    with client(tmp_path / "store", Runtime()) as http:
        owner = project(http, tmp_path)
        watch = post(http,"/watches", {"project_id":owner["id"], "kind":"schedule", "cron":"0 9 * * 1", "prompt":"Review."})
        url = "/watches/" + watch["id"] + "/chat"
        first = post(http,url)["chat"]
        assert http.patch("/api/chats/" + first["id"], json={"archived":True}).is_success
        second = post(http,url)["chat"]
        assert second["id"] != first["id"]
        assert http.patch("/api/chats/" + second["id"], json={"project_id":None}).is_success
        third = post(http,url)["chat"]
        assert third["id"] not in {first["id"],second["id"]}
        assert third["project_id"] == owner["id"]
        assert not http.get("/api/state").json()["runs"]
