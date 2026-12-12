import asyncio
from datetime import datetime, timezone
from pathlib import Path

from chaathans import experiment_patterns, experiment_workspace, initiative, orchestration
from chaathans.store import Store, now
from chaathans.watches import Watches
from test_core_api import Runtime, client, eventually, mark_project_idle, post, project


def request(store, project, title, *, chat=None, role="user"):
    chat = chat or store.add("chat", project_id=project["id"], title=title)
    message = store.add("message", chat_id=chat["id"], role=role, content=title)
    return store.add("run", chat_id=chat["id"], project_id=project["id"], message_id=message["id"],
                     origin="user", title=title, status="completed", finished_at=now(), summary="Measured it.")


def test_trial_requires_two_independent_owner_chats_in_same_project_and_rechecks_conflicts(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    (repo / "eval.py").write_text("print(1)")
    store = Store(tmp_path / "host")
    try:
        prefs = {"initiative": "high", "availability": "available"}
        store.set_setting("preferences", prefs)
        p = store.add("project", path=str(repo), role="Maintainer", name="A")
        other = store.add("project", path=str(tmp_path), role="Maintainer", name="B")
        initiative.discover(store, {p["id"]: p}, now())
        w, = store.items("watch")
        run = request(store, p, "Run the API eval.")
        request(store, p, "Run eval.py", chat=store.get("chat", run["chat_id"]))
        request(store, p, "Run eval.py", role="assistant")
        request(store, p, "Don't run eval.py")
        request(store, other, "Run eval.py")
        def check():
            return asyncio.run(Watches(store).check(w["id"]))
        assert check()["status"] == "waiting for idle time"
        second = request(store, p, "Please rerun eval.py on that fixture")
        active = store.add("run", project_id=p["id"], origin="user", status="running", title="Upgrade eval.py")
        assert check()["status"] == "waiting for idle time"
        store.update("run", active["id"], title="Edit the homepage")
        trial = check()["agent_run"]
        sources = trial["experiment_pattern"]["sources"]
        assert {source["chat_id"] for source in sources} == {run["chat_id"], second["chat_id"]}
        assert "isolated experiment for eval.py" in trial["assignment"]
        current = datetime.now(timezone.utc)
        assert initiative.reset_dispatch(store, trial, prefs, current) == "ready"
        store.update("run", active["id"], title="Run evals for latest samples")
        assert initiative.reset_dispatch(store, trial, prefs, current) == "wait"
        store.update("run", active["id"], status="completed")
        store.update("run", trial["id"], status="interrupted")
        with store.transaction():
            retry = orchestration.retry_experiment(store, trial, {}, after_restart=True)
        assert retry["experiment_pattern"] == trial["experiment_pattern"] and retry["chat_id"] == trial["chat_id"]
        assert retry["assignment"] == trial["assignment"] and not retry["manual_trigger"]
        assert "agent_run" not in check()
        store.set_setting("allowances", {"codex": {"observed_at": current.timestamp(), "windows":[{"remaining_percent":0}]}})
        assert initiative.reset_dispatch(store, retry, prefs, current) == "wait"
        store.update("project", p["id"], role="Contributor")
        assert initiative.reset_dispatch(store, retry, prefs, current) == "cancel"
    finally:
        store.close()


def test_report_decisions_gate_future_runs_and_undo_revokes_queued_routine(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path, role="Maintainer")
        script = Path(p["path"], "eval.py")
        script.write_text("print(1)")
        host = http.app.state.host
        for prompt in ("Run eval.py", "Please run eval.py again"):
            chat = post(http, "/chats", {"project_id":p["id"]})
            writer = post(http, f"/chats/{chat['id']}/messages", {"content":prompt})["run"]
            eventually(lambda: http.get("/api/runs/"+writer["id"]).json()["status"] == "completed")
        http.patch("/api/preferences", json={"initiative":"high", "provider":"test", "background_daily_limit":1,
                                              "auto_suggestions":False, "research_releases":False}).raise_for_status()
        def jobs():
            return [run for run in host.store.items("run") if run.get("experiment_pattern")]
        first = eventually(lambda: next((r for r in jobs() if r["status"] == "completed"), None))
        assert len(runtime.calls) == 3 and runtime.calls[-1]["background"]
        assert "Run eval.py" in runtime.prompts[-1] and "Please run eval.py again" in runtime.prompts[-1]
        def decide(decision):
            return post(http, f"/runs/{first['id']}/experiment-routine", {"decision":decision})
        def check():
            return http.portal.call(host.watches.check, first["watch_id"])
        script.write_text("print(2)")
        assert "agent_run" not in check()
        for value in ("once", "mute"):
            assert decide(value)["experiment_pattern"]["decision"] == value
            assert "agent_run" not in check() and len(jobs()) == 1
            assert decide("undo")["experiment_pattern"]["decision"] == "pending"
        decide("always")
        followup = check()["agent_run"]
        assert followup["chat_id"] != first["chat_id"]
        assert followup["experiment_pattern"]["original_chat_id"] == first["chat_id"]
        assert not check().get("agent_run") and len(jobs()) == 2
        assert host.store.get("run", followup["id"])["status"] == "queued"
        decide("undo")
        eventually(lambda: host.store.get("run", followup["id"])["status"] == "cancelled")
        assert len(runtime.calls) == 3
        script.write_text("print(3)")
        decide("always")
        queued = check()["agent_run"]
        http.patch("/api/preferences", json={"background_daily_limit":2}).raise_for_status()
        eventually(lambda: host.store.get("run", queued["id"])["status"] == "completed")
        assert len(runtime.calls) == 4
        assert not check().get("agent_run") and len(jobs()) == 3


def test_ambiguous_and_unrequested_checks_do_not_create_routine():
    assert not experiment_patterns.mentions("Why are evals slow?", "eval_api.py")
    assert not experiment_patterns.mentions("Run evals", "eval_api.py")
    assert experiment_patterns.mentions("Please run eval_api.py", "eval_api.py")


def test_only_a_saved_routine_with_prior_runner_inputs_selects_legacy_replay(tmp_path):
    store = Store(tmp_path / "profile")
    try:
        project = store.add("project", name="Simulated", path=str(tmp_path / "repo"))
        chat = store.add("chat", project_id=project["id"], title="Trial", experiment_run_id="previous")
        run = {"project_id":project["id"], "experiment_pattern":{"target":"eval.py", "original_chat_id":chat["id"]}}
        assert not experiment_patterns.legacy_replay(store, run, "eval.py")
        store.set_setting("experiment-inputs:previous", {"entries":["eval.py"], "all_files":True})
        assert not experiment_patterns.legacy_replay(store, run, "eval.py")
        store.set_setting("experiment-inputs:previous", {"entries":["eval.py"], "focus":"eval.py"})
        assert experiment_patterns.legacy_replay(store, run, "eval.py")
        assert not experiment_patterns.legacy_replay(store, run, "benchmark.py")
    finally:
        store.close()


def test_muting_survives_day_rollover_and_new_owner_history_without_blocking_a_different_suite(tmp_path):
    repo = tmp_path / "source"
    repo.mkdir()
    (repo / "eval.py").write_text("print(1)")
    store = Store(tmp_path / "data")
    try:
        store.set_setting("preferences", {"initiative": "high"})
        p = store.add("project", path=str(repo), role="Maintainer", name="Forecasts")
        for title in ("Run eval.py", "Rerun eval.py for this release"):
            request(store, p, title)
        initiative.discover(store, {p["id"]: p}, now())
        watch, = store.items("watch")
        def check():
            return asyncio.run(Watches(store).check(watch["id"]))
        job = check()["agent_run"]
        store.update("run", job["id"], status="completed", finished_at=now())
        experiment_patterns.policy(store, job["id"], "mute")
        (repo / "eval.py").write_text("print(2)")
        request(store, p, "Run eval.py with the extra fixture.")
        mark_project_idle(store, p["id"])
        slot = "last-initiative:" + watch["id"] + ":day:" + now()[:10]
        store.set_setting(slot, False)
        assert check()["status"] == "waiting for new project work"
        (repo / "benchmark.py").write_text("print(3)")
        other = check()["agent_run"]
        assert other["title"] == "Experiment · Forecasts" and not other.get("experiment_pattern")
        files = {"eval.py": {"text":"print(2)"}, "benchmark.py": {"text":"print(3)"}}
        assert list(experiment_workspace.suites(files, "benchmark.py")) == ["python benchmark.py"]
        assert experiment_workspace.suites({"eval.py": files["eval.py"]}, "benchmark.py") == {}
        store.update("run", other["id"], status="completed", finished_at=now())
        # Replacing the old tools with a new stack keeps the old decision on
        # record without preventing the agent from inspecting the new project.
        (repo / "eval.py").unlink()
        (repo / "benchmark.py").unlink()
        (repo / "Makefile").write_text("check:\n\truby spec.rb\n")
        store.set_setting(slot, False)
        general = check()["agent_run"]
        assert store.get("run", general["source_run_id"])["experiment_focus"] == "project"
        assert store.get("watch", watch["id"])["learned_checks"]["eval.py"]["decision"] == "mute"
    finally:
        store.close()


def test_scheduler_runs_trial_beside_unrelated_live_turn_in_the_same_project(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "private", runtime) as http:
        p = project(http, tmp_path, role="Maintainer")
        Path(p["path"], "eval.py").write_text("print(1)")
        host = http.app.state.host
        for title in ("Run eval.py", "Rerun eval.py"):
            http.portal.call(request, host.store, p, title)
        chat = post(http, "/chats", {"project_id":p["id"]})
        fg = post(http, "/chats/"+chat["id"]+"/messages", {"content":"Draft the README, then wait here"})["run"]
        try:
            eventually(lambda: host.store.get("run", fg["id"]).get("steering"))
            http.patch("/api/preferences", json={"initiative":"high", "provider":"test", "background_daily_limit":1,
                                                 "auto_suggestions":False, "research_releases":False}).raise_for_status()
            job = eventually(lambda: next((r for r in host.store.items("run") if r.get("experiment_pattern")
                                           and r["status"] == "completed"), None))
            assert job["chat_id"] != chat["id"] and host.store.get("run",fg["id"])["status"] == "running"
            assert [call["background"] for call in runtime.calls] == [False, True]
        finally:
            runtime.release = True
        eventually(lambda: host.store.get("run", fg["id"])["status"] == "completed")


def test_failed_trial_can_be_muted_undone_and_retried_without_creating_a_routine_or_bypassing_budget(tmp_path):
    class FailsOnce(Runtime):
        attempted = False
        async def run_agent(self, **kwargs):
            if kwargs["background"] and not self.attempted:
                self.attempted = True
                raise RuntimeError("Fixture runner unavailable.")
            return await super().run_agent(**kwargs)

    runtime = FailsOnce()
    with client(tmp_path / "private", runtime) as http:
        p = project(http, tmp_path, role="Maintainer")
        Path(p["path"], "eval.py").write_text("print(1)")
        host = http.app.state.host
        for title in ("Run eval.py", "Rerun eval.py"):
            http.portal.call(request, host.store, p, title)
        http.patch("/api/preferences", json={"initiative":"high", "provider":"test", "background_daily_limit":1,
                                             "auto_suggestions":False, "research_releases":False}).raise_for_status()
        first = eventually(lambda: next((r for r in host.store.items("run") if r.get("experiment_pattern")
                                         and r["status"] == "failed"), None))
        assert first["experiment_result"]
        route = "/runs/"+first["id"]
        def decision(value):
            return http.post("/api"+route+"/experiment-routine",json={"decision":value})
        assert decision("always").status_code == 409
        assert decision("mute").status_code == 200
        assert http.post("/api"+route+"/retry",json={}).status_code == 409
        assert decision("undo").status_code == 200
        fresh = post(http,route+"/retry")["run"]
        assert fresh["status"] == "queued" and fresh["chat_id"] == first["chat_id"]
        assert decision("mute").status_code == 409
        assert "agent_run" not in http.portal.call(host.watches.check, first["watch_id"])
        assert not runtime.calls
        http.patch("/api/preferences",json={"background_daily_limit":2}).raise_for_status()
        eventually(lambda: host.store.get("run",fresh["id"])["status"] == "completed")
        assert len(runtime.calls) == 1
        assert post(http, "/runs/"+fresh["id"]+"/experiment-routine", {"decision":"always"})["experiment_pattern"]["decision"] == "always"
