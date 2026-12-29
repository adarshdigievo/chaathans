import asyncio
import json

import pytest
from datetime import UTC, datetime, timedelta

from chaathans import suggestion_planner as planner
from chaathans.host import Host
from chaathans.store import Store


class Native:
    def __init__(self):
        self.calls = []
        self.available = True
        self.respond = lambda activity: [
            {
                "kind": "watch",
                "title": "Watch the changed fixture",
                "reason": "Two recorded runs failed on the same mismatch.",
                "prompt": "Draft a check for the changed fixture.",
                "sources": [s["id"] for s in activity if s["kind"] == "run"][:2],
            }
        ]
        self.pause = None

    def providers(self):
        return [
            {
                "id": "claude",
                "available": True,
                "subscription_available": self.available,
            }
        ]

    async def run_agent(self, **kwargs):
        assert kwargs["planning"] and kwargs["review"] and kwargs["background"]
        assert kwargs["credential_source"] == "subscription" and not list(
            kwargs["cwd"].iterdir()
        )
        assert not kwargs.get("extensions") and not kwargs.get("session_key")
        activity = json.loads(kwargs["prompt"].split("\n", 1)[1])["activity"]
        self.calls.append(activity)
        if self.pause:
            await self.pause.wait()
        return {"text": json.dumps(self.respond(activity))}


def turn(store, project, instant, text, *, origin="user", chat=None, **extra):
    pid = project["id"] if project else None
    chat = chat or store.add("chat", project_id=pid, archived=False, title=text)
    msg = store.add("message", chat_id=chat["id"], role="user", content=text)
    run = store.add(
        "run",
        project_id=pid,
        chat_id=chat["id"],
        origin=origin,
        status="completed",
        finished_at=planner.stamp(instant),
        summary="The migration remains unverified.",
        message_id=msg["id"],
        provider="claude",
        title=text,
        **extra,
    )
    return chat, run


