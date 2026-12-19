from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from chaathans import suggestions, tonight
from chaathans.store import now
from test_core_api import Runtime, client, eventually, post, recommend_review, project


def later(**span):
    return tonight.timestamp(datetime.now(UTC) + timedelta(**span))


class Research(Runtime):
    def __init__(self, mode="answer"):
        super().__init__()
        self.mode = mode

    def providers(self):
        return [{"id": "codex", "available": True}]

    async def run_agent(self, *, prompt, emit, cancel, ask, **kwargs):
        self.prompts.append(prompt)
        self.calls.append(kwargs)
        await emit({"type": "session", "session_id": "night-run"})
        if self.mode == "wait":
            await cancel.wait()
        elif self.mode == "question":
            await ask({"message": "Which release?", "requestedSchema": {"type": "object"}})
        text = "Verified release 3.4. See the comparison in this chat."
        await emit({"type": "delta", "text": text})
        return {"text": text, "session_id": "night-run"}


def plans(http):
    return http.get("/api/tonight").json()["plans"]


def test_saved_background_limit_survives_restart_and_controls_dispatch(tmp_path):
    with client(tmp_path, Research()) as http:
        store = http.app.state.host.store
        store.set_setting("preferences", {"background_concurrency": None})
        assert http.get("/api/state").json()["preferences"]["background_concurrency"] == 100
        for invalid in (None, 0, 101):
            assert http.patch("/api/preferences", json={"background_concurrency": invalid}).status_code == 422
        http.patch("/api/preferences", json={"background_concurrency": 100}).raise_for_status()
        http.patch("/api/preferences", json={"background_concurrency": 1}).raise_for_status()

    with client(tmp_path, Research("wait")) as http:
        for task in range(3):
            post(http, "/tonight", {"instruction": f"Check fixture {task}", "ends_at": later(hours=1)})
        def statuses():
            return sorted(p["status"] for p in plans(http))

        eventually(lambda: statuses() == ["queued", "queued", "running"])
        http.patch("/api/preferences", json={"background_concurrency": 2}).raise_for_status()
        eventually(lambda: statuses() == ["queued", "running", "running"])


@pytest.mark.parametrize("chat_starts_first", [False, True])
def test_interactive_chat_shares_a_full_background_pool(tmp_path, chat_starts_first, monkeypatch):
    monkeypatch.setattr("chaathans.host.MAX_ACTIVE_TURNS", 6)
    with client(tmp_path, Research("wait")) as http:
        assert http.get("/api/state").json()["preferences"]["background_concurrency"] == 100
        http.patch("/api/preferences", json={"background_concurrency": 5}).raise_for_status()
        first = post(http, "/chats", {})
        second = post(http, "/chats", {})

        def send(chat):
            return post(http, f"/chats/{chat['id']}/messages", {"content": "Check the version"})["run"][
                "id"
            ]

        def status(run_id):
            return http.app.state.host.store.get("run", run_id)["status"]

        front = send(first) if chat_starts_first else None
        if front:
            eventually(lambda: status(front) == "running")
        for task in range(6):
            post(http, "/tonight", {"instruction": f"Compare release {task}", "ends_at": later(hours=1)})
        eventually(
            lambda: sorted(p["status"] for p in plans(http)) == ["queued"] + ["running"] * 5,
            timeout=3,
        )
        if front is None:
            front = send(first)
        eventually(lambda: status(front) == "running")
        next_front = send(second)
        assert status(next_front) == "queued"
        post(http, f"/runs/{front}/cancel")
        eventually(lambda: status(next_front) == "running")
        assert sum(p["status"] == "running" for p in plans(http)) == 5


@pytest.mark.parametrize("interactive,background", [(5, 5), (9, 1)])
def test_background_work_can_fill_free_capacity_during_interactive_chats(tmp_path, interactive, background, monkeypatch):
    monkeypatch.setattr("chaathans.host.MAX_ACTIVE_TURNS", 10)
    with client(tmp_path, Research("wait")) as http:
        for _ in range(interactive):
            chat = post(http, "/chats")
            run = post(http, f"/chats/{chat['id']}/messages", {"content": "Check this fixture"})["run"]
            eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "running")
        for number in range(background + 1):
            post(http, "/tonight", {"instruction": f"Read fixture {number}", "ends_at": later(hours=1)})
        eventually(lambda: sorted(p["status"] for p in plans(http)) == ["queued"] + ["running"] * background)
        assert not http.app.state.host.helper_has_capacity()


