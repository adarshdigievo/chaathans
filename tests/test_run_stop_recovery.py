import re
import sqlite3

import pytest
from test_core_api import client, eventually, post
from test_goals import GoalAgent, goal_state
from test_peer_tasks import PeerRuntime

from chaathans import goals


def test_pausing_a_sleeping_goal_before_its_question_detaches(tmp_path, monkeypatch):
    class AskOnce(GoalAgent):
        async def run_agent(self, *, prompt, ask, **kwargs):
            if not self.prompts:
                self.prompts.append(prompt)
                await ask({"message": "Which source should I use?"})
            return {
                "text": "Verified the source.\n"
                + re.search(r"GOAL COMPLETE [a-f0-9]{32}", prompt)[0]
            }

    with client(tmp_path, AskOnce()) as http:
        host = http.app.state.host
        defer = host.defer_question

        def pause_after_defer(identifier):
            defer(identifier)
            goal_id = host.store.get("run", identifier)["goal_id"]
            goals.transition(host, goal_id, "pause")

        monkeypatch.setattr(host, "defer_question", pause_after_defer)
        http.patch(
            "/api/preferences", json={"availability": "sleeping"}
        ).raise_for_status()
        chat = post(http, "/chats")
        goal = post(
            http, f"/chats/{chat['id']}/goals", {"objective": "Verify a source"}
        )
        eventually(lambda: goal_state(http, goal["id"])["status"] == "paused")
        run_id = goal_state(http, goal["id"])["last_run_id"]
        eventually(lambda: run_id not in host.active)
        run = http.get(f"/api/runs/{run_id}").json()
        assert (run["status"], run["question"]) == ("cancelled", None)
        post(http, f"/goals/{goal['id']}/resume")
        eventually(lambda: goal_state(http, goal["id"])["status"] == "completed")
        assert goal_state(http, goal["id"])["turns"] == 2


def test_crash_immediately_after_stopping_writer_and_questioning_peer(tmp_path):
    class QuestioningPeer(PeerRuntime):
        async def run_agent(self, *, provider, ask, emit, **kwargs):
            self.calls.append(provider)
            if provider == "reader":
                await ask(
                    {"message": "Which file?", "requestedSchema": {"type": "object"}}
                )
            else:
                await emit(
                    {
                        "type": "helper_request",
                        "arguments": {"profile": "Docs", "question": "Check docs"},
                    }
                )
            return {"text": "Finished", "session_id": provider}

    recovered = tmp_path / "recovered"
    recovered.mkdir()
    with client(tmp_path / "live", QuestioningPeer()) as http:
        host = http.app.state.host
        http.patch(
            "/api/preferences",
            json={
                "provider": "writer",
                "reviewer_profiles": [{"name": "Docs", "provider": "reader"}],
            },
        ).raise_for_status()
        chat = post(http, "/chats")
        writer = post(
            http, f"/chats/{chat['id']}/messages", {"content": "Check docs with a peer"}
        )["run"]
        peer = eventually(
            lambda: next(
                (
                    r
                    for r in host.store.items("run", helper_of=writer["id"])
                    if r.get("question")
                ),
                None,
            )
        )

        def stop_and_capture():
            # Snapshot in the same event-loop callback before either task can unwind.
            host.cancel(writer["id"])
            assert all(
                identifier in host.active for identifier in (writer["id"], peer["id"])
            )
            with sqlite3.connect(recovered / "workspace.sqlite3") as dest:
                host.store.db.backup(dest)

        http.portal.call(stop_and_capture)

    replacement = QuestioningPeer()
    with client(recovered, replacement) as http:
        restored = [http.get(f"/api/runs/{row['id']}").json() for row in (writer, peer)]
        assert [(r["status"], r.get("question")) for r in restored] == [
            ("cancelled", None),
            ("cancelled", None),
        ]
        assert (
            http.post(
                f"/api/runs/{peer['id']}/answer",
                json={"question_id": peer["question"]["id"], "values": {}},
            ).status_code
            == 409
        )
        assert not replacement.calls


def test_failed_stop_transaction_leaves_both_questions_active(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        host = http.app.state.host
        chat = post(http, "/chats")
        base = {
            "chat_id": chat["id"],
            "status": "waiting",
            "detached": True,
            "question": {"id": "form", "message": "Continue?"},
        }
        writer = host.store.add("run", origin="user", **base)
        peer = host.store.add(
            "run",
            origin="helper",
            helper_of=writer["id"],
            review_of=writer["id"],
            **base,
        )
        original_update = host.store.update

        def fail_second_mark(kind, identifier, **changes):
            if identifier == peer["id"] and changes.get("stop_requested"):
                raise sqlite3.OperationalError("fixture write failure")
            return original_update(kind, identifier, **changes)

        with monkeypatch.context() as patch:
            patch.setattr(host.store, "update", fail_second_mark)
            with pytest.raises(sqlite3.OperationalError, match="fixture write failure"):
                host.cancel(writer["id"])

        for row in (writer, peer):
            current = host.store.get("run", row["id"])
            assert (
                current["status"] == "waiting"
                and current["question"] == base["question"]
            )
            assert not current.get("stop_requested")
