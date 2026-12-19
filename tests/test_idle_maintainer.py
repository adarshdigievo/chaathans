import asyncio
from datetime import datetime, timedelta, timezone
from threading import Event

from chaathans import drafts, experiment_results, initiative, watch_chats
from chaathans.paths import digest
from chaathans.store import Store, now
from chaathans.watches import Watches
from test_core_api import mark_project_idle, Runtime, client, eventually, post


def test_unlimited_experiments_share_daily_budget_but_not_turn_slots(tmp_path, monkeypatch):
    class HoldingRuntime(Runtime):
        async def run_agent(self, *, prompt, **kwargs):
            return await super().run_agent(prompt=prompt + " wait here", **kwargs)

    monkeypatch.setattr("chaathans.host.MAX_ACTIVE_TURNS", 3)
    with client(tmp_path / "profile", HoldingRuntime()) as http:
        host = http.app.state.host

        def configure(**settings):
            http.patch("/api/preferences", json=settings).raise_for_status()

        def statuses():
            return sorted(r["status"] for r in http.get("/api/state").json()["runs"] if r.get("experiment"))

        configure(initiative="high", background_concurrency=2, background_daily_limit=5,
                  auto_suggestions=False, research_releases=False)
        for i in range(6):
            folder = tmp_path / f"project-{i}"
            folder.mkdir()
            (folder / "eval.py").write_text("assert True\n")
            project = post(http, "/projects", {"path": str(folder), "role": "Maintainer"})
            http.portal.call(mark_project_idle, host.store, project["id"])

        eventually(lambda: statuses() == ["queued"] * 4 + ["running"] * 2)
        chat = post(http, "/chats")
        front = post(http, f"/chats/{chat['id']}/messages", {"content": "Hold"})["run"]
        eventually(lambda: host.store.get("run", front["id"])["status"] == "running")
        configure(unlimited_concurrent_experiments=True)
        eventually(lambda: statuses() == ["queued"] + ["running"] * 5)
        assert not host.helper_has_capacity()
        configure(background_daily_limit=0)
        eventually(lambda: statuses() == ["running"] * 6)
        assert host.helper_has_capacity()
        configure(unlimited_concurrent_experiments=False)
        assert not host.helper_has_capacity()
        assert statuses() == ["running"] * 6


def test_idle_projects_start_experiments_without_a_chat_and_respect_daily_cap(tmp_path):
    native = Runtime()
    profile = tmp_path / "profile"
    with client(profile, native) as http:
        http.patch("/api/preferences", json={"initiative": "high", "background_daily_limit": 1,
                   "auto_suggestions": False, "research_releases": False}).raise_for_status()
        maintainers = []
        for name, role in [("inventory", "Maintainer"), ("parsing", "Maintainer"), ("other", "Contributor")]:
            folder = tmp_path / name
            folder.mkdir()
            (folder / "eval.py").write_text(f"assert {len(name)} > 0\n")
            p = post(http, "/projects", {"path": str(folder), "role": role})
            if role == "Maintainer":
                maintainers.append(p["id"])
        state = lambda: http.get("/api/state").json()
        eventually(lambda: len([w for w in state()["watches"] if w["last_status"] == "waiting for idle time"]) == 2)
        assert not state()["runs"] and not native.calls
        http.patch("/api/preferences", json={"availability": "sleeping"}).raise_for_status()

        for identifier in maintainers:
            http.portal.call(mark_project_idle, http.app.state.host.store, identifier)
        def jobs():
            return [r for r in state()["runs"] if r.get("experiment")]

        eventually(lambda: sorted(r["status"] for r in jobs()) == ["completed", "queued"])
        assert len(native.calls) == 1
        assert {r["project_id"] for r in jobs()} == set(maintainers)
        assert all(r["origin"] == "watch" and not r["manual_trigger"] for r in jobs())
        http.patch("/api/preferences", json={"availability": "available", "background_daily_limit": 2}).raise_for_status()
        eventually(lambda: [r["status"] for r in jobs()] == ["completed", "completed"])
        assert all(call["background"] for call in native.calls)
        for row in jobs():
            chat = http.get("/api/chats/" + row["chat_id"]).json()
            assert chat["watch_kind"] == "initiative" and chat["experiment_run_id"] == row["id"]
            assert "eval.py" in native.prompts[0]
            assert not [message for message in chat["messages"] if message["role"] == "user"]
        chats = {r["chat_id"] for r in jobs()}
    with client(profile, native) as http:
        rows = lambda: http.get("/api/state").json()
        eventually(lambda: all(w["last_status"] == "checked this period" for w in rows()["watches"]))
        assert {c["id"] for c in rows()["chats"]} == chats and len(native.calls) == 2


