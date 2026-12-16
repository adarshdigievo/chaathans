from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from chaathans import companions
from test_core_api import Runtime, client, eventually, post, project


class Research(Runtime):
    async def run_agent(self, *, prompt, emit, **kwargs):
        self.prompts.append(prompt)
        self.calls.append(kwargs)
        text = "Fixture report: Acme added export." if kwargs["background"] else "Research context saved."
        await emit({"type": "session", "session_id": "background" if kwargs["background"] else "foreground"})
        await emit({"type": "delta", "text": text})
        return {"text": text, "session_id": "background" if kwargs["background"] else "foreground"}


@pytest.mark.parametrize("provider", ["codex", "claude", "copilot"])
def test_owner_and_scheduled_research_use_tools_for_their_scope(tmp_path, monkeypatch, provider):
    from chaathans import serpapi_plugin

    async def validate(_key):
        return None

    class Agent(Runtime):
        def providers(self):
            return [{"id": provider, "available": True}]

    monkeypatch.setattr(serpapi_plugin, "validate", validate)
    driver = Agent()
    with client(tmp_path / "state", driver) as http:
        p = project(http, tmp_path)
        assert http.put(
            "/api/builtins/serpapi", json={"key": "synthetic-test-search", "storage": "session"}
        ).is_success
        chat = post(http, "/chats", {"project_id": p["id"], "provider": provider})

        def finish(row):
            eventually(lambda: http.get("/api/runs/" + row["id"]).json()["status"] == "completed")
            return driver.calls[-1]["extensions"]

        direct = finish(
            post(http, f"/chats/{chat['id']}/messages", {"content": "Compare Acme prices."})["run"]
        )
        assert direct["native_owner_tools"] and direct["native_web_search"] and any(
            s["name"] == serpapi_plugin.NAME for s in direct["mcp_servers"]
        )
        http.patch("/api/projects/" + p["id"], json={"file_edits": "review"}).raise_for_status()
        protected = finish(post(http, f"/chats/{chat['id']}/messages", {"content":"Find Acme's release notes."})["run"])
        assert protected["review_edits"] and protected["native_web_search"] and "mcp_servers" not in protected
        assert "native_owner_tools" not in protected

        instruction = {"kind": "schedule", "prompt": "Report Acme prices and sources.", "cron": "0 9 * * 1"}
        project_watch = post(http, "/watches", {**instruction, "project_id": p["id"]})
        personal_watch = post(http, "/watches", {**instruction, "chat_id": chat["id"]})
        assert not project_watch["web_research"] and personal_watch["web_research"]
        # Older schedules only recorded their project/chat destination.
        with http.app.state.host.store.transaction():
            http.app.state.host.store.db.execute(
                "UPDATE objects SET data=json_remove(data,'$.web_research') WHERE kind='watch' AND id in (?,?)",
                (project_watch["id"], personal_watch["id"]),
            )
        inherited = post(http, f"/watches/{personal_watch['id']}/check")["agent_run"]
        assert finish(inherited)["scheduled_research"]
        path = "/watches/" + project_watch["id"]

        def check():
            run = post(http, path + "/check")["agent_run"]
            granted = dict(finish(run))
            assert granted.pop("task_workspace") is True
            if provider == "copilot":
                assert granted.pop("scheduled_workspace") is True
            return granted

        assert not check().get("scheduled_research")
        http.patch("/api" + path, json={"web_research": True}).raise_for_status()
        extensions = check()
        assert set(extensions) == {"scheduled_research", "scheduled_serpapi"}
        assert extensions["scheduled_serpapi"]["name"] == serpapi_plugin.NAME
        assert "Keep private files, conversations and account details out of queries" in driver.prompts[-1]

        http.patch("/api/builtins/serpapi?enabled=false").raise_for_status()
        assert check() == {"scheduled_research": True}
        watch_chat = post(http, path + "/chat")["chat"]
        held = post(http, f"/chats/{watch_chat['id']}/messages", {"content": "wait here"})["run"]
        eventually(lambda: http.get("/api/runs/" + held["id"]).json()["status"] == "running")
        queued = post(http, path + "/check")["agent_run"]
        assert queued["web_research"]
        http.patch("/api" + path, json={"web_research": False}).raise_for_status()
        driver.release = True
        assert not finish(queued).get("scheduled_research")


