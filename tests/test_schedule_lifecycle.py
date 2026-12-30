import asyncio
import json
from contextlib import closing
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from chaathans import artifacts, continuity, copilot_history, orchestration, review_sources, reviewers, schedules, watch_chats
from chaathans.acp_transport import Connection
from chaathans.agent_runtime import PromptGuard, Session
from chaathans.store import Problem, Store, now
from test_core_api import Runtime, client, eventually, post, project


def test_schedule_and_retry_keep_provider_model_and_effort_together(tmp_path, monkeypatch):
    with client(tmp_path / "workspace") as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        host.store.set_setting("preferences", {"provider":"codex", "model":"gpt-6.2-astra", "effort":"ultra"})
        owner = project(http, tmp_path)
        host.store.update("project", owner["id"], provider="claude")
        watch = post(http, "/watches", {"kind":"schedule", "project_id":owner["id"],
                                       "prompt":"Check the fixture", "cron":"0 9 * * 1", "timezone":"UTC"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        assert (job["provider"], job["model"], job["effort"]) == ("claude", None, None)

        host.store.update("run", job["id"], status="interrupted")
        host.store.update("project", owner["id"], provider="codex", model="other-codex-model")
        retry = post(http, f"/runs/{job['id']}/retry")["run"]
        assert (retry["provider"], retry["model"], retry["effort"]) == ("codex", "other-codex-model", None)

        host.store.update("run", job["id"], status="failed")
        host.store.update("project", owner["id"], provider="claude", model="claude-fable-5-2", effort="xhigh")
        retry = post(http, f"/runs/{job['id']}/retry")["run"]
        assert (retry["provider"], retry["model"], retry["effort"]) == ("claude", "claude-fable-5-2", "xhigh")

        # An old workspace could select Astra while its provider was "First signed-in agent".
        async def available():
            return [{"id":"codex", "available":True}, {"id":"claude", "available":True}]
        monkeypatch.setattr(host, "providers", available)
        host.store.set_setting("preferences", {"model":"gpt-6.2-astra", "effort":"ultra"})
        host.store.update("project", owner["id"], provider=None, model=None, effort=None)
        host.store.update("run", job["id"], status="interrupted")
        retry = post(http, f"/runs/{job['id']}/retry")["run"]
        assert (retry["provider"], retry["model"], retry["effort"]) == ("codex", "gpt-6.2-astra", "ultra")


def test_schedule_binds_implicit_workspace_model_at_dispatch(tmp_path):
    class Clients(Runtime):
        def providers(self):
            return [{"id":"codex", "available":True}, {"id":"claude", "available":True}]

    runtime = Clients()
    with client(tmp_path / "workspace", runtime) as http:
        host = http.app.state.host
        host.store.set_setting("preferences", {"model":"gpt-6.2-astra", "effort":"ultra"})
        owner = project(http, tmp_path)
        watch = post(http, "/watches", {"kind":"schedule", "project_id":owner["id"], "cron":"0 8 * * 1", "prompt":"Check the fixture"})
        for provider, model, effort in (("codex","gpt-6.2-astra","ultra"),("claude",None,None)):
            host.store.update("project", owner["id"], provider=provider)
            job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
            eventually(lambda: host.store.get("run",job["id"])["status"] == "completed")
            assert (runtime.calls[-1]["provider"],runtime.calls[-1]["model"],runtime.calls[-1]["effort"]) == (provider,model,effort)


def test_edit_pause_resume_then_remove_completed_schedule_through_api(tmp_path):
    with client(tmp_path / "store", Runtime()) as http:
        owner = project(http, tmp_path)
        watch = post(http, "/watches", {"kind":"schedule", "project_id":owner["id"],
                                        "prompt":"Check the draft.", "cron":"0 9 * * 1", "timezone":"UTC"})
        url = "/api/watches/" + watch["id"]
        assert http.patch(url, json={"timezone":"Invalid/Clock", "prompt":"Invalid update"}).status_code == 422
        assert http.patch(url, json={"cron":"nope"}).status_code == 422
        paused = http.patch(url, json={"enabled":False}).json()
        assert paused["prompt"] == watch["prompt"] and paused["next_check_at"] == watch["next_check_at"]
        changes = {"prompt":"Review the final notes.", "cron":"30 8 * * 2", "timezone":"Asia/Kolkata"}
        edited = http.patch(url, json=changes).json()
        assert all(edited[k] == value for k,value in changes.items()) and not edited["enabled"]
        assert edited["name"] == changes["prompt"]
        assert edited["next_check_at"] == schedules.next_occurrence(changes["cron"], changes["timezone"], datetime.now(timezone.utc))
        assert http.patch(url, json={"enabled":True}).json()["enabled"]
        sensor_ids, chat_ids, labels = [], [], []
        for _ in range(2):
            run = post(http, "/watches/" + watch["id"] + "/check")
            chat_ids.append(run["chat_id"])
            sensor_ids.append(run["run"]["id"])
            labels.append(run["run"]["title"])
            assert run["run"]["summary"] == changes["prompt"]
            eventually(lambda: http.get("/api/runs/" + run["agent_run"]["id"]).json()["status"] == "completed")
        assert chat_ids[0] == chat_ids[1] and sensor_ids[0] != sensor_ids[1]
        assert len(set(labels)) == 2 and all(label.endswith("+05:30") for label in labels)
        assert http.delete(url).is_success
        assert http.delete(url).status_code == 404
        assert http.post(url + "/check", json={}).status_code == 404
        state = http.get("/api/state").json()
        assert not any(item["id"] == watch["id"] for item in state["watches"])
        chat = http.get("/api/chats/" + chat_ids[0]).json()
        assert chat["archived"] and {r["id"] for r in chat["runs"]} >= set(sensor_ids)


def test_schedule_retirement_respects_checks_active_runs_legacy_chats_and_user_followups(tmp_path):
    store = Store(tmp_path / "schedule store")
    try:
        watch = store.add("watch", kind="schedule", project_id="project", name="Legacy", enabled=False)
        def fixture(status):
            chat = store.add("chat", origin="watch", project_id="project", title="Legacy", archived=False)
            run = store.add("run", chat_id=chat["id"], watch_id=watch["id"], status=status, summary="Recorded result")
            return chat, run

        first, _ = fixture("completed")
        active, running = fixture("running")
        mine, queued = fixture("queued")
        watch = store.update("watch", watch["id"], last_run_id=queued["id"])
        assert watch_chats.result_chat(store,watch)["id"] == mine["id"]
        with pytest.raises(Problem,match="active schedule run"):
            with store.transaction():
                schedules.retire_results(store,watch)
        assert not store.get("chat", first["id"])["archived"]
        assert store.get("run",queued["id"])["status"] == "queued"
        store.update("run",running["id"],status="completed")
        store.add("message", role="user", chat_id=mine["id"], content="Remember this result")
        with store.transaction():
            schedules.retire_results(store, watch)
        assert store.get("chat", first["id"])["archived"] and store.get("chat",active["id"])["archived"]
        assert not store.get("chat",mine["id"])["archived"]
        assert store.get("run",queued["id"])["status"] == "cancelled"
    finally:
        store.close()

    with client(tmp_path / "host", Runtime()) as http:
        owner = project(http,tmp_path)
        watch = post(http,"/watches",{"kind":"schedule","project_id":owner["id"],"cron":"0 8 * * 1","prompt":"Fixture"})
        identifier = watch["id"]
        lock = http.app.state.host.watches.locks.setdefault(identifier,asyncio.Lock())
        with http.portal.wrap_async_context_manager(lock):
            assert http.patch("/api/watches/"+identifier,json={"prompt":"Later"}).status_code == 409
            assert http.delete("/api/watches/"+identifier).status_code == 409
        assert http.delete("/api/watches/"+identifier).is_success


def test_schedule_retry_rolls_back_if_attempt_marker_fails(tmp_path, monkeypatch):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats")
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        failed = store.update("run", job["id"], status="failed", summary="Original failure",
                              stop_reason="provider_error", manual_trigger=False)
        event = store.event

        def reject_marker(identifier, data):
            if identifier == job["id"] and data["type"] == "queued":
                raise RuntimeError("Attempt marker failed")
            return event(identifier, data)

        with monkeypatch.context() as patch:
            patch.setattr(store, "event", reject_marker)
            with pytest.raises(RuntimeError, match="Attempt marker failed"):
                http.post(f"/api/runs/{job['id']}/retry")
        assert store.get("run", job["id"]) == failed
        assert post(http, f"/runs/{job['id']}/retry")["run"]["status"] == "queued"


@pytest.mark.parametrize("stage", ["enqueue", "queued", "running"])
@pytest.mark.parametrize("edit", [{"prompt": "New report"}, {"web_research": False}])
def test_schedule_retry_rechecks_instruction(tmp_path, monkeypatch, stage, edit):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats")
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1", "web_research": True})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        failed = store.update("run", job["id"], status="running", manual_trigger=False)
        host.finish(failed, "failed", "No answer")
        assert store.get("chat", chat["id"])["latest_result_id"] == job["id"]
        retry = f"/api/runs/{job['id']}/retry"
        if stage == "enqueue":
            state = http.get("/api/state", headers={"x-chaathans-view": "summary"}).json()
            assert job["id"] in next(w for w in state["watches"] if w["id"] == watch["id"])["retryable_report_ids"]
            assert "assignment" not in next(r for r in state["runs"] if r["id"] == job["id"])
        if stage != "enqueue":
            assert http.post(retry).status_code == 200
        if stage == "running":
            active = store.update("run", job["id"], status="running")
        assert http.patch("/api/watches/" + watch["id"], json=edit).status_code == 200
        if stage == "running" and edit.get("prompt"):
            store.update("chat", chat["id"], latest_result_id="newer")
        if stage == "enqueue":
            assert http.post(retry).status_code == 409
            for headers in ({}, {"x-chaathans-view": "summary"}):
                state = http.get("/api/state", headers=headers).json()
                assert job["id"] not in next(w for w in state["watches"] if w["id"] == watch["id"]).get("retryable_report_ids", [])
        elif stage == "queued":
            http.portal.call(host.wake.set)
            eventually(lambda: store.get("run", job["id"])["status"] == "cancelled", timeout=4)
            assert not store.get("chat", chat["id"]).get("latest_result_id")
        else:
            store.update("watch", watch["id"], last_status="scheduled")
            result = store.add("message", chat_id=chat["id"], run_id=job["id"], role="assistant", content="Old report")
            host.finish(active, "completed", "Old report", final_message_id=result["id"])
            assert store.get("watch", watch["id"])["last_status"] == "scheduled"
            assert store.get("chat", chat["id"]).get("latest_result_id") == ("newer" if edit.get("prompt") else None)
            assert watch_chats.latest_assessment(store, store.get("watch", watch["id"])) is None
            assert not store.recent_responses()
            selected, = orchestration.selected_chats(store, {"id": "other"}, [chat["id"]])
            followup = store.add("run", origin="user", chat_id=chat["id"], message_id="question")
            context = continuity.schedule_context(store, chat["id"], None)
            excerpts = continuity.excerpts(store, followup, None, None)
            assert result["id"] not in [m["message_id"] for m in context]
            assert result["id"] not in [m["message_id"] for m in selected["messages"]]
            assert job["id"] not in [turn["run_id"] for turn in excerpts]
            assert store.get("message", result["id"]) == result


@pytest.mark.parametrize("requested", [False, True])
@pytest.mark.parametrize("change", ["prompt", "newer", "pause", "project", "preferences", "none"])
def test_retry_rechecks_schedule_after_adapter_startup(tmp_path, monkeypatch, requested, change):
    class Starting(Runtime):
        started = False

        async def run_agent(self, *, before_prompt=None, **kwargs):
            self.started = True
            if change == "prompt":
                store.update("watch", watch["id"], prompt="New instruction")
            elif change == "newer":
                store.update("watch", watch["id"], last_run_id="newer")
            elif change == "pause":
                store.update("watch", watch["id"], enabled=False)
            elif change in {"project", "preferences"}:
                # Projects derive their effective initiative from this setting.
                store.set_setting("preferences", {"initiative": "no"})
            if before_prompt:
                before_prompt()
            return await super().run_agent(**kwargs)

    runtime = Starting()
    with client(tmp_path / "workspace", runtime) as http:
        host = http.app.state.host
        store, launch = host.store, host.launch
        monkeypatch.setattr(host, "launch", lambda run: None)
        owner = ({"project_id": project(http, tmp_path)["id"]} if change == "project"
                 else {"chat_id": post(http, "/chats")["id"]})
        watch = post(http, "/watches", {**owner, "kind": "schedule", "prompt": "Original instruction",
                                        "cron": "0 9 * * 1", "timezone": "UTC"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        store.update("run", job["id"], status="failed", requested_schedule=requested, manual_trigger=requested)
        retry = post(http, f"/runs/{job['id']}/retry")["run"]

        async def execute():
            launch(retry)
            await host.active[job["id"]]

        http.portal.call(execute)
        assert runtime.started
        allowed = change == "none" or (requested and change in {"pause", "project", "preferences"})
        assert bool(runtime.prompts) == allowed
        assert store.get("run", job["id"])["status"] == ("completed" if allowed else "cancelled")


@pytest.mark.parametrize("stage", ["lock", "empty_report"])
@pytest.mark.parametrize("checkout", [False, True])
def test_schedule_retry_authorization_at_each_prompt_write(tmp_path, stage, checkout):
    async def run():
        session = Session("copilot", tmp_path / "project", tmp_path, True, False, {})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id, session.hello, session.steering = "s", {}, False
        stream = asyncio.StreamReader()
        sent = []
        waiting = asyncio.Event()
        changed = False

        def write(data):
            request = json.loads(data)
            sent.append(request["method"])
            stream.feed_data((json.dumps({"jsonrpc": "2.0", "id": request["id"],
                                          "result": {"stopReason": "end_turn"}}) + "\n").encode())

        def authorize():
            if changed or sent:
                raise RuntimeError("Schedule changed")

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle, check_prompt=session.check_prompt_permissions)
        send = conn.send

        async def contend(message, **kwargs):
            if message.get("method") == "session/prompt":
                waiting.set()
            await send(message, **kwargs)

        conn.send = contend
        guard = PromptGuard(lambda: None, authorize) if checkout else authorize
        try:
            async with conn.lock:
                turn = asyncio.create_task(session.turn("Report", None, None, AsyncMock(), None, None, False,
                                                        scheduled_report=True, before_prompt=guard))
                await asyncio.wait_for(waiting.wait(), timeout=2)
                changed = stage == "lock"
            with pytest.raises(RuntimeError, match="Schedule changed"):
                await asyncio.wait_for(turn, timeout=2)
            assert sent == ([] if changed else ["session/prompt"])
            # The same session may subsequently serve an unrelated turn.
            await session.request_prompt([])
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


def save_legacy_report(store, job):
    notice = copilot_history.RETRY_NOTICE
    error = "Error: Failed to get response from the AI model; retried 1 time Last error: 502 private"
    first = store.event(job["id"], {"type": "delta", "text": notice})
    store.event(job["id"], {"type": "delta", "text": error})
    store.event(job["id"], {"type": "status", "status": "completed", "text": notice + error})
    old = store.add("message", chat_id=job["chat_id"], run_id=job["id"], role="assistant",
                    first_event_seq=first, content=notice + error)
    return store.update("run", job["id"], status="completed", provider="copilot", stop_reason="end_turn",
                        summary=notice + error, final_message_id=old["id"], review_digest="old", finished_at=now())


@pytest.mark.parametrize("superseded", [True, False])
@pytest.mark.parametrize("requested", [True, False])
def test_only_current_schedule_retry_queues_review(tmp_path, monkeypatch, superseded, requested):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        profile = {"name": "Peer", "provider": "claude", "automatic": not requested}
        http.patch("/api/preferences", json={"reviewer_profiles": [profile]}).raise_for_status()
        chat = post(http, "/chats")
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        # Older hosts treated the diagnostic as an answer and queued a
        # named review. Repair must not let it satisfy a later retry.
        previous = {"type": "tool", "id": "check", "session_id": "fixture", "title": "Old test", "result": "old pass"}
        store.event(job["id"], previous)
        store.event(job["id"], {"type": "evidence", "kind": "check", "title": "Old test"})
        store.update("run", job["id"], evidence=[{"kind": "check", "title": "Old test", "content": "old pass"}])
        save_legacy_report(store, job)
        stale = store.add("run", chat_id=chat["id"], origin="review", review_of=job["id"], auto_review=True,
                          status="queued", reviewer_key=reviewers.key(profile), review_digest="old", review_format=2)
        store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
        copilot_history.repair_retry_failures(store)
        assert store.get("run", stale["id"])["status"] == "cancelled"
        post(http, f"/runs/{job['id']}/retry")
        queued = store.get("run", job["id"])
        # Even the same tool ID and session must not inherit an earlier check result.
        latest = store.event(job["id"], {"type": "tool", "id": "check", "session_id": "fixture", "title": "New test"})
        fresh = {"kind": "check", "title": "New test", "content": "new pass"}
        active = store.update("run", job["id"], status="running", session_id="fixture",
                              evidence=[*queued["evidence"], fresh],
                              requested_reviewers={"Peer": "Check the report"} if requested else {},
                              auto_review_recommended=not requested)
        if superseded:
            store.update("watch", watch["id"], last_run_id="next")
        result = store.add("message", chat_id=chat["id"], run_id=job["id"], role="assistant", content="Report")
        host.finish(active, "completed", "Report", final_message_id=result["id"])
        current = store.get("run", job["id"])
        assert current["review_digest"]
        packet = json.loads(artifacts.read(store.directory, current["review_digest"]))
        assert [item for item in packet["evidence"] if item["kind"] == "check"] == [fresh]
        call, = packet["tool_trace"]
        assert call["first_event_seq"] == latest and call["title"] == "New test" and "result" not in call
        assert [e["type"] for e in store.events(job["id"]) if e.get("title") == "Old test"] == ["tool", "evidence"]
        if not superseded:
            host.schedule_reviews(current)
        peers = [p for p in store.items("run", review_of=job["id"]) if p["id"] != stale["id"]]
        assert len(peers) == (0 if superseded else 1)
        if peers:
            assert peers[0]["status"] == "queued" and peers[0]["review_digest"] == current["review_digest"]
        assert store.get("run", stale["id"])["status"] == "cancelled"


@pytest.mark.parametrize("request_profile", [None, "Named", "Automatic"])
def test_retry_uses_only_the_new_schedule_attempt_for_review(tmp_path, monkeypatch, request_profile):
    class Writer(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            if request_profile:
                args = {"reason": "Check this answer"}
                if request_profile == "Named":
                    args["profile"] = request_profile
                await emit({"type": "workspace_proposal",
                            "proposal": {"tool": "request_independent_review", "arguments": args}})
            return await super().run_agent(emit=emit, **kwargs)

    def unavailable(*args, **kwargs):
        raise OSError("Fixture snapshot unavailable")

    with client(tmp_path / "workspace", Writer()) as http:
        host = http.app.state.host
        store, launch = host.store, host.launch
        monkeypatch.setattr(host, "launch", lambda run: None)
        profiles = [{"name": name, "provider": "test", "automatic": name == "Automatic"}
                    for name in ("Named", "Automatic")]
        http.patch("/api/preferences", json={"reviewer_profiles": profiles}).raise_for_status()
        chat = post(http, "/chats")
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        host.requested_review(job, {"profile": "Named", "reason": "Previous named request"})
        host.requested_review(job, {"reason": "Previous automatic request"})
        store.update("run", job["id"], status="failed", review_source={"digest": "old-source"},
                     ended_with_activity=True, session_id="old-session", auto_review_recommended=True)
        if not request_profile:
            monkeypatch.setattr(review_sources, "freeze", unavailable)
        queued = post(http, f"/runs/{job['id']}/retry")["run"]

        async def execute():
            launch(queued)
            await host.active[job["id"]]

        http.portal.call(execute)
        writer = store.get("run", job["id"])
        assert writer["status"] == "completed", writer["summary"]
        packet = json.loads(artifacts.read(store.directory, writer["review_digest"]))
        events = store.events(job["id"])
        if not request_profile:
            assert any(e["type"] == "coverage" and "Fixture snapshot unavailable" in e["text"] for e in events)
            assert "writer_source" not in packet
        else:
            assert packet["writer_source"]["digest"] != "old-source"
        peers = store.items("run", review_of=job["id"])
        assert [peer["reviewer_name"] for peer in peers] == ([request_profile] if request_profile else [])
        assert [e["text"] for e in events if e["type"] == "review_requested"][:2] == [
            "Previous named request", "Previous automatic request"]
        assert not queued.get("session_id") and not queued.get("auto_review_recommended")
        assert not writer.get("ended_with_activity") and packet["session_id"] == "local"


@pytest.mark.parametrize("already_repaired", [False, True])
def test_schedule_retry_retires_peer_feedback_without_revision(tmp_path, monkeypatch, already_repaired):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats")["id"]
        watch = post(http, "/watches", {"chat_id": chat, "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1"})
        writer = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        save_legacy_report(store, writer)
        if already_repaired:
            store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
            copilot_history.repair_retry_failures(store)
        # The reviewer accepted the old report, so no revision was created.
        peer = store.add("run", chat_id=chat, review_of=writer["id"], origin="review", auto_review=True,
                         status="completed", review_outcome="assessed", review_changes_requested=False)
        feedback = store.add("message", chat_id=chat, run_id=peer["id"], role="assistant", content="Old feedback")
        store.update("run", peer["id"], final_message_id=feedback["id"])
        helper = store.add("run", chat_id=chat, review_of=writer["id"], helper_of=writer["id"], status="completed")
        snapshot = store.add("run", chat_id="other", status="waiting",
                             context=[{"messages": [{"message_id": feedback["id"]}, {"message_id": "other"}]}])
        if already_repaired:
            post(http, f"/runs/{writer['id']}/retry")
        else:
            store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
            copilot_history.repair_retry_failures(store)
        assert store.get("run", snapshot["id"])["context"] == [{"messages": [{"message_id": "other"}]}]
        assert not continuity.schedule_context(store, chat, None)
        selected, = orchestration.selected_chats(store, {"id": "other"}, [chat])
        assert [m["content"] for m in selected["messages"]] == ["Daily report"]
        assert store.get("message", feedback["id"]) == feedback
        assert store.get("run", helper["id"]) == helper


@pytest.mark.parametrize("status", ["completed", "failed", "interrupted"])
@pytest.mark.parametrize("already_repaired", [False, True])
def test_repaired_writer_retires_old_revision_before_schedule_retry(tmp_path, monkeypatch, status, already_repaired):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats")["id"]
        watch = post(http, "/watches", {"chat_id": chat, "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        save_legacy_report(store, job)
        writer = store.update("run", job["id"], requested_schedule=False, manual_trigger=False)

        def review(turn, text):
            peer = store.add("run", chat_id=chat, origin="review", review_of=turn["id"], auto_review=True,
                             status="completed", review_outcome="assessed", review_changes_requested=True,
                             review_digest=turn["review_digest"])
            reply = store.add("message", chat_id=chat, run_id=peer["id"], role="assistant", content=text)
            return store.update("run", peer["id"], final_message_id=reply["id"])

        peer = review(writer, "Old feedback")
        revision = reviewers.queue_watch_revision(store, writer)
        answer = store.add("message", chat_id=chat, run_id=revision["id"], role="assistant", content="Old revision")
        store.update("run", revision["id"], status=status, final_message_id=answer["id"], finished_at=now())
        store.update("chat", chat, latest_result_id=revision["id"] if status == "completed" else writer["id"])
        snapshot = store.add("run", chat_id="other", status="waiting",
                             context=[{"messages": [{"message_id": answer["id"]}, {"message_id": peer["final_message_id"]}]}])
        if already_repaired:
            store.update("message", writer["final_message_id"], mode="run_failure", content="Copilot failed")
            store.update("run", writer["id"], status="failed", stop_reason="provider_error",
                         review_digest=None, summary="Copilot failed")
        else:
            store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
            copilot_history.repair_retry_failures(store)
            assert store.get("run", writer["id"])["status"] == "failed"
            assert store.get("chat", chat)["latest_result_id"] == writer["id"]
        queued = post(http, f"/runs/{writer['id']}/retry")["run"]
        assert not queued.get("revision_run_id")
        assert store.get("run", snapshot["id"])["context"] == [{"messages": []}]
        result = store.add("message", chat_id=chat, run_id=writer["id"], role="assistant", content="Recovered")
        active = store.update("run", queued["id"], status="running", session_id="fixture")
        current = host.finish(active, "completed", "Recovered", final_message_id=result["id"])
        assert [r["id"] for r in store.recent_responses()] == [result["id"]]
        assert store.get("chat", chat)["latest_result_id"] == current["id"]
        assert not current.get("revision_run_id")
        assert http.post(f"/api/runs/{revision['id']}/retry").status_code == 409
        current_watch = store.get("watch", watch["id"])
        schedules.add_report_actions(store, [current_watch], store.run_summaries(), summary=True)
        assert not current_watch.get("retryable_report_ids")
        assert watch_chats.open_chat(store, watch["id"])["run_id"] == writer["id"]
        assert [m["content"] for m in continuity.schedule_context(store, chat, None)] == ["Recovered"]
        selected, = orchestration.selected_chats(store, {"id": "other"}, [chat])
        assert [m["content"] for m in selected["messages"]] == ["Daily report", "Recovered"]
        followup = store.add("run", origin="user", chat_id=chat, message_id="question")
        assert [t["run_id"] for t in continuity.excerpts(store, followup, None, None)] == [writer["id"]]
        assert store.get("message", answer["id"]) == answer
        assert store.get("message", peer["final_message_id"])["content"] == "Old feedback"
        assert store.get("run", revision["id"])["status"] == status
        assert reviewers.queue_watch_revision(store, current) is None
        fresh = review(current, "New feedback")
        replacement = reviewers.queue_watch_revision(store, current)
        assert replacement["revision_reviews"] == [fresh["id"]]
        prompt = reviewers.revision_prompt(store, replacement)
        assert "New feedback" in prompt and "Recovered" in prompt and "Old feedback" not in prompt
        with pytest.raises(Problem, match="revision belongs to an earlier report"):
            reviewers.revision_prompt(store, revision)
        with pytest.raises(Problem, match="feedback belongs to an earlier report"):
            reviewers.revision_prompt(store, {**replacement, "revision_reviews": [peer["id"]]})


@pytest.mark.parametrize("stage", ["review", "startup", "running", "unchanged"])
@pytest.mark.parametrize("change", [{"prompt": "New task"}, {"web_research": False}])
def test_revision_of_recovered_report_respects_schedule_edits(tmp_path, monkeypatch, stage, change):
    class Starting(Runtime):
        async def run_agent(self, *, before_prompt=None, **kwargs):
            if stage == "startup":
                store.update("watch", watch["id"], **change)
            if before_prompt:
                before_prompt()
            if stage == "running":
                store.update("watch", watch["id"], **change)
            return await super().run_agent(**kwargs)

    runtime = Starting()
    with client(tmp_path / "workspace", runtime) as http:
        host = http.app.state.host
        store, launch = host.store, host.launch
        monkeypatch.setattr(host, "launch", lambda run: None)
        chat = post(http, "/chats")["id"]
        watch = post(http, "/watches", {"chat_id": chat, "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1", "web_research": True})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        reply = store.add("message", chat_id=chat, run_id=job["id"], role="assistant", content="Recovered")
        writer = store.update("run", job["id"], owner_retried=True, manual_trigger=False, requested_schedule=False,
                              status="completed", final_message_id=reply["id"], review_digest="current")
        store.update("chat", chat, latest_result_id=writer["id"])
        peer = store.add("run", chat_id=chat, review_of=writer["id"], auto_review=True, status="completed",
                         review_outcome="assessed", review_changes_requested=True, review_digest="current")
        report = store.add("message", chat_id=chat, run_id=peer["id"], role="assistant", content="Fix the date")
        store.update("run", peer["id"], final_message_id=report["id"])
        if stage == "review":
            def check_action(visible):
                for headers in ({}, {"x-chaathans-view": "summary"}):
                    state = http.get("/api/state", headers=headers).json()
                    schedule = next(w for w in state["watches"] if w["id"] == watch["id"])
                    assert (writer["id"] in schedule.get("current_recovered_report_ids", [])) == visible
                    if headers:
                        assert "assignment" not in next(r for r in state["runs"] if r["id"] == writer["id"])

            check_action(True)
            store.update("watch", watch["id"], **change)
            check_action(False)
            assert reviewers.queue_watch_revision(store, writer) is None
            assert http.post(f"/api/runs/{writer['id']}/resolve-reviews").status_code == 409
            return
        revision = reviewers.queue_watch_revision(store, writer)

        async def execute():
            launch(revision)
            await host.active[revision["id"]]

        http.portal.call(execute)
        saved = store.get("run", revision["id"])
        assert bool(runtime.prompts) == (stage != "startup")
        assert saved["status"] == ("cancelled" if stage == "startup" else "completed"), saved["summary"]
        assert store.get("chat", chat)["latest_result_id"] == (revision["id"] if stage == "unchanged" else writer["id"])
        if stage == "running":
            assert saved["proactive_outdated"]
            assert store.get("message", saved["final_message_id"])["content"]


def test_old_review_cannot_request_revision_of_recovered_report(tmp_path):
    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Daily")
        watch = store.add("watch", kind="schedule", enabled=True, last_run_id="source")
        writer = store.add("run", chat_id=chat["id"], watch_id=watch["id"], source_run_id="source",
                           status="completed", origin="watch", owner_retried=True, watch_kind="schedule",
                           final_message_id="answer", review_digest="recovered")
        peer = store.add("run", chat_id=chat["id"], review_of=writer["id"], auto_review=True,
                         status="completed", review_outcome="assessed", review_changes_requested=True,
                         final_message_id="feedback", review_digest="old")
        assert reviewers.queue_watch_revision(store, writer) is None
        store.update("run", peer["id"], review_digest="recovered", proactive_outdated="The original scheduled report failed.")
        assert reviewers.queue_watch_revision(store, writer) is None
        store.update("run", peer["id"], proactive_outdated=None)
        assert reviewers.queue_watch_revision(store, writer)["revision_reviews"] == [peer["id"]]


@pytest.mark.parametrize("case", ["newer", "paused", "deleted", "requested", "stale_revision", "failed", "completed"])
def test_schedule_retry_only_delivers_the_current_report(tmp_path, monkeypatch, case):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats")
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1", "timezone": "UTC"})
        report = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        job = store.update("run", report["id"], status="failed", requested_schedule=case == "requested",
                           manual_trigger=case == "requested")
        if case == "newer":
            store.update("watch", watch["id"], last_run_id="new-source")
        if case == "deleted":
            store.remove("watch", watch["id"])
        if case in ("paused", "requested"):
            store.update("watch", watch["id"], enabled=False)
        if case == "stale_revision":
            writer = store.add("run", chat_id=chat["id"], status="completed", final_message_id="original",
                               source_run_id=job["source_run_id"], watch_id=watch["id"], revision_run_id="replacement")
            job = store.update("run", job["id"], revision_of=writer["id"])
        response = http.post(f"/api/runs/{job['id']}/retry")
        if case in {"newer", "paused", "deleted", "stale_revision"}:
            assert response.status_code == 409
            assert store.get("run", job["id"])["status"] == "failed"
            return
        assert response.status_code == 200 and response.json()["run"]["id"] == job["id"]
        if case == "requested":
            return
        # The occurrence can change after the retry leaves the queue.
        active = store.update("run", job["id"], status="running")
        store.update("watch", watch["id"], last_run_id="new-source", last_status="completed")
        store.update("chat", chat["id"], latest_result_id="newest", seen_result_id="newest")
        host.finish(active, case, "Old result")
        saved = store.get("chat", chat["id"])
        assert saved["latest_result_id"] == saved["seen_result_id"] == "newest"
        assert store.get("watch", watch["id"])["last_status"] == "completed"


@pytest.mark.parametrize("case", ["moved", "archived", "replaced", "restored", "legacy"])
def test_project_schedule_retry_requires_its_current_report_chat(tmp_path, monkeypatch, case):
    with client(tmp_path / "workspace", Runtime()) as http:
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        owner = project(http, tmp_path)
        watch = post(http, "/watches", {"project_id": owner["id"], "kind": "schedule", "prompt": "Project report",
                                        "cron": "0 9 * * 1", "timezone": "UTC"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        notice = store.add("message", role="assistant", chat_id=job["chat_id"], run_id=job["id"],
                           mode="run_failure", content="Prior report failed.")
        store.update("run", job["id"], status="failed", final_message_id=notice["id"])
        if case == "moved":
            store.update("chat", job["chat_id"], project_id=None)
        elif case == "legacy":
            store.update("watch", watch["id"], watch_chat_id=None, schedule_chat_id=None)
        else:
            store.update("chat", job["chat_id"], archived=True)
            if case == "replaced":
                replacement = post(http, f"/watches/{watch['id']}/chat")["chat"]
                assert replacement["id"] != job["chat_id"]
            if case in {"restored", "replaced"}:
                store.update("chat", job["chat_id"], archived=False)
        response = http.post(f"/api/runs/{job['id']}/retry")
        if case in {"restored", "legacy"}:
            assert response.status_code == 200 and response.json()["run"]["id"] == job["id"]
            assert not response.json()["run"].get("final_message_id")
            host.finish(response.json()["run"], "failed", "Failed again.")
            assert store.get("run", job["id"]).get("final_message_id") != notice["id"]
            assert store.get("message", notice["id"]) == notice
        else:
            assert response.status_code == 409
            assert store.get("run", job["id"])["status"] == "failed"
            assert store.get("run", job["id"])["final_message_id"] == notice["id"]
