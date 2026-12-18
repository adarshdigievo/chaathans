"""Owner follow-ups must read the work and the feedback that belong to their chat."""

import asyncio
import json
import sys
import threading
from pathlib import Path

import pytest

from chaathans import agent_runtime, artifacts, copilot_adapter, drafts, experiment_workspace, github_drafts, github_inbox, github_roles
from chaathans.paths import digest
from chaathans.reviewers import finish_github_proposals
from test_core_api import Runtime, client, eventually, post
from test_git_actions import repo, run as git


class WorkspaceReader(Runtime):
    """Use the production provider workspace setup and replace the model with a file reader."""

    def __init__(self):
        super().__init__()
        self.release_readers = threading.Event()

    def providers(self):
        return [{"id": provider, "available": True, "review": True} for provider in ("claude", "copilot")]

    async def run_agent(self, *, provider, cwd, session_key, session_dir, prompt, background, review, extensions, emit, **kw):
        if provider == "copilot":
            assert review
            _, _, config = copilot_adapter.launch(sys.executable, session_dir, cwd)
        else:
            _, config = agent_runtime.prepare(provider, Path(session_dir), sys.executable, Path(cwd), background,
                                              review, extensions)
        work = Path(config["cwd"])
        self.calls.append({"prompt": prompt, "session_key": session_key, "work": work, "source": Path(cwd), "provider": provider, "review": review})
        while not self.release_readers.is_set():
            await asyncio.sleep(0.01)
        if review and (Path(cwd) / "review.json").is_file():
            # Copilot's restricted reviewer can only see the serialized prompt.
            # Claude can also inspect the frozen file in its private workspace.
            if provider == "copilot":
                packet = json.loads(prompt.split("SHA-256 ")[1].split("\n", 1)[1])
            else:
                packet = json.loads((work / "review.json").read_text())
            original, = [row for row in packet["github_followup"]["local_edits"] if row["path"] == "a.py"]
            current, = packet["proposals"]
            text = original["current_diff_from_reviewed_revision"] + current["diff"]
        elif provider == "copilot":
            # The restricted Copilot reviewer reads the host's source excerpts.
            assert not (work / "a.py").exists()
            excerpt = json.loads(prompt.split("Project file excerpts and paths (source material):\n")[1])
            text = excerpt["files"]["a.py"]["text"].strip()
        else:
            text = (work / "a.py").read_text().strip()
        if not review and prompt.endswith("Ask both peers to inspect a.py."):
            result = await emit({"type": "helper_request", "arguments": {"requests": [
                {"profile": name, "question": "Inspect a.py against the original reviewer comment.", "paths": ["a.py"]}
                for name in ("Claude peer", "Copilot peer")
            ]}})
            text = " / ".join(answer["result"] for answer in result["results"])
        if not review and prompt.endswith("Add the follow-up check."):
            change = {"path": "verification.py", "content": "verified = True\n", "base_sha256": None}
            (work / change["path"]).write_text(change["content"])
            await emit({"type": "experiment_edit", **change})
        return {"text": text, "session_id": session_key}


def feedback_chat(http, project, watch, number, pull, comment, *, reviewer="author", comment_id=None):
    store = http.app.state.host.store
    chat = store.add("chat", project_id=project["id"], watch_id=watch["id"], watch_kind=watch["kind"],
                     title=f"Feedback on PR {number}", archived=False, origin="watch", author="Chaathans")
    _, entry = github_roles.feedback_entry("comment", {
        "id": comment_id or number * 5, "user": {"login": reviewer}, "created_at": "2026-02-10T00:00:00Z",
        "body": comment,
    }, "team/library", number, "owner", "")
    contents = "original\n"
    captured = {"a.py": {"text": contents, "sha256": digest(contents.encode())}}
    sensor = store.add("run", chat_id=chat["id"], project_id=project["id"], watch_id=watch["id"],
                       origin="watch", provider="github-inbox", status="completed", remote_kind="pr",
                       github_event="pr_review", github_work="feedback_fix", repository="team/library",
                       subject_number=number, title=chat["title"], summary=chat["title"],
                       evidence=[entry], revision=pull["head"]["sha"], feedback_target=github_drafts.target(pull),
                       source_fixture=artifacts.save(store.directory, json.dumps(captured).encode()))
    writer = store.add("run", project_id=project["id"], chat_id=chat["id"], watch_id=watch["id"],
                       origin="watch", provider="claude", source_run_id=sensor["id"], title=chat["title"],
                       github_work="feedback_fix", status="running")
    proposal = drafts.create_draft(store, writer, {
        "path": "a.py", "content": f"fixed in PR {number}\n", "base_sha256": captured["a.py"]["sha256"],
    })
    store.set_setting("experiment-inputs:" + writer["id"], experiment_workspace.evaluation_inputs(captured))
    finish_github_proposals(store, store.update("run", writer["id"], status="completed"))
    return chat, proposal