def test_scheduled_research_runs_from_one_off_history_and_returns_to_chat_after_restart(tmp_path):
    runtime = Research()
    directory = tmp_path / "state"
    schedule = {"kind": "schedule", "name": "Weekly competitors", "prompt": "Report product changes.",
                "cron": "0 9 * * 1", "timezone": "Asia/Kolkata"}

    with client(directory, runtime) as http:
        chat = post(http, "/chats", {"title": "Competitor discussion", "provider": "test", "model": "analyst"})
        sibling = post(http, "/chats", {"title": "Other chat"})
        for owner, prompt in ((sibling, "SIBLING-CONFIDENTIAL"), (chat, "Track Acme and Beta. Cover export pricing.")):
            run = post(http, f"/chats/{owner['id']}/messages", {"content": prompt})["run"]
            eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        watch = post(http, "/watches", {**schedule, "chat_id": chat["id"]})
        assert watch["project_id"] is None and watch["chat_id"] == chat["id"]
        assert post(http, "/watches/" + watch["id"] + "/chat")["chat"]["id"] == chat["id"]
        http.patch("/api/preferences", json={"desktop_notifications": True, "morning_digest_enabled": True,
                                              "availability": "sleeping"}).raise_for_status()
        store = http.app.state.host.store
        for i in range(9):
            store.add("message", role="user", chat_id=chat["id"], content=f"Follow-up note {i}")
        # The next real host loop should catch up without a manual check.
        store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")
    with client(directory, runtime) as http:
        def result():
            return http.get("/api/chats/" + chat["id"]).json().get("latest_result_id")
        worker_id = eventually(result)
        run = http.get("/api/runs/" + worker_id).json()
        assert run["watch_id"] == watch["id"] and run["project_id"] is None and run["status"] == "completed"
        assert run["model"] == "analyst" and run["schedule_owner_chat_id"] == chat["id"]
        assert Path(runtime.calls[-1]["cwd"]) == directory / "chat-workspaces" / chat["id"]
        assert runtime.calls[-1]["background"] and "Track Acme and Beta" in runtime.prompts[-1]
        assert "Follow-up note 8" in runtime.prompts[-1] and "SIBLING-CONFIDENTIAL" not in runtime.prompts[-1]
        assert http.get("/api/desktop/activity").json()["notifications"] is None
        http.patch("/api/preferences", json={"availability": "available"}).raise_for_status()
        notification = next(n for n in http.get("/api/desktop/activity").json()["notifications"] if n["kind"] == "finding")
        assert (notification["target"], notification["run"]) == (chat["id"], worker_id)
        digest = http.get("/api/digest").json()["projects"]
        assert any(item["chat_id"] == chat["id"] and item["id"] == worker_id
                   for group in digest if group["name"] == "One-off chats" for item in group["items"])
        assert any(row["chat_id"] == chat["id"] and "Acme added" in row["preview"]
                   for row in http.get("/api/responses/recent").json())
        assert post(http, f"/chats/{chat['id']}/results/{worker_id}/seen")["changed"]
        assert notification not in http.get("/api/desktop/activity").json()["notifications"]
        question = post(http, f"/chats/{chat['id']}/messages", {"content": "What did they add?"})["run"]
        eventually(lambda: http.get("/api/runs/" + question["id"]).json()["status"] == "completed")
        assert "Acme added export" in runtime.prompts[-1]
        assert len(http.get("/api/state").json()["chats"]) == 2


