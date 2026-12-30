import asyncio
import sqlite3
import threading

import pytest

from chaathans.acp_transport import FORM_WITHDRAWN
from test_core_api import Runtime, client, eventually, post, project
from test_core_orchestration import done


@pytest.fixture
def desktop(monkeypatch):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "test-launch")
    return {"X-Chaathans-Desktop": "test-launch"}


def drain(http, desktop, enabled=True):
    response = http.post("/api/desktop/update-drain", json={"enabled": enabled}, headers=desktop)
    response.raise_for_status()
    return response.json()


def activity(http):
    return http.get("/api/desktop/activity").json()


def test_update_preserves_watch_question_and_queue_across_relaunch(tmp_path, desktop):
    class Watch(Runtime):
        async def run_agent(self, *, ask, prompt, **kwargs):
            self.prompts.append(prompt)
            if kwargs["background"] and "blue" not in prompt:
                await ask({"kind": "elicitation", "message": "Which color?",
                           "requestedSchema": {"type": "object", "properties": {"color": {"type": "string"}}}})
            return {"text": "Reported", "session_id": "watch"}

    root = tmp_path / "data"
    with client(root, Watch()) as http:
        p = project(http, tmp_path)
        source = tmp_path / "project" / "color.txt"
        source.write_text("red")
        watch = post(http, "/watches", {"project_id": p["id"], "path": source.name})
        source.write_text("green")
        run = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        url = "/api/runs/" + run["id"]
        question = eventually(lambda: http.get(url).json().get("question"))
        drain(http, desktop)
        chat = post(http, "/chats")
        queued = post(http, f"/chats/{chat['id']}/messages", {"content": "queued work"})["run"]
        eventually(lambda: activity(http)["drain_tasks"] == 0, timeout=3)
        assert activity(http)["active_tasks"] == 2
        backup = http.post("/api/desktop/update-backup", json={}, headers=desktop).json()["path"]
        with sqlite3.connect(backup) as db:
            assert db.execute("SELECT data->>'$.detached',data->>'$.question.id' FROM objects WHERE id=?",
                              (run["id"],)).fetchone() == (1, question["id"])
    replacement = Watch()
    with client(root, replacement) as http:
        done(http, queued)
        assert len(replacement.prompts) == 1
        assert http.get(url).json()["question"] == question
        answer = {"question_id": question["id"], "values": {"color": "blue"}}
        assert http.post(url + "/answer", json=answer).json()["resumed"]
        done(http, run)
        assert len(replacement.prompts) == 2 and "blue" in replacement.prompts[-1]


@pytest.mark.parametrize("outcome", ["restart", "cancel-update", "stop-review"])
def test_auto_review_resumes_once_unless_stopped(tmp_path, desktop, outcome):
    class Review(Runtime):
        recommend_review = True

        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.attempts = []

        async def run_agent(self, *, emit, **kwargs):
            if not kwargs["review"]:
                return await super().run_agent(emit=emit, **kwargs)
            self.attempts.append((kwargs["session_key"], kwargs["resume_id"]))
            if len(self.attempts) == 1:
                await emit({"type": "session", "session_id": "review-session"})
                self.started.set()
                await asyncio.Event().wait()
            return {"text": "Verified", "session_id": "review-session"}

    runtime = Review()
    with client(tmp_path, runtime) as http:
        http.patch("/api/preferences", json={"reviewer_provider": "test", "reviewer_model": "peer"}).raise_for_status()
        chat = post(http, "/chats")
        writer = done(http, post(http, f"/chats/{chat['id']}/messages", {"content": "review me"})["run"])
        assert runtime.started.wait(3)
        store = http.app.state.host.store
        review, = store.items("run", review_of=writer["id"])
        if outcome == "stop-review":
            host = http.app.state.host

            def stop_while_pausing():
                host.set_update_drain(True)
                host.cancel(review["id"])

            http.portal.call(stop_while_pausing)
        else:
            drain(http, desktop)
        eventually(lambda: activity(http)["drain_tasks"] == 0, timeout=3)
        assert drain(http, desktop)["active_tasks"] == 0
        paused = store.get("run", review["id"])
        if outcome == "stop-review":
            assert paused["status"] == "cancelled"
        else:
            assert paused["status"] == "queued" and paused["started_at"] == review["started_at"]
            assert paused["review_digest"] == review["review_digest"]
            assert not paused.get("stop_requested")
        if outcome != "cancel-update":
            http.post("/api/desktop/update-backup", json={}, headers=desktop).raise_for_status()
        else:
            drain(http, desktop, False)
            done(http, review)
    with client(tmp_path, runtime) as http:
        if outcome == "stop-review":
            assert http.get("/api/runs/" + review["id"]).json()["status"] == "cancelled"
            assert len(runtime.attempts) == 1
            return
        done(http, review)
        assert runtime.attempts == [(paused["session_key"], None), (paused["session_key"], "review-session")]
        assert len(runtime.calls) == 1
        assert len(http.app.state.host.store.items("run", review_of=writer["id"])) == 1


