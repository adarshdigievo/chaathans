import asyncio
import errno
from datetime import datetime, timedelta, timezone

import pytest

from chaathans import initiative, schedules
from chaathans.host import Host
from chaathans.models import WatchCreate
from chaathans.store import Problem, Store, now
from chaathans.watches import Watches

from test_core_api import mark_project_idle


def test_watch_recovers_after_store_fills_without_retrying_on_every_wake(tmp_path):
    async def run():
        project = tmp_path / "sdk"
        project.mkdir()
        (project / "contract.json").write_text("{}")
        store = Store(tmp_path / "profile")
        host = Host(store, None)
        first, recovered = asyncio.Event(), asyncio.Event()
        attempts = 0
        checks = host.watches.check

        async def check(identifier):
            nonlocal attempts
            attempts += 1
            if not first.is_set():
                first.set()
                raise OSError(errno.ENOSPC, "Storage full")
            result = await checks(identifier)
            recovered.set()
            return result

        try:
            owner = store.add("project", path=str(project), name="SDK", role="Contributor")
            watch = await host.watches.create(WatchCreate(path="contract.json", project_id=owner["id"]))
            store.update("watch", watch["id"], next_check_at=now())
            host.watches.check = check
            host.start()
            await asyncio.wait_for(first.wait(), 3)
            for _ in range(3):
                host.wake.set()
                await asyncio.sleep(0.02)
            assert attempts == 1
            await asyncio.wait_for(recovered.wait(), 4)
            assert attempts == 2 and not store.items("run")
        finally:
            await host.stop()
            store.close()

    asyncio.run(run())


def test_shutdown_while_scheduler_wakes(tmp_path):
    async def run():
        waiting = asyncio.Event()

        class ObservedWake(asyncio.Event):
            async def wait(self):
                waiting.set()
                return await super().wait()

        store = Store(tmp_path)
        host = Host(store, type("TestAgents", (), {"providers":lambda self: [{"id":"claude","available":True},{"id":"codex","available":True}]})())
        host.wake = ObservedWake()
        try:
            host.start()
            async with asyncio.timeout(2):
                await waiting.wait()
                host.wake.set()
                await host.stop()
            assert host.dispatch.done()
        finally:
            store.close()

    asyncio.run(run())


def test_foreground_google_build_pauses_explicit_initiative_and_leaves_history_usable(tmp_path, monkeypatch):
    from chaathans import antigravity, orchestration
    from unittest.mock import Mock

    store = Store(tmp_path / "profile")
    source = tmp_path / "repo"
    source.mkdir()
    (source / "eval.py").write_text("print('Correct: 1/1')\n")
    monkeypatch.setattr(antigravity, "flags", lambda _: {"--sandbox"})
    try:
        prefs = {"initiative":"high", "model":"foreground-model", "effort":"high"}
        store.set_setting("preferences", prefs)
        project = store.add("project", role="Maintainer", name="A", path=str(source), provider="antigravity")
        alternate = {"id":"codex", "available":True, "subscription_available":False}
        runtime = Mock(spec=["providers"])
        agent = {"id":"antigravity", "name":"Antigravity", "available":True, "background":False}
        runtime.providers.return_value = [agent, alternate]
        watches = Host(store, runtime).watches
        initiative.discover(store, {project["id"]:project}, now())
        watch, = store.items("watch")
        result = asyncio.run(initiative.check(watches, watch, project, manual=True))
        assert "antigravity is unavailable" in result["status"] and not store.items("run")
        project = store.update("project", project["id"], provider=None)
        store.add("run", project_id=project["id"], origin="user", title="Earlier chat", status="completed", provider="antigravity")
        assert "antigravity is unavailable" in asyncio.run(initiative.check(watches, watch, project, manual=True))["status"]
        agent["background"] = True
        result = asyncio.run(initiative.check(watches, watch, project, manual=True))
        assert result["status"] == "queued"
        assigned, = [r for r in store.items("run") if r.get("source_run_id")]
        assert assigned["provider"] == "antigravity"
        retry = orchestration.retry_experiment(store, assigned, prefs)
        assert retry["provider"] == "antigravity"
        project = store.update("project", project["id"], provider="claude", model="opus")
        changed = orchestration.retry_experiment(store, retry, prefs)
        assert changed["provider"] == "claude" and changed["model"] == "opus"
        assert not changed.get("background_provider_reason")
    finally:
        store.close()


