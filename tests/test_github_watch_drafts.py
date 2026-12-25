import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

import pytest

from chaathans import artifacts, drafts, experiment_workspace, github_drafts, github_inbox, github_roles, native_extensions, orchestration, pr_checks
from chaathans.agent_runtime import agents_dir, node, session_servers
from chaathans.github_source import SourceError
from chaathans.paths import digest
from chaathans.reviewers import finish_github_proposals
from chaathans.store import Problem, Store
from test_core_api import Runtime, client, eventually, post, recommend_review
from test_core_orchestration import done
from test_core_pr_checks import Assigned
from test_core_roles import Github
from test_git_actions import repo, run as git


def test_issue_source_spends_its_budget_on_tracked_files(repo, monkeypatch):
    git(repo, "remote", "add", "origin", "https://github.com/org/fixture.git")
    (repo / "0-generated.html").write_text("x" * 64)
    monkeypatch.setattr(pr_checks.acp_workspace, "MAX_SNAPSHOT", 64)

    source, _ = pr_checks.issue_source({"path": str(repo)}, {}, "org/fixture")
    assert set(source) == {"a.py"}
    # core.autocrlf may normalize the fixture on commit. Compare the exact blob.
    committed = subprocess.check_output(["git", "-C", str(repo), "show", "HEAD:a.py"])
    assert source["a.py"]["text"].encode("utf-8") == committed

    (repo / "a.py").write_text("local edits\n")
    source, _ = pr_checks.issue_source({"path": str(repo)}, {}, "org/fixture")
    assert not source