@pytest.mark.parametrize("permission", [True, False])
def test_question_arriving_during_drain_only_blocks_for_live_permission(tmp_path, desktop, permission):
    class LateQuestion(Runtime):
        async def run_agent(self, *, ask, **kwargs):
            self.calls.append(kwargs)
            while not self.release:
                await asyncio.sleep(0.01)
            if len(self.calls) == 1:
                await ask({"kind": "permission" if permission else "elicitation", "message": "Continue?",
                           "requestedSchema": {"type": "object", "properties": {"option": {"type": "string"}}}})
            return {"text": "Done"}

    runtime = LateQuestion()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "work"})["run"]
        eventually(lambda: runtime.calls)
        assert drain(http, desktop)["active_tasks"] == 1
        assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
        runtime.release = True
        url = "/api/runs/" + run["id"]
        question = eventually(lambda: http.get(url).json().get("question"))
        if permission:
            assert activity(http)["drain_tasks"] == 1
            assert "permission" in activity(http)["drain_titles"][0].lower()
            assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
        else:
            eventually(lambda: activity(http)["drain_tasks"] == 0, timeout=3)
        answer = {"question_id": question["id"], "values": {"option": "deny"}}
        assert http.post(url + "/answer", json=answer).json()["resumed"] is not permission
        if not permission:
            assert http.get(url).json()["status"] == "queued"
        drain(http, desktop, False)
        done(http, run)
        assert len(runtime.calls) == (1 if permission else 2)


def test_answer_racing_update_is_queued_until_old_worker_exits(tmp_path, desktop):
    runtime = Runtime()
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "ask me"})["run"]
        identifier = run["id"]
        eventually(lambda: http.get("/api/runs/" + identifier).json().get("question"))

        def answer_while_pausing():
            host.set_update_drain(True)
            assert host.answer(identifier, {"color": "blue"})["resumed"]
            assert host.drain_activity()["active_tasks"] == 1

        http.portal.call(answer_while_pausing)
        eventually(lambda: activity(http)["drain_tasks"] == 0)
        assert host.store.get("run", identifier)["status"] == "queued"
        drain(http, desktop, False)
        done(http, run)
        assert len(runtime.prompts) == 2
        assert "blue" in runtime.prompts[-1]