def send(http, chat, content):
    return post(http, f"/chats/{chat['id']}/messages", {"content": content, "provider": "claude"})["run"]


def completed(http, run):
    def terminal():
        result = http.get("/api/runs/" + run["id"]).json()
        return result if result["status"] in {"completed", "blocked", "failed"} else None
    result = eventually(terminal)
    assert result["status"] == "completed", result["summary"]
    return result


@pytest.fixture
def pr_head(repo):
    # A draft records byte hashes. Keep the fixture stable across Git's system newline settings.
    git(repo, "config", "core.autocrlf", "false")
    (repo / "a.py").write_bytes(b"original\n")
    git(repo, "add", "a.py")
    git(repo, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "Reviewed PR revision")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def parallel_prs(repo, pr_head, tmp_path, monkeypatch):
    # Both PRs point at the SAME commit in the same repository. Only their checkout
    # and their own review conversation distinguish their uncommitted work.
    head = pr_head
    git(repo, "remote", "add", "origin", "https://github.com/team/library.git")
    cases = [(21, "Handle an empty page cursor."), (22, "Keep leading whitespace in table cells.")]
    pulls, checkouts = {}, {}
    for number, _ in cases:
        name = f"fix/topic-{number}"
        checkouts[number] = tmp_path / f"PR {number} checkout"
        git(repo, "worktree", "add", "-b", name, str(checkouts[number]), head)
        pulls[f"/repos/team/library/pulls/{number}"] = {
            "state": "open", "head": {"sha": head, "ref": name, "repo": {"full_name": "team/library"}},
        }
    monkeypatch.setattr(github_inbox, "gh_json", lambda endpoint: (pulls[endpoint], {}))
    (repo / "a.py").write_text("unfinished main work\n")
    data = tmp_path / "store"
    with client(data) as http:
        project = post(http, "/projects", {"path": str(repo)})
        watch = http.app.state.host.store.add("watch", project_id=project["id"], kind="github_notifications",
                                             repository="team/library", enabled=False, last_status="idle")
        ordinary = post(http, "/chats", {"project_id": project["id"]})
        chats = {}
        for number, comment in cases:
            chat, proposal = feedback_chat(http, project, watch, number, pulls[f"/repos/team/library/pulls/{number}"], comment)
            chats[number] = chat
            receipt = post(http, f"/approvals/{proposal['id']}/approve")
            assert Path(receipt["applied_checkout"]).resolve() == checkouts[number].resolve()

    return data, project, ordinary, chats, cases, checkouts


@pytest.mark.parametrize("file_edits", ["native", "review"])
def test_parallel_owner_followups_read_their_approved_checkouts_after_restart(repo, parallel_prs, file_edits):
    data, project, ordinary, chats, cases, checkouts = parallel_prs
    reader = WorkspaceReader()
    with client(data, reader) as http:
        http.patch("/api/projects/" + project["id"], json={"file_edits": file_edits}).raise_for_status()
        try:
            runs = {number: send(http, chats[number], "Check the fix against the original feedback.") for number, _ in cases}
            plain_run = send(http, ordinary, "Inspect my current project file.")
            eventually(lambda: len(reader.calls) == 3)
        finally:
            reader.release_readers.set()
        for number, comment in cases:
            run = completed(http, runs[number])
            assert run["summary"] == f"fixed in PR {number}"
            call, = [call for call in reader.calls if call["session_key"] == run["session_key"]]
            assert call["source"].resolve() == checkouts[number].resolve()
            assert (call["work"].resolve() == call["source"].resolve()) is (file_edits == "native")
            assert comment in call["prompt"]
            assert all(other not in call["prompt"] for i, other in cases if i != number)
        plain = completed(http, plain_run)
        assert plain["summary"] == "original"
        ordinary_call, = [call for call in reader.calls if call["session_key"] == plain["session_key"]]
        assert ordinary_call["source"].resolve() == Path(ordinary["worktree"]["path"])
        assert ordinary_call["source"].resolve() != repo.resolve()
        assert all(comment not in ordinary_call["prompt"] for _, comment in cases)
        side = post(http, f"/chats/{chats[22]['id']}/side-chat")
        sidebar = completed(http, send(http, side, "What does the change in this PR do?"))
        assert sidebar["summary"] == "fixed in PR 22"
        assert reader.calls[-1]["source"].resolve() == checkouts[22].resolve()
        assert cases[1][1] in reader.calls[-1]["prompt"] and cases[0][1] not in reader.calls[-1]["prompt"]

    assert git(repo, "branch", "--show-current") == "main"
    assert (repo / "a.py").read_text() == "unfinished main work\n"