def test_default_allows_100_interactive_chats_and_reserves_background_capacity(tmp_path):
    with client(tmp_path, Research("wait")) as http:
        host = http.app.state.host
        runs = []
        for _ in range(101):
            chat = post(http, "/chats")
            runs.append(post(http, f"/chats/{chat['id']}/messages", {"content": "Wait"})["run"]["id"])
        eventually(lambda: len(host.active) == 100)
        assert host.helper_has_capacity()
        post(http, "/tonight", {"instruction": "Read fixture", "ends_at": later(hours=1)})
        eventually(lambda: plans(http)[0]["status"] == "running")
        assert not host.helper_has_capacity()
        assert host.store.get("run", runs[-1])["status"] == "queued"
        post(http, f"/runs/{runs[0]}/cancel")
        eventually(lambda: host.store.get("run", runs[-1])["status"] == "running")


@pytest.mark.parametrize("use_project", [False, True])
def test_plan_delivers_report_to_selected_chat_as_requested_background_work(tmp_path, use_project):
    driver = Research()
    with client(tmp_path / "db", driver) as http:
        http.patch(
            "/api/preferences", json={"initiative": "no", "morning_digest_enabled": True}
        ).raise_for_status()
        p = project(http, tmp_path) if use_project else None
        c = post(http, "/chats", {"project_id": p and p["id"], "provider": "codex", "model": "model-a"})
        records = http.app.state.host.store
        records.add("message", chat_id=c["id"], role="user", content="Follow Acme and Beta.")
        sibling = post(http, "/chats")
        records.add("message", chat_id=sibling["id"], role="user", content="PRIVATE-SIBLING")
        body = {
            "instruction": "Compare the two release notes",
            "digest_instruction": "Group by product.",
            "chat_id": c["id"],
            "quiet": True,
            "request_id": "click-1",
            "ends_at": later(hours=6),
        }
        plan = post(http, "/tonight", body)
        assert post(http, "/tonight", body)["id"] == plan["id"]
        assert (
            http.post("/api/tonight", json={**body, "instruction": "Different instruction"}).status_code
            == 409
        )
        eventually(lambda: plans(http)[0]["status"] == "completed")
        receipt = plans(http)[0]
        chat = http.get("/api/chats/" + c["id"]).json()
        assert receipt["chat_id"] == c["id"] and receipt["project_id"] == (p and p["id"])
        assert receipt["summary"].startswith("Verified release") and receipt["started_at"]
        assert (
            chat["latest_result_id"] == receipt["run_id"]
            and chat["messages"][-1]["content"] == receipt["summary"]
        )
        assert len(driver.calls) == 1
        call = driver.calls[0]
        assert (
            call["background"] and call["extensions"]["scheduled_research"] and call["model"] == "model-a"
        )
        assert Path(call["cwd"]) == (
            tmp_path / "project" if p else tmp_path / "db" / "chat-workspaces" / c["id"]
        )
        assert all(
            text in driver.prompts[0]
            for text in ("Compare the two release notes", "Follow Acme", "Group by product.")
        )
        assert "PRIVATE-SIBLING" not in driver.prompts[0]
        assert http.get("/api/state").json()["preferences"]["availability_until"] == body["ends_at"]
        http.patch("/api/preferences", json={"availability": "available"}).raise_for_status()
        digest = http.get("/api/state").json()["digest"]
        assert any(
            item["id"] == receipt["run_id"] for group in digest["projects"] for item in group["items"]
        )


