import asyncio
import json
import re
from datetime import datetime, timedelta

import pytest

from chaathans import agent_runtime, artifacts, goals
from chaathans.store import now
from test_core_api import Runtime, client, eventually, post, project


class GoalAgent(Runtime):
    def __init__(self):
        super().__init__()
        self.hold = False
        self.complete = False

    async def run_agent(self, *, prompt, emit, cancel, **kwargs):
        self.calls.append(kwargs)
        self.prompts.append(prompt)
        await emit({"type": "session", "session_id": "goal-fixture", "steering": False})
        while self.hold and not cancel.is_set():
            await asyncio.sleep(0.02)
        answer = "Local check passed."
        if self.complete:
            answer += "\n" + re.search(r"GOAL COMPLETE [a-f0-9]{32}", prompt)[0]
        await emit({"type": "delta", "text": answer})
        return {"session_id": "goal-fixture", "text": answer}


def goal_state(http, identifier):
    return next(
        g for g in http.get("/api/state").json()["goals"] if g["id"] == identifier
    )


def test_goal_runs_only_in_owner_chat_persists_and_accepts_explicit_evidence(tmp_path):
    root = tmp_path / "workspace"
    first = GoalAgent()
    with client(root, first) as http:
        p = project(http, tmp_path)
        c = post(
            http,
            "/chats",
            {
                "project_id": p["id"],
                "provider": "test",
                "model": "requested",
                "effort": "high",
            },
        )
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {
                "objective": "Finish the solver",
                "criteria": "Oracle has passed",
                "interval_seconds": 60,
            },
        )
        rid = eventually(lambda: goal_state(http, g["id"])["last_run_id"])
        eventually(lambda: http.get("/api/runs/" + rid).json()["status"] == "completed")
        before = goal_state(http, g["id"])
        store = http.app.state.host.store
        packet = json.loads(
            artifacts.read(store.directory, store.get("run", rid)["review_digest"])
        )
        assert (
            packet["request"]
            == "Finish the solver\nAcceptance criteria: Oracle has passed"
        )
        assert before["turns"] == 1 and before["status"] == "active"
        assert (
            first.calls[0]["model"] == "requested"
            and first.calls[0]["effort"] == "high"
        )
        assert "Oracle has passed" in first.prompts[0]
        assert (
            http.post(
                "/api/chats/" + c["id"] + "/goals", json={"objective": "A duplicate"}
            ).status_code
            == 409
        )
        assert (
            http.patch("/api/chats/" + c["id"], json={"archived": True}).status_code
            == 409
        )
        assert post(http, "/goals/" + g["id"] + "/pause")["status"] == "paused"

    second = GoalAgent()
    second.complete = True
    with client(root, second) as http:
        assert goal_state(http, g["id"])["turns"] == 1 and not second.calls
        post(http, "/goals/" + g["id"] + "/resume")
        eventually(lambda: goal_state(http, g["id"])["status"] == "completed")
        final = goal_state(http, g["id"])
        assert (
            final["turns"] == 2
            and final["next_run_at"] is None
            and final["summary"] == "Local check passed."
        )
        assert "Previous checkpoint: Local check passed." in second.prompts[0]
        assert (
            http.post("/api/goals/" + g["id"] + "/resume", json={}).status_code == 409
        )
        detail = http.get("/api/chats/" + c["id"]).json()
        assert all("GOAL COMPLETE" not in m["content"] for m in detail["messages"])
        assert http.patch("/api/chats/" + c["id"], json={"archived": True}).is_success


def test_goal_waits_on_decisions_caps_work_and_cancels_active_checkpoint(tmp_path):
    agent = GoalAgent()
    with client(tmp_path, agent) as http:
        c = post(http, "/chats", {"provider": "test"})
        host = http.app.state.host
        s = host.store
        decision = s.add("approval", chat_id=c["id"], status="pending")
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Run the checks", "max_turns": 1},
        )
        http.portal.call(goals.queue_due, host, now())
        assert not s.items("run", goal_id=g["id"])
        s.update("approval", decision["id"], status="rejected")
        host.wake.set()
        eventually(lambda: goal_state(http, g["id"])["status"] == "paused")
        assert goal_state(http, g["id"])["turns"] == 1
        agent.hold = True
        post(http, "/goals/" + g["id"] + "/resume")
        eventually(lambda: len(agent.calls) == 2)
        rid = goal_state(http, g["id"])["last_run_id"]
        assert post(http, "/goals/" + g["id"] + "/cancel")["status"] == "cancelled"
        eventually(lambda: http.get("/api/runs/" + rid).json()["status"] == "cancelled")
        assert goal_state(http, g["id"])["status"] == "cancelled"
        assert http.post("/api/runs/" + rid + "/retry", json={}).status_code == 409