def test_blocked_github_writer_names_available_agents_and_retries_with_project_selection(tmp_path, repo, monkeypatch):
    source = Assigned()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    class Adapter(Runtime):
        def providers(self):
            return [{"id": "copilot", "name": "GitHub Copilot", "available": True, "background": False},
                    {"id": "codex", "name": "Codex", "available": True, "background": True},
                    {"id": "claude", "name": "Claude Code", "available": True, "subscription_available": False}]

    runtime = Adapter()
    with client(tmp_path / "host", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        settings = "/api/projects/" + project["id"]
        http.patch(settings, json={"github_role_watch": False, "provider": "copilot"}).raise_for_status()
        git(repo, "remote", "add", "origin", "https://github.com/" + source.repo)
        watch = post(http, "/watches", {"kind": "github_notifications", "inbox_mode": "assigned",
                     "project_id": project["id"], "repository": source.repo, "backfill_days": 1})
        def failed():
            store = http.app.state.host.store
            return next((r for r in store.items("run") if r.get("source_run_id") == watch["last_run_id"]
                         and r["status"] == "blocked"), None)
        blocked = eventually(failed)
        assert "GitHub Copilot does not support background tasks" in blocked["summary"]
        assert "Available agents include Codex." in blocked["summary"] and "Claude" not in blocked["summary"]
        assert "Project settings → Agents" in blocked["summary"] and "Retry turn" in blocked["summary"]
        assert not runtime.calls
        http.patch(settings, json={"provider": "codex"}).raise_for_status()
        retried = done(http, post(http, "/runs/" + blocked["id"] + "/retry")["run"])
        assert retried["provider"] == "codex" and runtime.calls[-1]["background"]


@pytest.mark.parametrize("recovery", ["retry", "replace", "remove"])
def test_issue_fix_waits_for_review_retry_and_owner(tmp_path, repo, monkeypatch, recovery):
    source = Assigned()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    def unexpected_publish(*args):
        pytest.fail("GitHub publication requires a separate owner decision.")
    monkeypatch.setattr(native_extensions, "gh_json", unexpected_publish)
    (repo / "untracked.md").write_text("Private working note")
    (repo / "dirty.py").write_text("committed = True\n")
    git(repo, "add", "dirty.py")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Fixture")
    (repo / "dirty.py").write_text("owner_edit = True\n")

    class Worker(Runtime):
        def providers(self):
            return [{"id": p, "available": True} for p in ("claude", "codex")]

        async def run_agent(self, *, emit, **kw):
            self.calls.append(kw)
            await emit({"type": "session", "session_id": kw["session_key"]})
            if kw["review"]:
                packet = json.loads(Path(kw["cwd"], "review.json").read_bytes())
                assert "+fixed" in packet["proposals"][0]["diff"]
                assert packet["proposals"][1]["value"]["body"] == "The example is corrected in the draft."
                if len(self.calls) == 2:
                    raise RuntimeError("Temporary reviewer failure")
                return {"text": "Verified the correction.", "session_id": kw["session_key"]}
            assert kw["background"] and kw["extensions"]["github_fix"]
            assert kw["provider"] == "claude" and Path(kw["cwd"]) != repo
            assert {p.name for p in Path(kw["cwd"]).iterdir()} == {"a.py"}
            await emit({"type": "experiment_edit", "path": "a.py", "base_sha256": digest(b"original\n"), "content": "fixed\n"})
            result = await emit({"type": "workspace_proposal", "proposal": {"tool": "draft_github_reply",
                                 "arguments": {"action": "comment", "repository": source.repo, "number": 8,
                                               "body": "The example is corrected in the draft."}}})
            assert "approval_id" in result
            return {"text": recommend_review(kw["prompt"], "Validated the issue and drafted a correction."), "session_id": kw["session_key"]}

    with client(tmp_path / "host", Worker()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"github_role_watch": False, "provider": "claude",
                   "reviewer_profiles": [{"name": "Checks", "provider": "codex", "automatic": True}]}).raise_for_status()
        git(repo, "remote", "add", "origin", "https://github.com/" + source.repo)
        watch = post(http, "/watches", {"kind": "github_notifications", "inbox_mode": "assigned",
                     "project_id": project["id"], "repository": source.repo, "backfill_days": 1})
        chat_id = http.get("/api/runs/" + watch["last_run_id"]).json()["chat_id"]
        def runs():
            return http.get("/api/chats/" + chat_id).json()["runs"]
        def failed_review():
            return next((r for r in runs() if r.get("review_of") and r["status"] == "failed"), None)

        review = eventually(failed_review)
        assert review["summary"] == "Temporary reviewer failure"
        def proposals():
            return [a for a in http.get("/api/state").json()["approvals"] if a["run_id"] == review["review_of"]]
        edits = proposals()
        assert [a["status"] for a in edits] == ["preparing", "preparing"]
        for item in edits:
            assert http.post("/api/approvals/" + item["id"] + "/approve").status_code == 409
        assert (repo / "a.py").read_text() == "original\n"
        if recovery == "retry":
            done(http, post(http, "/runs/" + review["id"] + "/retry"))
        else:
            replacement = [{"name": "Alternate", "provider": "claude", "automatic": True}] if recovery == "replace" else []
            http.patch("/api/projects/" + project["id"], json={"reviewer_profiles": replacement}).raise_for_status()
            if replacement:
                newer = next(r for r in runs() if r.get("reviewer_name") == "Alternate")
                done(http, newer)
        assert [a["status"] for a in proposals()] == ["pending", "pending"]
        response = next(a for a in edits if a.get("tool") == "draft_github_reply")
        file = next(a for a in edits if a["kind"] == "file_edit")
        assert post(http, "/approvals/" + response["id"] + "/reject")["status"] == "rejected"
        git(repo, "remote", "set-url", "origin", "https://github.com/elsewhere/different")
        assert http.post("/api/approvals/" + file["id"] + "/approve").status_code == 409
        assert next(a for a in proposals() if a["id"] == file["id"])["status"] == "pending"
        assert (repo / "a.py").read_text() == "original\n"
        git(repo, "remote", "set-url", "origin", "https://github.com/" + source.repo)
        assert post(http, "/approvals/" + file["id"] + "/approve")["status"] == "approved"
        assert (repo / "a.py").read_text() == "fixed\n"


def test_delayed_feedback_rechecks_changed_head_with_original_review(tmp_path, monkeypatch):
    github = Github()
    monkeypatch.setattr(github_inbox, "gh_json", github)
    store = Store(tmp_path)
    try:
        old = "4" * 40
        watch = store.add("watch", inbox_mode="contributor", account="owner")
        sensor = store.add("run", subject_number=7, repository=github.repo, revision=old, remote_kind="pr",
                           evidence=[{"kind": "feedback", "title": "Copilot", "content": "Check the sample."},
                                     {"kind": "diff", "title": "old", "content": "old head diff"}])
        asyncio.run(pr_checks.prepare(store, {"source_run_id": sensor["id"], "watch_id": watch["id"], "github_work": "feedback_fix"}))
        sensor = store.get("run", sensor["id"])
        assert sensor["observed_revision"] == old and sensor["revision"] == github.head
        assert "Check the sample." in str(sensor["evidence"]) and "old head diff" not in str(sensor["evidence"])
        files = json.loads(artifacts.read(tmp_path, sensor["source_fixture"]))
        assert files["sample.json"]["text"] == github.content.decode()
    finally:
        store.close()