def test_cron_iana_timezone_and_invalid_schedules():
    after = datetime(2026, 3, 7, 16, tzinfo=timezone.utc)
    assert schedules.next_occurrence("0 9 * * *", "America/New_York", after).startswith(
        "2026-03-08T13:00"
    )
    for expression, zone in (
        ("0 0 * *", "UTC"),
        ("65 * * * *", "UTC"),
        ("0 0 * * *", "Not/AZone"),
    ):
        with pytest.raises(Problem):
            schedules.next_occurrence(expression, zone, after)


def test_overdue_cron_creates_one_assignment_on_wake(tmp_path):
    db = Store(tmp_path)
    try:
        project = db.add(
            "project",
            initiative="medium",
            provider="claude",
            name="Test",
            path=str(tmp_path),
        )
        watches = Watches(db)
        request = WatchCreate(
            kind="schedule",
            project_id=project["id"],
            cron="*/5 * * * *",
            timezone="Asia/Kolkata",
            prompt="Read the fixtures",
        )
        watch = asyncio.run(watches.create(request))
        slot = "2000-01-01T00:00:00.000+00:00"
        db.update("watch", watch["id"], next_check_at=slot)
        asyncio.run(watches.check(watch["id"]))
        asyncio.run(watches.check(watch["id"]))
        sensor, agent = db.items("run")
        assert sensor["revision"] == slot
        assert (agent["source_run_id"], agent["assignment"], agent["provider"]) == (
            sensor["id"],
            request.prompt,
            "claude",
        )
        assert db.get("watch", watch["id"])["next_check_at"] > now()
    finally:
        db.close()


def test_high_initiative_waits_for_idle_and_fresh_balance(tmp_path):
    db = Store(tmp_path)
    try:
        db.set_setting("preferences", {"initiative": "high"})
        p = db.add("project", name="Test", path=str(tmp_path), role="Maintainer")
        watches = Watches(db)
        initiative.discover(db, {p["id"]: p}, now())
        cold_watch, = db.items("watch")
        assert asyncio.run(initiative.check(watches, cold_watch, p))["status"] == "waiting for idle time"
        assert not db.items("run")
        db.add(
            "run",
            origin="user",
            project_id=p["id"],
            title="Compare checks",
            status="completed",
            summary="Measured two cases",
            finished_at=now(),
        )
        initiative.discover(db, {p["id"]: p}, now())
        w = db.items("watch")[0]
        assert (
            asyncio.run(initiative.check(watches, w, p))["status"]
            == "waiting for idle time"
        )
        db.set_setting(
            "preferences",
            {
                "availability": "sleeping", "initiative": "high",
                "use_expiring_allowance": True,
                "provider": None,
            },
        )
        instant = datetime.now(timezone.utc)
        report = {
            "observed_at": instant.timestamp(),
            "windows": [
                {
                    "name": "weekly",
                    "remaining_percent": 22,
                    "resets_at": int((instant + timedelta(minutes=25)).timestamp()),
                }
            ],
        }
        db.set_setting("allowances", {"codex": report})
        db.set_setting("allowance_bindings", {"codex": "test-subscription"})
        mark_project_idle(db, p["id"])
        result = asyncio.run(initiative.check(watches, w, p))
        assert result["agent_run"]["assignment"] == initiative.INSTRUCTION
        assert any(e["kind"] == "allowance" for e in db.items("run")[-2]["evidence"])
        db.update("run", result["agent_run"]["id"], status="completed")
        assert (
            asyncio.run(initiative.check(watches, w, p))["status"]
            == "checked this period"
        )
        assert not initiative.expiring_windows(
            db, "codex", instant + timedelta(hours=1)
        )
        report["last_event"] = {
            "observed_at": instant.timestamp() + 1,
            "windows": [{"status": "exhausted"}],
        }
        db.set_setting("allowances", {"codex": report})
        assert not initiative.expiring_windows(db, "codex", instant)
    finally:
        db.close()