def test_interrupted_goal_uses_one_later_checkpoint_and_incorporates_review(tmp_path):
    agent = GoalAgent()
    with client(tmp_path, agent) as http:
        host = http.app.state.host
        s = host.store
        host.draining = True
        c = post(http, "/chats", {"provider": "test"})
        g = post(http, "/chats/" + c["id"] + "/goals", {"objective": "Test restart"})
        http.portal.call(goals.queue_due, host, now())
        run = s.items("run", goal_id=g["id"])[0]
        s.update("run", run["id"], status="running")
        host.finish(run, "interrupted", "Host stopped")
        before = goal_state(http, g["id"])
        assert before["status"] == "active" and before["next_run_at"]
        http.portal.call(goals.queue_due, host, now())
        assert len(s.items("run", goal_id=g["id"])) == 1
        review = s.add(
            "message",
            chat_id=c["id"],
            role="assistant",
            content="Check jobs with cyclic prerequisites.",
        )
        s.add(
            "run",
            chat_id=c["id"],
            status="completed",
            review_of=run["id"],
            final_message_id=review["id"],
            reviewer_name="Peer",
        )
        after = (
            datetime.fromisoformat(before["next_run_at"]) + timedelta(seconds=1)
        ).isoformat()
        http.portal.call(goals.queue_due, host, after)
        http.portal.call(goals.queue_due, host, after)
        rows = s.items("run", goal_id=g["id"])
        assert len(rows) == 2
        msg = goals.prompt(s, s.get("goal", g["id"]), rows[-1])
        assert "Host stopped" in msg and "cyclic prerequisites" in msg


@pytest.mark.parametrize("name,expected", [("Fable 5.2", "fable"), ("Fable 5.1", None)])
def test_selects_claude_alias_only_for_exact_live_version(name, expected):
    options = [
        {
            "id": "model",
            "category": "model",
            "currentValue": "default",
            "options": [{"value": "fable", "name": name}],
        }
    ]

    class Adapter:
        async def request(self, method, args):
            assert method == "session/set_config_option"
            assert args["value"] == expected
            return {"configOptions": [{**options[0], "currentValue": args["value"]}]}

    action = agent_runtime.configure(
        Adapter(), "test-session", options, "claude-fable-5-2", None
    )
    if expected:
        assert asyncio.run(action)[0]["currentValue"] == expected
    else:
        with pytest.raises(agent_runtime.AgentError, match="cannot use model"):
            asyncio.run(action)


def test_goal_honors_overrides_and_inherits_the_default_agent_model_only(tmp_path):
    class TwoAgents(GoalAgent):
        def providers(self):
            return [
                {"id": "test", "available": True},
                {"id": "alternate", "available": True},
            ]

    agent = TwoAgents()
    with client(tmp_path / "workspace", agent) as http:
        assert http.patch(
            "/api/preferences", json={"model": "first-model", "effort": "high"}
        ).is_success
        p = project(http, tmp_path)
        assert http.patch(
            "/api/projects/" + p["id"], json={"provider": "test"}
        ).is_success
        for configuration, expected in (
            ({}, ("test", "first-model", "high")),
            ({"provider": "alternate"}, ("alternate", None, None)),
            (
                {"provider": "alternate", "model": "second-model", "effort": "low"},
                ("alternate", "second-model", "low"),
            ),
        ):
            c = post(http, "/chats", {"project_id": p["id"]})
            if configuration:
                g = post(
                    http,
                    "/chats/" + c["id"] + "/messages",
                    {"content": "/goal Check input", **configuration},
                )["goal"]
            else:
                g = post(
                    http, "/chats/" + c["id"] + "/goals", {"objective": "Check input"}
                )
            rid = eventually(lambda: goal_state(http, g["id"])["last_run_id"])
            eventually(
                lambda: http.get("/api/runs/" + rid).json()["status"] == "completed"
            )
            run = http.get("/api/runs/" + rid).json()
            assert (
                tuple(run.get(k) for k in ("provider", "model", "effort")) == expected
            )
            post(http, "/goals/" + g["id"] + "/cancel")