@pytest.mark.parametrize("checkout", ["branch", "detached", "advanced"])
def test_partial_pr_validation_applies_only_to_reviewed_checkout(repo, tmp_path, monkeypatch, checkout):
    git(repo, "remote", "add", "upstream", "git@github.com:org/fixture.git")
    git(repo, "remote", "add", "origin", "git@github.com:contributor/fork.git")
    (repo / "test_unrelated.py").write_text("import unittest\n")
    data = tmp_path / "host"
    store = Store(data)
    try:
        project = store.add("project", path=str(repo), name="Fixture")
        watch = store.add("watch", repository="org/fixture")
        partial = {"a.py": {"text": "original\n", "sha256": digest(b"original\n")}}
        head = git(repo, "rev-parse", "HEAD")
        pull = {"state": "open", "head": {"ref": "feature/foo", "repo": {"full_name": "contributor/fork"}, "sha": head}}
        monkeypatch.setattr(github_inbox, "gh_json", lambda endpoint: (pull, {}))
        sensor = store.add("run", repository="org/fixture", subject_number=3, feedback_target=github_drafts.target(pull),
                           source_fixture=artifacts.save(data, json.dumps(partial).encode()))
        writer = store.add("run", project_id=project["id"], watch_id=watch["id"], source_run_id=sensor["id"],
                           chat_id="pr-chat", github_work="feedback_fix", status="running")
        proposal = drafts.create_draft(store, writer, {"path": "a.py", "content": "fixed\n", "base_sha256": digest(b"original\n")})
        store.set_setting("experiment-inputs:" + writer["id"], experiment_workspace.evaluation_inputs(partial))
        finish_github_proposals(store, store.update("run", writer["id"], status="completed"))
        assert store.get("approval", proposal["id"])["status"] == "pending"
        with pytest.raises(Problem):
            drafts.apply_draft(store, proposal["id"])
        assert (repo / "a.py").read_text() == "original\n" and store.get("approval", proposal["id"])["status"] == "pending"
        if checkout == "detached":
            git(repo, "switch", "--detach", head)
        else:
            git(repo, "switch", "-c", "feature/foo")
        if checkout == "advanced":
            pull["head"]["sha"] = "d" * 40
            with pytest.raises(Problem, match="head changed"):
                asyncio.run(github_drafts.verify_remote(store, store.get("approval", proposal["id"])))
            assert store.get("approval", proposal["id"])["status"] == "stale"
            assert (repo / "a.py").read_text() == "original\n"
            return
        asyncio.run(github_drafts.verify_remote(store, store.get("approval", proposal["id"])))
        receipt = drafts.apply_draft(store, proposal["id"])
        assert receipt["status"] == "approved"
        applied = Path(receipt["applied_checkout"])
        assert (applied / "a.py").read_text() == "fixed\n"
        if checkout == "detached":
            assert applied != repo
            assert (repo / "a.py").read_text() == "original\n"
        else:
            assert applied == repo
    finally:
        store.close()


@pytest.fixture
def feedback_files(repo, tmp_path, monkeypatch, request):
    source = repo
    if getattr(request, "param", None) == "remote-only":
        source = tmp_path / "remote pull request"
        git(repo, "clone", "--no-local", str(repo), str(source))
        git(source, "config", "user.name", "PR Author")
        git(source, "config", "user.email", "author@example.test")
    git(repo, "remote", "add", "upstream", "https://github.com/team/library.git")
    git(repo, "remote", "add", "origin", "git@github.com:contributor/fork.git")
    git(source, "config", "core.autocrlf", "false")
    git(source, "switch", "-c", "feature/feedback")
    files = {"a.py": "PR contents\n", "test_a.py": "original test\n"}
    for filename, original in files.items():
        (source / filename).write_bytes(original.encode())
    git(source, "add", ".")
    git(source, "-c", "commit.gpgsign=false", "commit", "-m", "Pull request")
    head = git(source, "rev-parse", "HEAD")
    if source != repo:
        git(source, "update-ref", "refs/pull/84/head", head)
    git(source, "switch", "main")
    pull = {"state": "open", "head": {"sha": head, "ref": "feature/feedback", "repo": {"full_name": "contributor/fork"}}}

    def remote(endpoint):
        assert endpoint == "/repos/team/library/pulls/84"
        return pull, {}

    monkeypatch.setattr(github_inbox, "gh_json", remote)
    data = tmp_path / "host"
    with client(data) as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        store = http.app.state.host.store
        captured = {name: {"text": body, "sha256": digest(body.encode())} for name, body in files.items()}
        sensor = store.add("run", repository="team/library", subject_number=84, status="completed",
                           feedback_target=github_drafts.target(pull), source_fixture=artifacts.save(data, json.dumps(captured).encode()))
        writer = store.add("run", project_id=project["id"], chat_id=chat["id"], source_run_id=sensor["id"],
                           github_work="feedback_fix", status="running")
        edits = {}
        for filename, body in files.items():
            draft = drafts.create_draft(store, writer, {"path":filename, "content":"fixed " + body, "base_sha256":digest(body.encode())})
            edits[filename] = draft["id"]
        store.set_setting("experiment-inputs:" + writer["id"], experiment_workspace.evaluation_inputs(captured))
        finish_github_proposals(store, store.update("run", writer["id"], status="completed"))
    return data, pull, edits


