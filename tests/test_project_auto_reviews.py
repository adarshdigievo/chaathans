import json
import sys
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pytest

from test_core_api import Runtime, client, eventually, post, recommend_review, project
from test_core_orchestration import done


class ReviewRuntime(Runtime):
    def providers(self):
        from chaathans import copilot_adapter

        with patch.object(copilot_adapter, "_account_status", return_value=("installed", {"login": "fixture"})):
            copilot = copilot_adapter.provider_status(sys.executable)
        return [{"id": "codex", "available": True}, {"id": "claude", "available": True}, copilot]

    async def run_agent(self, *, emit, ask, on_steer_ready, **kwargs):
        self.calls.append(kwargs)
        await emit({"type": "session", "session_id": kwargs["session_key"]})
        if kwargs["review"]:
            return {"text": "Local review completed.", "session_id": kwargs["session_key"]}
        if kwargs["prompt"].endswith("Write the release note"):
            async def steer(text):
                self.steered.append(text)
                return True

            await on_steer_ready(steer)
            await ask({"message": "Which release?", "requestedSchema": {"type": "object"}})
        return {"text": recommend_review(kwargs["prompt"], "Finished."), "session_id": kwargs["session_key"]}


def config(name, provider, model):
    return {"name": name, "provider": provider, "model": model, "effort": "high", "automatic": True}


def test_one_off_reviewer_routes_the_shared_model_to_the_selected_connector(tmp_path):
    runtime = ReviewRuntime()
    with client(tmp_path / "data", runtime) as http:
        profile = {"name": "Independent", "provider": "copilot", "model": "shared-sonnet", "automatic": False}
        http.patch("/api/preferences", json={"provider": "claude", "model": "shared-sonnet",
                                            "reviewer_profiles": [profile]}).raise_for_status()
        chat = post(http, "/chats", {"title": "Check rounding"})
        writer = done(http, post(http, "/chats/" + chat["id"] + "/messages", {"content": "Check rounding"})["run"])
        path = "/runs/" + writer["id"] + "/review"
        assert len(runtime.calls) == 1
        peer = done(http, post(http, path, {"profile": "Independent"}))
        assert (peer["provider"], peer["model"], peer["effort"], peer["review_of"]) == (
            "copilot", "shared-sonnet", None, writer["id"])
        assert runtime.calls[1]["session_key"] != runtime.calls[0]["session_key"]
        custom = done(http, post(http, path, {"provider": "claude", "model": "shared-sonnet"}))
        assert custom["id"] != peer["id"] and runtime.calls[2]["provider"] == "claude"
        assert [c["review"] for c in runtime.calls] == [False, True, True]


@pytest.mark.parametrize(
    ("writer", "writer_model", "reviewer", "review_model"),
    [("codex", "astra", "claude", "opus"), ("claude", "opus", "codex", "astra"),
     ("claude", "sonnet", "copilot", "sonnet")],
)
def test_project_review_uses_corrected_request_and_excludes_queued_message(
    tmp_path, writer, writer_model, reviewer, review_model
):
    runtime = ReviewRuntime()
    with client(tmp_path / "data", runtime) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [config("Workspace default", writer, "other")]})
        p = project(http, tmp_path)
        http.patch("/api/projects/" + p["id"], json={"provider": writer, "model": writer_model,
                   "reviewer_profiles": [config("Project reviewer", reviewer, review_model)]}).raise_for_status()
        chat = post(http, "/chats", {"project_id": p["id"]})
        path = "/chats/" + chat["id"] + "/messages"
        first = post(http, path, {"content": "Write the release note", "mode": "steer"})["run"]
        question = eventually(lambda: http.get("/api/runs/" + first["id"]).json().get("question"))
        post(http, path, {"content": "Include only fixed regressions.", "mode": "steer"})
        linked = post(http, "/chats", {"title": "Launch requirements"})
        store = http.app.state.host.store
        store.add("message", chat_id=linked["id"], role="user", content="Announce the ARM installer first.")
        second = post(http, path, {"content": "Prepare a separate announcement.", "mode": "queue",
                                    "context_chat_ids": [linked["id"]]})["run"]
        store.add("message", chat_id=linked["id"], role="user", content="Later revision to the launch plan.")
        post(http, "/runs/" + first["id"] + "/answer", {"question_id": question["id"], "values": {"release": "2.1"}})
        done(http, second)

        def reviews():
            return [r for r in http.get("/api/chats/" + chat["id"]).json()["runs"] if r.get("review_of")]

        eventually(lambda: len(reviews()) == 2 and all(r["status"] == "completed" for r in reviews()))
        assert len(runtime.calls) == 4
        for run in (first, second):
            row = next(r for r in reviews() if r["review_of"] == run["id"])
            assert (row["provider"], row["model"], row["effort"], row["review_requester"]) == (
                reviewer, review_model, "high", "configuration"
            )
            call = next(c for c in runtime.calls if c["session_key"] == row["session_key"])
            assert (call["provider"], call["model"], call["review"]) == (reviewer, review_model, True)
            payload = json.loads(Path(call["cwd"], "review.json").read_text())
            assert payload["writer_run_id"] == run["id"] and payload["model"] == writer_model
            if run["id"] == first["id"]:
                assert payload["request"] == "Write the release note"
                assert payload["user_updates"] == [
                    {"mode": "steer", "content": "Include only fixed regressions."},
                    {"mode": "answer", "question": "Which release?", "content": "2.1"},
                ]
                assert "Include only fixed regressions." in call["prompt"]
                assert "Which release?" in call["prompt"] and "2.1" in call["prompt"]
                assert "Prepare a separate announcement." not in call["prompt"]
                assert "selected_chat_context" not in payload
            else:
                assert "Include only fixed regressions." not in call["prompt"]
                assert payload["selected_chat_context"] == second["context"]
                assert "Announce the ARM installer first." in call["prompt"]
                assert "Later revision to the launch plan." not in call["prompt"]