def test_paused_goal_blocks_reparenting_and_can_resume_after_project_reopen(tmp_path):
    agent = GoalAgent()
    root = tmp_path / "data"
    with client(root, agent) as http:
        p = project(http, tmp_path)
        c = post(http, "/chats", {"project_id": p["id"]})
        g = post(
            http, "/chats/" + c["id"] + "/goals", {"objective": "Keep project context"}
        )
        rid = eventually(lambda: goal_state(http, g["id"])["last_run_id"])
        eventually(lambda: http.get("/api/runs/" + rid).json()["status"] == "completed")
        assert http.delete("/api/projects/" + p["id"]).status_code == 409
        post(http, "/goals/" + g["id"] + "/pause")
        assert (
            http.patch("/api/chats/" + c["id"], json={"project_id": None}).status_code
            == 409
        )
        assert http.delete("/api/projects/" + p["id"]).is_success
        assert not any(
            row["id"] == g["id"] for row in http.get("/api/state").json()["goals"]
        )
        restored = post(http, "/projects", {"path": p["path"]})
        assert restored["id"] == p["id"]
        assert goal_state(http, g["id"])["status"] == "paused"
        post(http, "/goals/" + g["id"] + "/resume")
        eventually(lambda: goal_state(http, g["id"])["turns"] == 2)


def test_goal_pause_cancels_queued_child_and_denies_new_helpers(tmp_path):
    from chaathans import peers

    with client(tmp_path, GoalAgent()) as http:
        host = http.app.state.host
        s = host.store
        host.draining = True
        c = post(http, "/chats")
        g = post(
            http, "/chats/" + c["id"] + "/goals", {"objective": "Check nested work"}
        )
        http.portal.call(goals.queue_due, host, now())
        writer = s.items("run", goal_id=g["id"])[0]
        child = s.add(
            "run",
            chat_id=c["id"],
            review_of=writer["id"],
            helper_of=writer["id"],
            origin="helper",
            status="queued",
            title="Peer",
        )
        post(http, "/goals/" + g["id"] + "/pause")
        assert s.get("run", writer["id"])["status"] == "cancelled"
        assert s.get("run", child["id"])["status"] == "cancelled"
        assert (
            "no longer active"
            in http.portal.call(peers.ask, host, writer, {"question": "anything"})[
                "error"
            ]
        )


def test_closing_goal_allows_imported_chat_to_remap_native_continuation(tmp_path):
    from test_native_history import HistoryRuntime

    source = tmp_path / "original"
    source.mkdir()
    with client(tmp_path / "workspace", HistoryRuntime(source)) as http:
        imported = post(
            http,
            "/providers/test/sessions/import",
            {"session_id": "one", "use_session_folder": True},
        )
        assert imported["can_resume"]
        endpoint = "/api/chats/" + imported["chat_id"]
        original = http.get(endpoint).json()["project_id"]
        goal = post(
            http,
            "/chats/" + imported["chat_id"] + "/goals",
            {"objective": "Check imported work"},
        )
        run = eventually(lambda: goal_state(http, goal["id"])["last_run_id"])
        eventually(lambda: http.get("/api/runs/" + run).json()["status"] == "completed")
        assert http.patch(endpoint, json={"project_id": None}).status_code == 409
        post(http, "/goals/" + goal["id"] + "/complete")
        moved = http.patch(endpoint, json={"project_id": None}).json()
        assert (
            moved["project_id"] is None
            and moved["native_import"]["destination"] == "standalone"
        )
        assert moved["native_import"]["can_resume"] is False
        restored = http.patch(endpoint, json={"project_id": original}).json()
        assert restored["native_import"]["destination"] == "project"
        assert restored["native_import"]["can_resume"] is True