@pytest.mark.parametrize("branch", ["matching", "missing", "different revision"])
def test_feedback_apply_reuses_checkout_across_files_and_restart(repo, tmp_path, feedback_files, branch):
    data, pull, edits = feedback_files
    head = pull["head"]["sha"]
    # An unrelated branch can point to exactly the same commit.
    decoy = tmp_path / "another topic"
    git(repo, "worktree", "add", "-b", "other-topic", str(decoy), head)
    linked = tmp_path / "already open PR checkout"
    if branch != "missing":
        if branch == "different revision":
            git(repo, "branch", "-f", "feature/feedback", "main")
        git(repo, "worktree", "add", str(linked), "feature/feedback")
        (linked / "my note.txt").write_text("unfinished notes")
        git(linked, "add", "my note.txt")
    else:
        git(repo, "branch", "-D", "feature/feedback")
    (repo / "a.py").write_text("my unrelated edit")
    root_status = git(repo, "status", "--porcelain")

    with client(data) as http:
        receipt = post(http, f"/approvals/{edits['a.py']}/approve")
        assert receipt["status"] == "approved"
        applied = Path(receipt["applied_checkout"]).resolve()
        assert applied not in (repo, decoy)
        if branch == "matching":
            assert applied == linked
        if branch == "different revision":
            assert applied != linked and git(linked, "rev-parse", "HEAD") != head
        assert git(applied, "rev-parse", "HEAD") == head
        assert (applied / "a.py").read_text() == "fixed PR contents\n"
        assert (applied / "test_a.py").read_text() == "original test\n"

    with client(data) as http:
        assert post(http, f"/approvals/{edits['a.py']}/approve")["applied_checkout"] == str(applied)
        second = post(http, f"/approvals/{edits['test_a.py']}/approve")
        assert second["status"] == "approved" and Path(second["applied_checkout"]).resolve() == applied
        assert (applied / "test_a.py").read_text() == "fixed original test\n"
    if branch != "missing":
        assert git(linked, "show", ":my note.txt") == "unfinished notes"
    assert git(applied, "show", ":a.py") == "PR contents"
    assert git(repo, "branch", "--show-current") == "main" and git(repo, "status", "--porcelain") == root_status
    assert (repo / "a.py").read_text() == "my unrelated edit" and not (repo / "test_a.py").exists()
    assert git(decoy, "status", "--porcelain") == ""


def checkout_paths(porcelain):
    return {Path(line.removeprefix("worktree ")).resolve() for line in porcelain.splitlines()
            if line.startswith("worktree ")}


def test_two_windows_applying_sibling_pr_drafts_share_one_checkout(repo, feedback_files):
    data, _, edits = feedback_files
    # The fixture's ordinary project chat already owns a separate checkout.
    before = checkout_paths(git(repo, "worktree", "list", "--porcelain"))
    with client(data) as http, ThreadPoolExecutor(max_workers=3) as windows:
        def approve(identifier):
            return post(http, f"/approvals/{identifier}/approve")
        receipts = list(windows.map(approve, [edits["a.py"], edits["test_a.py"], edits["a.py"]]))
        assert {item["status"] for item in receipts} == {"approved"}
        roots = {Path(item["applied_checkout"]) for item in receipts}
        assert len(roots) == 1
        checkout = roots.pop()
        assert checkout != repo
        assert (checkout / "a.py").read_text() == "fixed PR contents\n"
        assert (checkout / "test_a.py").read_text() == "fixed original test\n"
    assert checkout.resolve() not in before
    assert checkout_paths(git(repo, "worktree", "list", "--porcelain")) == before | {checkout.resolve()}