def test_followup_file_proposal_applies_only_in_its_pr(repo, parallel_prs, monkeypatch):
    data, project, _, chats, _, checkouts = parallel_prs
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(data, reader) as http:
        http.patch("/api/projects/" + project["id"], json={"file_edits": "review"}).raise_for_status()
        run = completed(http, send(http, chats[21], "Add the follow-up check."))
        change, = http.app.state.host.store.items("approval", run_id=run["id"])
        assert change["status"] == "pending"
        assert not (checkouts[21] / "verification.py").exists()
        applied = post(http, f"/approvals/{change['id']}/approve")
        assert applied["status"] == "approved"
        assert (checkouts[21] / "verification.py").read_text() == "verified = True\n"
        assert not (checkouts[22] / "verification.py").exists()
        assert not (repo / "verification.py").exists()
        # A separate task changes this checkout after the run was finished.
        # Both reviewer providers must report what the original owner turn saw.
        (checkouts[21] / "a.py").write_text("later work after review was frozen\n")
        monkeypatch.setattr(copilot_adapter, "selected_account", lambda: {"login": "fixture", "host": "github.com"})
        for provider in ("claude", "copilot"):
            review = completed(http, post(http, f"/runs/{run['id']}/review", {"provider": provider, "model": "peer-model"}))
            assert "+fixed in PR 21" in review["summary"]
            assert "+verified = True" in review["summary"]
            assert "later work" not in review["summary"]



def test_foreground_delegation_gives_both_peers_the_same_review_and_changes(parallel_prs, monkeypatch):
    data, _, _, chats, cases, checkouts = parallel_prs
    reader = WorkspaceReader()
    reader.release_readers.set()
    monkeypatch.setattr(copilot_adapter, "selected_account", lambda: {"login": "fixture", "host": "github.com"})
    with client(data, reader) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": [
            {"name": name, "provider": provider, "model": "peer-model", "automatic": False}
            for name, provider in (("Claude peer", "claude"), ("Copilot peer", "copilot"))
        ]}).raise_for_status()
        run = completed(http, send(http, chats[21], "Ask both peers to inspect a.py."))
        assert run["summary"] == "fixed in PR 21 / fixed in PR 21"
        peers = [row for row in reader.calls if row["review"]]
        assert {row["provider"] for row in peers} == {"claude", "copilot"}
        for row in peers:
            assert row["source"].resolve() != checkouts[21].resolve()
            assert (row["source"] / "a.py").read_bytes() == (checkouts[21] / "a.py").read_bytes()
            assert row["work"].resolve() != row["source"].resolve()
            assert cases[0][1] in row["prompt"] and cases[1][1] not in row["prompt"]


def test_private_followup_reads_changes_made_between_turns(parallel_prs):
    data, project, _, chats, _, checkouts = parallel_prs
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(data, reader) as http:
        http.patch("/api/projects/" + project["id"], json={"file_edits": "review"}).raise_for_status()
        first = completed(http, send(http, chats[21], "Inspect a.py."))
        assert first["summary"] == "fixed in PR 21"
        (checkouts[21] / "a.py").write_text("updated independently after approval\n")
        second = completed(http, send(http, chats[21], "Read the current a.py again."))
        assert second["summary"] == "updated independently after approval"
        context = reader.calls[-1]["prompt"]
        assert "+updated independently after approval" in context