def test_sleeping_goal_keeps_questions_across_restart_without_using_a_worker(tmp_path):
    class AskingGoal(GoalAgent):
        async def run_agent(self, *, prompt, ask, emit, **kwargs):
            await emit({"type": "session", "session_id": "question-session"})
            if "safe policy" not in prompt:
                await ask(
                    {
                        "message": "Choose the policy",
                        "requestedSchema": {"type": "object"},
                    }
                )
            return {
                "text": "Used the safe policy.\n"
                + re.search(r"GOAL COMPLETE [a-f0-9]{32}", prompt)[0],
                "session_id": "question-session",
            }

    directory = tmp_path / "state"
    with client(directory, AskingGoal()) as http:
        assert http.patch(
            "/api/preferences", json={"availability": "sleeping"}
        ).is_success
        chat = post(http, "/chats")
        goal = post(
            http, "/chats/" + chat["id"] + "/goals", {"objective": "Choose a policy"}
        )
        rid = eventually(lambda: goal_state(http, goal["id"])["last_run_id"])
        eventually(lambda: http.get("/api/runs/" + rid).json().get("detached"))
        eventually(lambda: rid not in http.app.state.host.active)
        assert goal_state(http, goal["id"])["turns"] == 1
    with client(directory, AskingGoal()) as http:
        run = http.get("/api/runs/" + rid).json()
        assert run["status"] == "waiting" and run["detached"]
        result = post(
            http,
            "/runs/" + rid + "/answer",
            {"question_id": run["question"]["id"], "values": {"policy": "safe policy"}},
        )
        assert result["resumed"]
        eventually(lambda: goal_state(http, goal["id"])["status"] == "completed")
        assert goal_state(http, goal["id"])["turns"] == 1


def test_completion_requires_written_evidence_and_an_owner_decision(tmp_path):
    agent = GoalAgent()
    with client(tmp_path, agent) as http:
        host = http.app.state.host
        host.draining = True
        s = host.store
        chat = post(http, "/chats")
        g = post(
            http, "/chats/" + chat["id"] + "/goals", {"objective": "Verify the change"}
        )
        for evidence, needs_owner in [
            ("", False),
            ("Checks passed.", True),
            ("Checks passed.", False),
        ]:
            s.update("goal", g["id"], next_run_at=now())
            http.portal.call(goals.queue_due, host, now())
            run = s.items("run", goal_id=g["id"])[-1]
            message = s.add(
                "message",
                run_id=run["id"],
                chat_id=chat["id"],
                role="assistant",
                content=evidence + "\n" + f"GOAL COMPLETE {g['id']}",
            )
            if needs_owner:
                decision = s.add("approval", chat_id=chat["id"], status="pending")
            host.finish(
                run,
                "completed",
                message["content"][:200],
                final_message_id=message["id"],
            )
            result = s.get("goal", g["id"])
            assert result["status"] == (
                "completed" if evidence and not needs_owner else "active"
            )
            assert "GOAL COMPLETE" not in s.get("run", run["id"])["summary"]
            assert "GOAL COMPLETE" not in s.events(run["id"])[-1]["text"]
            if needs_owner:
                s.update("approval", decision["id"], status="rejected")


def test_goal_sees_owner_requirements_after_switching_native_model(tmp_path):
    agent = GoalAgent()
    with client(tmp_path / "data", agent) as http:
        c = post(http, "/chats", {"provider": "test", "model": "first"})
        sent = post(
            http,
            "/chats/" + c["id"] + "/messages",
            {"content": "Preserve the original Unicode labels."},
        )
        eventually(
            lambda: (
                http.get("/api/runs/" + sent["run"]["id"]).json()["status"]
                == "completed"
            )
        )
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Finish checking the file", "model": "second"},
        )
        goal_run = eventually(lambda: goal_state(http, g["id"])["last_run_id"])
        eventually(
            lambda: http.get("/api/runs/" + goal_run).json()["status"] == "completed"
        )
        assert "Preserve the original Unicode labels." in agent.prompts[-1]
        assert "historical context" in agent.prompts[-1]
        assert http.get("/api/runs/" + goal_run).json()["handoff"]["turn_ids"] == [
            sent["run"]["id"]
        ]