def test_disabling_queued_project_policy_avoids_automatic_call_but_allows_manual_retry(tmp_path):
    runtime = ReviewRuntime()
    with client(tmp_path / "data", runtime) as http:
        http.patch("/api/preferences", json={"background_daily_limit": 1}).raise_for_status()
        p = project(http, tmp_path)
        project_path = "/api/projects/" + p["id"]
        automatic = config("Project reviewer", "claude", "opus")
        http.patch(project_path, json={"reviewer_profiles": [automatic]}).raise_for_status()
        chat = post(http, "/chats", {"project_id": p["id"], "provider": "codex"})
        path = "/chats/" + chat["id"] + "/messages"

        def review_of(writer):
            return next(r for r in http.get("/api/chats/" + chat["id"]).json()["runs"] if r.get("review_of") == writer["id"])

        first = done(http, post(http, path, {"content": "First task"})["run"])
        done(http, review_of(first))
        second = done(http, post(http, path, {"content": "Second task"})["run"])
        queued = review_of(second)
        assert queued["status"] == "queued"
        http.patch(project_path, json={"reviewer_profiles": []}).raise_for_status()
        http.patch("/api/preferences", json={"background_daily_limit": 0}).raise_for_status()
        result = eventually(lambda: row if (row := http.get("/api/runs/" + queued["id"]).json())["status"]
                            in {"completed", "cancelled"} else None)
        assert result["status"] == "cancelled" and result["started_at"] is None
        assert sum(c["review"] for c in runtime.calls) == 1
        retry = post(http, "/runs/" + queued["id"] + "/retry")
        assert done(http, retry)["review_requester"] == "user"
        assert sum(c["review"] for c in runtime.calls) == 2


@pytest.mark.parametrize("owner_confirmed", [False, True])
def test_changed_project_policy_during_catalog_lookup(tmp_path, owner_confirmed):
    discovering = Event()
    release = Event()

    class GatedReview(ReviewRuntime):
        def providers(self):
            if len(self.calls) == 1:
                discovering.set()
                assert release.wait(5)
            return super().providers()

    runtime = GatedReview()
    with client(tmp_path / "data", runtime) as http:
        p = project(http, tmp_path)
        policy = config("Project reviewer", "claude", "opus")
        project_path = "/api/projects/" + p["id"]
        http.patch(project_path, json={"reviewer_profiles": [policy]}).raise_for_status()
        chat = post(http, "/chats", {"project_id": p["id"], "provider": "codex"})
        path = "/chats/" + chat["id"] + "/messages"
        writer = post(http, path, {"content": "First task"})["run"]
        try:
            assert discovering.wait(4)
            row = next(r for r in http.get("/api/chats/" + chat["id"]).json()["runs"] if r.get("review_of") == writer["id"])
            if owner_confirmed:
                confirmed = post(http, "/runs/" + writer["id"] + "/review", {"profile": policy["name"]})
                assert confirmed["id"] == row["id"]
            http.patch(project_path, json={"reviewer_profiles": [{**policy, "model": "sonnet"}]}).raise_for_status()
        finally:
            release.set()
        target = "completed" if owner_confirmed else "cancelled"
        eventually(lambda: http.get("/api/runs/" + row["id"]).json()["status"] == target)
        second = done(http, post(http, path, {"content": "Second task"})["run"])
        next_review = next(r for r in http.get("/api/chats/" + chat["id"]).json()["runs"] if r.get("review_of") == second["id"])
        done(http, next_review)
        assert [c["model"] for c in runtime.calls if c["review"]] == (["opus", "sonnet"] if owner_confirmed else ["sonnet"])