def test_reassigned_worktree_never_redirects_followup_to_main_or_another_pr(repo, parallel_prs):
    data, _, _, chats, _, checkouts = parallel_prs
    git(checkouts[21], "switch", "-c", "owners-unrelated-work")
    (checkouts[21] / "a.py").write_text("unrelated pending work\n")
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(data, reader) as http:
        wrong = send(http, chats[21], "Inspect the PR file now.")
        result = eventually(lambda: r if (r := http.get("/api/runs/" + wrong["id"]).json())["status"] in
                            {"completed", "blocked", "failed"} else None)
        assert result["status"] == "blocked", result["summary"]
        assert not reader.calls
        assert completed(http, send(http, chats[22], "Inspect the PR file now."))["summary"] == "fixed in PR 22"
    assert (repo / "a.py").read_text() == "unfinished main work\n"
    assert (checkouts[21] / "a.py").read_text() == "unrelated pending work\n"


def test_two_forks_with_identical_branch_and_commit_get_separate_checkouts(repo, pr_head, tmp_path, monkeypatch):
    head = pr_head
    git(repo, "remote", "add", "origin", "https://github.com/team/library.git")
    git(repo, "remote", "add", "alice", "https://github.com/alice/fork.git")
    git(repo, "update-ref", "refs/remotes/alice/topic", head)
    git(repo, "worktree", "add", "-b", "topic", str(tmp_path / "Alice checkout"), head)
    git(repo, "branch", "--set-upstream-to", "alice/topic", "topic")
    git(repo, "switch", "--detach", head)
    (repo / "owner-note.txt").write_text("work in progress")
    pulls = {}
    monkeypatch.setattr(github_inbox, "gh_json", lambda endpoint: (pulls[endpoint], {}))
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(tmp_path / "state", reader) as http:
        project = post(http, "/projects", {"path": str(repo)})
        watch = http.app.state.host.store.add("watch", project_id=project["id"], kind="github_notifications",
                                             repository="team/library", enabled=False, last_status="idle")
        tasks, paths = [], []
        for number, owner in ((31, "alice"), (32, "bob")):
            pull = {"state": "open", "head": {"sha": head, "ref": "topic", "repo": {"full_name": owner + "/fork"}}}
            pulls[f"/repos/team/library/pulls/{number}"] = pull
            chat, proposal = feedback_chat(http, project, watch, number, pull, f"Check {owner}'s changes.")
            receipt = post(http, f"/approvals/{proposal['id']}/approve")
            assert receipt["status"] == "approved"
            paths.append(Path(receipt["applied_checkout"]).resolve())
            tasks.append((number, chat))
        assert len(set(paths)) == 2 and repo.resolve() not in paths
        for number, chat in tasks:
            assert completed(http, send(http, chat, "Inspect this local change."))["summary"] == f"fixed in PR {number}"
        assert (repo / "a.py").read_text() == "original\n"
        assert (repo / "owner-note.txt").read_text() == "work in progress"


def test_separate_reviews_on_same_pr_share_checkout_and_keep_their_own_feedback(parallel_prs):
    data, project, _, chats, cases, checkouts = parallel_prs
    reader = WorkspaceReader()
    reader.release_readers.set()
    with client(data, reader) as http:
        store = http.app.state.host.store
        watch = store.get("watch", chats[21]["watch_id"])
        pull = {"state": "open", "head": {"sha": git(checkouts[21], "rev-parse", "HEAD"),
                "ref": "fix/topic-21", "repo": {"full_name": "team/library"}}}
        second_comment = "Preserve the original query ordering."
        second, _ = feedback_chat(http, project, watch, 21, pull, second_comment, reviewer="other-reviewer", comment_id=500)
        for chat, expected, unrelated in ((chats[21], cases[0][1], second_comment), (second, second_comment, cases[0][1])):
            run = completed(http, send(http, chat, "Review the original comment."))
            assert run["summary"] == "fixed in PR 21"
            assert reader.calls[-1]["source"].resolve() == checkouts[21].resolve()
            assert expected in reader.calls[-1]["prompt"] and unrelated not in reader.calls[-1]["prompt"]