def test_project_schedule_proposal_keeps_web_research_choice_until_owner_review(tmp_path):
    from chaathans.native_extensions import record_proposal

    with client(tmp_path / "state") as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        store = http.app.state.host.store
        args = {"kind": "schedule", "name": "Product news", "cron": "0 9 * * 1", "web_research": True,
                "prompt": "Check Acme release notes and cite its changelog."}
        result = record_proposal(store, {"id": "writer", "chat_id": chat["id"], "project_id": p["id"],
                                         "origin": "user"}, {"tool": "propose_watch", "arguments": args})
        approval = store.get("approval", result["approval_id"])
        assert approval["value"]["web_research"] and "Allow public web research" in approval["description"]
        assert not store.items("watch")
        watch_id = post(http, f"/approvals/{approval['id']}/approve")["watch_id"]
        assert store.get("watch", watch_id)["web_research"]


def test_chat_schedule_validation_pause_move_run_now_and_remove(tmp_path):
    runtime = Research()
    with client(tmp_path / "state", runtime) as http:
        proj = project(http, tmp_path)
        chat = post(http, "/chats", {"title": "Original discussion"})
        body = {"kind":"schedule", "cron":"0 9 * * 1", "prompt":"Check rival releases"}
        assert http.post("/api/watches", json=body).status_code == 422
        assert http.post("/api/watches", json={**body, "project_id":proj["id"], "chat_id":chat["id"]}).status_code == 422
        assert http.post("/api/watches", json={"kind":"local", "chat_id":chat["id"], "path":"notes.txt"}).status_code == 422
        watch = post(http, "/watches", {**body, "chat_id":chat["id"]})
        url = "/watches/" + watch["id"]
        chat_url = "/api/chats/" + chat["id"]
        host = http.app.state.host
        http.patch("/api/preferences", json={"initiative":"no"}).raise_for_status()
        assert http.portal.call(host.watches.check, watch["id"])["status"] == "paused"
        run = post(http, url + "/check")["agent_run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert len(host.store.items("chat")) == 1
        http.patch("/api"+url, json={"name":"Original discussion"}).raise_for_status()
        http.patch("/api"+url, json={"name":"Other instruction"}).raise_for_status()
        assert http.get(chat_url).json()["title"] == "Original discussion"
        device = {"id":"test", "name":"Phone", "created_at":watch["created_at"], "projects":[proj["id"]]}
        assert watch["id"] not in [w["id"] for w in companions.bootstrap(host, device)["watches"]]
        assert companions.bootstrap(host, {**device, "projects":None})["watches"][0]["chat_id"] == chat["id"]
        http.patch(chat_url, json={"project_id":proj["id"]}).raise_for_status()
        moved = host.store.get("watch", watch["id"])
        assert moved["project_id"] == proj["id"] and not moved["enabled"]
        http.patch("/api"+url, json={"enabled":True}).raise_for_status()
        http.patch(chat_url, json={"archived":True}).raise_for_status()
        assert not host.store.get("watch", watch["id"])["enabled"]
        assert http.post("/api"+url+"/check").status_code == 409
        assert http.patch("/api"+url, json={"enabled":True}).status_code == 409
        http.patch(chat_url, json={"archived":False}).raise_for_status()
        assert not host.store.get("watch", watch["id"])["enabled"]
        http.delete("/api"+url).raise_for_status()
        assert not http.get(chat_url).json()["archived"]
        kept = post(http, "/watches", {**body, "chat_id":chat["id"]})
        http.patch(chat_url, json={"archived":True}).raise_for_status()
        http.delete(chat_url, params={"confirm":chat["id"]}).raise_for_status()
        assert http.post("/api/watches/"+kept["id"]+"/check").status_code == 404


@pytest.mark.parametrize("text", ["", "  \n"])
def test_run_now_records_empty_scheduled_report_as_failure(tmp_path, text):
    class Empty(Research):
        async def run_agent(self, *, emit, **kwargs):
            assert kwargs["scheduled_report"]
            await emit({"type": "delta", "text": text})
            return {"text": text, "session_id": "writer", "stop_reason": "end_turn"}

    with client(tmp_path / "state", Empty()) as http:
        chat = post(http, "/chats", {"title": "Daily report"})
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "cron": "0 9 * * 1", "prompt": "Report findings"})
        run = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        # Read through the host so we never observe its SQLite transaction
        # between saving the failed run and updating the watch.
        def failed_run():
            result = http.get("/api/runs/" + run["id"]).json()
            return result if result["status"] == "failed" else None

        result = eventually(failed_run)
        assert (result["session_id"], result["stop_reason"]) == ("writer", "end_turn")
        watches = http.get("/api/state").json()["watches"]
        assert next(w for w in watches if w["id"] == watch["id"])["last_status"] == "failed"
        reports = [m for m in http.get("/api/chats/" + chat["id"]).json()["messages"]
                   if m.get("run_id") == run["id"] and m["role"] == "assistant"]
        assert [m["id"] for m in reports] == [result["final_message_id"]]
        assert "without returning the scheduled report" in reports[0]["content"]