def test_restart_does_not_dispatch_stale_goal_or_background_review_after_owner_stop(
    tmp_path,
):
    agent = GoalAgent()
    root = tmp_path / "store"
    with client(root, agent) as http:
        host = http.app.state.host
        host.draining = True
        s = host.store
        c = post(http, "/chats")
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Check the current project"},
        )
        http.portal.call(goals.queue_due, host, now())
        parent = s.items("run", goal_id=g["id"])[0]
        review = s.add(
            "run",
            chat_id=c["id"],
            review_of=parent["id"],
            auto_review=True,
            status="queued",
            summary="",
            title="Review",
            started_at=None,
        )
        # Model process crashed after saving the owner's stop but before cancelling queued work.
        s.update("goal", g["id"], status="cancelled", next_run_at=None)
    with client(root, agent) as http:
        eventually(
            lambda: all(
                http.get("/api/runs/" + r["id"]).json()["status"] == "cancelled"
                for r in (parent, review)
            )
        )
        assert not agent.calls


def test_explicit_unavailable_agent_pauses_goal_and_retry_uses_connected_agent(
    tmp_path,
):
    class Connection(GoalAgent):
        connected = False

        def providers(self):
            return [
                {"id": "unavailable", "available": self.connected},
                {"id": "signed-in", "available": True},
            ]

    agent = Connection()
    with client(tmp_path, agent) as http:
        c = post(http, "/chats")
        assert (
            http.post(
                "/api/chats/" + c["id"] + "/goals",
                json={"objective": "Check the file", "provider": "custom-lab"},
            ).status_code
            == 422
        )
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Choose the file", "provider": "unavailable"},
        )
        eventually(lambda: goal_state(http, g["id"])["status"] == "paused")
        previous = goal_state(http, g["id"])["last_run_id"]
        assert (
            http.get("/api/runs/" + previous).json()["status"] == "blocked"
            and not agent.calls
        )
        agent.connected = True
        agent.complete = True
        post(http, "/runs/" + previous + "/retry")
        eventually(lambda: goal_state(http, g["id"])["status"] == "completed")
        final = goal_state(http, g["id"])
        assert final["turns"] == 2 and final["completed_by"] == "agent"
        assert (
            http.get("/api/runs/" + final["last_run_id"]).json()["provider"]
            == "unavailable"
        )


def test_workspace_poll_returns_latest_goal_while_chat_keeps_its_history(tmp_path):
    with client(tmp_path, GoalAgent()) as http:
        host = http.app.state.host
        host.draining = True
        c = post(http, "/chats")
        one = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "First useful objective"},
        )
        assert (
            http.get("/api/chats/" + c["id"]).json()["title"]
            == "First useful objective"
        )
        post(http, "/goals/" + one["id"] + "/complete")
        two = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Second useful objective"},
        )
        assert (
            http.get("/api/chats/" + c["id"]).json()["title"]
            == "First useful objective"
        )
        state = http.get("/api/state", headers={"X-Chaathans-View": "summary"}).json()
        assert [g["id"] for g in state["goals"]] == [two["id"]]
        assert [
            g["id"] for g in http.get("/api/chats/" + c["id"] + "/goals").json()
        ] == [one["id"], two["id"]]
        assert {g["id"] for g in http.get("/api/state").json()["goals"]} == {
            one["id"],
            two["id"],
        }