def test_update_keeps_form_when_provider_withdraws_it_during_disconnect(tmp_path, desktop):
    class Withdrawing(Runtime):
        async def run_agent(self, *, ask, **kwargs):
            form = asyncio.create_task(ask({"kind": "elicitation", "message": "Which color?",
                                            "requestedSchema": {"type": "object"}}))
            try:
                await asyncio.Event().wait()
            finally:
                # ACP processes the prompt response on a separate reader task.
                form.cancel(FORM_WITHDRAWN)
                await asyncio.gather(form, return_exceptions=True)

    with client(tmp_path, Withdrawing()) as http:
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "work"})["run"]
        url = "/api/runs/" + run["id"]
        question = eventually(lambda: http.get(url).json().get("question"))
        drain(http, desktop)
        eventually(lambda: activity(http)["drain_tasks"] == 0)
        saved = http.get(url).json()
        assert saved["status"] == "waiting" and saved["detached"]
        assert saved["question"] == question


def test_draining_writer_is_not_told_to_wait_for_paused_helpers(tmp_path, desktop):
    class Writer(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            self.ready = True
            while not self.release:
                await asyncio.sleep(0.01)
            self.results = [await emit({"type": "helper_request", "arguments": request}) for request in (
                {"profile": "Docs", "question": "New assignment"},
                {"profile": "Docs", "question": "Existing assignment"},
                {"run_id": self.helper_id},
            )]
            return {"text": "Review incomplete."}

    writer = Writer()
    writer.ready = False
    with client(tmp_path, writer) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [
            {"name": "Docs", "provider": "test", "automatic": False}
        ]}).raise_for_status()
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "work"})["run"]
        eventually(lambda: writer.ready)
        store = http.app.state.host.store
        drain(http, desktop)
        helper = store.add("run", chat_id=chat["id"], origin="helper", status="queued",
                           helper_of=run["id"], review_of=run["id"], helper_question="Existing assignment",
                           reviewer_name="Docs", provider="test", title="Existing assignment")
        writer.helper_id = helper["id"]
        writer.release = True
        done(http, run)
        assert all("update" in result.get("error", "") and result["retryable"] is False for result in writer.results)
        assert store.items("run", helper_of=run["id"]) == [helper]
        eventually(lambda: activity(http)["drain_tasks"] == 0)


@pytest.mark.parametrize("late", [False, True])
def test_live_helper_stays_attached_until_its_question_is_answered(tmp_path, desktop, late):
    class Writer(Runtime):
        async def run_agent(self, *, emit, ask, review, **kwargs):
            if review:
                self.started.set()
                while not self.release:
                    await asyncio.sleep(0.01)
                await ask({"kind": "elicitation", "message": "Check the README?", "requestedSchema": {"type": "object"}})
                return {"text": "Checked."}
            self.answer = await emit({"type": "helper_request", "arguments": {"profile": "Docs", "question": "Check docs"}})
            return {"text": "Finished."}

    runtime = Writer()
    runtime.started = threading.Event()
    runtime.release = not late
    with client(tmp_path, runtime) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [
            {"name": "Docs", "provider": "test", "automatic": False}
        ]}).raise_for_status()
        chat = post(http, "/chats")
        writer = post(http, f"/chats/{chat['id']}/messages", {"content": "Check docs"})["run"]
        assert runtime.started.wait(5)
        helper, = http.app.state.host.store.items("run", helper_of=writer["id"])
        url = "/api/runs/" + helper["id"]
        if late:
            drain(http, desktop)
            runtime.release = True
        question = eventually(lambda: http.get(url).json().get("question"))
        if not late:
            drain(http, desktop)
        assert activity(http)["drain_tasks"] == 2
        assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
        assert not http.post(url + "/answer", json={"question_id": question["id"], "values": {}}).json()["resumed"]
        done(http, writer)
        assert runtime.answer["result"] == "Checked."
        eventually(lambda: activity(http)["drain_tasks"] == 0)