def test_role_inherits_workspace_initiative_for_legacy_projects_and_live_changes(tmp_path):
    from test_core_api import Runtime, client, post

    folder = tmp_path / "project"
    folder.mkdir()
    data = tmp_path / "host"
    with client(data, Runtime()) as http:
        host = http.app.state.host
        p = post(http, "/projects", {"path":str(folder), "role":"Maintainer"})
        endpoint = "/api/projects/" + p["id"]
        # Simulate a persisted project from before initiative was a workspace preference.
        host.store.db.execute("UPDATE objects SET data=json_set(data,'$.initiative','no') WHERE kind='project' AND id=?", (p["id"],))
        http.patch("/api/preferences", json={"initiative":"high"}).raise_for_status()
        assert http.get(endpoint).json()["initiative"] == "high"
        assert http.patch(endpoint, json={"initiative":"high"}).status_code == 422
        assert http.patch(endpoint, json={"role":"Contributor"}).json()["initiative"] == "low"
        assert host.store.items("project")[0]["initiative"] == "low"
        assert host.store.get("project", p["id"])["initiative"] == "low"
        http.patch("/api/preferences", json={"initiative":"no"}).raise_for_status()
        assert http.get(endpoint).json()["initiative"] == "no"
    with client(data, Runtime()) as http:
        http.patch("/api/preferences", json={"initiative":"medium"}).raise_for_status()
        assert http.get(endpoint).json()["initiative"] == "low"
        assert http.patch(endpoint,json={"role":"Maintainer"}).json()["initiative"] == "medium"


def test_morning_digest_requires_opt_in_before_returning_and_clears_on_disable(tmp_path):
    from test_core_api import Runtime, client

    with client(tmp_path, Runtime()) as http:
        host = http.app.state.host
        assert host.preferences()["morning_digest_enabled"] is False
        for enabled in (False, True):
            if enabled:
                http.patch("/api/preferences", json={"morning_digest_enabled":True}).raise_for_status()
            for value in ("sleeping","available"):
                http.patch("/api/preferences", json={"availability":value}).raise_for_status()
            assert bool(http.get("/api/digest").json()) == enabled
        http.patch("/api/preferences", json={"morning_digest_enabled":False}).raise_for_status()
        assert http.get("/api/state").json()["digest"] is None
        assert host.store.setting("morning_pending", None) == {}


def test_opted_in_quota_refresh_uses_the_selected_agent_and_recent_project_work(tmp_path):
    class Observations:
        def providers(self):
            return [{"id":"claude", "available":True}, {"id":"copilot", "available":True}]
        def __init__(self):
            self.reads = []

        async def provider_allowance(self, provider):
            self.reads.append(provider)

    async def run():
        store = Store(tmp_path)
        native = Observations()
        host = Host(store, native)
        try:
            prefs = {"initiative": "high", "use_expiring_allowance": False}
            store.set_setting("preferences", prefs)
            maintainer = store.add("project", role="Maintainer", path=str(tmp_path), name="Maintenance")
            store.add("run", project_id=maintainer["id"], origin="user", status="completed", provider="copilot")
            contributor = store.add("project", role="Contributor", name="Contributions", provider="claude")
            projects = {p["id"]: p for p in (maintainer, contributor)}
            host.refresh_allowances(projects)
            assert not host.allowance_tasks
            store.set_setting("preferences", {**prefs, "use_expiring_allowance": True})
            host.refresh_allowances(projects)
            await asyncio.gather(*host.allowance_tasks.values())
            assert native.reads == ["copilot"]
            store.set_setting("preferences", {**prefs, "use_expiring_allowance": True, "provider": "codex"})
            host.refresh_allowances(projects)
            await asyncio.gather(*host.allowance_tasks.values())
            assert native.reads == ["copilot", "codex"]
            selected = store.update("project", maintainer["id"], provider="copilot")
            initiative.discover(store, {selected["id"]: selected}, now())
            watch, = store.items("watch", project_id=selected["id"])
            receipt = await initiative.check(host.watches, watch, selected, manual=True)
            assert receipt["status"] == "queued" and receipt["agent_run"]["provider"] == "copilot"
        finally:
            store.close()

    asyncio.run(run())