def test_reopen_after_sleep_catches_up_only_inside_window_and_never_replays(tmp_path):
    directory = tmp_path / "state"
    driver = Research()
    with client(directory, driver) as http:
        body = {"instruction": "Track release", "starts_at": later(hours=1), "ends_at": later(hours=2)}
        late = post(http, "/tonight", body)
        missed = post(http, "/tonight", body)
        assert all(plan["status"] == "scheduled" for plan in plans(http))
    from chaathans.store import Store

    store = Store(directory)
    try:
        store.update("tonight", late["id"], starts_at=later(minutes=-30))
        store.update("tonight", missed["id"], starts_at=later(hours=-2), ends_at=later(hours=-1))
        store.set_setting("preferences", {"availability": "sleeping", "morning_digest_enabled": True})
        store.set_setting("sleep_started", later(hours=-12))
    finally:
        store.close()
    with client(directory, driver) as http:
        eventually(lambda: {p["status"] for p in plans(http)} == {"completed", "expired"})
        result, expired = {p["id"]: p for p in plans(http)}[late["id"]], plans(http)[0]
        assert result["delayed"] and expired["started_at"] is None and "No work ran" in expired["summary"]
        source = http.app.state.host.store
        evidence = source.get("run", source.get("run", result["run_id"])["source_run_id"])["evidence"]
        assert any(row["title"] == "Delayed start" for row in evidence)
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["availability"] == "available" and prefs["availability_until"] is None
    with client(directory, driver) as http:
        assert len(plans(http)) == 2 and len(driver.calls) == 1


def test_deadline_stops_worker_and_releases_desktop_assertion(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "local-desktop")
    driver = Research("wait")
    with client(tmp_path / "db", driver) as http:
        project_row = project(http, tmp_path)
        body = {
            "instruction": "Examine the build.",
            "keep_awake": True,
            "project_id": project_row["id"],
            "ends_at": later(hours=1),
        }
        assert http.post("/api/tonight", json=body).status_code == 403
        res = http.post("/api/tonight", json=body, headers={"X-Chaathans-Desktop": "local-desktop"})
        res.raise_for_status()
        plan = res.json()
        eventually(lambda: plans(http)[0]["status"] == "running" and driver.calls)

        def activity():
            return http.get("/api/desktop/activity").json()

        assert activity()["tonight_awake_until"] == body["ends_at"] and activity()["active_user_tasks"] == 0
        store = http.app.state.host.store
        running = plans(http)[0]
        decision = store.add(
            "approval",
            status="pending",
            run_id=running["run_id"],
            chat_id=plan["chat_id"],
            title="Review the change",
        )
        assert activity()["tonight_awake_until"] is None and plans(http)[0]["pending_approvals"] == 1
        assert plans(http)[0]["pending_approval_id"] == decision["id"]
        store.update("approval", decision["id"], status="approved")
        assert activity()["tonight_awake_until"]
        store.update("tonight", plan["id"], ends_at=later(seconds=-1))
        eventually(
            lambda: (
                plans(http)[0]["status"] == "expired"
                and store.get("run", running["run_id"])["status"] == "cancelled"
            )
        )
        assert not activity()["tonight_awake_until"]
        assert "before the agent finished" in store.get("run", running["run_id"])["summary"]


def test_cancel_waiting_plan_and_keep_question_visible(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "local-desktop")
    with client(tmp_path / "db", Research("question")) as http:
        body = {
            "instruction": "Check the release",
            "ends_at": later(hours=2),
            "keep_awake": True,
            "quiet": True,
        }
        plan = http.post("/api/tonight", json=body, headers={"X-Chaathans-Desktop": "local-desktop"}).json()
        eventually(lambda: plans(http)[0]["status"] == "waiting")
        assert plans(http)[0]["summary"] == "Which release?"
        assert http.get("/api/desktop/activity").json()["tonight_awake_until"] is None
        receipt = post(http, f"/tonight/{plan['id']}/cancel")
        assert receipt["status"] == "cancelled" and "Which release?" in receipt["summary"]
        assert post(http, f"/tonight/{plan['id']}/cancel")["id"] == receipt["id"]