def test_update_waits_for_review_inputs_before_releasing_the_session(tmp_path, desktop, monkeypatch):
    from chaathans import agent_runtime, review_sources

    started = threading.Event()
    release = threading.Event()
    install = review_sources.install_inputs
    session_lock = None

    async def no_provider(*args, **kwargs):
        raise AssertionError("No provider should launch while the review is pausing.")

    monkeypatch.setattr(agent_runtime.Session, "open", no_provider)

    def prepare(directory, files, **options):
        nonlocal session_lock
        if directory not in agent_runtime.LOCKS:
            return install(directory, files, **options)
        session_lock = agent_runtime.LOCKS[directory]
        started.set()
        assert release.wait(10)
        return install(directory, files, **options)

    class Review(Runtime):
        recommend_review = True
        attempts = 0

        async def run_agent(self, **kwargs):
            if not kwargs["review"]:
                return await super().run_agent(**kwargs)
            self.attempts += 1
            if self.attempts == 1:
                monkeypatch.setattr(review_sources, "install_inputs", prepare)
                return await agent_runtime.run_agent(**{**kwargs, "provider": "codex"})
            return {"text": "Checked."}

    runtime = Review()
    with client(tmp_path, runtime) as http:
        http.patch("/api/preferences", json={"reviewer_provider": "test", "reviewer_model": "peer"}).raise_for_status()
        chat = post(http, "/chats")
        writer = done(http, post(http, f"/chats/{chat['id']}/messages", {"content": "review me"})["run"])
        host = http.app.state.host
        try:
            assert started.wait(5)
            review, = host.store.items("run", review_of=writer["id"])
            drain(http, desktop)
            assert activity(http)["drain_tasks"] == 1
            http.portal.call(host.active[review["id"]].cancel)
            assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
            drain(http, desktop, False)
            assert host.store.get("run", review["id"])["status"] == "running"
            assert session_lock.locked()
            assert runtime.attempts == 1
        finally:
            release.set()
        done(http, review)
        assert runtime.attempts == 2
        assert not session_lock.locked()


@pytest.mark.parametrize("failed", [True, False])
def test_update_waits_for_review_worker_teardown_after_adapter_exit(tmp_path, desktop, monkeypatch, failed):
    from chaathans import agent_runtime, review_engine, review_worker

    monkeypatch.setattr(review_engine, "configured", lambda root: (["fixture"], "image"))
    worker = review_worker.ContainerWorker(tmp_path)
    lease = tmp_path / "runs" / worker.name
    lease.parent.mkdir()
    lease.touch()
    worker.owned = True
    closing = threading.Event()
    release = asyncio.Event()
    removed = []

    async def command(argv, root, **kwargs):
        removed.append(argv[1:])
        return 0, b"", False

    async def bridge():
        try:
            await asyncio.Event().wait()
        finally:
            closing.set()
            await release.wait()

    async def open_session(session, *args, **kwargs):
        session.worker = worker
        worker.bridge = asyncio.create_task(bridge())
        await asyncio.sleep(0)
        return "new"

    async def turn(*args, **kwargs):
        if failed:
            raise agent_runtime.AgentError("Fixture adapter exited.")
        return {"text": "Checked."}

    monkeypatch.setattr(review_engine, "command", command)
    monkeypatch.setattr(agent_runtime.Session, "open", open_session)
    monkeypatch.setattr(agent_runtime.Session, "turn", turn)

    class Review(Runtime):
        recommend_review = True

        async def run_agent(self, **kwargs):
            if kwargs["review"]:
                return await agent_runtime.run_agent(**{**kwargs, "provider": "copilot", "model": None})
            return await super().run_agent(**kwargs)

    with client(tmp_path / "data", Review()) as http:
        http.patch("/api/preferences", json={"reviewer_provider": "test", "reviewer_model": "peer"}).raise_for_status()
        chat = post(http, "/chats")
        writer = done(http, post(http, f"/chats/{chat['id']}/messages", {"content": "review me"})["run"])
        host = http.app.state.host
        try:
            assert closing.wait(5)
            review, = host.store.items("run", review_of=writer["id"])
            drain(http, desktop)
            assert activity(http)["drain_tasks"] == 1
            http.portal.call(host.active[review["id"]].cancel)
            assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
            assert lease.exists() and not removed
        finally:
            http.portal.call(release.set)
        eventually(lambda: activity(http)["drain_tasks"] == 0)
        assert host.store.get("run", review["id"])["status"] == "queued"
        assert not lease.exists() and not worker.owned
        assert removed == [["rm", "-f", worker.name, worker.gateway], ["volume", "rm", worker.volume]]


