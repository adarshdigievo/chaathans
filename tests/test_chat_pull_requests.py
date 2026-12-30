import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import parse_qs, urlsplit

import pytest

from chaathans import github_inbox, pull_requests as pulls
from test_core_api import client, post


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Tests", "-c", "user.email=local@example.invalid", "-C", str(path), *args], text=True
    ).strip()


def make_repo(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "release/async")
    git(path, "commit", "-q", "--allow-empty", "-m", "fixture")
    git(path, "remote", "add", "origin", "git@github.com:fork/python.git")
    return git(path, "rev-parse", "HEAD")


def row(number, status="open", *, repo="upstream/python", head="fork/python", sha="f" * 40, branch="release/async"):
    return {
        "number": number,
        "title": f"Async #{number}",
        "state": "closed" if status == "merged" else "open" if status == "draft" else status,
        "html_url": f"https://github.com/{repo}/pull/{number}",
        "draft": status == "draft",
        "merged_at": "2026-11-24" if status == "merged" else None,
        "head": {"ref": branch, "repo": {"full_name": head}, "sha": sha},
    }


@pytest.mark.parametrize("status", ["open", "draft", "merged", "closed"])
def test_exact_chat_pr_after_branch_change_and_without_plugin(tmp_path, monkeypatch, status):
    seen = []

    def read(endpoint):
        seen.append(endpoint)
        assert endpoint == "/repos/upstream/python/pulls/50"
        return row(50, status), {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "host") as http:
        store = http.app.state.host.store
        for fields in [
            {"github_work_item": {"repository": "Upstream/Python", "kind": "pr", "number": 50}},
            {"native_import": {"provider": "copilot", "pull_request": {"repository": "Upstream/Python", "number": 50}}},
        ]:
            chat = store.add("chat", project_id=None, origin="user", **fields)
            result = http.get("/api/chats/" + chat["id"] + "/pull-request").json()
            assert result == {
                "pull_request": {
                    "title": "Async #50",
                    "state": status,
                    "number": 50,
                    "url": "https://github.com/upstream/python/pull/50",
                },
                "chat_linked": True,
            }
        assert seen == ["/repos/upstream/python/pulls/50"]


def test_project_branch_switch_fork_identity_and_non_pr_chats(tmp_path, monkeypatch):
    folder = tmp_path / "python"
    make_repo(folder)
    seen = []

    def read(endpoint):
        seen.append(endpoint)
        if endpoint == "/repos/fork/python":
            return {"full_name": "fork/python", "fork": True, "parent": {"full_name": "upstream/python"}}, {}
        path = urlsplit(endpoint)
        params = parse_qs(path.query)
        if path.path == "/repos/upstream/python/pulls" and params["head"] == ["fork:release/async"]:
            return [row(11, head="someone_else/python"), row(12, branch="other"), row(50, "draft")], {}
        return [], {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "host") as http:
        project = post(http, "/projects", {"path": str(folder), "role": "Observer"})
        project_url = "/api/projects/" + project["id"] + "/pull-request"
        result = http.get(project_url).json()
        assert result["pull_request"]["number"] == 50 and not result["chat_linked"]
        assert parse_qs(urlsplit(seen[1]).query)["head"] == ["fork:release/async"]
        store = http.app.state.host.store
        for fields in [
            {"github_work_item": {"kind": "issue", "number": 63, "repository": "upstream/python"}},
            {"native_import": {"provider": "codex", "cwd": str(tmp_path / "missing-worktree")}},
        ]:
            chat = store.add("chat", origin="user", project_id=project["id"], **fields)
            assert http.get("/api/chats/" + chat["id"] + "/pull-request").json()["pull_request"] is None
        ordinary = post(http, "/chats", {"project_id": project["id"], "title": "Build SDK"})
        assert http.get("/api/chats/" + ordinary["id"] + "/pull-request").json()["pull_request"] is None
        assert any(parse_qs(urlsplit(url).query).get("head") == ["fork:" + ordinary["worktree"]["branch"]]
                   for url in seen)
        # Existing shared chats retain the project lookup and its cached result.
        shared = store.add("chat", origin="user", project_id=project["id"])
        count = len(seen)
        assert http.get("/api/chats/" + shared["id"] + "/pull-request").json() == result
        assert len(seen) == count
        git(folder, "switch", "-q", "-c", "different")
        assert http.get(project_url).json()["pull_request"] is None
        git(folder, "checkout", "-q", "--detach")
        count = len(seen)
        assert http.get(project_url).json()["pull_request"] is None
        assert len(seen) == count