def test_validate_deadline_quiet_and_target(tmp_path):
    with client(tmp_path / "db") as http:
        instruction = {"instruction": "Check the release", "ends_at": later(hours=1)}
        for changes in (
            {"ends_at": later(seconds=-1)},
            {"ends_at": later(hours=25)},
            {"ends_at": "2026-01-02"},
            {"starts_at": later(days=8), "ends_at": later(days=8, hours=1)},
            {"instruction": " "},
        ):
            assert http.post("/api/tonight", json={**instruction, **changes}).status_code == 422
        assert (
            http.patch(
                "/api/preferences",
                json={"availability": "sleeping", "availability_until": later(minutes=-2)},
            ).status_code
            == 422
        )
        assert (
            http.patch(
                "/api/preferences", json={"evening_reminder_timezone": "Unknown/Nowhere"}
            ).status_code
            == 422
        )
        assert http.patch("/api/preferences", json={"evening_reminder_time": "24:30"}).status_code == 422
        c = post(http, "/chats")
        p = project(http, tmp_path)
        assert (
            http.post(
                "/api/tonight", json={**instruction, "chat_id": c["id"], "project_id": p["id"]}
            ).status_code
            == 409
        )
        plan = post(http, "/tonight", {**instruction, "chat_id": c["id"], "starts_at": later(minutes=10)})
        assert http.patch("/api/chats/" + c["id"], json={"archived": True}).status_code == 409
        assert http.patch("/api/chats/" + c["id"], json={"project_id": p["id"]}).status_code == 409
        post(http, f"/tonight/{plan['id']}/cancel")
        http.patch("/api/chats/" + c["id"], json={"project_id": p["id"]}).raise_for_status()


@pytest.mark.parametrize("block", ["approval", "daily limit"])
def test_active_budget_and_approval_leave_plan_queued_without_power_assertion(tmp_path, monkeypatch, block):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "local-desktop")
    driver = Research()
    with client(tmp_path / "db", driver) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")
        if block == "approval":
            a = store.add(
                "approval", chat_id=chat["id"], project_id=None, title="Publish the patch", status="pending"
            )
            expected = "pending decision"
        else:
            store.add(
                "run",
                chat_id=chat["id"],
                project_id=None,
                title="Earlier work",
                origin="review",
                status="completed",
                started_at=now(),
                finished_at=now(),
                auto_review=True,
                summary="Reviewed.",
            )
            http.patch("/api/preferences", json={"background_daily_limit": 1}).raise_for_status()
            expected = "daily background limit"
        body = {
            "instruction": "Check releases",
            "ends_at": later(hours=1),
            "keep_awake": True,
            "chat_id": chat["id"],
        }
        res = http.post("/api/tonight", json=body, headers={"X-Chaathans-Desktop": "local-desktop"})
        res.raise_for_status()
        eventually(lambda: plans(http)[0]["status"] == "queued")
        assert expected in plans(http)[0]["summary"] and not driver.calls
        assert plans(http)[0]["pending_approval_id"] == (a["id"] if block == "approval" else None)
        assert http.get("/api/desktop/activity").json()["tonight_awake_until"] is None
        if block == "approval":
            store.update("approval", a["id"], status="rejected")
        else:
            http.patch("/api/preferences", json={"background_daily_limit": 0}).raise_for_status()
        eventually(lambda: plans(http)[0]["status"] == "completed")
        assert len(driver.calls) == 1


def test_evening_notice_targets_suggestions_with_local_time_and_respects_quiet(tmp_path):
    with client(tmp_path / "db") as http:
        host = http.app.state.host
        store = host.store
        local_zone = "Asia/Kolkata"
        current = datetime(2026, 11, 23, 14, 35, tzinfo=UTC)  # 20:05 in Kolkata
        prefs = host.preferences_update(
            {
                "evening_reminder_enabled": True,
                "desktop_notifications": True,
                "evening_reminder_timezone": local_zone,
                "evening_reminder_time": "20:00",
            }
        )
        assert tonight.evening_notice(store, prefs, current) is None
        chat = post(http, "/chats")
        suggestions.record(
            store,
            dedupe_key="release",
            kind="research",
            title="Review release notes",
            reason="A relevant release is out.",
            prompt="Compare release notes.",
            chat_id=chat["id"],
            sources=[{"kind": "chat", "id": chat["id"]}],
        )
        notice = {"id": "tonight-2026-11-23", "kind": "tonight", "target": "tonight"}
        assert tonight.evening_notice(store, prefs, current) == notice
        assert tonight.evening_notice(store, prefs, current + timedelta(minutes=30)) == notice
        assert tonight.evening_notice(store, prefs, current + timedelta(hours=5)) is None
        assert tonight.evening_notice(store, {**prefs, "availability": "sleeping"}, current) is None
        assert tonight.evening_notice(store, {**prefs, "evening_reminder_enabled": False}, current) is None
        store.add(
            "tonight",
            starts_at=tonight.timestamp(current),
            ends_at=tonight.timestamp(current + timedelta(hours=3)),
            status="completed",
        )
        assert tonight.evening_notice(store, prefs, current) is None