@pytest.mark.parametrize(("condition", "expected"), [
    ("available", "completed"), ("opted out", "cancelled"), ("elapsed", "cancelled"),
    ("stale", "queued"), ("unknown", "queued"), ("exhausted", "queued"), ("daily cap", "queued"),
    ("changed account", "cancelled"), ("unknown account", "queued"), ("legacy unbound job", "cancelled"),
])
def test_deferred_allowance_work_rechecks_the_window_at_dispatch(tmp_path, condition, expected):
    async def run():
        store = Store(tmp_path)
        host = Host(store, type("TestAgents", (), {"providers":lambda self: [{"id":"claude","available":True},{"id":"codex","available":True}]})())
        prefs = {"initiative": "high", "availability": "sleeping", "use_expiring_allowance": True,
                 "background_daily_limit": 1, "auto_suggestions": False}
        try:
            store.set_setting("preferences", prefs)
            project = store.add("project", name="Fixture", role="Maintainer", path=str(tmp_path))
            store.add("run", project_id=project["id"], origin="user", status="completed", finished_at=now(),
                      provider="claude", title="Local regression", summary="Use the local fixture.")
            stamp = datetime.now(timezone.utc).timestamp()
            window = {"name":"weekly", "remaining_percent":20, "resets_at":int(stamp) + 900}
            report = {"observed_at":stamp, "windows":[window]}
            store.set_setting("allowances", {"claude":report})
            store.set_setting("allowance_bindings", {"claude":"fixture-owner-a"})
            mark_project_idle(store, project["id"])
            initiative.discover(store, {project["id"]: project}, now())
            watch, = store.items("watch")
            queued = await initiative.check(host.watches, watch, project)
            job = queued["agent_run"]
            assert job["provider"] == "claude"
            if condition == "opted out":
                store.set_setting("preferences", {**prefs, "use_expiring_allowance":False})
            elif condition == "elapsed":
                store.update("run", job["source_run_id"], revision="reset:" + str(int(stamp) - 60))
            elif condition == "daily cap":
                store.set_setting("suggestion-planner-usage", {"day":now()[:10], "count":1})
            elif condition == "stale":
                store.set_setting("allowances", {"claude": {**report, "observed_at": stamp - 190}})
            elif condition == "unknown":
                store.set_setting("allowances", {})
            elif condition == "changed account":
                host.record_allowance({**report, "provider":"claude", "observed_at":stamp + .1}, "fixture-owner-b")
            elif condition == "unknown account":
                store.set_setting("allowance_bindings", {})
            elif condition == "legacy unbound job":
                store.update("run", job["id"], allowance_account_fingerprint=None)
            elif condition == "exhausted":
                store.set_setting("allowances", {"claude":{**report, "windows":[{**window, "remaining_percent":0}]}})
            dispatched = []
            def launch(item):
                dispatched.append(item["id"])
                store.update("run", item["id"], status="completed")
            host.launch = launch
            host.start()
            await asyncio.sleep(0)
            assert store.get("run", job["id"])["status"] == expected
            assert dispatched == ([job["id"]] if expected == "completed" else [])
            if condition in {"unknown", "stale", "exhausted", "unknown account"}:
                store.set_setting("allowances", {"claude":report})
                store.set_setting("allowance_bindings", {"claude":"fixture-owner-a"})
                host.wake.set()
                for _ in range(30):
                    if dispatched:
                        break
                    await asyncio.sleep(.001)
                assert dispatched == [job["id"]]
        finally:
            await host.stop()
            store.close()

    asyncio.run(run())


def test_allowance_work_needs_a_bound_observation_and_the_same_live_signin(tmp_path):
    from test_core_api import Runtime

    class SwitchedAccount(Runtime):
        def providers(self):
            return [{"id":"claude", "available":True}]

        def allowance_identity(self, provider):
            return "another-fixture-account"

    async def check():
        store = Store(tmp_path)
        runtime = SwitchedAccount()
        host = Host(store, runtime)
        try:
            store.set_setting("preferences", {"provider":"claude", "initiative":"high", "availability":"sleeping",
                                              "use_expiring_allowance":True, "auto_suggestions":False})
            project = store.add("project", name="Fixture", role="Maintainer", path=str(tmp_path))
            store.add("run", project_id=project["id"], origin="user", status="completed", finished_at=now(),
                      provider="claude", title="Check the fixture", summary="One local result.")
            instant = datetime.now(timezone.utc)
            report = {"provider":"claude", "observed_at":instant.timestamp(),
                      "windows":[{"name":"weekly", "remaining_percent":16, "resets_at":int(instant.timestamp()) + 300}]}
            host.record_allowance(report)
            mark_project_idle(store, project["id"])
            initiative.discover(store, {project["id"]:project}, now())
            watch, = store.items("watch")
            store.set_setting("last-initiative:" + watch["id"] + ":day:" + instant.date().isoformat(), True)
            assert (await initiative.check(host.watches, watch, project))["status"] == "checked this period"
            host.record_allowance(report, "original-fixture-account")
            job = (await initiative.check(host.watches, watch, project))["agent_run"]
            host.launch(job)
            await host.active[job["id"]]
            finished = store.get("run", job["id"])
            assert finished["status"] == "cancelled" and finished["started_at"] is None
            assert not runtime.calls
        finally:
            await host.stop()
            store.close()

    asyncio.run(check())