def test_pr_closes_while_preparing_worktree(repo, feedback_files, monkeypatch):
    data, pull, edits = feedback_files
    worktrees_before = git(repo, "worktree", "list", "--porcelain")
    def remote(endpoint):
        assert endpoint == "/repos/team/library/pulls/84"
        if git(repo, "worktree", "list", "--porcelain") != worktrees_before:
            return {**pull, "state": "closed", "merged": True}, {}
        return pull, {}
    monkeypatch.setattr(github_inbox, "gh_json", remote)
    with client(data) as http:
        result = http.post(f"/api/approvals/{edits['a.py']}/approve")
        assert result.status_code == 409 and "merged" in result.text.lower()
        store = http.app.state.host.store
        assert all(store.get("approval", identifier)["status"] == "stale" for identifier in edits.values())
    assert (repo / "a.py").read_text() == "original\n"
    before = checkout_paths(worktrees_before)
    after = checkout_paths(git(repo, "worktree", "list", "--porcelain"))
    assert before < after
    reviewed, = after - before
    assert git(reviewed, "status", "--porcelain") == ""
    assert (reviewed / "a.py").read_text() == "PR contents\n"


def test_retry_after_file_write_recovers_receipt_offline(feedback_files, monkeypatch):
    data, _, edits = feedback_files
    identifier = edits["a.py"]
    with client(data) as http:
        store = http.app.state.host.store
        proposal = store.get("approval", identifier)
        asyncio.run(github_drafts.verify_remote(store, proposal))
        update = store.update
        def interrupt_receipt(kind, key, **fields):
            if (kind, key, fields.get("status")) == ("approval", identifier, "approved"):
                raise OSError("interrupted receipt")
            return update(kind, key, **fields)
        with monkeypatch.context() as patch:
            patch.setattr(store, "update", interrupt_receipt)
            with pytest.raises(OSError, match="interrupted receipt"):
                drafts.apply_draft(store, identifier)
        pending = store.get("approval", identifier)
        assert pending["status"] == "pending" and pending["applying"] is True
        changed = Path(pending["applied_checkout"]) / "a.py"
        assert changed.read_text() == "fixed PR contents\n"
        before = changed.stat()
    monkeypatch.setattr(github_inbox, "gh_json", lambda endpoint: pytest.fail("receipt recovery accessed GitHub"))
    with client(data) as http:
        recovered = post(http, f"/approvals/{identifier}/approve")
        assert recovered["status"] == "approved" and recovered["applying"] is False
        assert Path(recovered["applied_checkout"]) == changed.parent
        after = changed.stat()
        assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


@pytest.mark.parametrize("change", ["advanced", "closed", "merged", "different fork", "offline", "different repository", "local edit"])
def test_feedback_apply_keeps_changes_in_place_if_head_or_target_disagrees(repo, tmp_path, feedback_files, monkeypatch, change):
    data, pull, edits = feedback_files
    linked = tmp_path / "pull checkout"
    if change == "local edit":
        git(repo, "worktree", "add", str(linked), "feature/feedback")
        (linked / "a.py").write_text("a local fix in progress")
    elif change == "advanced":
        pull["head"]["sha"] = "4" * 40
    elif change in {"closed", "merged"}:
        pull["state"] = "closed"
        pull["merged"] = change == "merged"
    elif change == "different fork":
        pull["head"]["repo"]["full_name"] = "other/fork"
    elif change == "different repository":
        git(repo, "remote", "remove", "upstream")
        git(repo, "remote", "set-url", "origin", "https://github.com/other/library.git")
    else:
        def disconnected(endpoint):
            raise SourceError("Network unavailable")
        monkeypatch.setattr(github_inbox, "gh_json", disconnected)

    before = git(repo, "worktree", "list", "--porcelain")
    with client(data) as http:
        approval = edits["a.py"]
        response = http.post(f"/api/approvals/{approval}/approve")
        assert response.status_code == 409, response.text
        store = http.app.state.host.store
        status = store.get("approval", approval)["status"]
        assert status == ("pending" if change in {"offline", "different repository"} else "stale")
        if change in {"advanced", "closed", "merged", "different fork"}:
            sibling = store.get("approval", edits["test_a.py"])
            assert sibling["status"] == "stale"
            if change == "merged":
                assert "merged" in sibling["description"].lower()
        else:
            assert store.get("approval", edits["test_a.py"])["status"] == "pending"
    assert git(repo, "worktree", "list", "--porcelain") == before
    assert (repo / "a.py").read_text() == "original\n"
    if change == "local edit":
        assert (linked / "a.py").read_text() == "a local fix in progress"


