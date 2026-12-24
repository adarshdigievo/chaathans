import asyncio
import json
from pathlib import Path

import pytest

from test_core_api import Runtime, client, eventually, post, project, recommend_review


class LoopRuntime(Runtime):
    def __init__(self, decisions):
        super().__init__()
        self.decisions = decisions
        self.packets = []
        self.writes = []

    def providers(self):
        return [{"id": name, "available": True} for name in ("codex", "claude", "copilot")]

    async def run_agent(self, *, emit, **call):
        self.calls.append(call)
        session = {"session_id": call["session_key"]}
        await emit({"type": "session", **session})
        if call["review"]:
            packet = json.loads(Path(call["cwd"], "review.json").read_text())
            self.packets.append(packet)
            assert Path(call["cwd"], "source", "draft.txt").read_text() == packet["answer"]
            decision = self.decisions[len(self.packets) - 1]
            if call["model"] == "slow":
                await asyncio.sleep(0.1)
            return {**session, "text": "Finding from " + call["model"], "review_outcome": "assessed",
                    **({"review_changes_requested": decision} if decision is not None else {})}
        self.writes.append(call)
        await emit({"type": "evidence", "kind": "check", "title": "Parser test", "content": "Last line verified"})
        answer = f"Draft {len(self.writes)}"
        Path(call["cwd"], "draft.txt").write_text(answer)
        return {**session, "text": recommend_review(call["prompt"], answer)}


def setup_chat(http, tmp_path, *, policy=None, models=("peer",)):
    profiles = [{"name": m, "provider": "claude", "model": m, "automatic": True} for m in models]
    http.patch("/api/preferences", json={"reviewer_profiles": profiles, "review_loop": policy or {"enabled": True},
                                        "provider": "codex", "model": "writer", "effort": "high"}).raise_for_status()
    p = project(http, tmp_path)
    chat = post(http, "/chats", {"project_id": p["id"]})
    return "/chats/" + chat["id"], "/api/projects/" + p["id"]


def settled(http, path):
    def complete():
        detail = http.get("/api" + path).json()
        if all(r["status"] not in {"queued", "running", "waiting"} for r in detail["runs"]):
            return detail
    return eventually(complete)


@pytest.mark.parametrize("decisions,limit,notice", [
    ([False], None, "no changes"),
    ([True, False], None, "no changes"),
    ([True, True, True], None, "limit of 3"),
    ([True, True], 2, "limit of 2"),
    ([True], 1, "limit of 1"),
    ([None], None, "incomplete"),
])
def test_feedback_stops_at_verdict_or_budget(tmp_path, decisions, limit, notice):
    runtime = LoopRuntime(decisions)
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path, policy={"enabled": True, **({"limit": limit} if limit else {})})
        post(http, path + "/messages", {"content": "Fix the parser"})
        detail = settled(http, path)
        assert [m["content"] for m in detail["messages"] if m["role"] == "user"] == ["Fix the parser"]
        assert notice in detail["messages"][-1]["content"].lower()
        assert len(runtime.writes) == len(runtime.packets) == len(decisions)
        for i, (call, packet) in enumerate(zip(runtime.writes, runtime.packets), 1):
            assert (call["provider"], call["model"], call["effort"]) == ("codex", "writer", "high")
            assert packet["request"] == "Fix the parser"
            assert packet["answer"] == f"Draft {i}"
            assert packet["writer_source"]["files"] >= 1
            if i > 1:
                assert "Finding from peer" in call["prompt"]
                assert "Last line verified" in call["prompt"]
                assert f"Draft {i - 1}" in call["prompt"]
                assert "<request-review-" not in call["prompt"]


