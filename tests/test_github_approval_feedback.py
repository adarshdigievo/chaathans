import json
import os
from pathlib import Path

import pytest

from chaathans import artifacts, github_feedback, github_inbox, native_extensions, orchestration
from chaathans.paths import digest
from chaathans.store import Problem, Store
from test_core_api import Runtime, client, eventually, post, recommend_review
from test_git_actions import repo, run as git


def test_github_checkout_line_endings_do_not_hide_other_changes():
    from chaathans.drafts import windows_github_base

    expected = digest(b"first\nsecond\n")
    assert windows_github_base(b"first\r\nsecond\r\n", expected) == (os.name == "nt")
    assert not windows_github_base(b"first\r\nsecond!\r\n", expected)
    assert not windows_github_base(b"first\r\nsecond", expected)
    assert not windows_github_base(b"binary\0\r\n", digest(b"binary\0\n"))
    assert not windows_github_base(None, expected)


@pytest.mark.skipif(os.name != "nt", reason="Windows checkout line endings")
@pytest.mark.parametrize("source", ["local", "github", "feedback"])
def test_windows_draft_keeps_crlf_and_records_actual_digest(tmp_path, monkeypatch, source):
    from contextlib import closing
    from chaathans import drafts

    root = tmp_path / "project"
    root.mkdir()
    target = root / "run.cmd"
    target.write_bytes(b"@echo off\r\necho old\r\n")
    original = target.read_bytes()
    expected = b"@echo off\r\necho new\r\n"
    monkeypatch.setattr(drafts, "matches_github_project", lambda *args: True)
    with closing(Store(tmp_path / "data")) as store:
        project = store.add("project", path=str(root.resolve()), name="test")
        run = store.add("run", project_id=project["id"], chat_id="chat", status="completed",
                        github_work={"local": None, "github": "issue", "feedback": "feedback_fix"}[source])
        base = original if source == "local" else original.replace(b"\r\n", b"\n")
        if source == "feedback":
            monkeypatch.setattr(drafts.github_drafts, "original", lambda *args: (base, {"ref": "test"}, False))
            monkeypatch.setattr(drafts.github_drafts, "checkout_hint", lambda _: "Ready")
            monkeypatch.setattr(drafts.github_drafts, "require_checkout", lambda *args: root)
        proposal = drafts.create_draft(store, run, {"path": "run.cmd", "base_sha256": digest(base),
                                                   "content": "@echo off\necho new\n"})
        assert proposal["status"] != "stale"
        assert "-@echo off" not in proposal["diff"]
        if source == "local":
            assert proposal["content"].encode() == expected
        store.update("approval", proposal["id"], status="pending")
        receipt = drafts.apply_draft(store, proposal["id"])
        assert target.read_bytes() == expected
        assert receipt["result_sha256"] == digest(expected)


@pytest.mark.skipif(os.name != "nt", reason="Windows checkout line endings")
@pytest.mark.parametrize("name, original, requested", [
    ("run.sh", b"#!/bin/sh\r\ntrue\r\n", "#!/bin/sh\ntrue\n"),
    ("notes.txt", b"one\r\ntwo\r\n", "one\ntwo\n"),
])
def test_windows_preserves_requested_lf_for_shell_scripts_and_normalization(tmp_path, name, original, requested):
    from contextlib import closing
    from chaathans import drafts

    project = tmp_path / "project"
    project.mkdir()
    target = project / name
    target.write_bytes(original)
    with closing(Store(tmp_path / "data")) as store:
        item = store.add("project", path=str(project.resolve()), name="test")
        run = store.add("run", project_id=item["id"], chat_id="chat", status="completed")
        proposal = drafts.create_draft(store, run, {"path": name, "base_sha256": digest(target.read_bytes()),
                                                   "content": requested})
        assert proposal["content"] == requested
        drafts.apply_draft(store, proposal["id"])
        assert target.read_bytes() == requested.encode()


def seed(store, project, chat, value, **writer_fields):
    writer = store.add("run", chat_id=chat["id"], project_id=project["id"], status="completed",
                       title="Review the issue", summary="Proposed a response.", evidence=[],
                       origin="user", provider="codex", model="writer-model", effort="high", **writer_fields)
    return store.add("approval", chat_id=chat["id"], project_id=project["id"], run_id=writer["id"],
                     title="Post on GitHub", status="pending", kind="workspace_change",
                     tool="draft_github_reply", value=value)


ISSUE = {"repository": "example/tools", "number": 83, "body": "Please add a **regression test**.",
         "action": "comment", "revision": ""}