def test_interrupted_attempt_keeps_late_peer_finding_with_earlier_progress(tmp_path):
    with client(tmp_path, GoalAgent()) as http:
        host = http.app.state.host
        host.draining = True
        store = host.store
        chat = post(http, "/chats")
        goal = post(
            http,
            "/chats/" + chat["id"] + "/goals",
            {"objective": "Verify the scheduling solver"},
        )

        def queue():
            store.update("goal", goal["id"], next_run_at=now())
            http.portal.call(goals.queue_due, host, now())
            return store.items("run", goal_id=goal["id"])[-1]

        done = queue()
        answer = store.add(
            "message",
            role="assistant",
            run_id=done["id"],
            chat_id=chat["id"],
            content="Baseline optimizer passed.",
        )
        host.finish(done, "completed", answer["content"], final_message_id=answer["id"])
        crashed = queue()
        finding = store.add(
            "message",
            role="assistant",
            chat_id=chat["id"],
            content="Test a disjoint room before pruning.",
        )
        store.add(
            "run",
            status="completed",
            review_of=crashed["id"],
            helper_of=crashed["id"],
            final_message_id=finding["id"],
            reviewer_name="Fable",
            chat_id=chat["id"],
        )
        host.finish(
            crashed, "interrupted", "The host stopped before this turn finished."
        )
        resumed = queue()
        handoff = goals.prompt(store, store.get("goal", goal["id"]), resumed)
        assert "Baseline optimizer passed." in handoff
        assert "Most recent attempt (interrupted)" in handoff
        assert "Fable: Test a disjoint room before pruning." in handoff

        host.finish(resumed, "interrupted", "Crashed before model discovery returned.")
        retried = queue()
        handoff = goals.prompt(store, store.get("goal", goal["id"]), retried)
        assert "Crashed before model discovery returned." in handoff
        assert "Fable: Test a disjoint room before pruning." in handoff

        progress = store.add(
            "message", role="assistant", run_id=retried["id"],
            chat_id=chat["id"], content="Verified the disjoint-room case.",
        )
        host.finish(retried, "completed", progress["content"], final_message_id=progress["id"])
        following = queue()
        handoff = goals.prompt(store, store.get("goal", goal["id"]), following)
        assert "Verified the disjoint-room case." in handoff
        assert "Fable: Test a disjoint room before pruning." not in handoff


class SlowStop(GoalAgent):
    def __init__(self):
        super().__init__()
        self.release = False

    async def run_agent(self, *, prompt, emit, **kwargs):
        self.calls.append(kwargs)
        await emit({"type": "session", "session_id": "slow-stop"})
        if len(self.calls) == 1:
            while not self.release:
                await asyncio.sleep(0.01)
        return {
            "text": "Verified evidence.\n"
            + re.search(r"GOAL COMPLETE [a-f0-9]{32}", prompt)[0],
            "session_id": "slow-stop",
        }


def test_immediate_resume_ignores_the_winding_down_checkpoint(tmp_path):
    agent = SlowStop()
    with client(tmp_path, agent) as http:
        c = post(http, "/chats")
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Continue after a quick pause"},
        )
        eventually(lambda: agent.calls)
        old = goal_state(http, g["id"])["last_run_id"]
        post(http, "/goals/" + g["id"] + "/pause")
        post(http, "/goals/" + g["id"] + "/resume")
        assert http.get("/api/runs/" + old).json()["stop_requested"]
        agent.release = True
        eventually(lambda: goal_state(http, g["id"])["status"] == "completed")
        assert goal_state(http, g["id"])["turns"] == 2
        assert http.get("/api/runs/" + old).json()["status"] == "cancelled"


def test_new_pending_decision_holds_already_queued_checkpoint(tmp_path):
    agent = GoalAgent()
    with client(tmp_path, agent) as http:
        host = http.app.state.host
        host.draining = True
        chat = post(http, "/chats")
        g = post(
            http,
            "/chats/" + chat["id"] + "/goals",
            {"objective": "Hold for a new decision"},
        )
        http.portal.call(goals.queue_due, host, now())
        run = host.store.items("run", goal_id=g["id"])[0]
        dec = host.store.add("approval", chat_id=chat["id"], status="pending")

        async def tick():
            host.draining = False
            host.wake.set()
            await asyncio.sleep(0.05)

        http.portal.call(tick)
        assert (
            http.get("/api/runs/" + run["id"]).json()["status"] == "queued"
            and not agent.calls
        )
        owner = post(
            http,
            "/chats/" + chat["id"] + "/messages",
            {"content": "Explain the pending review."},
        )["run"]
        eventually(
            lambda: http.get("/api/runs/" + owner["id"]).json()["status"] == "completed"
        )
        assert http.get("/api/runs/" + run["id"]).json()["status"] == "queued"
        host.store.update("approval", dec["id"], status="rejected")
        host.wake.set()
        eventually(
            lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed"
        )