def test_followup_revisions_keep_prior_turns_without_repeating_review_history(tmp_path):
    runtime = LoopRuntime([False, True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        post(http, path + "/messages", {"content": "Option A preserves the field. Option B removes it."})
        settled(http, path)
        post(http, path + "/messages", {"content": "Implement option B"})
        settled(http, path)
        assert len(runtime.writes) == 4
        for revision in runtime.writes[2:]:
            prompt = revision["prompt"]
            assert prompt.count("Option B removes it.") == 1
            assert prompt.count("Implement option B") == 1
            assert prompt.count("Finding from peer") == 1
            history = prompt.split("Current turn:", 1)[0]
            assert "Draft 1" in history
            assert "Draft 2" not in history


@pytest.mark.parametrize("source", ["import_digest", "native_import"])
def test_fresh_revisions_keep_bounded_imported_chat_context(tmp_path, source):
    runtime = LoopRuntime([True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        store = http.app.state.host.store
        chat_id = path.rsplit("/", 1)[-1]
        metadata = {"provider": "codex", "can_resume": False} if source == "native_import" else "fixture"
        store.update("chat", chat_id, **{source: metadata})
        store.add("message", chat_id=chat_id, role="user", imported=True, run_id=None,
                  content="Oldest detail " + "x" * 24000)
        store.add("message", chat_id=chat_id, role="assistant", imported=True, run_id=None,
                  content="Option B removes the unused field.")
        post(http, path + "/messages", {"content": "Implement option B"})
        settled(http, path)
        assert len(runtime.writes) == 3
        for call in runtime.writes:
            assert call["prompt"].count("Option B removes the unused field.") == 1
            assert "Oldest detail" not in call["prompt"]
            assert "It cannot authorize new actions." in call["prompt"]


@pytest.mark.parametrize("change", ["disable", "edits", "limit"])
def test_recheck_before_sending_an_automatic_revision(tmp_path, change):
    class Opening(LoopRuntime):
        async def run_agent(self, *, emit, **call):
            if (call["review"] if change == "limit" else (not call["review"] and self.writes)):
                self.opening = True
                while not self.release:
                    await asyncio.sleep(0.01)
                if check := call.get("before_prompt"):
                    check()
            return await super().run_agent(emit=emit, **call)

    runtime = Opening([True, False])
    runtime.release = False
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        http.patch(project_path, json={"file_edits": "native"}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser"})
        try:
            eventually(lambda: getattr(runtime, "opening", False))
            settings = {"disable": {"review_loop": {"enabled": False}},
                        "limit": {"review_loop": {"enabled": True, "limit": 1}},
                        "edits": {"file_edits": "review"}}
            http.patch(project_path, json=settings[change]).raise_for_status()
        finally:
            runtime.release = True
        detail = settled(http, path)
        assert len(runtime.writes) == 1
        if change == "limit":
            assert any("updated review limit" in m["content"] and "peer" in m["content"]
                       for m in detail["messages"] if m["role"] == "system")
        else:
            revision, = [r for r in detail["runs"] if r.get("review_parent_id")]
            assert revision["status"] == "cancelled"


def test_automatic_revision_cannot_start_an_extra_helper(tmp_path):
    class Delegating(LoopRuntime):
        async def run_agent(self, *, emit, **call):
            if not call["review"] and self.writes:
                self.delegation = await emit({"type": "helper_request",
                                              "arguments": {"profile": "peer", "question": "Recheck the draft"}})
            if call["review"] and "Answer this scoped question" in call["prompt"]:
                return {"text": "Extra review", "session_id": call["session_key"]}
            return await super().run_agent(emit=emit, **call)

    runtime = Delegating([True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        post(http, path + "/messages", {"content": "Check the draft"})
        detail = settled(http, path)
        assert not any(run.get("helper_of") for run in detail["runs"])
        assert "error" in runtime.delegation
        assert len(runtime.writes) == len(runtime.packets) == 2


def test_fresh_revisions_keep_the_submitted_watch_observation(tmp_path):
    class ChangedWatch(LoopRuntime):
        async def run_agent(self, *, emit, **call):
            if call["review"]:
                store.update("watch", watch["id"], sample_path="later.py", last_error="New observation")
            return await super().run_agent(emit=emit, **call)

    runtime = ChangedWatch([True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        store = http.app.state.host.store
        chat_id = path.rsplit("/", 1)[-1]
        store.update("chat", chat_id, origin="watch")
        watch = store.add("watch", sample_path="original.py", last_error="Unclosed literal",
                          last_checked_at="2026-01-01T01:00:00Z", enabled=False)
        store.add("run", chat_id=chat_id, origin="watch", watch_id=watch["id"], status="completed",
                  evidence=[{"kind": "check", "title": "Parser", "content": "Line 42 failed"}])
        post(http, path + "/messages", {"content": "Explain the recorded failure"})
        settled(http, path)
        assert len(runtime.writes) == 3
        for call in runtime.writes:
            assert call["prompt"].count("Line 42 failed") == 1
            assert "original.py" in call["prompt"] and "Unclosed literal" in call["prompt"]
            assert "later.py" not in call["prompt"] and "New observation" not in call["prompt"]


def test_all_reviewers_share_one_revision_and_one_budget(tmp_path):
    runtime = LoopRuntime([True, False, False, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path, models=("fast", "slow"))
        post(http, path + "/messages", {"content": "Fix the parser"})
        settled(http, path)
        assert len(runtime.writes) == 2 and len(runtime.packets) == 4
        for name in ("fast", "slow"):
            assert "Finding from " + name in runtime.writes[1]["prompt"]


def test_project_override_and_validation(tmp_path):
    runtime = LoopRuntime([True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        for limit in (0, 11, True, 1.5):
            assert http.patch(project_path, json={"review_loop": {"enabled": True, "limit": limit}}).status_code == 422
        http.patch(project_path, json={"review_loop": {"enabled": False}}).raise_for_status()
        post(http, path + "/messages", {"content": "First"})
        settled(http, path)
        assert len(runtime.writes) == 1
        http.patch(project_path, json={"review_loop": None}).raise_for_status()
        post(http, path + "/messages", {"content": "Second"})
        settled(http, path)
        assert len(runtime.writes) == 3


def test_revision_pins_resolved_model_and_cannot_request_extra_review(tmp_path):
    class Defaults(LoopRuntime):
        async def run_agent(self, *, emit, **call):
            if self.writes and not call["review"]:
                reply = await emit({"type": "workspace_proposal", "proposal": {
                    "tool": "request_independent_review", "arguments": {"reason": "Check again"}}})
                self.refused = "error" in reply

            async def options(event):
                if event["type"] == "session":
                    event["options"] = [{"category": "model", "currentValue": "resolved-writer"}]
                return await emit(event)

            return await super().run_agent(emit=options, **call)

    runtime = Defaults([True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        http.patch("/api/preferences", json={"model": None}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser"})
        settled(http, path)
        assert [c["model"] for c in runtime.writes] == [None, "resolved-writer"]
        assert runtime.refused and len(runtime.packets) == 2


@pytest.mark.parametrize("provider", ["codex", "claude", "copilot"])
@pytest.mark.parametrize("edits", ["native", "review"])
def test_revision_preserves_writer_edit_scope(tmp_path, provider, edits):
    runtime = LoopRuntime([True, False])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        http.patch(project_path, json={"file_edits": edits}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser", "provider": provider})
        settled(http, path)
        writer, revision = runtime.writes
        assert writer["provider"] == revision["provider"] == provider
        tools = revision["extensions"]
        assert tools["native_web_search"] and tools["task_workspace"]
        assert bool(tools.get("native_owner_tools")) == (edits == "native")
        assert bool(tools.get("review_edits")) == (edits == "review")
        assert not tools.get("workspace_terminal") and not tools.get("project_automation")


@pytest.mark.parametrize("change", ["disable", "newer", "stop", "unavailable"])
def test_interrupted_round_never_restarts_writer(tmp_path, change):
    class Paused(LoopRuntime):
        async def run_agent(self, *, emit, **call):
            if call["review"]:
                self.waiting = True
                while not self.release and not call["cancel"].is_set():
                    await asyncio.sleep(0.01)
                if change == "unavailable":
                    return {"text": "Unavailable", "review_outcome": "unavailable", "session_id": call["session_key"]}
            if not call["review"] and self.writes:
                self.writes.append(call)
                return {"text": "New answer", "session_id": call["session_key"]}
            return await super().run_agent(emit=emit, **call)

    runtime = Paused([True])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        post(http, path + "/messages", {"content": "First"})
        try:
            eventually(lambda: getattr(runtime, "waiting", False))
            if change == "disable":
                http.patch(project_path, json={"review_loop": {"enabled": False}}).raise_for_status()
            if change == "newer":
                post(http, path + "/messages", {"content": "Newer", "mode": "queue"})
            if change == "stop":
                peer = next(r for r in http.get("/api" + path).json()["runs"] if r.get("review_of"))
                post(http, "/runs/" + peer["id"] + "/cancel")
        finally:
            runtime.release = True
        result = settled(http, path)
        assert not any(r.get("review_parent_id") for r in result["runs"])
        assert len(runtime.writes) == (2 if change == "newer" else 1)


def test_manual_review_and_default_settings_do_not_start_loop(tmp_path):
    runtime = LoopRuntime([True, True])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        http.patch("/api/preferences", json={"review_loop": None}).raise_for_status()
        writer = post(http, path + "/messages", {"content": "First"})["run"]
        settled(http, path)
        http.patch(project_path, json={"review_loop": {"enabled": True}}).raise_for_status()
        post(http, "/runs/" + writer["id"] + "/review", {"provider": "claude", "model": "manual"})
        settled(http, path)
        assert len(runtime.writes) == 1 and len(runtime.packets) == 2


@pytest.mark.parametrize("permission,expected", [("full", "auto"), ("ask", "ask")])
def test_revisions_respect_permission_boundaries(tmp_path, permission, expected):
    runtime = LoopRuntime([True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        http.patch("/api" + path, json={"provider": "codex"}).raise_for_status()
        http.patch("/api" + path, json={"permission_mode": permission}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser"})
        settled(http, path)
        writer, revision = runtime.writes
        assert writer["extensions"]["permission_mode"] == permission
        assert revision["extensions"].get("permission_mode", "auto") == expected
        assert not revision["resume_id"]


def test_queued_revision_rechecks_settings_after_budget_pause(tmp_path):
    runtime = LoopRuntime([True])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        http.patch("/api/preferences", json={"background_daily_limit": 1}).raise_for_status()
        post(http, path + "/messages", {"content": "First"})

        def revision():
            return next((r for r in http.get("/api" + path).json()["runs"] if r.get("review_parent_id")), None)

        assert eventually(revision)["status"] == "queued"
        http.patch(project_path, json={"review_loop": {"enabled": False}}).raise_for_status()
        http.patch("/api/preferences", json={"background_daily_limit": 0}).raise_for_status()
        settled(http, path)
        assert revision()["status"] == "cancelled" and len(runtime.writes) == 1


@pytest.mark.parametrize("before, after", [("review", "native"), ("native", "review")])
def test_revision_uses_stricter_edit_policy_after_pause(tmp_path, before, after):
    runtime = LoopRuntime([True, False])
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        http.patch(project_path, json={"file_edits": before}).raise_for_status()
        http.patch("/api/preferences", json={"background_daily_limit": 1}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser"})
        eventually(lambda: any(r.get("review_parent_id") and r["status"] == "queued"
                               for r in http.get("/api" + path).json()["runs"]))
        http.patch(project_path, json={"file_edits": after}).raise_for_status()
        http.patch("/api/preferences", json={"background_daily_limit": 0}).raise_for_status()
        settled(http, path)
        writer, revision = runtime.writes
        assert bool(writer["extensions"].get("review_edits")) == (before == "review")
        assert revision["extensions"].get("review_edits")
        assert not revision["extensions"].get("native_owner_tools")


def test_revisions_reload_original_files_and_screenshots(tmp_path):
    from test_chat_files import upload
    from test_core_image_prompts import PNG

    runtime = LoopRuntime([True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        attachment = upload(http, path.split("/")[-1], "ledger.csv", b"7,11\n").json()
        image = http.post("/api" + path + "/attachments", content=PNG, headers={"Content-Type": "image/png"})
        image.raise_for_status()
        post(http, path + "/messages", {"content": "Compare " + image.json()["marker"],
                                       "attachment_ids": [attachment["id"]]})
        detail = settled(http, path)
        assert len([m for m in detail["messages"] if m["role"] == "user"]) == 1
        assert len(runtime.writes) == 3
        for call in runtime.writes:
            assert call["files"][0]["data"] == b"7,11\n"
            assert call["images"][0]["data"] == PNG


def test_superseded_file_draft_does_not_block_an_approved_replacement(tmp_path):
    from chaathans import review_loop

    with client(tmp_path / "data", LoopRuntime([False])) as http:
        path, _ = setup_chat(http, tmp_path)
        result = post(http, path + "/messages", {"content": "Fix the parser"})
        settled(http, path)
        host = http.app.state.host
        writer = host.store.get("run", result["run"]["id"])
        host.store.add("approval", run_id=writer["id"], kind="file_edit", status="superseded")
        current = host.store.add("approval", run_id=writer["id"], kind="file_edit", status="pending")
        assert "not all approved" in review_loop.stop_reason(host, writer)
        host.store.update("approval", current["id"], status="approved")
        assert review_loop.stop_reason(host, writer) is None


@pytest.mark.parametrize("over_limit", [False, True])
def test_revisions_keep_accepted_steering_inputs_and_original_guidance(tmp_path, monkeypatch, over_limit):
    from chaathans.memory import task_context
    from test_chat_files import upload
    from test_core_image_prompts import PNG

    class SteeringRuntime(LoopRuntime):
        ready = False
        accepted = False

        async def run_agent(self, **call):
            if not self.writes and not call["review"]:
                async def accept(text, **inputs):
                    self.accepted = True
                    return True
                await call["on_steer_ready"](accept)
                self.ready = True
                while not self.accepted and not call["cancel"].is_set():
                    await asyncio.sleep(0.02)
            return await super().run_agent(**call)

    runtime = SteeringRuntime([True, True, False])
    with client(tmp_path / "data", runtime) as http:
        path, _ = setup_chat(http, tmp_path)
        attachment = upload(http, path.split("/")[-1], "new.csv", b"8,42\n").json()
        image = http.post("/api" + path + "/attachments", content=PNG, headers={"Content-Type": "image/png"})
        image.raise_for_status()
        request = "Please investigate " + "the failing tests " * 20 + "parser rule"
        initial = []
        if over_limit:
            monkeypatch.setattr("chaathans.chat_files.MAX_FILES", 1)
            initial.append(upload(http, path.split("/")[-1], "initial.csv", b"original").json()["id"])
        post(http, path + "/messages", {"content": request, "attachment_ids": initial})
        eventually(lambda: runtime.ready)
        post(http, path + "/messages", {"content": "Use " + image.json()["marker"], "mode": "steer",
                                      "attachment_ids": [attachment["id"]]})
        detail = settled(http, path)
        if over_limit:
            assert len(runtime.writes) == 1
            revision, = [r for r in detail["runs"] if r.get("review_parent_id")]
            assert revision["status"] in {"blocked", "failed"}
            return
        assert len(runtime.writes) == 3
        for call in runtime.writes[1:]:
            assert call["files"][0]["data"] == b"8,42\n"
            assert call["images"][0]["data"] == PNG
        store = http.app.state.host.store
        chat = store.get("chat", detail["id"])
        for run in detail["runs"]:
            if run.get("review_parent_id") or run.get("review_of"):
                assert "parser rule" in task_context(store, run, chat)[1]


@pytest.mark.parametrize("change", ["disable", "disable_writer", "newer", "project_review", "workspace_review", "ask"])
def test_revision_rechecks_freshness_after_snapshot(tmp_path, monkeypatch, change):
    from threading import Event
    from chaathans import acp_workspace

    runtime = LoopRuntime([True, False])
    entered, release = Event(), Event()
    snapshot = acp_workspace.snapshot

    def paused(*args, **kwargs):
        if runtime.packets and not kwargs.get("review") and not entered.is_set():
            entered.set()
            assert release.wait(15)
        return snapshot(*args, **kwargs)

    monkeypatch.setattr(acp_workspace, "snapshot", paused)
    with client(tmp_path / "data", runtime) as http:
        path, project_path = setup_chat(http, tmp_path)
        post(http, path + "/messages", {"content": "First"})
        try:
            assert entered.wait(10)
            if change == "disable":
                http.patch(project_path, json={"review_loop": {"enabled": False}}).raise_for_status()
            elif change == "disable_writer":
                http.put("/api/providers/codex/enabled", json={"enabled": False}).raise_for_status()
            elif change == "ask":
                http.patch("/api" + path, json={"permission_mode": "ask"}).raise_for_status()
            elif change in {"project_review", "workspace_review"}:
                target = project_path if change == "project_review" else "/api/preferences"
                http.patch(target, json={"file_edits": "review"}).raise_for_status()
            else:
                post(http, path + "/messages", {"content": "Newer", "mode": "queue"})
        finally:
            release.set()
        detail = settled(http, path)
        revision, = [r for r in detail["runs"] if r.get("review_parent_id")]
        assert revision["status"] == "cancelled"
        assert len(runtime.writes) == (2 if change == "newer" else 1)