@pytest.mark.parametrize("kind", ["pinned_pr", "issue"])
def test_feedback_dispatch_stages_private_fix_and_runs_configured_review(tmp_path, repo, monkeypatch, kind):
    requests = []
    revision = git(repo, "rev-parse", "HEAD")
    value = dict(ISSUE)
    if kind == "pinned_pr":
        value.update(action="review", revision=revision)
    new_body = "Prepared the local regression fix."
    instructions = "If maintainer edits are allowed, prepare the regression fix locally." if kind == "pinned_pr" else "Fix this locally."
    def get(endpoint):
        requests.append(endpoint)
        if endpoint == "/user":
            return {"login": "fixture-maintainer"}, {}
        assert kind == "pinned_pr" and endpoint == "/repos/example/tools/pulls/83"
        return {"number": 83, "state": "open", "html_url": "https://github.com/example/tools/pull/83",
                "maintainer_can_modify": True, "base": {"repo": {"full_name": "example/tools", "permissions": {"push": True}}},
                "head": {"ref": "main", "sha": revision, "repo": {"full_name": "contributor/tools", "permissions": {"push": False}}}}, {}
    monkeypatch.setattr(github_inbox, "gh_json", get)
    monkeypatch.setattr(native_extensions, "gh_json", lambda *args: pytest.fail("Private feedback triggered a public write"))

    class Worker(Runtime):
        def providers(self):
            return [{"id": p, "available": True} for p in ("codex", "claude")]

        async def run_agent(self, *, emit, **kw):
            self.calls.append(kw)
            await emit({"type": "session", "session_id": kw["session_key"]})
            if kw["review"]:
                packet = json.loads((Path(kw["cwd"]) / "review.json").read_bytes())
                assert packet["request"] == instructions
                assert packet["evidence"][-1]["content"] == value["body"]
                assert packet["proposals"][0]["path"] == "a.py"
                assert packet["proposals"][1]["value"]["body"] == new_body
                return {"text": "Verified the proposed correction.", "session_id": "reviewer"}
            assert kw["background"] and kw["extensions"]["github_fix"] and not kw["extensions"].get("native_owner_tools")
            assert kw["model"] == "writer-model" and kw["effort"] == "high"
            assert Path(kw["cwd"]) != repo and (Path(kw["cwd"]) / "a.py").read_text() == "original\n"
            assert not (Path(kw["cwd"]) / "owner.txt").exists()
            assert instructions in kw["prompt"] and value["body"] in kw["prompt"]
            if kind == "pinned_pr":
                assert '"allowed": true' in kw["prompt"] and revision in kw["prompt"]
            await emit({"type": "experiment_edit", "path": "a.py", "base_sha256": digest(b"original\n"), "content": "fixed\n"})
            invalid = await emit({"type": "workspace_proposal", "proposal": {"tool": "draft_github_reply",
                                  "arguments": {**value, "number": 94, "body": new_body}}})
            assert "error" in invalid
            valid = await emit({"type": "workspace_proposal", "proposal": {"tool": "draft_github_reply",
                                "arguments": {**value, "body": new_body}}})
            assert "approval_id" in valid, valid
            return {"text": recommend_review(kw["prompt"], "Prepared a fix and updated the proposed response."), "session_id": "feedback-writer"}

    with client(tmp_path / "host", Worker()) as http:
        p = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + p["id"], json={"github_role_watch": False,
                   "reviewer_profiles": [{"name": "Quality", "provider": "claude", "automatic": True}]}).raise_for_status()
        git(repo, "remote", "add", "origin", "https://github.com/example/tools")
        (repo / "owner.txt").write_text("untracked owner file")
        c = post(http, "/chats", {"project_id": p["id"]})
        store = http.app.state.host.store
        writer_fields = {}
        if kind == "pinned_pr":
            fixture = {"a.py": {"text": "original\n", "sha256": digest(b"original\n")}}
            source = store.add("run", chat_id=c["id"], project_id=p["id"], origin="watch", status="completed",
                               title="PR opened", summary="Checked SHA", revision=revision, repository=value["repository"],
                               subject_number=83, remote_kind="pr", account="fixture-maintainer", evidence=[],
                               source_fixture=artifacts.save(store.directory, json.dumps(fixture).encode()))
            writer_fields["source_run_id"] = source["id"]
        original = seed(store, p, c, value, **writer_fields)
        link = "/approvals/" + original["id"]
        assert http.post("/api" + link + "/request-changes", json={"comment": " "}).status_code == 422
        redirected = post(http, link + "/request-changes", {"comment": instructions})
        run_id = redirected["followup_run_id"]
        assert redirected["status"] == "superseded"
        assert post(http, link + "/request-changes", {"comment": instructions})["followup_run_id"] == run_id
        assert http.post("/api" + link + "/request-changes", json={"comment": "different"}).status_code == 409
        assert post(http, link + "/approve")["status"] == "superseded"
        def finished():
            job = http.get("/api/runs/" + run_id).json()
            if job["status"] in ("failed", "blocked", "cancelled"):
                pytest.fail(str(job.get("summary")))
            return job if job["status"] == "completed" else None
        followup = eventually(finished)
        assert followup["chat_id"] == c["id"] and followup["project_id"] == p["id"]
        assert orchestration.source_record(store, followup)["id"] != writer_fields.get("source_run_id")
        if kind == "pinned_pr":
            assert store.get("run", source["id"]) == source and requests == ["/user", "/repos/example/tools/pulls/83"]
        else:
            assert not requests
        def reviewed():
            rows = store.items("run", review_of=followup["id"])
            if rows and rows[0]["status"] == "failed":
                pytest.fail(rows[0]["summary"])
            return rows and rows[0]["status"] == "completed"
        eventually(reviewed)
        edits, revised = store.items("approval", run_id=followup["id"])
        assert edits["status"] == revised["status"] == "pending"
        assert revised["value"]["body"] == new_body and original["value"]["body"] == value["body"]
        assert (repo / "a.py").read_text() == "original\n"
        assert [m["content"] for m in store.items("message", run_id=run_id) if m["role"] == "user"] == [instructions]