def test_disabling_one_projects_reviews_preserves_another_projects_inheritance(tmp_path):
    runtime = ReviewRuntime()
    with client(tmp_path / "data", runtime) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [config("Workspace", "claude", "opus")]}).raise_for_status()
        projects = []
        for name in ("east", "west"):
            path = tmp_path / name
            path.mkdir()
            p = post(http, "/projects", {"path": str(path)})
            chat = post(http, "/chats", {"project_id": p["id"], "provider": "codex"})
            projects.append((p, chat["id"]))
        east, west = projects
        config_path = "/api/projects/" + east[0]["id"]
        http.patch(config_path, json={"reviewer_profiles": []}).raise_for_status()

        def send_and_collect(chat_id):
            writer = done(http, post(http, "/chats/" + chat_id + "/messages", {"content": "Check the release"})["run"])
            return [r for r in http.get("/api/chats/" + chat_id).json()["runs"] if r.get("review_of") == writer["id"]]

        assert send_and_collect(east[1]) == []
        [west_peer] = send_and_collect(west[1])
        assert done(http, west_peer)["reviewer_name"] == "Workspace"
        http.patch(config_path, json={"reviewer_profiles": None}).raise_for_status()
        [east_peer] = send_and_collect(east[1])
        assert done(http, east_peer)["reviewer_name"] == "Workspace"
        assert len(runtime.calls) == 5


@pytest.mark.parametrize("stream_only", [False, True])
def test_writer_selects_all_automatic_reviewers_only_when_needed(tmp_path, stream_only):
    class SelectiveRuntime(Runtime):
        async def run_agent(self, *, prompt, emit, review, session_key, **kwargs):
            self.calls.append((review, prompt))
            await emit({"type": "session", "session_id": session_key})
            text = "Done."
            if not review and prompt.endswith("Evaluate the migration."):
                text = recommend_review(prompt, text)
            # Deliver tiny chunks to cover native clients that split control text.
            for offset in range(0, len(text), 3):
                await emit({"type": "delta", "message_id": "answer", "text": text[offset:offset + 3]})
            return {"text": "" if stream_only else text, "session_id": session_key}

    runtime = SelectiveRuntime()
    with client(tmp_path / "db", runtime) as http:
        profiles = [config(name, "test", name) for name in ("A", "B", "C", "Manual")]
        profiles[-1]["automatic"] = False
        http.patch("/api/preferences", json={"reviewer_profiles": profiles}).raise_for_status()
        chat_id = post(http, "/chats")["id"]
        send = f"/chats/{chat_id}/messages"
        store = http.app.state.host.store
        simple = done(http, post(http, send, {"content": "Remember my preference."})["run"])
        assert simple["auto_review_recommended"] is False
        assert not store.items("run", review_of=simple["id"])
        assert len(runtime.calls) == 1

        writer = done(http, post(http, send, {"content": "Evaluate the migration."})["run"])
        assert writer["auto_review_recommended"] is True
        reviews = store.items("run", review_of=writer["id"])
        assert sorted(r["reviewer_name"] for r in reviews) == ["A", "B", "C"]
        for r in reviews:
            done(http, r)
        assert len(runtime.calls) == 5
        assert store.get("message", writer["final_message_id"])["content"] == "Done."
        assert "<request-review" not in "".join(e.get("text", "") for e in store.events(writer["id"]))
        assert "request-review" not in Path(http.app.state.host.store.directory, "artifacts",
                                             writer["review_digest"][:2], writer["review_digest"]).read_text()
        manual = done(http, post(http, f"/runs/{simple['id']}/review", {"profile": "Manual"}))
        assert manual["review_requester"] == "user"


def test_streamed_review_decision_preserves_normal_text_and_ignores_stale_markers():
    from chaathans.reviewers import ReviewDecision

    decision = ReviewDecision("123456789abcdef")
    examples = [
        ("Compare a < b and use <em> locally.", False),
        ("A stale decision\n<request-review-aaaaaaaaaaaa/>", False),
        ("Return this incomplete example: <request-", False),
        ("Only a quoted marker\n" + decision.marker + "\nMore discussion", False),
        ("Report ready.\n" + decision.marker, True),
    ]
    for index, (answer, should_review) in enumerate(examples):
        decision = ReviewDecision("123456789abcdef")
        public = []
        for i, char in enumerate(answer):
            for event in decision.deltas({"message_id": index, "text": char, "new_message": i == 0}):
                public.append(event["text"])
        public.extend(e["text"] for e in decision.flush())
        decoded, requested = decision.answer(answer, "".join(public))
        assert requested is should_review
        assert decoded == ("Report ready." if should_review else answer)
        assert decision.answer("", "".join(public)) == (decoded, should_review)


