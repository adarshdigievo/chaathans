from chaathans import desktop_notices, suggestions
from chaathans.host import Host
from chaathans.store import Store


def test_sound_modes_use_real_chat_questions_and_completed_turns_independently_of_banners(tmp_path):
    from test_core_api import client, eventually, post

    with client(tmp_path) as http:
        chat = post(http, "/chats")
        turns = f"/chats/{chat['id']}/messages"
        def activity():
            return http.get("/api/desktop/activity").json()
        def configure(**values):
            response = http.patch("/api/preferences", json=values)
            response.raise_for_status()
            return response.json()
        def question():
            run = post(http, turns, {"content": "ask me"})["run"]["id"]
            q = eventually(lambda: http.get("/api/runs/" + run).json().get("question"))
            return run, {"id": f"run-{run}-{q['id']}", "kind": "input"}
        def answer(run):
            post(http, f"/runs/{run}/answer", {"color": "red"})
            eventually(lambda: http.get("/api/runs/" + run).json()["status"] == "completed")

        assert activity()["sound_events"] == []
        assert http.patch("/api/preferences", json={"notification_sounds": "invalid"}).status_code == 422
        old, _ = question()
        assert configure(notification_sounds="input")["desktop_notifications"] is False
        assert activity()["sound_events"] == []
        answer(old)
        fresh, request = question()
        assert activity()["notifications"] is None
        assert activity()["sound_events"] == [request]
        assert activity()["sound_events"] == [request]
        answer(fresh)
        assert activity()["sound_events"] == []
        configure(notification_sounds="completion", desktop_notifications=True)
        run, request = question()
        assert activity()["notifications"][0]["id"] == request["id"]
        assert activity()["sound_events"] == []
        answer(run)
        completion = activity()["sound_events"]
        assert [event["kind"] for event in completion] == ["completion"]
        configure(notification_sounds="both")
        other, request = question()
        assert activity()["sound_events"] == [*completion, request]
        configure(availability="sleeping")
        assert activity()["sound_events"] == []
        configure(availability="available")
        assert activity()["sound_events"] == []
        answer(other)
        assert activity()["sound_events"][0]["kind"] == "completion"
        configure(notification_sounds="off")
        assert activity()["sound_events"] == []
        configure(notification_sounds="both")
        assert activity()["sound_events"] == []
        approval = http.app.state.host.store.add("approval", chat_id=chat["id"], status="pending", kind="external_draft")
        assert activity()["sound_events"] == [{"id":"approval-" + approval["id"], "kind":"input"}]
    with client(tmp_path) as http:
        assert http.app.state.host.preferences()["notification_sounds"] == "both"
        assert http.get("/api/desktop/activity").json()["sound_events"] == []


def test_completion_chimes_for_background_results_and_finished_goals_only(tmp_path):
    store = Store(tmp_path)
    try:
        host = Host(store, object())
        host.preferences_update({"notification_sounds":"completion"})
        chat = store.add("chat", title="Benchmarks")
        sensor = store.add("run", chat_id=chat["id"], origin="watch", status="completed", outcome="triggered")
        worker = store.add("run", chat_id=chat["id"], origin="watch", status="running", source_run_id=sensor["id"],
                           evidence=[{"kind":"check", "content":"Measured baseline"}])
        host.finish(worker, "completed", "Benchmarks ready")
        result = [{"id":"completion-" + worker["id"], "kind":"completion"}]
        assert host.desktop_sounds.events(None) == result
        host.finish(worker, "completed", "Replayed settlement")
        for fields in [{"origin":"helper", "helper_of":"parent"}, {"origin":"review", "review_of":"parent"},
                       {"origin":"watch"}, {"origin":"user", "status":"cancelled"}]:
            host.desktop_sounds.completed({"id":"internal", "status":"completed", **fields})
        goal = store.add("goal", status="active", last_run_id="goal-turn")
        turn = {"id":"goal-turn", "status":"completed", "origin":"goal", "goal_id":goal["id"]}
        host.desktop_sounds.completed(turn)
        assert host.desktop_sounds.events(None) == result
        store.update("goal", goal["id"], status="completed")
        host.desktop_sounds.completed(turn)
        assert host.desktop_sounds.events(None) == [*result, {"id":"completion-goal-turn", "kind":"completion"}]
    finally:
        store.close()


def test_input_chime_once_per_existing_provider_signin_outage_with_or_without_banners(tmp_path, monkeypatch):
    from chaathans import provider_signin
    from test_core_api import client

    with client(tmp_path) as http:
        host = http.app.state.host
        store = host.store
        stamp = "2026-11-26T09:00:00+00:00"
        monkeypatch.setattr(provider_signin, "now", lambda: stamp)
        def poll():
            return http.get("/api/desktop/activity").json()["sound_events"]

        # Ignore an adapter which has never been connected, and an outage from before opt-in.
        provider_signin.require_signin(store, "copilot", "signed_out")
        provider_signin.connected(store, "claude")
        provider_signin.require_signin(store, "claude", "signed_out")
        host.preferences_update({"notification_sounds": "input"})
        assert poll() == []
        provider_signin.connected(store, "codex")
        provider_signin.require_signin(store, "codex", "signed_out")
        first = [{"id":"signin-codex-" + stamp, "kind":"input"}]
        assert poll() == first
        stamp = "2026-11-26T10:00:00+00:00"
        provider_signin.require_signin(store, "codex", "adapter")
        host.preferences_update({"desktop_notifications":True})
        assert poll() == first
        provider_signin.connected(store, "codex")
        assert poll() == []
        provider_signin.require_signin(store, "codex", "adapter")
        assert poll() == [{"id":"signin-codex-" + stamp, "kind":"input"}]
        host.preferences_update({"availability":"sleeping"})
        assert poll() == []
        host.preferences_update({"availability":"available"})
        assert poll() == []