def test_quiet_deadline_returns_without_manual_toggle_and_survives_restart(tmp_path):
    directory = tmp_path / "state"
    with client(directory) as http:
        saved = http.patch(
            "/api/preferences",
            json={
                "availability": "sleeping",
                "availability_until": later(hours=1),
                "morning_digest_enabled": True,
            },
        ).json()
        assert saved["availability"] == "sleeping"
    with client(directory) as http:
        source = http.app.state.host.store
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["availability_until"] == saved["availability_until"]
        # Resume after the bounded period with a durable result to include in the digest.
        chat = post(http, "/chats")
        result = source.add(
            "run",
            chat_id=chat["id"],
            project_id=None,
            title="Read APIs",
            origin="user",
            status="completed",
            started_at=now(),
            finished_at=now(),
            summary="Checked 4 APIs.",
        )
        source.set_setting("preferences", {**prefs, "availability_until": later(minutes=-1)})
        state = http.get("/api/state").json()
        assert (
            state["preferences"]["availability"] == "available"
            and state["preferences"]["availability_until"] is None
        )
        assert any(
            item["id"] == result["id"] for group in state["digest"]["projects"] for item in group["items"]
        )


def test_budgeted_plan_ending_before_dispatch_leaves_honest_receipt(tmp_path):
    with client(tmp_path / "db", Research()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")
        store.add("approval", chat_id=chat["id"], project_id=None, title="Earlier review", status="pending")
        plan = post(
            http,
            "/tonight",
            {"instruction": "Check releases", "ends_at": later(hours=1), "chat_id": chat["id"]},
        )
        eventually(lambda: plans(http)[0]["status"] == "queued")
        store.update("tonight", plan["id"], ends_at=later(seconds=-1))
        eventually(lambda: plans(http)[0]["status"] == "expired")
        result = plans(http)[0]
        assert "No work ran" in result["summary"] and result["started_at"] is None
        assert store.get("run", result["run_id"])["summary"] == result["summary"]
        assert http.get("/api/responses/recent").json()[0]["result_run_id"] == result["run_id"]


@pytest.mark.parametrize("stop_method", ["cancel", "deadline"])
def test_configured_review_inherits_deadline_and_can_be_stopped_after_writer_finishes(
    tmp_path, stop_method
):
    class Review(Research):
        async def run_agent(self, *, cancel, **kwargs):
            if kwargs["review"]:
                await cancel.wait()
            result = await super().run_agent(cancel=cancel, **kwargs)
            result["text"] = recommend_review(kwargs["prompt"], result["text"])
            return result

    with client(tmp_path / "db", Review()) as http:
        p = project(http, tmp_path)
        http.patch(
            "/api/projects/" + p["id"],
            json={
                "provider": "codex",
                "reviewer_profiles": [{"name": "Code reviewer", "provider": "codex", "automatic": True}],
            },
        ).raise_for_status()
        plan = post(
            http,
            "/tonight",
            {"instruction": "Summarize the release", "project_id": p["id"], "ends_at": later(hours=1)},
        )
        store = http.app.state.host.store
        review = eventually(
            lambda: next(
                (
                    r
                    for r in store.items("run", chat_id=plan["chat_id"])
                    if r.get("review_of") and r["status"] == "running"
                ),
                None,
            )
        )
        assert review["ends_at"] == plan["ends_at"]
        result = plans(http)[0]
        assert result["status"] == "completed" and result["summary"].startswith("Verified release")
        assert (
            result["review_status"] == "running"
            and result["pending_reviews"] == result["total_reviews"] == 1
        )
        if stop_method == "deadline":
            store.update("run", review["id"], ends_at=later(minutes=-1))
        else:
            post(http, f"/tonight/{plan['id']}/cancel")
        eventually(lambda: store.get("run", review["id"])["status"] == "cancelled")
        result = plans(http)[0]
        assert result["review_status"] == "cancelled" and result["pending_reviews"] == 0
        assert result["status"] == "completed" and result["summary"].startswith("Verified release")
        assert len(store.items("run", review_of=review["review_of"])) == 1