@pytest.mark.parametrize("mode", ["changes", "clean", "unconfirmed", "legacy", "revision_failure"])
def test_watch_writer_resolves_assessed_feedback_once(tmp_path, mode):
    from chaathans import reviewers

    class Agent(ReviewRuntime):
        async def run_agent(self, *, emit, **kwargs):
            self.calls.append(kwargs)
            session = kwargs["session_key"]
            await emit({"type": "session", "session_id": session})
            if kwargs["review"]:
                change = kwargs["provider"] == "claude" and mode != "clean"
                report = {"outcome": "assessed", "assessment": "Verify the missing source." if change else "Sources checked.",
                          "summary": "One citation needs correction." if change else "The dates match.",
                          "evidence": ["Compared the source."]}
                if mode != "legacy":
                    report["changes_requested"] = change
                outcome, text, fields = reviewers.read_report(json.dumps(report))
                if mode == "unconfirmed" and change:
                    outcome = "unconfirmed"
                return {"text": text, "session_id": session, "review_outcome": outcome, **fields}
            if "Revise the existing deliverable" in kwargs["prompt"]:
                assert kwargs["background"] and kwargs["provider"] == "codex"
                assert all(s in kwargs["prompt"] for s in ("Original report.", "Verify the missing source.",
                                                           "Sources checked.", "Compare export pricing"))
                assert "<request-review-" not in kwargs["prompt"]
                if mode == "revision_failure":
                    raise RuntimeError("Source went offline")
                return {"text": "Revised report with the checked citation.", "session_id": session}
            return {"text": recommend_review(kwargs["prompt"], "Original report."), "session_id": session}

    runtime = Agent()
    with client(tmp_path / "data", runtime) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [config("Fact check", "claude", "opus"),
                   config("Verification", "codex", "sol")]}).raise_for_status()
        chat = post(http, "/chats", {"title": "Research", "provider": "codex", "model": "sol"})
        watch = post(http, "/watches", {"kind": "schedule", "chat_id": chat["id"], "name": "Price check",
                     "cron": "0 9 * * *", "timezone": "Asia/Kolkata", "prompt": "Compare export pricing."})
        writer = done(http, post(http, f"/watches/{watch['id']}/check")["agent_run"])
        def runs():
            return http.get("/api/chats/" + chat["id"]).json()["runs"]
        def peers():
            return [r for r in runs() if r.get("review_of") == writer["id"]]
        eventually(lambda: len(peers()) == 2 and all(r["status"] in {"completed","blocked"} for r in peers()))
        resolve = f"/api/runs/{writer['id']}/resolve-reviews"
        if mode in {"clean", "unconfirmed"}:
            assert not any(r.get("revision_of") for r in runs())
            assert http.post(resolve).status_code == 409
            return
        if mode == "legacy":
            assert not any(r.get("revision_of") for r in runs())
            http.post(resolve).raise_for_status()
        revision = eventually(lambda: next((r for r in runs() if r.get("revision_of") and r["status"] in {"completed","failed"}), None))
        assert revision["status"] == ("failed" if mode == "revision_failure" else "completed"), revision["summary"]
        assert {p["id"] for p in peers()} == set(revision["revision_reviews"])
        assert http.post(resolve).json()["id"] == revision["id"]
        assert not any(r.get("review_of") == revision["id"] for r in runs())
        assert len(runtime.calls) == 4


def test_historical_watch_feedback_stays_with_the_current_occurrence(tmp_path):
    from chaathans.reviewers import queue_watch_revision
    from chaathans.store import Store
    from contextlib import closing

    with closing(Store(tmp_path)) as store, store.transaction():
        chat = store.add("chat", title="Stock count", project_id=None)
        watch = store.add("watch", enabled=True, last_run_id="source")
        original = store.add("run", origin="watch", title="Stock report", status="completed", watch_kind="schedule",
                             chat_id=chat["id"], watch_id=watch["id"], source_run_id="source",
                             assignment="Count stock", final_message_id="answer")
        peer = store.add("run", review_of=original["id"], auto_review=True, status="completed",
                         review_outcome="assessed", final_message_id="report", review_changes_requested=True)
        last = store.add("run", review_of=original["id"], auto_review=True, status="running")
        assert queue_watch_revision(store, original, requested=True) is None
        store.update("run", last["id"], status="cancelled", stop_requested=True)
        assert queue_watch_revision(store, original) is None
        store.update("watch", watch["id"], enabled=False)
        assert queue_watch_revision(store, original, requested=True) is None
        store.update("watch", watch["id"], enabled=True, last_run_id="next")
        assert queue_watch_revision(store, original, requested=True) is None
        store.update("watch", watch["id"], last_run_id="source")
        revision = queue_watch_revision(store, original, requested=True)
        assert revision["revision_reviews"] == [peer["id"]]
        assert queue_watch_revision(store, store.get("run", original["id"]))["id"] == revision["id"]
