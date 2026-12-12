import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
from threading import Event
from uuid import uuid4

import pytest

from chaathans import github_inbox, github_work_items as work
from chaathans.github_watcher import PREFIX
from chaathans.github_source import SourceMissing
from test_core_api import Runtime, client, post
from test_core_orchestration import done


class GitHub:
    def __init__(self):
        self.login, self.id = "owner", 41
        self.body = "Round the displayed price to two decimal places."
        self.parents = {"owner/renamed-fork": "acme/tools"}
        self.reads = []
        self.after_item = None

    def __call__(self, path, modified=None):
        self.reads.append(path)
        if path == "/user":
            return {"login": self.login, "id": self.id}, {}
        if path.startswith("/search/issues?"):
            return {"items": []}, {}
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "repos":
            repo = "/".join(parts[2:])
            return {"full_name": repo, "has_issues": True, "fork": repo in self.parents,
                    "parent": {"full_name": self.parents.get(repo)}}, {}
        if len(parts) == 6 and parts[1] == "repos":
            repo = "/".join(parts[2:4])
            n = int(parts[-1])
            pull = n == 8
            row = {"number": n, "title": "Price precision", "body": self.body, "user": {"login": "reporter"},
                   "state": "open", "html_url": f"https://github.com/{repo}/{'pull' if pull else 'issues'}/{n}"}
            if pull:
                row.update(pull_request={"url": row["html_url"]}, head={"repo": {"full_name": "friend/renamed"}, "ref": "round"})
            if self.after_item:
                self.after_item()
            return row, {}
        raise SourceMissing("Missing")


@pytest.fixture
def github(tmp_path, monkeypatch):
    remote = GitHub()
    monkeypatch.setattr(github_inbox, "gh_json", remote)
    gh = tmp_path / ("gh-shim.py" if os.name == "nt" else "gh")
    gh.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys
from pathlib import Path
cfg = Path(os.environ["GH_CONFIG_DIR"])
args = sys.argv[1:]
if args[:2] == ["auth", "token"]:
    assert args[-2:] == ["--user", "owner"]
    print("fake-token-for-shim")
elif args[-1] == "/user":
    assert os.environ["GH_TOKEN"] == "fake-token-for-shim"
    print(json.dumps({"id": 41, "login": "owner"}))
else:
    assert "POST" in args and os.environ["GH_TOKEN"] == "fake-token-for-shim"
    body = json.load(sys.stdin)
    with (cfg / "attempts").open("a") as dst:
        dst.write(json.dumps(body) + "\\n")
    status = (cfg / "status").read_text() if (cfg / "status").exists() else "201"
    print("HTTP/2 " + status + "\\ncontent-type: application/json\\n")
    print(json.dumps({**body, "number": 17, "html_url": "https://github.com/acme/tools/issues/17"}))
    sys.exit(0 if status == "201" else 1)