def test_proactive_notices_are_opt_in_private_scoped_and_only_for_recorded_findings(tmp_path):
    store = Store(tmp_path)
    host = Host(store, object())
    project = store.add("project", name="Sensitive project", role="Maintainer")
    chat = store.add("chat", title="Private discussion", project_id=project["id"])
    user_run = store.add("run", chat_id=chat["id"], project_id=project["id"], origin="user", status="completed")
    check = {"kind":"check", "title":"Private step", "content":"Sensitive finding"}
    def propose(key, sourced=True):
        return suggestions.record(store, project_id=project["id"], chat_id=chat["id"],
            kind="research", title="Private capability idea", reason="Private reason", prompt="Private follow-up",
            dedupe_key=key, sources=[{"kind":"run", "id":user_run["id"]}],
            release={"url":"https://github.com/openai/codex/releases/tag/fixture"} if sourced else None)
    def completed(outcome, source_evidence, agent_evidence, *, requested=False, decision=False):
        sensor = store.add("run", origin="watch", status="completed", outcome=outcome, evidence=source_evidence,
                           chat_id=chat["id"], project_id=project["id"])
        worker = store.add("run", origin="watch", source_run_id=sensor["id"], evidence=agent_evidence, status="running",
                           chat_id=chat["id"], project_id=project["id"], requested_schedule=requested)
        if decision:
            store.add("approval", run_id=worker["id"], chat_id=chat["id"], status="pending")
        return host.finish(worker, "completed", "Sensitive work result"), sensor
    def notices():
        return desktop_notices.pending(store,host.preferences())
    try:
        propose("before")
        completed("failed",[check],[])
        assert notices() is None
        host.preferences_update({"desktop_notifications":True})
        assert notices() == []
        propose("local", sourced=False)
        completed("triggered",[],[])
        previous = store.get("chat", chat["id"])["latest_result_id"]
        completed("unchanged",[],[])
        completed("triggered",[],[check], requested=True)
        assert store.get("chat", chat["id"])["latest_result_id"] == previous
        assert notices() == []
        completed("failed", [check], [], decision=True)
        assert [item["kind"] for item in notices()] == ["approval"]
        store.update("approval", store.items("approval")[0]["id"], status="approved")
        host.preferences_update({"availability":"sleeping"})
        suggestion = propose("new")
        propose("new")
        worker, sensor = completed("failed",[check],[])
        assert notices() is None
        host.preferences_update({"availability":"available"})
        assert notices() == [
            {"id":"suggestion-"+suggestion["id"], "kind":"suggestion", "target":chat["id"]},
            {"id":"finding-"+sensor["id"], "kind":"finding", "target":chat["id"], "run":worker["id"]},
        ]
        # A later reassessment of the same source cannot create a second notice.
        desktop_notices.finding_completed(store, worker)
        assert len(notices()) == 2
        suggestions.dismiss(store,suggestion["id"])
        assert [n["kind"] for n in notices()] == ["finding"]
        store.update("chat",chat["id"],archived=True)
        assert notices() == []
        store.update("chat",chat["id"],archived=False)
        completed("triggered",[],[{"kind":"diff","content":"Private patch"}])
        assert len(notices()) == 2
        host.preferences_update({"desktop_notifications":False})
        host.preferences_update({"desktop_notifications":True})
        assert notices() == []
    finally:
        store.close()


def test_automatic_text_results_have_durable_exact_read_receipts(tmp_path):
    from test_core_api import Runtime, client, eventually, post, project

    root = tmp_path / "state"
    with client(root, Runtime()) as http:
        p = project(http, tmp_path)
        watch = post(http, "/watches", {"kind": "schedule", "project_id": p["id"],
                     "prompt": "Check the draft.", "cron": "0 8 * * 1", "timezone": "UTC"})
        host = http.app.state.host
        assert not host.preferences()["desktop_notifications"]

        async def tick():
            host.store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")
            return await host.watches.check(watch["id"])

        def finish(check):
            run = check["agent_run"]
            eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
            return run["id"]

        first = http.portal.call(tick)
        run1 = finish(first)
        url = "/chats/" + first["chat_id"]
        def receipt():
            return http.get("/api" + url).json()

        assert receipt()["latest_result_id"] == run1
        assert not receipt().get("seen_result_id")
        before = receipt()["updated_at"]
        assert post(http, url + "/results/" + run1 + "/seen")["changed"]
        assert receipt()["seen_result_id"] == run1 and receipt()["updated_at"] == before
        assert not post(http, url + "/results/" + run1 + "/seen")["changed"]
        finish(post(http, "/watches/" + watch["id"] + "/check"))
        assert receipt()["latest_result_id"] == run1
        run2 = finish(http.portal.call(tick))
        assert run2 != run1 and receipt()["latest_result_id"] == run2
        assert not post(http, url + "/results/" + run1 + "/seen")["changed"]

    with client(root, Runtime()) as http:
        assert receipt()["latest_result_id"] == run2 and receipt()["seen_result_id"] == run1
        assert post(http, url + "/results/" + run2 + "/seen")["changed"]


