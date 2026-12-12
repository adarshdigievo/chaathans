import asyncio
import subprocess

import pytest

from chaathans import git_actions as ga
from chaathans.store import Problem


def run(p, *args):
    return (
        subprocess.check_output(["git", "-C", str(p), *args], stderr=subprocess.DEVNULL)
        .decode()
        .strip()
    )


@pytest.fixture
def repo(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    run(p, "init", "-b", "main")
    run(p, "config", "user.name", "Fixture")
    run(p, "config", "user.email", "fixture@example.test")
    (p / "a.py").write_text("original\n")
    run(p, "add", "a.py")
    run(p, "-c", "commit.gpgsign=false", "commit", "-m", "Initial")
    return p


def test_review_stage_preserves_unrelated_index_and_no_draft_writes(repo):
    (repo / "a.py").write_text("approved\n")
    (repo / "other.py").write_text("already staged\n")
    run(repo, "add", "other.py")
    old = (repo / ".git/index").read_bytes()
    objects = list((repo / ".git/objects").rglob("*"))
    draft = ga.draft(repo, {"action": "stage", "paths": ["a.py"]})
    assert (repo / ".git/index").read_bytes() == old and list(
        (repo / ".git/objects").rglob("*")
    ) == objects
    assert "+approved" in draft["diff"]
    ga.apply_local(repo, draft)
    assert run(repo, "show", ":a.py") == "approved"
    assert run(repo, "show", ":other.py") == "already staged"


def test_stage_rejects_stale_source_and_new_staged_changes(repo):
    (repo / "a.py").write_text("first\n")
    proposed = ga.draft(repo, {"action": "stage", "paths": ["a.py"]})
    (repo / "a.py").write_text("different\n")
    with pytest.raises(ga.Stale):
        ga.apply_local(repo, proposed)
    (repo / "a.py").write_text("first\n")
    (repo / "more.py").write_text("more\n")
    run(repo, "add", "more.py")
    with pytest.raises(ga.Stale):
        ga.apply_local(repo, proposed)
    assert run(repo, "show", ":a.py") == "original"


def test_pr_chat_git_proposal_and_approval_use_the_same_linked_index(repo, tmp_path):
    from chaathans.native_extensions import record_proposal
    from test_core_api import client, post

    branch = "review-topic"
    tree = tmp_path / "PR worktree"
    run(repo, "remote", "add", "origin", "https://github.com/team/library.git")
    run(repo, "worktree", "add", "-b", branch, str(tree), "HEAD")
    (tree / "a.py").write_text("reviewed edit\n")
    (repo / "a.py").write_text("unrelated work\n")
    with client(tmp_path / "host") as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        store = http.app.state.host.store
        target = {"repository": "team/library", "branch": branch, "revision": run(tree, "rev-parse", "HEAD")}
        writer = store.add("run", project_id=project["id"], chat_id=chat["id"], status="completed",
                           origin="user", pr_followup={"path": str(tree), "repository": target["repository"],
                                                      "target": target})
        change = record_proposal(store, writer, {
            "tool": "draft_git_action", "arguments": {"action": "stage", "paths": ["a.py"]},
        })
        proposal = store.get("approval", change["approval_id"])
        assert "+reviewed edit" in proposal["value"]["diff"]
        url = "/api/approvals/" + proposal["id"] + "/approve"
        run(tree, "switch", "-c", "different-task")
        assert http.post(url, json={}).status_code == 409
        assert run(tree, "show", ":a.py") == "original"
        run(tree, "switch", branch)
        approved = http.post(url, json={})
        assert approved.is_success, approved.text
        assert run(tree, "show", ":a.py") == "reviewed edit"
        assert run(repo, "show", ":a.py") == "original"
        assert (repo / "a.py").read_text() == "unrelated work\n"


def test_commit_exact_tree_message_trailer_stale_and_hooks(repo):
    (repo / "a.py").write_text("changed\n")
    run(repo, "add", "a.py")
    hook = repo / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\ntouch should-not-run\nexit 1\n")
    hook.chmod(0o700)
    proposed = ga.draft(
        repo,
        {"action": "commit", "message": "Exact message"},
        ["Co-authored-by: Helper <h@example.test>"],
    )
    assert "+changed" in proposed["diff"] and proposed["message"].endswith(
        "Helper <h@example.test>"
    )
    (repo / "untracked.py").write_text("kept\n")
    rev = ga.apply_local(repo, proposed)
    assert rev == run(repo, "rev-parse", "HEAD")
    assert run(repo, "log", "-1", "--format=%B") == proposed["message"]
    assert run(repo, "ls-tree", "--name-only", "HEAD") == "a.py"
    assert not (repo / "should-not-run").exists()
    assert not (repo / ".git/index.lock").exists()


def test_proposed_commit_uses_only_visible_rules_and_preserves_git_trailers(repo, tmp_path):
    from test_core_api import client, post
    from chaathans.native_extensions import record_proposal

    (repo / "a.py").write_text("new content\n")
    run(repo, "add", "a.py")
    with client(tmp_path / "host") as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        other = post(http, "/chats", {"project_id": project["id"]})
        for name, scope in [
            ("Global", {}), ("Project", {"project_id": project["id"]}),
            ("Active", {"chat_id": chat["id"]}), ("Other", {"chat_id": other["id"]}),
            ("Disabled", {}), ("Note", {"kind": "note"}),
        ]:
            rule = post(http, "/memories", {**scope, "content": f"Co-authored-by: {name} <{name.lower()}@example.test>"})
            if name == "Disabled":
                http.patch("/api/memories/" + rule["id"], json={"active": False}).raise_for_status()
        store = http.app.state.host.store
        writer = {"id": "writer", "chat_id": chat["id"], "project_id": project["id"]}
        original = "Fix the parser\n\nReviewed-by: Owner <owner@example.test>\nCo-authored-by: Active <ACTIVE@example.test>"
        proposal = record_proposal(store, writer, {
            "tool": "draft_git_action", "arguments": {"action": "commit", "message": original},
        })
        change = store.get("approval", proposal["approval_id"])
        assert change["status"] == "pending"
        message = change["value"]["message"]
        assert message.startswith(original)
        footers = ga.text(repo, "interpret-trailers", "--parse", data=message.encode()).splitlines()
        assert footers == [
            "Reviewed-by: Owner <owner@example.test>", "Co-authored-by: Active <ACTIVE@example.test>",
            "Co-authored-by: Global <global@example.test>", "Co-authored-by: Project <project@example.test>",
        ]


def test_native_normalization_and_refusal_of_filter_drivers(repo):
    (repo / ".gitattributes").write_text("a.py text eol=lf\n")
    (repo / "a.py").write_bytes(b"x\r\n")
    item = ga.draft(repo, {"action": "stage", "paths": ["a.py"]})
    ga.apply_local(repo, item)
    assert subprocess.check_output(["git", "-C", str(repo), "show", ":a.py"]) == b"x\n"
    (repo / ".gitattributes").write_text("a.py filter=custom\n")
    with pytest.raises(Problem, match="filter"):
        ga.draft(repo, {"action": "stage", "paths": ["a.py"]})


def test_push_rechecks_exact_ref_and_recovers_lost_ack_without_resend(
    repo, monkeypatch
):
    run(repo, "remote", "add", "origin", "https://github.com/example/fixture.git")
    base = run(repo, "rev-parse", "HEAD")
    run(repo, "update-ref", "refs/remotes/origin/main", base)
    (repo / "a.py").write_text("publish\n")
    run(repo, "add", "a.py")
    run(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Local")
    item = ga.draft(repo, {"action": "push", "branch": "main"})
    assert (
        item["remote_revision"] == base
        and item["target_ref"] == "refs/heads/main"
        and "+publish" in item["diff"]
    )

    class Store:
        def __init__(self):
            self.row = {"status": "pending", "value": item, "project_id": "p"}

        def get(self, kind, id):
            return {"path": str(repo)} if kind == "project" else self.row.copy()

        def update(self, kind, id, **v):
            self.row.update(v)
            return self.row.copy()

    store = Store()
    sends = []
    remote = [base]

    def transport(root, v, *, send):
        if not send:
            return remote[0]
        sends.append(v["revision"])
        remote[0] = v["revision"]
        raise Problem(409, "Lost acknowledgement")

    monkeypatch.setattr(ga, "transport", transport)
    with pytest.raises(Problem):
        asyncio.run(ga.decide(store, "a"))
    assert store.row["status"] == "unconfirmed"
    assert asyncio.run(ga.decide(store, "a"))["status"] == "approved"
    assert sends == [item["revision"]]
    remote[0] = "0" * 40
    store.row["status"] = "pending"
    with pytest.raises(ga.Stale):
        asyncio.run(ga.decide(store, "a"))
    assert store.row["status"] == "stale" and len(sends) == 1