def test_failed_automatic_report_can_be_read_then_retried_and_next_tick_runs(tmp_path):
    from chaathans.acp_transport import AgentError

    class Unavailable(Research):
        def __init__(self):
            super().__init__()
            self.failure = True

        async def run_agent(self, **kwargs):
            if self.failure:
                raise AgentError("Research provider disconnected before returning sources.")
            return await super().run_agent(**kwargs)

    runtime = Unavailable()
    path = tmp_path / "state"
    with client(path, runtime) as http:
        chat = post(http, "/chats", {"title":"Research"})
        watch = post(http, "/watches", {"chat_id":chat["id"], "kind":"schedule", "cron":"0 9 * * 1", "prompt":"Research competitors"})
        url = "/api/chats/" + chat["id"]
        host = http.app.state.host

        def tick():
            host.store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")
            http.portal.call(host.wake.set)

        def recent():
            return [r for r in http.get("/api/responses/recent").json() if r["chat_id"] == chat["id"]]

        tick()
        failed_id = eventually(lambda: http.get(url).json().get("latest_result_id"))
        failure = http.get("/api/runs/" + failed_id).json()
        assert failure["status"] == "failed"
        assert len(recent()) == 1 and recent()[0]["result_run_id"] == failed_id
        assert "disconnected" in recent()[0]["preview"]
        assert post(http, f"/watches/{watch['id']}/chat")["run_id"] == failed_id
        host.store.remove("message", failure["final_message_id"])
        assert len(recent()) == 1 and recent()[0]["result_run_id"] == failed_id
        assert post(http, f"/chats/{chat['id']}/results/{failed_id}/seen")["changed"]

    runtime.failure = False
    with client(path, runtime) as http:
        host = http.app.state.host
        post(http, "/runs/" + failed_id + "/retry")
        eventually(lambda: host.store.get("run", failed_id)["status"] == "completed")
        result = http.get(url).json()
        assert result["latest_result_id"] == failed_id and result.get("seen_result_id") != failed_id
        assert len(recent()) == 1 and "Acme added" in recent()[0]["preview"]
        assert post(http, f"/chats/{chat['id']}/results/{failed_id}/seen")["changed"]
        tick()
        eventually(lambda: (http.get(url).json()["latest_result_id"] != failed_id))
        assert len(recent()) == 2

def test_schedule_preview_uses_selected_zone_without_creating_a_watch(tmp_path):
    with client(tmp_path / "state", Runtime()) as http:
        before = http.get("/api/state").json()["watches"]
        zone = "Asia/Kolkata"
        endpoint = "/api/schedules/preview"
        response = http.get(endpoint, params={"cron": "30 10 * * 2", "zone": zone})
        assert response.is_success
        local = datetime.fromisoformat(response.json()["next_run"]).astimezone(ZoneInfo(zone))
        assert (local.weekday(), local.hour, local.minute) == (1, 10, 30)
        for cron, tz in [("bad cron", zone), ("0 9 * * *", "Invalid/Timezone")]:
            assert http.get(endpoint, params={"cron": cron, "zone": tz}).status_code == 422
        assert http.get("/api/state").json()["watches"] == before