def test_reading_latest_finding_before_desktop_poll_keeps_other_chats_unread(tmp_path):
    from test_core_api import client, post

    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"desktop_notifications": True}).raise_for_status()

        def record(chat):
            run = store.add("run", chat_id=chat["id"], status="completed")
            store.update("chat", chat["id"], latest_result_id=run["id"])
            desktop_notices.remember(store, {"id": "finding-" + run["id"], "kind": "finding",
                                            "target": chat["id"], "run": run["id"]})
            return run["id"]

        def pending_runs():
            return [n["run"] for n in http.get("/api/desktop/activity").json()["notifications"]
                    if n["kind"] == "finding"]

        first_chat = store.add("chat", title="North")
        second_chat = store.add("chat", title="South")
        other = record(first_chat)
        older = record(second_chat)
        latest = record(second_chat)
        path = "/chats/" + second_chat["id"] + "/results/"
        assert not post(http, path + older + "/seen")["changed"]
        assert pending_runs() == [other, older, latest]
        assert post(http, path + latest + "/seen")["changed"]
        assert pending_runs() == [other]
        next_result = record(second_chat)
        assert pending_runs() == [other, next_result]


def test_completed_experiment_notifies_once_for_private_files_and_keeps_owner_actions_separate(tmp_path):
    store = Store(tmp_path)
    try:
        host = Host(store, object())
        prefs = host.preferences_update({"desktop_notifications": True})
        project = store.add("project", name="Parser")
        chat = store.add("chat", project_id=project["id"], title="Measure parser")
        scope = {"chat_id": chat["id"], "project_id": project["id"]}
        sensor = store.add("run", **scope, origin="watch", outcome="triggered", status="completed")
        run = store.add("run", **scope, origin="watch", source_run_id=sensor["id"], experiment=True,
                        status="completed", evidence=[{"kind":"diff", "content":"Candidate patch"}])
        for filename in ("parser.py", "test_parser.py"):
            store.add("approval", **scope, kind="file_edit", run_id=run["id"], path=filename, status="pending")
        desktop_notices.finding_completed(store, run)
        desktop_notices.finding_completed(store, run)
        finding = {"id":"finding-" + sensor["id"], "kind":"finding", "target":chat["id"], "run":run["id"]}
        assert desktop_notices.pending(store,prefs) == [finding]
        publish = store.add("approval", **scope, kind="external_draft", tool="draft_github_reply",
                            run_id=run["id"], status="pending")
        key = "approval-" + publish["id"]
        assert desktop_notices.pending(store,prefs) == [{"kind":"approval", "id":key, "target":key}, finding]
    finally:
        store.close()


def test_interrupted_file_or_feedback_target_requires_own_notification(tmp_path):
    store = Store(tmp_path)
    try:
        host = Host(store, object())
        prefs = host.preferences_update({"desktop_notifications": True})
        chat = store.add("chat", project_id="project", title="Measure parser")
        scope = {"chat_id":chat["id"], "project_id":"project"}
        sensor = store.add("run", **scope, origin="watch", outcome="triggered", status="completed")
        run = store.add("run", **scope, origin="watch", source_run_id=sensor["id"], experiment=True,
                        status="completed", evidence=[{"kind":"diff", "content":"Candidate patch"}])
        optional = store.add("approval", **scope, kind="file_edit", run_id=run["id"], path="candidate.py", status="pending")
        required = store.add("approval", **scope, kind="file_edit", run_id=run["id"], path="feedback.py",
                             status="pending", feedback_target={"branch":"feedback"})
        for overrides in ({"feedback_target":{"branch":"feedback"}}, {"feedback_target":None, "applying":True}):
            store.update("approval", required["id"], **overrides)
            desktop_notices.finding_completed(store, run)
            assert [(n["kind"], n["id"]) for n in desktop_notices.pending(store, prefs)] == [
                ("approval", "approval-"+required["id"])]
        store.update("approval", required["id"], status="approved", applying=False)
        desktop_notices.finding_completed(store, run)
        assert [(n["kind"], n["id"]) for n in desktop_notices.pending(store, prefs)] == [
            ("finding", "finding-"+sensor["id"])]
        store.update("run", run["id"], status="running")
        assert [(n["kind"], n["id"]) for n in desktop_notices.pending(store, prefs)] == [
            ("approval", "approval-"+optional["id"])]
    finally:
        store.close()
