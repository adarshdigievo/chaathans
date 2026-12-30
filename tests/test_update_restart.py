import asyncio
import sqlite3
import threading

import pytest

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
