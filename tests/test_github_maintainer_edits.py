import asyncio

import pytest

from chaathans import artifacts, github_drafts, github_inbox, pr_checks
from chaathans.github_source import SourceError
from chaathans.store import Store


BASE = "team/library"
FORK = "contributor/library"
SHA = "e" * 40


def pull(*, fork=FORK, head_write=False, upstream_write=True, author_opt_in=True):
    return {
        "number": 17, "html_url": f"https://github.com/{BASE}/pull/17", "state": "open",
        "base": {"repo": {"full_name": BASE, "permissions": {"push": upstream_write}}},
        "head": {"ref": "topic", "sha": SHA, "repo": {"full_name": fork, "permissions": {"push": head_write}}},
        "maintainer_can_modify": author_opt_in,
    }


@pytest.mark.parametrize(("metadata", "allowed"), [
    (pull(), True),
    (pull(author_opt_in=False), False),
    (pull(upstream_write=False), False),
    (pull(head_write=True, upstream_write=False, author_opt_in=False), True),
    (pull(fork=BASE, head_write=False, upstream_write=False), False),
    (pull(fork=BASE, head_write=True, author_opt_in=False), True),
    (pull(author_opt_in=None), None),
    ({**pull(), "head": {"repo": None}}, None),
])
def test_maintainer_edit_access_depends_on_fork_and_account(metadata, allowed, monkeypatch):
    monkeypatch.setattr(github_inbox, "gh_json", lambda *args: pytest.fail("Unexpected permission lookup"))
    assert github_drafts.maintainer_edits(metadata, BASE)["allowed"] is allowed


def test_missing_permissions_are_read_for_the_current_account(monkeypatch):
    row = pull(head_write=None, upstream_write=None)
    reads = []
    def read(endpoint):
        name = endpoint.removeprefix("/repos/")
        reads.append(name)
        return {"full_name": name, "permissions": {"push": name == BASE}}, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    assert github_drafts.maintainer_edits(row, BASE)["allowed"] is True
    assert reads == [FORK, BASE]
    def unavailable(endpoint):
        raise SourceError("GitHub is unavailable.")
    monkeypatch.setattr(github_inbox, "gh_json", unavailable)
    assert github_drafts.maintainer_edits(row, BASE)["allowed"] is None


@pytest.mark.parametrize("change", ["none", "head", "closed", "account", "draft"])
def test_private_feedback_stays_bound_to_its_review(tmp_path, monkeypatch, change):
    store = Store(tmp_path)
    try:
        fixture = artifacts.save(store.directory, b'{}')
        sensor = store.add("github_feedback_source", repository=BASE, subject_number=17, revision=SHA,
                           remote_kind="pr", source_fixture=fixture, account="owner")
        approval = store.add("approval", value={"repository": BASE, "number": 17, "action": "review",
                                                "revision": SHA if change != "draft" else "c" * 40})
        run = store.add("run", github_work="feedback_fix", source_run_id=sensor["id"],
                        github_feedback_approval_id=approval["id"])
        row = pull()
        if change == "head":
            row["head"]["sha"] = "a" * 40
        elif change == "closed":
            row["state"] = "closed"
        def read(endpoint):
            if endpoint == "/user":
                return {"login": "owner" if change != "account" else "another-account"}, {}
            assert endpoint == f"/repos/{BASE}/pulls/17"
            return row, {}
        monkeypatch.setattr(github_inbox, "gh_json", read)
        if change == "none":
            asyncio.run(pr_checks.prepare(store, run))
            assert store.get("run", run["id"])["github_maintainer_edits"]["allowed"] is True
            source = store.get("github_feedback_source", sensor["id"])
            assert source["feedback_target"] == {"repository": FORK, "branch": "topic", "revision": SHA}
        else:
            with pytest.raises(SourceError):
                asyncio.run(pr_checks.prepare(store, run))
            assert "github_maintainer_edits" not in store.get("run", run["id"])
            assert store.get("github_feedback_source", sensor["id"]) == sensor
    finally:
        store.close()
