import multiprocessing
import os
from datetime import datetime
from pathlib import Path

from chaathans import initiative
from chaathans.store import now
from test_core_api import mark_project_idle, Runtime, client, eventually, post, project


def _crash_during_experiment(root, ready, *, first):
    """Exit the disposable host between a persisted partial draft and its final report."""
    class LosingPower(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            await emit({"type": "session", "session_id": "lost-session"})
            await emit({"type": "experiment_edit", "path": "partial.py", "content": "unfinished\n",
                        "base_sha256": None})
            await emit({"type": "evidence", "kind": "check", "title": "Before interruption",
                        "content": "Only a baseline was available."})
            os._exit(72)

    with client(root / "data", LosingPower()) as http:
        if first:
            repo = project(http, root, role="Maintainer")
            http.portal.call(mark_project_idle, http.app.state.host.store, repo["id"])
            Path(repo["path"], "source.py").write_text("x = 1\n")
        # Creation of the interpreter, application and repository is a separate
        # phase from dispatch. Especially important under CPU-only emulation.
        ready.send("host ready")
        ready.close()
        http.patch("/api/preferences", json={
            "provider": "test", "initiative": "high", "availability": "sleeping",
            "background_daily_limit": 1 if first else 2, "auto_suggestions": False,
        }).raise_for_status()
        eventually(lambda: False)  # The child exits during the scheduled turn.


def _power_loss(root, *, first):
    context = multiprocessing.get_context("spawn")
    listener, ready = context.Pipe(duplex=False)
    worker = context.Process(
        target=_crash_during_experiment, args=(root, ready), kwargs={"first": first},
    )
    worker.start()
    ready.close()
    try:
        assert listener.poll(120), "The crash fixture did not finish host startup"
        assert listener.recv() == "host ready"
        worker.join(25)
        assert worker.exitcode == 72, "The ready host did not exit during its scheduled experiment"
    finally:
        listener.close()
        if worker.is_alive():
            worker.kill()
            worker.join(5)
        worker.close()


def test_hard_restart_retries_automatic_work_once_without_reusing_a_draft_or_spending_past_budget(tmp_path):
    _power_loss(tmp_path, first=True)
    with client(tmp_path / "data") as http:
        host = http.app.state.host
        old, fresh = [r for r in host.store.items("run") if r.get("experiment")]
        assert old["status"] == "interrupted" and old["retry_run_id"] == fresh["id"]
        assert fresh["retry_of"] == old["id"] and fresh["recovered_after_restart"]
        assert fresh["status"] == "queued" and fresh["started_at"] is None
        assert not fresh["manual_trigger"] and not fresh["evidence"]
        assert old["experiment_result"]["checks"][0]["title"] == "Before interruption"
        assert old["chat_id"] == fresh["chat_id"]
        assert host.store.get("chat", old["chat_id"])["experiment_run_id"] == fresh["id"]
        stale, = host.store.items("approval", run_id=old["id"])
        assert stale["status"] == "superseded"
        assert http.post(f"/api/approvals/{stale['id']}/approve", json={}).status_code == 409
        assert not host.runtime.calls
        assert http.post(f"/api/runs/{old['id']}/retry", json={}).status_code == 409

    _power_loss(tmp_path, first=False)
    with client(tmp_path / "data") as http:
        host = http.app.state.host
        original, retry = [r for r in host.store.items("run") if r.get("experiment")]
        assert retry["status"] == "interrupted" and not retry.get("retry_run_id")
        assert original["session_key"] != retry["session_key"]
        assert host.store.get("chat", retry["chat_id"])["latest_result_id"] == retry["id"]
        assert [a["status"] for a in host.store.items("approval")] == ["superseded", "superseded"]
        assert not (tmp_path / "project" / "partial.py").exists()
        assert not host.runtime.calls
        http.patch("/api/preferences", json={"background_daily_limit": 3}).raise_for_status()
        manual = post(http, f"/runs/{retry['id']}/retry")["run"]
        eventually(lambda: host.store.get("run", manual["id"])["status"] == "completed")
        assert manual["retry_of"] == retry["id"] and manual["manual_trigger"]
        assert host.runtime.calls[0]["resume_id"] is None


def test_restart_waits_for_idle_then_delivers_one_report_and_only_the_finished_draft(tmp_path):
    class FinishAfterRestart(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            self.calls.append(kwargs)
            await emit({"type": "experiment_edit", "path": "finished.py", "content": "working = True\n",
                        "base_sha256": None})
            return {"text": "The fresh experiment produced finished.py."}

    _power_loss(tmp_path, first=True)
    with client(tmp_path / "data", FinishAfterRestart()) as http:
        host = http.app.state.host
        original, retry = [r for r in host.store.items("run") if r.get("experiment")]
        http.portal.call(host.store.update, "project", retry["project_id"])
        http.patch("/api/preferences", json={"background_daily_limit": 2, "availability": "available",
                                             "morning_digest_enabled": True}).raise_for_status()
        assert http.portal.call(initiative.reset_dispatch, host.store, retry, host.preferences(),
                                datetime.fromisoformat(now())) == "wait"
        assert not host.runtime.calls
        http.portal.call(mark_project_idle, host.store, retry["project_id"])
        eventually(lambda: http.get("/api/runs/" + retry["id"]).json()["status"] == "completed")
        assert len(host.runtime.calls) == 1 and host.runtime.calls[0]["resume_id"] is None
        assert not host.store.get("run", retry["id"])["experiment_result"]["checks"]
        chat = http.get(f"/api/chats/{retry['chat_id']}").json()
        assert chat["latest_result_id"] == retry["id"] == chat["experiment_run_id"]
        assert all(message["role"] != "user" for message in chat["messages"])
        proposals = host.store.items("approval")
        assert [(p["path"], p["status"]) for p in proposals] == [
            ("partial.py", "superseded"), ("finished.py", "pending")]
        digest = http.portal.call(host.digest, original["created_at"])
        items = [item for group in digest["projects"] for item in group["items"]]
        assert [item["id"] for item in items if item["kind"] == "result"] == [retry["id"]]
        assert not [item for item in items if item["kind"] in {"approval", "experiment_changes"}]
        later = http.portal.call(host.digest, "2099-01-01")
        assert [(i["kind"], i["id"]) for g in later["projects"] for i in g["items"]] == [
            ("experiment_changes", retry["id"])]
        destination = tmp_path / "project" / "finished.py"
        assert not destination.exists()
        post(http, f"/approvals/{proposals[1]['id']}/approve")
        assert destination.read_text() == "working = True\n"


def test_restart_preserves_owner_stop_disabled_watch_and_pending_question(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path, role="Maintainer")
        http.patch("/api/preferences", json={"initiative": "high", "provider": "test",
                                             "auto_suggestions": False}).raise_for_status()
        store = http.app.state.host.store
        def seed(reason):
            watch = store.add("watch", project_id=p["id"], kind="initiative", name=reason, prompt=reason,
                              enabled=reason != "disabled", last_status="queued", next_check_at="2099-01-01")
            chat = store.add("chat", project_id=p["id"], origin="watch", title=reason)
            sensor = store.add("run", project_id=p["id"], chat_id=chat["id"], watch_id=watch["id"],
                               origin="watch", title=reason, status="completed", summary=reason, evidence=[])
            question = {"id": "choice", "message": "Which suite?"} if reason == "question" else None
            run = store.add("run", project_id=p["id"], chat_id=chat["id"], watch_id=watch["id"],
                            origin="watch", experiment=True, title=reason, source_run_id=sensor["id"],
                            started_at=now(), status="waiting" if question else "running", question=question,
                            provider="test", stop_requested=reason == "stopped", evidence=[])
            store.update("chat", chat["id"], experiment_run_id=run["id"])
            return run["id"]
        stopped, disabled, waiting = [http.portal.call(seed, name) for name in ("stopped", "disabled", "question")]

    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        assert len([r for r in store.items("run") if r.get("experiment")]) == 3
        assert store.get("run", stopped)["status"] == "cancelled"
        assert store.get("run", disabled)["status"] == "interrupted"
        question = store.get("run", waiting)
        assert question["status"] == "waiting" and question["detached"]
        assert question["question"]["id"] == "choice"