def test_quiet_mode_during_update_preserves_a_revision_permission(tmp_path, desktop):
    from test_review_loop import LoopRuntime, setup_chat

    class Revision(LoopRuntime):
        async def run_agent(self, *, ask, **call):
            if self.writes and not call["review"]:
                await ask({"kind": "permission", "message": "Proceed?", "requestedSchema": {
                    "type": "object", "properties": {"option": {"type": "string"}}}})
            return await super().run_agent(ask=ask, **call)

    with client(tmp_path / "data", Revision([True, False])) as http:
        path, _ = setup_chat(http, tmp_path)
        post(http, path + "/messages", {"content": "Fix the parser"})
        revision = eventually(lambda: next(iter(http.app.state.host.store.items("run", status="waiting")), None))
        assert revision["auto_review"] and revision["review_parent_id"]
        drain(http, desktop)
        http.patch("/api/preferences", json={"availability": "sleeping"}).raise_for_status()
        assert activity(http)["drain_tasks"] == 1
        url = "/api/runs/" + revision["id"] + "/answer"
        answer = {"question_id": revision["question"]["id"], "values": {"option": "deny"}}
        assert not http.post(url, json=answer).json()["resumed"]
        done(http, revision)


@pytest.mark.parametrize("outcome", ["completed", "cancelled", "waiting"])
def test_review_checkpoint_never_interrupts_worker_cleanup(tmp_path, desktop, monkeypatch, outcome):
    from chaathans.review_worker import Commands

    class Review(Runtime):
        recommend_review = True

        async def run_agent(self, *, ask, **kwargs):
            if not kwargs["review"]:
                return await super().run_agent(ask=ask, **kwargs)
            self.ready.set()
            await self.finish.wait()
            if outcome == "waiting":
                await ask({"kind": "elicitation", "message": "Which file?", "requestedSchema": {"type": "object"}})
            return {"text": "Checked."}

    runtime = Review()
    runtime.ready = threading.Event()
    runtime.finish = asyncio.Event()
    with client(tmp_path, runtime) as http:
        http.patch("/api/preferences", json={"reviewer_provider": "test", "reviewer_model": "peer"}).raise_for_status()
        chat = post(http, "/chats")
        writer = done(http, post(http, f"/chats/{chat['id']}/messages", {"content": "review me"})["run"])
        assert runtime.ready.wait(5)
        host = http.app.state.host
        review, = host.store.items("run", review_of=writer["id"])
        identifier = review["id"]
        closing = threading.Event()
        release = asyncio.Event()
        cleaned = threading.Event()

        async def close(_):
            closing.set()
            await release.wait()
            cleaned.set()

        def complete_and_drain():
            # The review continuation is ahead of the scheduled pause callback.
            runtime.finish.set()
            host.set_update_drain(True)
            if outcome == "cancelled":
                host.cancel(identifier)

        monkeypatch.setattr(Commands, "close", close)
        try:
            http.portal.call(complete_and_drain)
            assert closing.wait(5)
            assert activity(http)["drain_tasks"] == 1
            assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
        finally:
            http.portal.call(release.set)
        eventually(lambda: identifier not in host.active)
        assert cleaned.is_set()
        assert identifier not in host.paused_reviews and identifier not in host.cancel_events
        assert identifier not in host.deferred_questions and identifier not in host.checkpoint_cancels
        result = host.store.get("run", identifier)
        assert result["status"] == outcome
        if outcome == "waiting":
            assert result["detached"] and result["question"]["message"] == "Which file?"