def test_later_day_changes_focus_preserves_decisions_and_ignores_an_adopted_change(tmp_path, monkeypatch):
    class Clock(datetime):
        days = 0

        @classmethod
        def now(cls, tz):
            return datetime.now(tz) + timedelta(days=cls.days)

    monkeypatch.setattr(initiative, "datetime", Clock)
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "eval_replay.py").write_text("assert 1\n")
    source = folder / "inventory.py"
    source.write_text("initial = 1\n")
    (folder / ".env").write_text("FAKE_SENTINEL=keep_local\n")
    store = Store(tmp_path / "profile")
    try:
        store.set_setting("preferences", {"initiative": "high", "availability": "sleeping"})
        p = store.add("project", path=str(folder), name="Ledger", role="Maintainer")
        mark_project_idle(store, p["id"])
        initiative.discover(store, {p["id"]: p}, now())
        watch, = store.items("watch")
        placeholder = watch_chats.open_chat(store, watch["id"])["chat"]
        def check():
            return asyncio.run(Watches(store).check(watch["id"]))

        first = check()["agent_run"]
        assert placeholder["id"] == first["chat_id"] and first["title"] == "Experiment · Ledger"
        store.update("run", first["id"], status="completed", summary="Checked the ledger.", finished_at=now())
        draft = drafts.experiment_draft(store, first, {"path": source.name, "base_sha256": digest(source.read_bytes()),
                                                       "content": "updated = 2\n"})
        drafts.apply_draft(store, draft["id"])
        assert source.read_text() == "updated = 2\n"
        generated_check = drafts.experiment_draft(store, first, {"path": "tests_generated.py", "base_sha256": None,
                                                                "content": "assert 2 > 1\n"})
        drafts.apply_draft(store, generated_check["id"])
        Clock.days += 1
        assert check()["status"] == "waiting for new project work"
        (folder / "bench_replay.py").write_text("assert 2\n")
        second = check()["agent_run"]
        assert second["title"] == "Experiment · Ledger" and first["chat_id"] != second["chat_id"]
        evidence = store.get("run", second["source_run_id"])["evidence"]
        assert any(e.get("status") == "approved" and e.get("approval_id") == draft["id"] for e in evidence)
        assert ".env" not in str(evidence) and "FAKE_SENTINEL" not in str(evidence)
        store.update("run", second["id"], status="completed", summary="Checked throughput.", finished_at=now())
        experiment_results.feedback(store, second["id"], "skip")
        Clock.days += 1
        assert check()["status"] == "waiting for new project work"
        (folder / "test_edge.py").write_text("import unittest\nclass Edge(unittest.TestCase):\n"
                                              "    def test_edge(self): self.assertTrue(3)\n")
        third = check()["agent_run"]
        assert third["title"] == "Experiment · Ledger"
        assert "Owner decision: skip" in str(store.get("run", third["source_run_id"])["evidence"])
        assert watch_chats.open_chat(store, watch["id"])["chat"]["id"] == third["chat_id"]
        assert len({r["chat_id"] for r in [first, second, third]}) == 3
    finally:
        store.close()


def test_project_selects_its_own_verification_for_unrecognized_stacks(tmp_path):
    root = tmp_path / "project"
    (root / "tests" / "fixtures").mkdir(parents=True)
    (root / "tests" / "fixtures" / "test_response.json").write_text("{}")
    (root / "benchmarks").mkdir()
    (root / "benchmarks" / "README.md").write_text("Use the check task declared in the Makefile.")
    (root / "eval.py").write_text("raise AssertionError('filename is not execution consent')")
    (root / "Makefile").write_text("check:\n\tgo test ./...\n")
    (root / "main_test.go").write_text('package app\nimport "testing"\nfunc TestApp(t *testing.T) {}')
    with client(tmp_path / "profile", Runtime()) as http:
        http.patch("/api/preferences", json={"initiative":"high", "provider":"test",
                   "auto_suggestions":False, "research_releases":False}).raise_for_status()
        p = post(http, "/projects", {"path": str(root), "role":"Maintainer"})
        host = http.app.state.host
        http.portal.call(mark_project_idle, host.store, p["id"])
        run = eventually(lambda: next((r for r in http.get("/api/state").json()["runs"] if r.get("experiment")), None))
        sensor = host.store.get("run", run["source_run_id"])
        assert sensor["experiment_focus"] == "project"
        assert "Makefile" in next(e["content"] for e in sensor["evidence"] if e["kind"] == "source")