def test_idle_dispatch_runs_once_and_honors_scopes(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        host = Host(store, native)
        time = datetime.now(UTC)
        past = time - timedelta(minutes=45)
        projects = [
            store.add(
                "project", name="Fixture", role="Maintainer", path=str(tmp_path)
            )
            for _ in range(4)
        ]
        p, chosen, outsider, unselected = projects
        store.update("project", p["id"], role="Contributor")
        store.update("project", chosen["id"], role="Contributor")
        mapping = {p["id"]: p for p in store.items("project")}
        store.set_setting(
            "preferences",
            {"suggestion_project_ids": [p["id"], chosen["id"]]},
        )
        shared, _ = turn(
            store,
            outsider,
            past - timedelta(minutes=4),
            "FOREIGN UNREAD latest message",
        )
        pool, _ = turn(
            store, chosen, past - timedelta(minutes=4), "OWNER SELECTED project example"
        )
        turn(store, unselected, past - timedelta(minutes=6), "UNSELECTED PROJECT")
        turn(store, None, past - timedelta(minutes=1), "PRIVATE STANDALONE")
        chat, r1 = turn(
            store,
            p,
            past,
            "A provider changed the schema I need to verify",
            context_chat_ids=[shared["id"]],
            context=[
                {
                    "chat_id": shared["id"],
                    "messages": [{"role": "user", "content": "SHARED EARLIER only"}],
                }
            ],
        )
        _, r2 = turn(
            store, p, past - timedelta(minutes=2), "The schema changed in another chat"
        )
        turn(store, p, past, "AUTOMATED ONLY", origin="watch")
        turn(store, p, past, "GENERATED REPLAY", suggestion_id="seed")
        turn(store, p, past, "PRIVATE api_key=hiddenlongsecretvalue")
        store.update(
            "chat", turn(store, p, past, "ARCHIVED ONLY")[0]["id"], archived=True
        )
        native.respond = lambda rows: [
            {
                "kind": "extension",
                "title": "Inspect repeated schema changes",
                "reason": "Two requests compare releases",
                "prompt": "Draft a reusable schema view.",
                "sources": [r1["id"], r2["id"], shared["id"], pool["id"]],
            },
            {
                "kind": "task",
                "title": "Forged",
                "reason": "x",
                "prompt": "x",
                "sources": ["forged"],
            },
        ]
        # Starting from the normal Host.loop picks up the already idle human work.
        host.start()
        for _ in range(100):
            if store.items("suggestion"):
                break
            await asyncio.sleep(0.01)
        await host.stop()
        assert len(native.calls) == 1
        wire = json.dumps(native.calls[0])
        assert (
            "SHARED EARLIER" in wire
            and "OWNER SELECTED" in wire
            and "another chat" in wire
        )
        assert not any(
            t in wire
            for t in (
                "FOREIGN UNREAD",
                "UNSELECTED PROJECT",
                "PRIVATE",
                "ARCHIVED ONLY",
                "GENERATED REPLAY",
                "AUTOMATED ONLY",
            )
        )
        (row,) = store.items("suggestion")
        assert (
            row["kind"] == "extension"
            and row["status"] == "pending"
            and row["chat_id"] == chat["id"]
        )
        assert {ref["id"] for ref in row["sources"]} >= {
            r1["id"],
            r2["id"],
            shared["id"],
            pool["id"],
        }
        # After the cadence and UTC budget reset, other scopes can plan.
        # The restarted planner must still recognize this project's completed work.
        restarted = planner.Planner(Host(store, native))
        later = time + timedelta(days=2)
        for _ in range(len(projects) + 1):
            await restarted.scan(mapping, later)
        assert sum(any(source["id"] == r1["id"] for source in call) for call in native.calls) == 1
        assert any(source.get("request") == "PRIVATE STANDALONE" for call in native.calls[1:] for source in call)
        store.close()

    asyncio.run(exercise())


def test_declines_idle_off_empty_unavailable_and_repeated_scans(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        host = Host(store, native)
        p = host.suggestion_planner
        time = datetime.now(UTC)
        await p.scan({}, time)
        assert not native.calls
        turn(store, None, time, "Investigate last failed verification")
        await p.scan({}, time)
        assert not native.calls
        later = time + timedelta(hours=1)
        store.set_setting("preferences", {"initiative": "no"})
        await p.scan({}, later)
        store.set_setting("preferences", {"auto_suggestions": False})
        await p.scan({}, later)
        assert not native.calls
        store.set_setting("preferences", {})
        native.available = False
        await p.scan({}, later)
        assert (
            not native.calls
            and store.setting(planner.key(None), {})["status"] == "provider_unavailable"
        )
        native.available = True
        native.respond = lambda rows: []
        await p.scan({}, later + timedelta(minutes=45))
        assert len(native.calls) == 1 and not store.items("suggestion")
        await planner.Planner(Host(store, native)).scan({}, later + timedelta(days=2))
        assert len(native.calls) == 1
        store.close()

    asyncio.run(exercise())


def test_rechecks_owner_pool_before_recording_after_native_wait(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.pause = asyncio.Event()
        p = store.add("project", name="One", role="Maintainer", path=str(tmp_path))
        q = store.add("project", name="Two", role="Maintainer", path=str(tmp_path))
        projects = {r["id"]: r for r in (p, q)}
        store.set_setting("preferences", {"suggestion_project_ids": list(projects)})
        now = datetime.now(UTC)
        turn(store, p, now - timedelta(hours=1), "Primary owner's task")
        turn(store, q, now - timedelta(hours=2), "Selected related task")
        work = asyncio.create_task(
            Host(store, native).suggestion_planner.scan(projects, now)
        )
        for _ in range(80):
            if native.calls:
                break
            await asyncio.sleep(0.005)
        assert "Selected related task" in json.dumps(native.calls[0])
        store.set_setting("preferences", {"suggestion_project_ids": []})
        native.pause.set()
        await work
        assert not store.items("suggestion")
        assert store.setting(planner.key(p["id"]), {})["status"] == "superseded"
        store.close()

    asyncio.run(exercise())


def test_native_diagnostics_are_bounded_and_do_not_mask_unrelated_prose():
    import pytest

    sources = [{"id": "r1", "kind": "run", "chat_id": "c"}]
    answer = json.dumps(
        [
            {
                "kind": "research",
                "title": "Compare formats",
                "reason": "Local schema changed",
                "prompt": "Compare released schemas",
                "sources": ["r1"],
            }
        ]
    )
    warning = "Warning: Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed; enable `features.code_mode_host` and install `codex-code-mode-host`."
    assert (
        next(planner.parse(warning + "\n\n" + answer, sources))["title"]
        == "Compare formats"
    )
    with pytest.raises(ValueError):
        list(planner.parse("Unrecognized tool failure\n" + answer, sources))
    with pytest.raises(ValueError):
        list(planner.parse(warning + " another error\n" + answer, sources))


def test_writer_options_do_not_cross_provider_or_model():
    prefs = {"provider": "claude", "model": "claude-fixture", "effort": "high"}
    assert planner.writer_options("claude", prefs, {}, "codex") == (
        "claude-fixture",
        "high",
    )
    assert planner.writer_options("codex", prefs, {"provider": "codex"}, "codex") == (
        None,
        None,
    )
    assert planner.writer_options(
        "codex", prefs, {"provider": "codex", "model": "one", "effort": "low"}, "codex"
    ) == ("one", "low")
    assert planner.writer_options("claude", prefs, {"model": "other"}, "codex") == (
        "other",
        None,
    )
    assert planner.writer_options(
        "codex", {"model": "only-default", "effort": "medium"}, {}, "claude"
    ) == (None, None)


def test_capabilities_share_names_and_kinds_only_for_current_or_global_scope(tmp_path):
    store = Store(tmp_path)
    try:
        store.add(
            "watch",
            project_id="p",
            kind="schedule",
            name="Migration test",
            enabled=False,
            prompt="UNSHARED_COMMAND",
            path="/private/file",
        )
        store.add(
            "extension",
            project_id=None,
            kind="skill",
            name="Release notes",
            enabled=True,
            config={"instructions": "UNSHARED_INSTRUCTIONS"},
        )
        store.add(
            "extension", project_id="q", kind="view", name="Private view", enabled=True
        )
        store.add(
            "extension", project_id="p", kind="view", name="Hidden", enabled=False
        )
        store.add(
            "extension",
            project_id="p",
            kind="view",
            name="/home/private/file",
            enabled=True,
        )
        assert planner.capabilities(store, "p") == [
            {"type": "watch", "name": "Migration test", "kind": "schedule"},
            {"type": "extension", "name": "Release notes", "kind": "skill"},
        ]
        assert planner.capabilities(store, None) == [
            {"type": "extension", "name": "Release notes", "kind": "skill"}
        ]
    finally:
        store.close()


def test_planner_sees_scoped_preferences_before_choosing_topics_and_rechecks_edits(tmp_path):
    from chaathans import memory

    class RecordingNative(Native):
        async def run_agent(self, **kwargs):
            self.guidance = json.loads(kwargs["prompt"].split("\n", 1)[1])["owner_guidance"]
            return await super().run_agent(**kwargs)

    async def exercise():
        store = Store(tmp_path)
        try:
            native = RecordingNative()
            native.pause = asyncio.Event()
            host = Host(store, native)
            instant = datetime.now(UTC)
            project = store.add("project", name="SDK", role="Maintainer", path=str(tmp_path))
            pid = project["id"]
            projects = {pid:project}
            store.set_setting("preferences", {"initiative":"high","research_releases":False})
            chat, _ = turn(store, project, instant - timedelta(hours=1), "Investigate duplicate labels.")
            rule = memory.create_memory(store, {
                "content":"Avoid proposing a Rust integration.", "workflows":["proactive"],
                "condition":"When choosing a new integration.",
            })
            writing = memory.create_memory(store, {
                "content":"Use the editorial checklist.", "keywords":["blog post"], "project_id":pid,
            })
            private_project = store.add("project", name="Other")
            memory.create_memory(store, {"content":"Private project.", "project_id":private_project["id"]})
            memory.create_memory(store, {"content":"Private chat.", "chat_id":chat["id"]})
            memory.create_memory(store, {"content":"Manual requests only.", "workflows":["interactive"]})
            task = asyncio.create_task(host.suggestion_planner.scan(projects, instant))
            for _ in range(100):
                if native.calls:
                    break
                await asyncio.sleep(.005)
            assert {r["content"] for r in native.guidance} == {rule["content"],writing["content"]}
            rules = {r["content"]:r for r in native.guidance}
            assert rules[rule["content"]]["workflows"] == ["proactive"]
            assert rules[writing["content"]]["keywords"] == ["blog post"]
            assert "rust" not in str(native.calls).lower()
            changed = "Choose Python for the integration."
            memory.revise_memory(store, rule["id"], {"content":changed})
            native.pause.set()
            await task
            assert store.setting(planner.key(pid), {})["status"] == "superseded"
            assert not store.items("suggestion")
            await host.suggestion_planner.scan(projects, instant + timedelta(minutes=11))
            assert {r["content"] for r in native.guidance} == {changed,writing["content"]}
            assert len(store.items("suggestion")) == 1
        finally:
            store.close()

    asyncio.run(exercise())


def test_planner_accounts_for_project_experiments_and_new_decisions(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        host = Host(store, native)
        instant = datetime.now(UTC)
        p = store.add("project", name="Parcel", role="Maintainer", path=str(tmp_path))
        pid = p["id"]
        projects = {pid: p}
        store.set_setting("preferences", {"initiative": "high", "research_releases": False})
        past = instant - timedelta(hours=1)
        chat, request = turn(store, p, past, "Check duplicate parcel labels")
        legacy = {"kind": "history", "title": chat["title"], "content": request["summary"]}
        result_chat = store.add("chat", project_id=pid, archived=False, origin="watch")
        watch = store.add("watch", project_id=pid, kind="initiative", enabled=True)
        refs = {"project_id": pid, "chat_id": result_chat["id"], "watch_id": watch["id"]}
        sensor = store.add("run", **refs, origin="watch", status="completed", evidence=[legacy])
        result = store.add("run", **refs, source_run_id=sensor["id"], origin="watch",
                           status="completed", summary="Tested the 32-label fixture in an isolated copy.")
        approval = store.add("approval", project_id=pid, chat_id=result_chat["id"], run_id=result["id"],
                             status="pending", title="Private file name", content="PRIVATE DIFF")
        since = planner.stamp(past - timedelta(days=1))

        def evidence():
            return planner.batch(store, projects, pid, since)[0]

        try:
            receipt, = evidence()["related_experiments"]
            assert receipt == {"status":"completed", "result":result["summary"], "approvals":{"pending":1}}
            assert "Private file name" not in str(receipt) and "PRIVATE DIFF" not in str(receipt)
            # Native planning can overlap a human decision taken in the approval inbox.
            native.pause = asyncio.Event()
            task = asyncio.create_task(host.suggestion_planner.scan(projects, instant))
            for _ in range(100):
                if native.calls:
                    break
                await asyncio.sleep(.005)
            assert native.calls and native.calls[0][0]["related_experiments"] == [receipt]
            store.update("approval", approval["id"], status="rejected")
            native.pause.set()
            await task
            state = store.setting(planner.key(pid), {})
            assert state["status"] == "superseded" and not store.items("suggestion")
            assert state["next_at"] == planner.stamp(instant + timedelta(minutes=10))
            native.respond = lambda activity: [{
                "kind":"research", "title":"Check a second dataset", "reason":"The first fixture was already tested.",
                "prompt":"Measure duplicates in a separately collected batch.", "sources":[request["id"]]
            }]
            await host.suggestion_planner.scan(projects, instant + timedelta(minutes=11))
            assert native.calls[-1][0]["related_experiments"][0]["approvals"] == {"rejected":1}
            assert [s["title"] for s in store.items("suggestion")] == ["Check a second dataset"]
            # Modern receipts carry explicit run IDs. Other private activity can only contribute state.
            store.update("run", sensor["id"], evidence=[{"kind":"history","run_id":request["id"]},
                                                       {"kind":"history","run_id":"inaccessible"}])
            assert evidence()["related_experiments"] == [{"status":"completed","approvals":{"rejected":1}}]
            store.update("chat", result_chat["id"], archived=True)
            assert "related_experiments" not in evidence()
            store.update("chat", result_chat["id"], archived=False, project_id="elsewhere")
            assert "related_experiments" not in evidence()
        finally:
            store.close()

    asyncio.run(exercise())


def test_foreground_work_interrupts_planning_and_never_records_partial_answer(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.pause = asyncio.Event()
        host = Host(store, native)
        clock = datetime.now(UTC)
        turn(store, None, clock - timedelta(hours=1), "Verify a repeated release check")
        scheduler = host.suggestion_planner
        scheduler.tick({}, False, clock)
        for _ in range(80):
            if native.calls:
                break
            await asyncio.sleep(0.005)
        assert len(native.calls) == 1
        scheduler.tick({}, True, clock)
        await asyncio.gather(scheduler.task, return_exceptions=True)
        assert scheduler.task.cancelled()
        assert store.setting(planner.key(None), {})["status"] == "interrupted"
        assert not store.items("suggestion")
        store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("hold", ["attached-question", "detached-question", "goal-approval", "one-off", "network-retry"])
def test_waiting_project_allows_other_projects_to_plan(tmp_path, hold):
    from chaathans.acp_transport import AgentStartupOffline
    from test_core_api import Runtime, client, eventually, post

    native = Native()
    native.pause = asyncio.Event()
    plans = []

    class MixedRuntime(Runtime):
        def providers(self):
            if hold == "network-retry":
                return [*native.providers(), {"id": "copilot", "available": True}]
            return native.providers()

        async def run_agent(self, **call):
            if call.get("scheduled_report"):
                raise AgentStartupOffline("Offline")
            if call.get("planning"):
                plans.append(call["prompt"])
                return await native.run_agent(**call)
            return await super().run_agent(**call)

    with client(tmp_path / "profile", MixedRuntime()) as http:
        host = http.app.state.host
        def make_project(name):
            folder = tmp_path / name
            folder.mkdir()
            return post(http, "/projects", {"path": str(folder), "role": "Maintainer"})

        waiting = None if hold == "one-off" else make_project("waiting")
        ready = None if hold == "one-off" else make_project("ready")
        chat = post(http, "/chats", {"project_id": waiting["id"],
                                     "provider": "copilot" if hold == "network-retry" else "claude"} if waiting else {})
        messages = f"/chats/{chat['id']}/messages"
        if hold == "network-retry":
            watch = post(http, "/watches", {"kind": "schedule", "chat_id": chat["id"],
                                            "cron": "0 9 * * *", "prompt": "Summarize changes."})
            host.store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")
            pending = eventually(lambda: next((r["id"] for r in host.store.items("run", chat_id=chat["id"])
                                               if r.get("network_retry_at")), None))
        elif hold == "goal-approval":
            # A pending change arrives after the goal has already queued its checkpoint.
            def queue_blocked_goal():
                refs = {"chat_id": chat["id"], "project_id": waiting["id"]}
                goal = host.store.add("goal", **refs, status="active")
                run = host.store.add("run", **refs, goal_id=goal["id"], status="queued")
                host.store.update("goal", goal["id"], last_run_id=run["id"])
                host.store.add("approval", **refs, status="pending", run_id=run["id"])
                return run["id"]

            pending = http.portal.call(queue_blocked_goal)
        else:
            question = post(http, messages, {"content": "ask me"})["run"]["id"]
            eventually(lambda: http.get("/api/runs/" + question).json()["status"] == "waiting")
            pending = post(http, messages, {"content": "after your answer", "mode": "queue"})["run"]["id"]
            if hold == "detached-question":
                http.portal.call(host.defer_question, question)
                eventually(lambda: http.get("/api/runs/" + question).json().get("detached"))

        def seed_idle_activity():
            before = datetime.now(UTC) - timedelta(hours=3)
            held_time = datetime.now(UTC) if hold == "one-off" else before + timedelta(hours=1)
            turn(host.store, waiting, held_time, "Owner-held evidence", chat=chat)
            other, _ = turn(host.store, ready, before, "Check the independent release fixture",
                            context_chat_ids=[chat["id"]], context=[{"chat_id": chat["id"],
                                "messages": [{"role": "user", "content": "Owner-held linked excerpt"}]}])
            if hold == "one-off":
                host.store.add("suggestion", title="Owner-held suggestion title",
                               chat_id=chat["id"], project_id=None, status="dismissed", sources=[])
                host.store.add("watch", name="Owner-held schedule", enabled=False, kind="schedule",
                               chat_id=chat["id"], project_id=None)
            host.suggestion_planner.next_check = 0
            host.wake.set()
            return other["id"]

        target_chat = http.portal.call(seed_idle_activity)
        eventually(lambda: native.calls, timeout=2)
        assert [e["request"] for e in native.calls[0]] == ["Check the independent release fixture"]
        assert "Owner-held" not in plans[0]
        scan = host.suggestion_planner.task
        # A second dispatcher pass must leave the existing planning turn alive.
        async def scan_another_tick():
            loop = asyncio.get_running_loop()
            ticked = loop.create_future()
            tick = host.suggestion_planner.tick
            def observe(*args):
                tick(*args)
                if not ticked.done():
                    ticked.set_result(None)
            host.suggestion_planner.tick = observe
            try:
                host.wake.set()
                await asyncio.wait_for(ticked, 2)
                assert not scan.cancelling()
                native.pause.set()
            finally:
                host.suggestion_planner.tick = tick

        http.portal.call(scan_another_tick)
        rows = eventually(lambda: [row for row in http.portal.call(host.store.items, "suggestion")
                                   if row["status"] == "pending"])
        assert [(row["project_id"], row["chat_id"]) for row in rows] == [(ready["id"] if ready else None, target_chat)]
        assert http.portal.call(host.store.get, "run", pending)["status"] == "queued"
        if waiting:
            assert not http.portal.call(host.store.setting, planner.key(waiting["id"]), {})


@pytest.mark.parametrize("installed,subscription,background,review,allowed", [
    (True, True, True, True, True),
    (True, True, False, False, False),
    (True, True, True, False, False),
    (True, False, True, True, False),
    (False, True, True, True, False),
])
def test_google_planning_needs_installed_subscription_and_private_profile(
    tmp_path, installed, subscription, background, review, allowed
):
    async def exercise():
        native = Native()
        store = Store(tmp_path)
        try:
            host = Host(store, native)
            host.preferences_update({"provider": "antigravity", "initiative": "high"})
            instant = datetime.now(UTC)
            turn(store, None, instant - timedelta(hours=1), "Watch the fixture after the release")
            inventory = [{"id": "antigravity", "available": installed, "subscription_available": subscription,
                          "background": background, "review": review}]
            await host.suggestion_planner.scan({}, instant, providers=inventory)
            assert len(native.calls) == planner.used_today(store, instant.date().isoformat()) == int(allowed)
            assert len(store.items("suggestion")) == int(allowed)
            assert not store.setting("release-research:antigravity", {})
        finally:
            store.close()
    asyncio.run(exercise())


@pytest.mark.parametrize("next_action", ["finish", "foreground", "queued-watch"])
def test_idle_planner_coexists_with_unchanged_file_polls(tmp_path, next_action):
    from test_core_api import Runtime, client, eventually, mark_project_idle, post, project

    native = Native()
    native.pause = asyncio.Event()

    class SlowPlanner(Runtime):
        def providers(self):
            return native.providers()

        async def run_agent(self, **call):
            if call.get("planning"):
                return await native.run_agent(**call)
            return await super().run_agent(**call)

    runtime = SlowPlanner()
    with client(tmp_path / "profile", runtime) as http:
        host = http.app.state.host
        http.patch("/api/preferences", json={"background_daily_limit": 1, "background_concurrency": 1}).raise_for_status()
        owner = project(http, tmp_path, role="Maintainer")
        (tmp_path / "project" / "spec.json").write_text("{}")
        watch = post(http, "/watches", {"project_id": owner["id"], "path": "spec.json"})
        chat = post(http, "/chats", {"project_id": owner["id"]})
        messages = f"/chats/{chat['id']}/messages"
        run = post(http, messages, {"content": "Check the schema migration"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")

        def start_idle_check():
            mark_project_idle(host.store, owner["id"])
            host.suggestion_planner.next_check = 0
            host.wake.set()

        http.portal.call(start_idle_check)
        eventually(lambda: native.calls)
        scan = host.suggestion_planner.task

        def poll_file():
            host.store.update("watch", watch["id"], next_check_at=planner.stamp(datetime.now(UTC)))
            host.wake.set()

        def latest_file_check():
            watches = http.get("/api/state").json()["watches"]
            row = next(w for w in watches if w["id"] == watch["id"])
            if row["last_status"] == "unchanged" and row["last_checked_at"] > before:
                return row["last_checked_at"]

        before = watch["last_checked_at"]
        for _ in range(2):
            http.portal.call(poll_file)
            before = eventually(latest_file_check)
            assert not scan.done(), "Polling an unchanged file interrupted an active suggestion scan"

        if next_action == "queued-watch":
            schedule = post(http, "/watches", {
                "kind": "schedule", "project_id": owner["id"], "cron": "0 8 * * 1", "prompt": "Check the schema",
            })
            queued = post(http, f"/watches/{schedule['id']}/check")["agent_run"]
            eventually(scan.cancelled)
            # The already-reserved planning turn exhausted today's single background turn.
            assert http.get("/api/runs/" + queued["id"]).json()["status"] == "queued"
        elif next_action == "foreground":
            turn = post(http, messages, {"content": "wait here"})["run"]
            eventually(lambda: http.get("/api/runs/" + turn["id"]).json()["status"] == "running")
            eventually(scan.cancelled)
            assert not http.get("/api/state").json()["suggestions"]
            runtime.release = True
            eventually(lambda: http.get("/api/runs/" + turn["id"]).json()["status"] == "completed")
        else:
            http.portal.call(native.pause.set)
            suggestion, = eventually(lambda: http.get("/api/state").json()["suggestions"])
            assert suggestion["project_id"] == owner["id"] and suggestion["status"] == "pending"
        assert len(native.calls) == 1
        assert http.portal.call(planner.used_today, host.store, datetime.now(UTC).date().isoformat()) == 1


def test_cannot_enable_planner_with_project_contents_or_billing_credentials(tmp_path):
    import pytest

    from chaathans import agent_runtime
    from chaathans.acp_transport import AgentError

    async def observe(_event):
        pass

    (tmp_path / "owner-file.txt").write_text("private fixture")
    args = {
        "provider": "copilot",
        "prompt": "[]",
        "emit": observe,
        "cwd": tmp_path,
        "planning": True,
        "review": True,
        "background": True,
    }
    with pytest.raises(AgentError, match="empty working folder"):
        asyncio.run(agent_runtime.run_agent(**args))
    with pytest.raises(AgentError, match="isolated subscription"):
        asyncio.run(agent_runtime.run_agent(**args, credential_source="environment"))


def test_prior_titles_follow_current_evidence_after_revocation_and_across_mirrors(
    tmp_path,
):
    from chaathans import suggestions

    store = Store(tmp_path)
    try:
        a, b, c = [
            store.add("project", name=n, role="Maintainer")
            for n in ("api", "sdk", "private")
        ]
        now = datetime.now(UTC)
        ca, ra = turn(store, a, now, "API schema validation")
        cb, rb = turn(store, b, now, "SDK validation")
        cc, rc = turn(store, c, now, "Unrelated work")
        _, rb_other = turn(
            store, b, now - timedelta(seconds=10), "Other private SDK task"
        )
        projects = {p["id"]: p for p in (a, b, c)}
        store.set_setting("preferences", {"suggestion_project_ids": [a["id"], b["id"]]})

        def create(title, project, anchor, refs, peers=()):
            return suggestions.record(
                store,
                dedupe_key=title,
                kind="task",
                title=title,
                reason="Fixture",
                prompt="Inspect the results",
                project_id=project["id"],
                chat_id=anchor["id"],
                sources=[{"kind": kind, "id": row["id"]} for kind, row in refs],
                planning_peers=peers,
            )

        local = create("Local baseline", a, ca, [("run", ra)])
        mirrored = create(
            "Repeat API and SDK check", b, cb, [("run", rb), ("chat", ca)]
        )
        suggestions.dismiss(store, mirrored["id"])
        create("Foreign evidence cited", a, ca, [("run", ra), ("chat", cb)])
        create("Foreign evidence used but uncited", a, ca, [("run", ra)], [cb["id"]])
        create("Unrelated private work", c, cc, [("run", rc)])
        create("Do not show api_key=hiddenlongsecretvalue", a, ca, [("run", ra)])
        create("Inspect /private/internal", a, ca, [("run", ra)])
        create(
            "Foreign unrelated chat",
            b,
            store.get("chat", rb_other["chat_id"]),
            [("run", rb_other)],
        )
        since = planner.stamp(now - timedelta(days=1))

        def titles():
            batch = planner.batch(store, projects, a["id"], since)
            return json.loads(
                planner.plan_input(
                    batch, planner.prior_titles(store, a["id"], batch), []
                ).split("\n", 1)[1]
            )["existing_or_dismissed_titles"]

        assert set(titles()) == {
            "Local baseline",
            "Repeat API and SDK check",
            "Foreign evidence cited",
            "Foreign evidence used but uncited",
        }
        store.set_setting("preferences", {"suggestion_project_ids": []})
        assert titles() == [local["title"]]
        store.set_setting("preferences", {"suggestion_project_ids": [a["id"], b["id"]]})
        store.update("chat", cb["id"], archived=True)
        assert set(titles()) == {"Local baseline", "Foreign unrelated chat"}
    finally:
        store.close()


def test_high_initiative_matches_public_release_to_private_work(tmp_path):
    from chaathans import release_research, suggestions

    class NativeResearch(Native):
        research_calls = 0

        async def run_agent(self, **call):
            if not call.get("public_research"):
                context = json.loads(call["prompt"].split("\n", 1)[1])
                assert context["communication_preferences"] == "Lead with a measurement."
                self.calls.append(context["activity"])
                release = context.get("provider_release")
                if not release:
                    return {"text": "[]"}
                return {"text": json.dumps([{
                    "kind": "research", "title": "Compare fixture pass rates", "reason": "A release changes extraction.",
                    "prompt": "Compare the new model against the saved fixtures.", "release_url": release["url"],
                    "sources": [context["activity"][0]["id"]],
                }])}
            self.research_calls += 1
            assert "PRIVATE" not in call["prompt"] and "measurement" not in call["prompt"]
            assert not list(call["cwd"].iterdir()) and not call.get("extensions") and not call.get("resume_id")
            url = "https://github.com/anthropics/claude-code/releases/tag/v-test"
            await call["emit"]({"type": "tool", "id": "a", "kind": "fetch", "status": "pending"})
            await call["emit"]({"type": "tool", "id": "a", "status": "completed", "result": "Release (" + url + ")"})
            return {"text": "Checking releases.\n" + json.dumps({
                "title": "Test release", "date": today.date().isoformat(), "finding": "Extraction changed.", "url": url,
            }) + "\nSources: " + url}

    async def exercise():
        store = Store(tmp_path)
        store.set_setting("preferences", {"initiative": "high", "personality": "Lead with a measurement."})
        native = NativeResearch()
        host = Host(store, native)
        _, run = turn(store, None, today - timedelta(minutes=40), "PRIVATE example for comparing extraction")
        await host.suggestion_planner.scan({}, today)
        item, = suggestions.pending(store)
        assert item["release"]["provider"] == "claude" and any(s["id"] == run["id"] for s in item["sources"])
        assert planner.used_today(store, planner.stamp(today)[:10]) == 2
        assert item["release"]["url"] in suggestions.start(store, item["id"])["prompt"]
        await host.suggestion_planner.scan({}, today + timedelta(hours=7))
        assert native.research_calls == 1 and len(native.calls) == 1

        # Disabling public research keeps the ordinary no-tools planner available.
        store.set_setting("preferences", host.preferences() | {"research_releases": False})
        turn(store, None, today + timedelta(hours=7), "PRIVATE next request")
        await host.suggestion_planner.scan({}, today + timedelta(hours=8))
        assert native.research_calls == 1 and len(native.calls) == 2

    today = datetime.now(UTC)
    assert not release_research.official("claude", "https://anthropic.com.other.invalid/releases/foo")
    assert not release_research.official("claude", "https://github.com/another-org/claude-code/releases/tag/foo")
    for parent in ("..", "%2e%2e", "%252E%252E"):
        assert not release_research.official("claude", f"https://github.com/anthropics/claude-code/releases/{parent}/x")
    asyncio.run(exercise())


def test_inline_release_citation_must_match_the_verified_url():
    url = "https://github.com/openai/codex/releases/tag/rust-v0.171.0"
    release = {"url": url}
    sources = [{"kind": "run", "id": "r"}]
    item = {
        "kind": "research", "title": "Compare fixture results", "reason": "The default model changed.",
        "prompt": f"Run one local comparison (release_url: {url}) against the previous baseline.", "sources": ["r"],
    }
    def parsed(**changes):
        return list(planner.parse(json.dumps([item | changes]), sources, release=release))

    assert parsed()[0]["release"] == release
    assert parsed(reason=f"See [release notes]({url}).", prompt="Compare the fixture.")[0]["release"] == release
    for suffix in (".1", "/other", "?next=example", "#different"):
        assert "release" not in parsed(prompt=f"Compare against {url}{suffix}")[0]
    assert parsed(release_url="https://example.org/other") == []


def test_release_needs_recent_official_url_in_completed_tool_output():
    from chaathans import release_research

    class Unverified:
        async def run_agent(self, **call):
            await call["emit"]({"type": "tool", "id": "s", "kind": "fetch", "status": "completed",
                                "input": "Find https://openai.com/index/model", "result": "No matching document"})
            return {"text": json.dumps({"url": "https://openai.com/index/model", "title": "Recall",
                                       "finding": "Improved performance", "date": datetime.now(UTC).date().isoformat()})}

    assert asyncio.run(release_research.search(Unverified(), "codex", datetime.now(UTC), None, None)) is None


def test_codex_release_feed_needs_no_search_turn_and_skips_empty_notes(monkeypatch):
    from chaathans import release_research
    current = datetime.now(UTC)
    note = {"name": "New release", "published_at": current.isoformat(),
            "url": "https://github.com/openai/codex/releases/tag/test", "notes": "The CLI can now compare two model outputs in a local eval."}
    def latest(repo, etag):
        assert (repo, etag) == ("openai/codex", None)
        return note, None
    monkeypatch.setattr(release_research.github_source, "latest", latest)
    assert asyncio.run(release_research.lookup(None, "codex", current))["method"] == "release_feed"
    note["notes"] = "Fixes and changes"
    assert asyncio.run(release_research.lookup(None, "codex", current)) is None


@pytest.mark.parametrize("changed", [
    {"initiative": "no"},
    {"research_releases": False},
    {"background_daily_limit": 1},
])
def test_research_reservation_uses_current_preferences_after_discovery(tmp_path, changed):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        host = Host(store, native)
        host.preferences_update({"initiative": "high", "background_daily_limit": 2})
        moment = datetime.now(UTC)
        turn(store, None, moment - timedelta(hours=1), "Compare the previous example")

        async def changed_during_discovery():
            host.preferences_update(changed)
            return native.providers()

        host.providers = changed_during_discovery
        await host.suggestion_planner.scan({}, moment)
        assert not store.setting("release-research:claude", {})
        count = planner.used_today(store, planner.stamp(moment)[:10])
        assert count == len(native.calls) == (0 if changed.get("initiative") == "no" else 1)
        store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["disable", "lower", "suggestions-off"])
def test_research_revocation_cancels_native_turn_without_caching_or_ranking(tmp_path, change):
    async def exercise():
        started, interrupted = asyncio.Event(), asyncio.Event()

        class Waiting(Native):
            async def run_agent(self, **call):
                assert call["public_research"]
                started.set()
                try:
                    await asyncio.Future()
                finally:
                    interrupted.set()

        store = Store(tmp_path)
        host = Host(store, Waiting())
        host.preferences_update({"initiative": "high"})
        project = store.add("project", name="Fixture", role="Maintainer", path=str(tmp_path))
        moment = datetime.now(UTC)
        turn(store, project, moment - timedelta(hours=1), "Look at the public release example")
        manager = host.suggestion_planner
        manager.tick({project["id"]: project}, False, moment)
        await asyncio.wait_for(started.wait(), 2)
        if change == "suggestions-off":
            host.preferences_update({"auto_suggestions":False})
        else:
            host.preferences_update({"research_releases": False} if change == "disable" else {"initiative": "medium"})
        manager.tick({p["id"]: p for p in store.items("project")}, False, moment)
        with pytest.raises(asyncio.CancelledError):
            await manager.task
        assert interrupted.is_set() and manager.research_scope is None
        assert planner.used_today(store, planner.stamp(moment)[:10]) == 1
        assert not store.setting("release-research:claude", {}).get("result")
        assert not store.items("suggestion")
        store.close()

    asyncio.run(exercise())


def test_old_release_evidence_is_excluded_when_only_one_planner_turn_is_available(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        moment = datetime.now(UTC)
        class Capture(Native):
            async def run_agent(self, **call):
                assert not call.get("public_research")
                assert "provider_release" not in json.loads(call["prompt"].split("\n", 1)[1])
                return await super().run_agent(**call)

        native = Capture()
        host = Host(store, native)
        host.preferences_update({"initiative": "high", "background_daily_limit": 1})
        store.set_setting("release-research:claude", {"result": {
            "date": (moment.date() - timedelta(days=31)).isoformat(),
            "url": "https://github.com/anthropics/claude-code/releases/tag/expired",
        }})
        turn(store, None, moment - timedelta(hours=1), "Try the previous fixture")
        await host.suggestion_planner.scan({}, moment)
        assert len(native.calls) == 1
        store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(("crossing", "today_full"), [("discovery", False), ("lookup", False), ("lookup", True)])
def test_quota_is_reserved_on_the_utc_date_each_turn_starts(tmp_path, monkeypatch, crossing, today_full):
    async def exercise():
        before = datetime(2026, 11, 21, 23, 59, 59, tzinfo=UTC)
        after = before + timedelta(seconds=2)
        current = before
        reservations = []
        store = Store(tmp_path)
        def receipt(stage):
            ledger = store.setting("suggestion-planner-usage", {})
            reservations.append((stage, ledger["day"], ledger["count"]))

        class Rank(Native):
            async def run_agent(self, **call):
                receipt("rank")
                return await super().run_agent(**call)

        native = Rank()
        host = Host(store, native)
        host.preferences_update({"initiative": "high", "background_daily_limit": 2})
        turn(store, None, before - timedelta(hours=1), "Check release compatibility")

        async def discover():
            nonlocal current
            if crossing == "discovery":
                current = after
            return native.providers()

        async def lookup(*args):
            nonlocal current
            receipt("lookup")
            current = after
            if today_full:
                for _ in range(2):
                    store.add("run", source_run_id="watch-run", status="completed", started_at=after.isoformat())
            return None

        host.providers = discover
        monkeypatch.setattr(planner.release_research, "lookup", lookup)
        try:
            await host.suggestion_planner.scan({}, before, clock=lambda: current)
            first_day, next_day = before.date().isoformat(), after.date().isoformat()
            if crossing == "discovery":
                assert reservations == [("lookup", next_day, 1), ("rank", next_day, 2)]
            elif today_full:
                assert reservations == [("lookup", first_day, 1)]
                assert planner.background_used(store, next_day) == 2
            else:
                assert reservations == [("lookup", first_day, 1), ("rank", next_day, 1)]
                assert store.setting(planner.key(None), {})["started_at"] == planner.stamp(after)
        finally:
            store.close()

    asyncio.run(exercise())


def test_high_uses_recent_imported_project_conversations_and_cites_the_owner_chat(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        host = Host(store, native)
        now = datetime.now(UTC)
        past = planner.stamp(now - timedelta(hours=2))
        old = planner.stamp(now - timedelta(days=12))
        project = store.add("project", name="Builds", path=str(tmp_path), role="Maintainer")

        def imported(pid, activity, request, archived=False):
            chat = store.add("chat", project_id=pid, title="Build check", origin="user", provider="claude",
                             native_import={"last_activity_at": activity}, archived=archived)
            store.add("message", chat_id=chat["id"], imported=True, role="user", content=request)
            store.add("message", chat_id=chat["id"], imported=True, role="assistant", content="Packaging is unverified.")
            return chat["id"]

        target = imported(project["id"], past, "Can we verify the build on Windows?")
        imported(project["id"], None, "UNDATED")
        imported(project["id"], old, "STALE")
        imported(None, past, "ONE OFF")
        imported(project["id"], past, "ARCHIVED", archived=True)
        imported(project["id"], past, "api_key=abcdefghijklmnop")
        native.respond = lambda activity: [{"kind":"task", "title":"Verify the Windows build",
            "reason":"Packaging is still unverified.", "prompt":"Run the Windows build.", "sources":[target]}]
        projects = lambda: {p["id"]: p for p in store.items("project")}
        try:
            await host.suggestion_planner.scan(projects(), now)
            assert not native.calls
            store.set_setting("preferences", {"initiative":"high", "provider":"claude", "research_releases":False})
            await host.suggestion_planner.scan(projects(), now)
            assert len(native.calls) == 1
            source, = native.calls[0]
            assert source["id"] == target and source["kind"] == "chat" and source["request"].endswith("Windows?")
            suggestion, = store.items("suggestion")
            assert suggestion["chat_id"] == target and suggestion["project_id"] == project["id"]
            from chaathans import suggestions
            result = suggestions.start(store, suggestion["id"])
            assert result["chat"]["initial_draft"] and not store.items("run")
            await host.suggestion_planner.scan(projects(), now + timedelta(hours=7))
            assert len(native.calls) == 1
        finally:
            store.close()
    asyncio.run(exercise())


def test_failed_planning_retries_same_evidence_once_backoff_expires(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        at = datetime.now(UTC)
        turn(store, None, at - timedelta(hours=1), "Check the release report")
        host = Host(store, native)
        def fail(_):
            raise RuntimeError("Adapter session interrupted")
        native.respond = fail
        try:
            await host.suggestion_planner.scan({}, at)
            assert store.setting(planner.key(None), {})["status"] == "failed"
            native.respond = lambda rows: []
            await host.suggestion_planner.scan({}, at + timedelta(minutes=3))
            assert len(native.calls) == 1
            await host.suggestion_planner.scan({}, at + timedelta(minutes=31))
            assert len(native.calls) == 2 and store.setting(planner.key(None), {})["status"] == "completed"
        finally:
            store.close()
    asyncio.run(exercise())


@pytest.mark.parametrize(("level","idle_minutes"), [("medium",30),("high",10)])
def test_default_contributor_gets_suggestions_at_workspace_cadence_without_repository_work(tmp_path, level, idle_minutes):
    async def exercise():
        store = Store(tmp_path)
        try:
            host = Host(store, Native())
            host.preferences_update({"initiative":level, "auto_suggestions":True, "research_releases":False})
            p = store.add("project", name="SDK", path=str(tmp_path))
            assert p["role"] == "Contributor" and p["initiative"] == "low" and not p["experiments_enabled"]
            moment = datetime.now(UTC)
            chat, run = turn(store, p, moment, "Investigate the previous fixture.")
            await host.suggestion_planner.scan({p["id"]:p}, moment + timedelta(minutes=idle_minutes-1))
            assert not host.runtime.calls
            await host.suggestion_planner.scan({p["id"]:p}, moment + timedelta(minutes=idle_minutes+1))
            row, = store.items("suggestion")
            assert (row["chat_id"], row["project_id"]) == (chat["id"], p["id"])
            assert len(host.runtime.calls) == 1 and not store.items("watch")
            assert [r["id"] for r in store.items("run")] == [run["id"]]
        finally:
            store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("consumer", ["initiative", "planner"])
@pytest.mark.parametrize("account", ["old", "new", None])
def test_windows_exhaustion_is_rechecked_after_an_account_switch(tmp_path, consumer, account):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.account_tag = lambda identity: "tag-" + identity
        native.allowance_identity = lambda provider: account
        native.providers = lambda: [{"id": "claude", "available": True, "allowance_account": "tag-new"}]
        host = Host(store, native)
        instant = datetime.now(UTC)
        host.record_allowance({
            "provider": "claude", "observed_at": instant.timestamp(), "reset_eligible": False,
            "windows": [{"name": "weekly", "remaining_percent": 0}],
        }, "old")
        try:
            if consumer == "initiative":
                await host.watches.providers()
            else:
                for text in ("Check the migration", "Verify the updated schema"):
                    turn(store, None, instant - timedelta(minutes=45), text)
                await host.suggestion_planner.scan({}, instant)
                assert bool(native.calls) == (account == "new")
            assert planner.exhausted(planner.current_windows(store, "claude", instant)) == (account != "new")
        finally:
            await host.stop()
            store.close()

    asyncio.run(exercise())


def test_provider_discovery_keeps_a_newer_windows_balance(tmp_path):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.account_tag = lambda identity: "tag-" + identity
        native.providers = lambda: [{"id": "claude", "available": True, "allowance_account": "tag-next"}]
        host = Host(store, native)
        report = {"provider": "claude", "observed_at": datetime.now(UTC).timestamp(),
                  "reset_eligible": False, "windows": [{"name": "weekly", "remaining_percent": 0}]}
        host.record_allowance(report, "old")

        async def switched_again(provider):
            host.record_allowance(report, "latest")
            return "next"

        native.allowance_identity = lambda provider: "next"
        host.account_usage.identity = switched_again
        try:
            await host.providers()
            assert store.setting("allowance_bindings", {}) == {"claude": "latest"}
            assert store.setting("allowances", {})["claude"] == report
        finally:
            await host.stop()
            store.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["before", "after"])
def test_inconclusive_windows_identity_preserves_exhaustion(tmp_path, failure):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.account_tag = lambda identity: "tag-" + identity
        native.providers = lambda: [{"id": "claude", "available": True, "allowance_account": "tag-old"}]
        identities = iter([None] if failure == "before" else ["old", None])
        native.allowance_identity = lambda provider: next(identities, "old")

        async def probe(provider):
            return None

        native.provider_allowance = probe
        host = Host(store, native)
        instant = datetime.now(UTC)
        host.record_allowance({
            "provider": "claude", "observed_at": instant.timestamp(), "reset_eligible": False,
            "source": "Claude ACP rate-limit event", "windows": [{"name": "weekly", "status": "exhausted"}],
        }, "old")
        try:
            result = await host.account_usage.get("claude")
            assert result["status"] == "unavailable" and result["report"] is None
            assert host.account_usage.for_state(native.providers()) == {}
            await host.account_usage.reconcile_windows_accounts(native.providers())
            assert "claude" in host.account_usage.for_state(native.providers())
            for text in ("Check the migration", "Verify the updated schema"):
                turn(store, None, instant - timedelta(minutes=45), text)
            await host.suggestion_planner.scan({}, instant)
            assert not native.calls
            assert planner.exhausted(planner.current_windows(store, "claude", instant))
        finally:
            await host.stop()
            store.close()

    asyncio.run(exercise())

@pytest.mark.parametrize("action", ["discovery", "usage"])
def test_codex_refresh_hides_old_windows_report_but_keeps_hold(tmp_path, action):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.account_tag = lambda identity: "tag-" + identity
        native.allowance_identity = lambda provider: "rotated"
        native.providers = lambda: [{"id": "codex", "available": True, "allowance_account": "tag-rotated"}]

        async def probe(provider):
            return None

        native.provider_allowance = probe
        host = Host(store, native)
        instant = datetime.now(UTC)
        report = {"provider": "codex", "observed_at": instant.timestamp(), "reset_eligible": False,
                  "source": "Codex", "windows": [{"name": "weekly", "remaining_percent": 0}]}
        host.record_allowance(report, "old")
        try:
            if action == "discovery":
                await host.providers()
            else:
                assert (await host.account_usage.get("codex"))["report"] is None
            assert planner.exhausted(planner.current_windows(store, "codex", instant))
            assert host.account_usage.for_state(native.providers()) == {}
            assert host.account_usage.for_state([{"id": "codex", "allowance_account": "tag-old"}]) == {}
            new = {**report, "windows": [{"name": "weekly", "remaining_percent": 50}]}
            host.record_allowance(new, "rotated")
            assert not planner.exhausted(planner.current_windows(store, "codex", instant))
            assert host.account_usage.for_state(native.providers()) == {"codex": new}
        finally:
            await host.stop()
            store.close()

    asyncio.run(exercise())

@pytest.mark.parametrize("phase", ["before", "after"])
@pytest.mark.parametrize("result", ["old", None])
def test_windows_usage_does_not_discard_newer_chat_observation(tmp_path, phase, result):
    async def exercise():
        store = Store(tmp_path)
        native = Native()
        native.account_tag = lambda identity: "tag-" + identity
        native.allowance_identity = lambda provider: "original"
        async def probe(provider):
            return None

        native.provider_allowance = probe
        host = Host(store, native)
        report = {"provider": "claude", "observed_at": datetime.now(UTC).timestamp(),
                  "source": "Claude ACP rate-limit event", "reset_eligible": False,
                  "windows": [{"name": "weekly", "status": "exhausted"}]}
        host.record_allowance(report, "original")
        step = 0

        async def switched(provider):
            nonlocal step
            step += 1
            if step == 1 and phase == "after":
                return "original"
            host.record_allowance(report, "latest")
            return result

        host.account_usage.identity = switched
        try:
            await host.account_usage.get("claude")
            assert store.setting("allowance_bindings", {}) == {"claude": "latest"}
            current = [{"id": "claude", "allowance_account": "tag-latest"}]
            assert host.account_usage.for_state(current) == {"claude": report}
        finally:
            await host.stop()
            store.close()

    asyncio.run(exercise())