@pytest.mark.parametrize("name", ["copilot-worktrees/python/agent", "my-linked-checkout"])
def test_native_worktree_uses_original_branch_and_repo(tmp_path, name):
    folder = tmp_path / "python"
    make_repo(folder)
    worktree = tmp_path / name
    worktree.parent.mkdir(parents=True, exist_ok=True)
    git(folder, "worktree", "add", "-q", "-b", "copilot/async", str(worktree))
    git(folder, "remote", "add", "upstream", "https://github.com/upstream/python")
    project = {"path": str(folder)}
    key, linked = pulls.checkout_head(project, {"cwd": str(worktree)})
    assert linked and key[:2] == ("fork/python", "copilot/async") and key[-1] == "upstream/python"
    assert pulls.checkout_head(project, {"cwd": str(tmp_path)}) == (None, False)
    git(worktree, "remote", "set-url", "--push", "origin", "git@github.com:actual/fork.git")
    assert pulls.checkout_head(project, {"cwd": str(worktree)})[0][0] == "actual/fork"


def test_watch_uses_verified_most_recent_subject(tmp_path, monkeypatch):
    monkeypatch.setattr(github_inbox, "gh_json", lambda _: (row(81, "merged"), {}))
    with client(tmp_path) as http:
        store = http.app.state.host.store
        watch = store.add("chat", origin="watch", project_id=None)
        url = "/api/chats/" + watch["id"] + "/pull-request"
        common = {
            "chat_id": watch["id"],
            "provider": "github-inbox",
            "origin": "watch",
            "repository": "upstream/python",
        }
        store.add(
            "run", evidence=[{"kind": "source", "content": "https://github.com/upstream/python/pull/81"}], **common
        )
        assert http.get(url).json()["pull_request"]["number"] == 81
        store.add("run", remote_kind="issue", subject_number=63, **common)
        assert http.get(url).json()["pull_request"] is None
        store.add("run", remote_kind="pr", subject_number=81, **common)
        assert http.get(url).json()["pull_request"]["number"] == 81


def test_closed_branch_requires_exact_revision_and_ambiguous_or_unsafe_fails_closed(monkeypatch):
    candidates = [
        row(81, "merged"),
        row(79, "closed", sha="e" * 40),
        {**row(93), "html_url": "https://other.example/pull/93"},
    ]
    monkeypatch.setattr(github_inbox, "gh_json", lambda path: (candidates if "/repos/upstream/" in path else [], {}))

    def lookup():
        return pulls.fetch_branch("fork/python", "release/async", "f" * 40, "upstream/python")

    assert lookup()["number"] == 81
    candidates.extend([row(1), row(2)])
    assert lookup() is None
    candidates.pop()
    assert lookup()["number"] == 1


def test_lookup_coalesces_calls_and_missing_gh_does_not_break_chat(tmp_path, monkeypatch):
    started, release = Event(), Event()
    calls = []

    def unavailable(endpoint):
        calls.append(endpoint)
        started.set()
        assert release.wait(5)
        raise github_inbox.MissingCLI("Install gh")

    monkeypatch.setattr(github_inbox, "gh_json", unavailable)
    with client(tmp_path) as http, ThreadPoolExecutor(max_workers=2) as pool:
        chat = http.app.state.host.store.add(
            "chat",
            project_id=None,
            origin="user",
            github_work_item={"repository": "test/pkg", "kind": "pr", "number": 1},
        )
        path = "/api/chats/" + chat["id"] + "/pull-request"
        one = pool.submit(http.get, path)
        assert started.wait(5)
        two = pool.submit(http.get, path)
        release.set()
        for future in (one, two):
            assert future.result().json()["pull_request"] is None
        assert len(calls) == 1
        assert http.get("/api/projects/missing/pull-request").status_code == 404