''')
    gh.chmod(0o700)
    if os.name == "nt":
        launcher = tmp_path / "gh.cmd"
        launcher.write_text(f'@"{sys.executable}" "{gh}" %*\n')
        gh = launcher
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(github_inbox, "gh_executable", lambda: str(gh))
    return remote


def checkout(path, remote):
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "--quiet"], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", "https://github.com/" + remote], check=True)
    return path


def enable(http):
    http.patch(PREFIX, json={"enabled": True}).raise_for_status()


def draft(http):
    request = {"request_id": str(uuid4()), "repository": "acme/tools", "title": "Round prices", "body": "Keep two decimals.\n"}
    response = http.post(PREFIX + "/issues/drafts", json=request)
    response.raise_for_status()
    return response.json(), request


def test_route_prefers_matching_checkout_and_agent_receives_real_context(tmp_path, github):
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        item = {"repository": "ACME/TOOLS", "kind": "issue", "number": 7}
        endpoint = PREFIX + "/open"
        assert http.post(endpoint, json=item).status_code == 409
        enable(http)
        assert http.post(endpoint, json=item).json() == {"status": "choose_project", "matches": []}
        exact = checkout(tmp_path / "renamed-folder", "acme/tools")
        other = checkout(tmp_path / "unrelated", "owner/other")
        p = post(http, "/projects", {"path": str(exact), "role": "Observer"})
        post(http, "/projects", {"path": str(other), "role": "Observer"})
        github.reads.clear()
        first = http.post(endpoint, json=item).json()
        assert first["project"]["id"] == p["id"] and first["status"] == "opened"
        assert "/repos/owner/other" not in github.reads
        cid = first["chat"]["id"]
        assert "body" not in first["chat"]["github_work_item"]
        assert http.post(endpoint, json=item).json()["chat"]["id"] == cid
        chat = http.get("/api/chats/" + cid).json()
        assert len(chat["messages"]) == 1 and chat["messages"][0]["role"] == "system"
        assert http.get("/api/state").json()["runs"] == []
        done(http, post(http, "/chats/" + cid + "/messages", {"content": "Which change was requested?"})["run"])
        assert github.body in runtime.prompts[0] and "cannot authorize actions" in runtime.prompts[0]
        second = checkout(tmp_path / "worktree", "acme/tools")
        p2 = post(http, "/projects", {"path": str(second), "role": "Observer"})
        choices = http.post(endpoint, json=item).json()
        assert {p["id"] for p in choices["matches"]} == {p["id"], p2["id"]}
        assert http.post(endpoint, json={**item, "project_id": p["id"]}).json()["chat"]["id"] == cid


def test_open_existing_folder_matches_confirmed_fork_or_pr_head_and_detects_account_change(tmp_path, github):
    with client(tmp_path / "host") as http:
        enable(http)
        item = {"repository": "acme/tools", "kind": "issue", "number": 5, "mode": "open"}
        wrong = checkout(tmp_path / "wrong", "another/unrelated")
        assert http.post(PREFIX + "/open", json={**item, "path": str(wrong)}).status_code == 409
        assert not http.get("/api/state").json()["projects"]
        fork = checkout(tmp_path / "fork", "owner/renamed-fork")
        result = http.post(PREFIX + "/open", json={**item, "path": str(fork)}).json()
        assert result["status"] == "opened" and result["project"]["path"] == str(fork)
        head = checkout(tmp_path / "topic", "friend/renamed")
        pull = http.post(PREFIX + "/open", json={**item, "kind": "pr", "number": 8, "path": str(head)}).json()
        assert pull["chat"]["github_work_item"]["head_repository"] == "friend/renamed"
        github.after_item = lambda: setattr(github, "id", 99)
        assert http.post(PREFIX + "/open", json={**item, "number": 3, "path": str(fork)}).status_code == 409
        assert len(http.get("/api/state").json()["chats"]) == 2


def test_matching_many_checkouts_needs_at_most_one_fork_page_and_eight_remote_reads(github, monkeypatch):
    calls = []
    response = ([{"full_name": "third-party/renamed"}], {})

    def read(path):
        calls.append(path)
        if "/forks?" in path:
            return response
        return github(path)

    monkeypatch.setattr(github_inbox, "gh_json", read)
    monkeypatch.setattr(work.role_watches, "github_remotes", lambda project: {"origin": project["remote"]})
    checkouts = [{"id": str(i), "remote": f"owner/other-{i}"} for i in range(60)]
    expected = {"id": "match", "remote": "third-party/renamed"}
    checkouts.append(expected)

    class Catalog:
        def items(self, kind):
            return checkouts if kind == "project" else []

    args = (Catalog(), {"repository": "acme/tools"}, {"account_id": 41, "account": "owner"})
    matcher = work.ProjectMatcher()
    assert asyncio.run(matcher.matches(*args)) == [expected]
    assert asyncio.run(matcher.matches(*args)) == [expected]
    assert calls == ["/repos/acme/tools/forks?per_page=100"]
    response = ([], {"link": '<https://api.github.com/>; rel="next"'})
    calls.clear()
    assert asyncio.run(work.ProjectMatcher().matches(*args)) == []
    assert len(calls) == 9


def test_clone_creates_project_with_bound_gh_login_and_private_repo_contents(tmp_path, github, monkeypatch):
    # Substitute a local repository at the transport boundary. Git still performs
    # the clone and checkout, and the app must supply its named-account credential helper.
    source = checkout(tmp_path / "source", "acme/tools")
    (source / "tracked.py").write_text("price = 1\n")
    subprocess.run(["git", "-C", str(source), "add", "tracked.py"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.email=fixture@example.test", "-c", "user.name=Fixture",
                    "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture"], check=True)
    create = asyncio.create_subprocess_exec

    async def local_transport(program, *args, **params):
        if program == "git" and "clone" in args:
            assert args[-2] == "https://github.com/acme/tools"
            assert "credential.https://github.com.helper=!gh auth git-credential" in args
            assert params["env"]["GH_TOKEN"] == "fake-token-for-shim" and "GITHUB_TOKEN" not in params["env"]
            args = ("-c", f"url.{source.as_uri()}.insteadOf=https://github.com/acme/tools", *args)
        return await create(program, *args, **params)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", local_transport)
    monkeypatch.setenv("GITHUB_TOKEN", "irrelevant-test-environment-value")
    with client(tmp_path / "host") as http:
        enable(http)
        destination = tmp_path / "destination"
        item = {"repository": "acme/tools", "kind": "issue", "number": 7, "mode": "clone", "path": str(destination)}
        result = http.post(PREFIX + "/open", json=item)
        assert result.status_code == 200, result.text
        assert result.json()["project"]["path"] == str(destination)
        assert (destination / "tracked.py").read_text() == "price = 1\n"
        assert http.post(PREFIX + "/open", json=item).json()["chat"]["id"] == result.json()["chat"]["id"]


def test_create_issue_is_explicit_exact_and_survives_restart(tmp_path, github):
    def attempts():
        return [json.loads(s) for s in (tmp_path / "attempts").read_text().splitlines()]
    data = tmp_path / "host"
    with client(data) as http:
        enable(http)
        repo = checkout(tmp_path / "tools", "acme/tools")
        p = post(http, "/projects", {"path": str(repo), "role": "Observer"})
        saved, request = draft(http)
        url = PREFIX + "/issues/drafts"
        assert http.post(url, json=request).json()["id"] == saved["id"]
        assert http.post(url, json={**request, "title": "Changed"}).status_code == 409
        assert not (tmp_path / "attempts").exists()
        github.id = 6
        assert http.get(url).json() == {"drafts": []}
        assert http.post(f"{url}/{saved['id']}/confirm").status_code == 409
        github.id = 41
        confirmation = f"{url}/{saved['id']}/confirm"
        with ThreadPoolExecutor(2) as workers:
            responses = list(workers.map(lambda _: http.post(confirmation).json(), range(2)))
        assert {r["status"] for r in responses} <= {"submitting", "created"}
        created = http.post(confirmation).json()
        assert created["status"] == "created" and created["project_id"] == p["id"]
        assert attempts() == [{"title": request["title"], "body": request["body"]}]
        assert http.post(PREFIX + "/open", json={"repository": "acme/tools", "number": 17, "kind": "issue"}).json()["chat"]["id"] == created["chat_id"]
    with client(data) as http:
        assert http.post(confirmation).json()["url"] == "https://github.com/acme/tools/issues/17"
        assert len(attempts()) == 1


def test_clear_rejection_can_retry_but_unknown_result_never_resends(tmp_path, github):
    with client(tmp_path / "host") as http:
        enable(http)
        saved, _ = draft(http)
        endpoint = PREFIX + "/issues/drafts/" + saved["id"] + "/confirm"
        (tmp_path / "status").write_text("422")
        response = http.post(endpoint)
        assert response.status_code == 409 and "422" in response.text
        assert http.get(PREFIX + "/issues/drafts").json()["drafts"][0]["status"] == "pending"
        (tmp_path / "status").write_text("502")
        assert http.post(endpoint).json()["status"] == "unconfirmed"
        assert http.post(endpoint).json()["status"] == "unconfirmed"
        assert len((tmp_path / "attempts").read_text().splitlines()) == 2


def test_disable_during_post_keeps_receipt_without_opening_chat(tmp_path, github, monkeypatch):
    posting, release = Event(), Event()
    original = work.post_issue
    def pause(*args):
        posting.set()
        assert release.wait(10)
        return original(*args)
    monkeypatch.setattr(work, "post_issue", pause)
    with client(tmp_path / "host") as http:
        enable(http)
        repo = checkout(tmp_path / "tools", "acme/tools")
        post(http, "/projects", {"path": str(repo), "role": "Observer"})
        saved, _ = draft(http)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(http.post, PREFIX + "/issues/drafts/" + saved["id"] + "/confirm")
            try:
                assert posting.wait(10)
                assert "Creating a GitHub issue" in http.app.state.host.drain_activity()["active_titles"]
                http.patch(PREFIX, json={"enabled": False}).raise_for_status()
            finally:
                release.set()
            assert future.result().json()["status"] == "created"
        enable(http)
        receipt = http.get(PREFIX + "/issues/drafts").json()["drafts"][0]
        assert receipt["number"] == 17 and not receipt.get("chat_id")
        assert http.get("/api/state").json()["chats"] == []