def test_acknowledged_stop_is_durable_before_the_native_agent_returns(tmp_path):
    import sqlite3

    agent = SlowStop()
    copy = tmp_path / "recovered"
    copy.mkdir()
    with client(tmp_path / "live", agent) as http:
        c = post(http, "/chats")
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Stop during a slow run"},
        )
        eventually(lambda: agent.calls)
        rid = goal_state(http, g["id"])["last_run_id"]
        post(http, "/runs/" + rid + "/cancel")
        assert goal_state(http, g["id"])["status"] == "paused"
        assert http.get("/api/runs/" + rid).json()["status"] == "running"
        with sqlite3.connect(copy / "workspace.sqlite3") as dest:
            http.app.state.host.store.db.backup(dest)
        agent.release = True
    replacement = GoalAgent()
    with client(copy, replacement) as http:
        assert goal_state(http, g["id"])["status"] == "paused"
        assert http.get("/api/runs/" + rid).json()["status"] == "cancelled"
        assert not replacement.calls
        before = goal_state(http, g["id"])
        assert before["next_run_at"] is None and before["turns"] == 1


@pytest.mark.parametrize("action,restart", [("pause", True), ("cancel", False)])
def test_goal_stop_recovers_saved_questions_after_the_state_commit(
    tmp_path, monkeypatch, action, restart
):
    path = tmp_path / "data"
    with client(path, GoalAgent()) as http:
        host = http.app.state.host
        host.draining = True
        chat = post(http, "/chats")
        g = post(
            http,
            "/chats/" + chat["id"] + "/goals",
            {"objective": "Check saved questions"},
        )
        http.portal.call(goals.queue_due, host, now())
        run = host.store.items("run", goal_id=g["id"])[0]
        host.store.update(
            "run",
            run["id"],
            status="waiting",
            detached=True,
            question={"id": "saved", "message": "Continue?"},
        )
        with monkeypatch.context() as patch:
            patch.setattr(goals, "cancel_marked", lambda *_: None)
            post(http, "/goals/" + g["id"] + "/" + action)
        assert host.store.get("run", run["id"])["stop_requested"]
        if not restart:
            post(http, "/goals/" + g["id"] + "/" + action)
            assert host.store.get("run", run["id"])["status"] == "cancelled"
    with client(path, GoalAgent()) as http:
        row = http.get("/api/runs/" + run["id"]).json()
        assert row["status"] == "cancelled" and not row["question"]
        assert http.patch(
            "/api/chats/" + chat["id"], json={"archived": True}
        ).is_success


def test_checkpoint_limit_stops_a_helper_still_working_after_a_poll(
    tmp_path, monkeypatch
):
    from chaathans import peers

    monkeypatch.setattr(peers, "PEER_POLL_SECONDS", 0.03)

    class PerformingReview(GoalAgent):
        def providers(self):
            return [
                {"id": "writer", "available": True},
                {"id": "peer", "available": True, "review": True},
            ]

        async def run_agent(self, *, provider, emit, prompt, cancel, **kwargs):
            await emit({"type": "session", "session_id": provider})
            if provider == "peer":
                while not cancel.is_set():
                    await asyncio.sleep(0.015)
                return {"text": "The helper stopped.", "session_id": "peer"}
            result = await emit(
                {
                    "type": "helper_request",
                    "arguments": {
                        "profile": "Reviewer",
                        "question": "Check the declaration",
                    },
                }
            )
            assert result["status"] == "running"
            return {
                "text": "Tentative checks.\n"
                + re.search(r"GOAL COMPLETE [a-f0-9]{32}", prompt)[0],
                "session_id": "writer",
            }

    with client(tmp_path, PerformingReview()) as http:
        assert http.patch(
            "/api/preferences",
            json={
                "provider": "writer",
                "reviewer_profiles": [{"name": "Reviewer", "provider": "peer"}],
            },
        ).is_success
        c = post(http, "/chats")
        g = post(
            http,
            "/chats/" + c["id"] + "/goals",
            {"objective": "Verify with a helper", "max_turns": 1},
        )
        eventually(lambda: goal_state(http, g["id"])["status"] == "paused")
        parent = goal_state(http, g["id"])["last_run_id"]
        helper = eventually(
            lambda: next(
                (
                    r
                    for r in http.app.state.host.store.items("run", chat_id=c["id"])
                    if r.get("helper_of") == parent
                ),
                None,
            )
        )
        eventually(
            lambda: (
                http.get("/api/runs/" + helper["id"]).json()["status"] == "cancelled"
            )
        )
        assert "Checkpoint limit reached" in goal_state(http, g["id"])["summary"]
