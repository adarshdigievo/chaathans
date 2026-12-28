import asyncio
import json
import os
import subprocess

import pytest

from chaathans import artifacts, github_inbox, pr_checks
from chaathans.store import Store
from test_git_actions import repo, run as git
from test_github_maintainer_edits import BASE, FORK, pull


@pytest.mark.parametrize("source", ["upstream", "matching-fork", "missing-commit", "unrelated-remote"])
def test_pinned_source_supplements_feedback_without_touching_checkout(repo, tmp_path, monkeypatch, source):
    git(repo, "switch", "-c", "contributor-topic")
    (repo / "utils.py").write_bytes(b"from_reviewed_commit = True\n")
    (repo / "build.sh").write_text("#!/bin/sh\n")
    (repo / "build.sh").chmod(0o755)
    git(repo, "add", "utils.py", "build.sh")
    git(repo, "update-index", "--chmod=+x", "build.sh")
    (repo / "binary.py").write_bytes(b"hidden\0binary")
    (repo / "secrets.py").write_text("committed project fixture")
    settings = "api_key = " + "example" * 4
    (repo / "settings.py").write_text(settings)
    if os.name != "nt":
        (repo / "alias.py").symlink_to("utils.py")
    git(repo, "add", "binary.py", "secrets.py", "settings.py")
    if os.name != "nt":
        git(repo, "add", "alias.py")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Contribution")
    head = git(repo, "rev-parse", "HEAD")
    # Match the reviewed blob exactly, even with Windows newline conversion disabled.
    original = subprocess.check_output(["git", "-C", str(repo), "show", "HEAD:a.py"])
    git(repo, "switch", "main")
    (repo / "unrelated.py").write_text("other_branch = True")
    git(repo, "add", "unrelated.py")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Unrelated main change")
    git(repo, "replace", head, "HEAD")
    (repo / "a.py").write_text("dirty working tree")
    (repo / "utils.py").write_text("untracked working file")
    remote = {"matching-fork": FORK, "unrelated-remote": "elsewhere/other"}.get(source, BASE)
    git(repo, "remote", "add", "origin", f"https://github.com/{remote}.git")
    status = git(repo, "status", "--porcelain")
    revision = "1" * 40 if source == "missing-commit" else head
    snapshot = {"a.py": pr_checks.source_record(original)}
    row = pull()
    row["head"]["sha"] = revision
    def read(endpoint):
        assert endpoint == f"/repos/{BASE}/pulls/17"
        return row, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    async def unavailable(*args):
        raise pr_checks.SourceError("Offline")
    monkeypatch.setattr(pr_checks, "github_archive", unavailable)

    store = Store(tmp_path / "host")
    try:
        project = store.add("project", path=str(repo))
        fixture = artifacts.save(store.directory, json.dumps(snapshot).encode())
        sensor = store.add("github_feedback_source", repository=BASE, subject_number=17, revision=revision,
                           remote_kind="pr", source_fixture=fixture)
        approval = store.add("approval", value={"repository": BASE, "number": 17, "revision": revision})
        run = store.add("run", project_id=project["id"], github_work="feedback_fix", source_run_id=sensor["id"],
                        github_feedback_approval_id=approval["id"])
        asyncio.run(pr_checks.prepare(store, run))
        updated = store.get("github_feedback_source", sensor["id"])
        files = json.loads(artifacts.read(store.directory, updated["source_fixture"]))
        assert files["a.py"] == snapshot["a.py"]
        if source in {"upstream", "matching-fork"}:
            assert set(files) == {"a.py", "build.sh", "utils.py", "settings.py", "secrets.py", "binary.py"}
            assert files["settings.py"]["text"] == settings
            assert files["secrets.py"]["text"] == "committed project fixture"
            assert files["utils.py"]["text"] == "from_reviewed_commit = True\n"
            assert files["build.sh"]["executable"] is True
            assert revision in updated["evidence"][0]["content"]
            asyncio.run(pr_checks.prepare(store, run))
            repeated = store.get("github_feedback_source", sensor["id"])
            assert repeated["source_fixture"] == updated["source_fixture"]
            assert repeated["evidence"] == updated["evidence"]
        else:
            assert updated["source_fixture"] == fixture and files == snapshot
        assert json.loads(artifacts.read(store.directory, fixture)) == snapshot
        assert git(repo, "branch", "--show-current") == "main"
        assert git(repo, "status", "--porcelain") == status
    finally:
        store.close()