@pytest.mark.parametrize("feedback_files", ["remote-only"], indirect=True)
@pytest.mark.parametrize("ref_moves", [False, True])
def test_feedback_apply_fetches_exact_pull_ref_if_commit_is_missing(repo, tmp_path, feedback_files, monkeypatch, ref_moves):
    from chaathans import git_actions

    data, pull, edits = feedback_files
    remote = tmp_path / "remote pull request"
    head = pull["head"]["sha"]
    assert not git_actions.text(repo, "rev-parse", "--verify", head + "^{commit}", optional=True)
    if ref_moves:
        git(remote, "update-ref", "refs/pull/84/head", "main")
    refs_before = git(repo, "show-ref")
    fetches = []
    run_git = git_actions.git

    def local_transport(root, *args, **kwargs):
        if "fetch" in args:
            # Substitute only the network endpoint. Git performs the real ref lookup and object transfer.
            url = "https://github.com/team/library.git"
            assert args[-2:] == (url, "refs/pull/84/head:refs/chaathans/pr")
            assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "https"
            fetches.append(url)
            args = (*args[:-2], str(remote), args[-1])
            kwargs["env"] = {**kwargs["env"], "GIT_ALLOW_PROTOCOL":"file"}
        return run_git(root, *args, **kwargs)

    monkeypatch.setattr(git_actions, "git", local_transport)
    with client(data) as http:
        response = http.post(f"/api/approvals/{edits['a.py']}/approve")
        if ref_moves:
            assert response.status_code == 409 and "revision" in response.json()["detail"]
            assert http.app.state.host.store.get("approval", edits["a.py"])["status"] == "pending"
        else:
            response.raise_for_status()
            applied = Path(response.json()["applied_checkout"])
            assert applied != repo and git(applied, "rev-parse", "HEAD") == head
            assert (applied / "a.py").read_text() == "fixed PR contents\n"
    assert len(fetches) == 1
    assert git(repo, "show-ref") == refs_before and git(repo, "status", "--porcelain") == ""


def test_large_review_can_read_every_comment_through_its_own_mcp(tmp_path):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install the bundled adapters to test the MCP client.")
    records = []
    for number in range(20):
        row = {"id": number + 1, "user": {"login": "reviewer"}, "state": "COMMENTED",
               "submitted_at": "2026-08-01T12:00:00Z", "body": str(number) + "x" * (17000 if number == 0 else 2990)}
        _, feedback = github_roles.feedback_entry("review", row, "org/demo", 1, "me", "")
        records.append(feedback)
    sensor = {"id": "sensor", "evidence": records, "github_work": "feedback_fix"}
    summary = orchestration.source_evidence(sensor)
    assert len(summary["feedback_index"]) == summary["feedback_count"] == len(records)
    def read_all(directory, enabled):
        servers, _ = session_servers(directory, {"github_feedback": records} if enabled else {}, True, False, False)
        js = """
const fs = require('node:fs'), path = require('node:path');
const server = JSON.parse(fs.readFileSync(0, 'utf8'));
const dep = require('node:module').createRequire(path.join(server.args[1], 'package.json'));
const {Client} = dep('@modelcontextprotocol/sdk/client/index.js');
const {StdioClientTransport} = dep('@modelcontextprotocol/sdk/client/stdio.js');
(async () => {
  const client = new Client({name:'feedback-check', version:'1'});
  await client.connect(new StdioClientTransport({command:server.command, args:server.args}));
  try {
    const available = (await client.listTools()).tools.some(t => t.name === 'read_github_feedback');
    const result = [];
    if (available) {
      let cursor = {index:0};
      do {
        const response = await client.callTool({name:'read_github_feedback', arguments:cursor});
        const page = JSON.parse(response.content[0].text);
        for (const item of page.items) result[item.index] = (result[item.index] || '') + item.content;
        cursor = page.next;
      } while (cursor);
    }
    console.log(JSON.stringify(result));
  } finally { await client.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run([node(), "-e", js], input=json.dumps(servers[0]), capture_output=True,
                                text=True, timeout=20, check=True)
        return json.loads(result.stdout)
    assert read_all(tmp_path / "github", True) == [row["content"] for row in records]
    assert read_all(tmp_path / "unrelated", False) == []