@pytest.mark.parametrize("finished", ["failed","completed"])
def test_feedback_is_atomic_and_survives_workspace_restart(tmp_path, monkeypatch, finished):
    store = Store(tmp_path / "host")
    p = store.add("project", path=str(tmp_path), name="Tools")
    c = store.add("chat", title="Chat", project_id=p["id"])
    draft = seed(store, p, c, ISSUE)
    native_add = store.add
    def fail_message(kind, **fields):
        if kind == "message":
            raise OSError("disk failure")
        return native_add(kind, **fields)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(store, "add", fail_message)
            with pytest.raises(OSError):
                github_feedback.request_changes(store, draft["id"], "Fix locally.")
        assert store.get("approval", draft["id"])["status"] == "pending"
        assert len(store.items("run")) == 1 and not store.items("github_feedback_source")
        store.update("chat", c["id"], project_id=None)
        with pytest.raises(Problem, match="original project"):
            github_feedback.request_changes(store, draft["id"], "Fix locally.")
        store.update("chat", c["id"], project_id=p["id"])
        for status in ("checking", "sending", "unconfirmed", "rejected", "approved"):
            store.update("approval", draft["id"], status=status)
            with pytest.raises(Problem, match="awaiting a decision"):
                github_feedback.request_changes(store, draft["id"], "Fix locally.")
        store.update("approval", draft["id"], status="pending", value=None, content="unreadable")
        with pytest.raises(Problem, match="complete target"):
            github_feedback.request_changes(store, draft["id"], "Fix locally.")
        store.update("approval", draft["id"], content=json.dumps(ISSUE))
        receipt = github_feedback.request_changes(store, draft["id"], "Fix locally.")
        assert receipt["value"] == ISSUE
    finally:
        store.close()
    reopened = Store(tmp_path / "host")
    try:
        assert github_feedback.request_changes(reopened, draft["id"], "Fix locally.") == receipt
        run = reopened.get("run", receipt["followup_run_id"])
        assert run["status"] == "queued" and github_feedback.prompt(reopened, run).endswith("Fix locally.")
        assert len(reopened.items("run")) == 2 and len(reopened.items("github_feedback_source")) == 1
        reopened.update("run", run["id"], status=finished, summary="No draft produced")
        retry = github_feedback.retry(reopened, run["id"], {}, False)
        assert retry["id"] != run["id"] and retry["source_run_id"] != run["source_run_id"]
        assert github_feedback.retry(reopened, run["id"], {}, False)["id"] == retry["id"]
        assert github_feedback.request_changes(reopened, draft["id"], "Fix locally.")["followup_run_id"] == retry["id"]
        assert reopened.get("run", run["id"])["summary"] == "No draft produced"
        assert github_feedback.prompt(reopened, retry).endswith("Fix locally.")
    finally:
        reopened.close()