@pytest.mark.parametrize("late", [False, True])
def test_update_never_replays_a_native_command_to_answer_its_question(tmp_path, desktop, late):
    from test_chat_commands import CommandAgent

    class Command(CommandAgent):
        async def run_agent(self, *, native_command, ask, **kwargs):
            self.calls.append(native_command)
            while not self.release:
                await asyncio.sleep(0.01)
            if len(self.calls) == 1:
                self.form = await ask({"kind": "elicitation", "message": "What length?", "requestedSchema": {
                    "type": "object", "properties": {"length": {"type": "string"}}}})
            return {"text": "Outlined."}

    runtime = Command()
    runtime.release = not late
    with client(tmp_path / "data", runtime) as http:
        folder = project(http, tmp_path)
        chat = post(http, "/chats", {"provider": "codex", "project_id": folder["id"]})
        run = post(http, f"/chats/{chat['id']}/messages", {"native_command": "$outline", "content": "$outline notes"})["run"]
        url = "/api/runs/" + run["id"]
        eventually(lambda: runtime.calls)
        if late:
            drain(http, desktop)
            runtime.release = True
        question = eventually(lambda: http.get(url).json().get("question"))
        if not late:
            drain(http, desktop)
        blocked = http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code
        response = http.post(url + "/answer", json={"question_id": question["id"], "values": {"length": "short"}})
        drain(http, desktop, False)
        done(http, run)
        assert runtime.calls == ["$outline notes"]
        assert runtime.form == {"length": "short"} and not response.json()["resumed"]
        assert blocked == 409


@pytest.mark.parametrize("late, stop", [(False, False), (True, False), (False, True)])
def test_saving_writer_question_keeps_its_live_peer_until_cleanup(tmp_path, desktop, late, stop):
    from chaathans import peers

    class Writer(Runtime):
        async def run_agent(self, *, ask, emit, review, **kwargs):
            if review:
                self.peer_started.set()
                while not self.release:
                    await asyncio.sleep(0.01)
                return {"text": "Checked."}
            inbox = tmp_path / "native" / "workspace-proposals"
            inbox.mkdir(parents=True)
            async with peers.handle_calls(inbox.parent, emit, enabled=True):
                (inbox / "check.peer").write_text('{"profile":"Docs","question":"Check docs"}')
                await self.peer_started.wait()
                while not self.ready:
                    await asyncio.sleep(0.01)
                await ask({"kind": "elicitation", "message": "Which file?", "requestedSchema": {"type": "object"}})
            return {"text": "Finished."}

    runtime = Writer()
    runtime.peer_started = asyncio.Event()
    runtime.ready = not late
    with client(tmp_path / "data", runtime) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [
            {"name": "Docs", "provider": "test", "automatic": False}
        ]}).raise_for_status()
        chat = post(http, "/chats")
        writer = post(http, f"/chats/{chat['id']}/messages", {"content": "Read docs"})["run"]
        url = "/api/runs/" + writer["id"]
        if late:
            eventually(runtime.peer_started.is_set)
            drain(http, desktop)
            runtime.ready = True
        question = eventually(lambda: http.get(url).json().get("question"))
        host = http.app.state.host
        peer, = host.store.items("run", helper_of=writer["id"])
        if not late:
            drain(http, desktop)
        eventually(lambda: writer["id"] not in host.active)
        assert host.store.get("run", peer["id"])["status"] == "running"
        assert http.post("/api/desktop/update-backup", json={}, headers=desktop).status_code == 409
        if stop:
            http.post(url + "/cancel", json={}).raise_for_status()
        runtime.release = True
        eventually(lambda: activity(http)["drain_tasks"] == 0)
        saved = http.get(url).json()
        assert host.store.get("run", peer["id"])["status"] == ("cancelled" if stop else "completed")
        if stop:
            assert saved["status"] == "cancelled"
        else:
            assert saved["detached"] and saved["question"] == question