def test_new_source_can_trigger_a_fresh_project_experiment_after_skip(tmp_path, monkeypatch):
    class Clock(datetime):
        day = 0

        @classmethod
        def now(cls, tz):
            return datetime.now(tz) + timedelta(days=cls.day)

    monkeypatch.setattr(initiative, "datetime", Clock)
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "eval.py").write_text("print(2)")
    store = Store(tmp_path / "profile")
    try:
        store.set_setting("preferences", {"initiative": "high", "availability": "sleeping"})
        project = store.add("project", path=str(folder), name="Ledger", role="Maintainer")
        mark_project_idle(store, project["id"])
        initiative.discover(store, {project["id"]: project}, now())
        watch, = store.items("watch")
        def check():
            return asyncio.run(Watches(store).check(watch["id"]))
        first = check()["agent_run"]
        store.update("run", first["id"], status="completed", summary="Already at target.", finished_at=now())
        experiment_results.feedback(store, first["id"], "skip")
        folder.joinpath("evals", "prices").mkdir(parents=True)
        second_target = "evals/prices/run.py"
        (folder / second_target).write_text("print(42)")
        (folder / "evals/prices/cases.json").write_text("[1, 2]")
        Clock.day += 1
        second = check()["agent_run"]
        sensor = store.get("run", second["source_run_id"])
        assert second["chat_id"] != first["chat_id"]
        assert sensor["experiment_focus"] == "project"
        assert second_target in str(sensor["evidence"])
        assert any(e.get("status") == "skip" for e in sensor["evidence"])
        store.update("run", second["id"], status="completed", summary="Evaluated.", finished_at=now())
        Clock.day += 1
        assert check()["status"] == "waiting for new project work"
    finally:
        store.close()


def test_demotion_during_source_scan_suppresses_job(tmp_path, monkeypatch):
    async def scenario():
        store = Store(tmp_path / "profile")
        started = Event()
        release = Event()

        def slow_sources(*args):
            started.set()
            assert release.wait(3)
            return {"tests.py": "fixture"}

        monkeypatch.setattr(initiative, "source_signals", slow_sources)
        try:
            store.set_setting("preferences", {"initiative": "high", "availability": "sleeping"})
            p = store.add("project", path=str(tmp_path), name="Sample", role="Maintainer")
            mark_project_idle(store, p["id"])
            initiative.discover(store, {p["id"]: p}, now())
            w, = store.items("watch")
            task = asyncio.create_task(Watches(store).check(w["id"]))
            assert await asyncio.to_thread(started.wait, 3)
            store.update("project", p["id"], role="Contributor")
            release.set()
            assert (await task)["status"] == "paused" and not store.items("chat")
        finally:
            release.set()
            store.close()

    asyncio.run(scenario())


def test_available_owner_gets_first_experiment_after_idle_and_queued_job_rechecks(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "run.py").write_text("result = 1\n")
    store = Store(tmp_path / "profile")
    try:
        prefs = {"initiative": "high", "availability": "available", "provider": "codex"}
        store.set_setting("preferences", prefs)
        idle_since = (datetime.now(timezone.utc) - timedelta(minutes=31)).isoformat()
        p = store.add("project", name="Cold start", path=str(folder), role="Maintainer", created_at=idle_since)
        initiative.discover(store, {p["id"]: p}, now())
        watch, = store.items("watch")
        job = asyncio.run(Watches(store).check(watch["id"]))["agent_run"]
        instant = datetime.now(timezone.utc)
        assert initiative.reset_dispatch(store, job, prefs, instant) == "ready"
        active = store.add("run", project_id=p["id"], origin="user", status="running")
        assert initiative.reset_dispatch(store, job, prefs, instant) == "wait"
        store.update("run", active["id"], status="completed", finished_at=now())
        assert initiative.reset_dispatch(store, job, prefs, instant) == "wait"
        sleeping = {**prefs, "availability": "sleeping"}
        assert initiative.reset_dispatch(store, job, sleeping, instant) == "wait"
        mark_project_idle(store, p["id"])
        assert initiative.reset_dispatch(store, job, sleeping, instant) == "ready"
        store.set_setting("allowances", {"codex": {"observed_at": instant.timestamp(), "windows": [
            {"name": "weekly", "remaining_percent": 0}]}})
        assert initiative.reset_dispatch(store, job, sleeping, instant) == "wait"
        store.update("project", p["id"], role="Contributor")
        assert initiative.reset_dispatch(store, job, sleeping, instant) == "cancel"
    finally:
        store.close()