def test_unsupported_connector_can_retry_with_new_chat_model(tmp_path, repo, monkeypatch):
    class Providers(Runtime):
        def providers(self):
            return [{"id": "copilot", "available": True, "background": False, "review": True},
                    {"id": "codex", "available": True, "background": True, "review": True}]

    agent = Providers()
    monkeypatch.setattr(native_extensions, "gh_json", lambda *args: pytest.fail("Unexpected write to GitHub"))
    with client(tmp_path / "host", agent) as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"github_role_watch": False}).raise_for_status()
        git(repo, "remote", "add", "origin", "https://github.com/example/tools")
        chat = post(http, "/chats", {"project_id": project["id"], "provider": "copilot", "model": "old"})
        store = http.app.state.host.store
        original = seed(store, project, chat, ISSUE)
        receipt = post(http, f"/approvals/{original['id']}/request-changes", {"comment": "Revise the explanation."})
        identifier = receipt["followup_run_id"]
        first = eventually(lambda: r if (r := http.get("/api/runs/" + identifier).json())["status"] == "blocked" else None)
        assert "Select a compatible agent" in first["summary"] and not agent.calls
        http.patch("/api/chats/" + chat["id"], json={"provider": "codex", "model": "other", "effort": "low"}).raise_for_status()
        retry = post(http, "/runs/" + identifier + "/retry")["run"]
        assert (retry["provider"], retry["model"], retry["effort"]) == ("codex", "other", "low")
        eventually(lambda: http.get("/api/runs/" + retry["id"]).json()["status"] == "completed")
        assert agent.calls[0]["background"] and agent.calls[0]["model"] == "other"
        assert "Revise the explanation." in agent.prompts[0]


def test_private_draft_feedback_can_learn_only_from_the_actual_owner_message(tmp_path):
    store = Store(tmp_path / "feedback-memory")
    try:
        project = store.add("project", name="Tools", path=str(tmp_path))
        chat = store.add("chat", title="Nightly review", project_id=project["id"])
        quoted_draft = "Use the contributor's table layout in every repo."
        draft = seed(store, project, chat, {**ISSUE, "body": quoted_draft})
        feedback = "Our Tools triage notes put the smallest reproducible example first."
        approval = github_feedback.request_changes(store, draft["id"], feedback)
        run = store.get("run", approval["followup_run_id"])
        prompt = github_feedback.prompt(store, run)
        assert prompt.index(quoted_draft) < prompt.index("owner_message_ref") < prompt.index(feedback)
        def capture(turn, excerpt):
            return native_extensions.record_proposal(store, turn, {"tool": "propose_rule", "arguments": {
                "scope": "project", "feedback_basis": "project_practice", "content": excerpt,
                "owner_message_ref": turn["message_id"], "owner_excerpt": excerpt,
            }})
        assert "error" in capture(run, quoted_draft) and not store.items("memory")
        saved = capture(run, feedback)
        assert saved["status"] == "saved"
        assert store.get("memory", saved["memory_id"])["source_message_id"] == run["message_id"]
        assert len(store.items("approval")) == 1
        store.update("run", run["id"], status="failed")
        retry = github_feedback.retry(store, run["id"], {}, False)
        assert "owner_message_ref" not in github_feedback.prompt(store, retry)
        assert "error" in capture(retry, feedback) and len(store.items("memory")) == 1
    finally:
        store.close()


def test_interrupted_feedback_write_recovers_only_the_recorded_windows_bytes(tmp_path, monkeypatch):
    from contextlib import closing
    from types import SimpleNamespace
    from chaathans import drafts

    # Select Windows line-ending handling without changing pathlib on the test host.
    monkeypatch.setattr(drafts, "os", SimpleNamespace(**{**vars(os), "name": "nt"}))
    root = tmp_path / "project"
    root.mkdir()
    target = root / "run.cmd"
    target.write_bytes(b"old\r\n")
    base = b"old\n"
    monkeypatch.setattr(drafts.github_drafts, "original", lambda *args: (base, {"ref": "test"}, False))
    monkeypatch.setattr(drafts.github_drafts, "checkout_hint", lambda _: "Ready")
    monkeypatch.setattr(drafts.github_drafts, "require_checkout", lambda *args: root)
    with closing(Store(tmp_path / "data")) as store:
        project = store.add("project", path=str(root.resolve()), name="test")
        run = store.add("run", project_id=project["id"], chat_id="chat", status="completed", github_work="feedback_fix")
        proposal = drafts.create_draft(store, run, {"path": "run.cmd", "base_sha256": digest(base), "content": "new\n"})
        store.update("approval", proposal["id"], status="pending")
        update = store.update

        def interrupted(kind, identifier, **changes):
            if changes.get("status") == "approved":
                raise InterruptedError("Stopped before recording approval")
            return update(kind, identifier, **changes)

        with monkeypatch.context() as patch:
            patch.setattr(store, "update", interrupted)
            with pytest.raises(InterruptedError):
                drafts.apply_draft(store, proposal["id"])
        pending = store.get("approval", proposal["id"])
        assert target.read_bytes() == b"new\r\n" and pending["applying"]
        assert pending["result_sha256"] == digest(target.read_bytes())
        target.write_bytes(b"new\n")
        assert not drafts.recover_pr_receipt(store, pending)
        target.write_bytes(b"new\r\n")
        assert drafts.recover_pr_receipt(store, pending)
        assert store.get("approval", proposal["id"])["status"] == "approved"
