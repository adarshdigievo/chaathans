"""Role watches are installed by opening a checkout, then follow its scope and lifetime."""

import asyncio
import subprocess
from contextlib import closing

from chaathans import github_inbox, project_sidebar, role_watches
from chaathans.store import Store
from chaathans.watches import Watches
from test_core_api import client, eventually, post
from test_core_roles import Github, stamp


def checkout(folder, origin):
    folder.mkdir()
    subprocess.run(["git", "init", "--quiet", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", origin], check=True)
    return folder


def current(http, project_id):
    return [w for w in http.get("/api/state").json()["watches"]
            if w["project_id"] == project_id and w.get("follows_project_role") and not w.get("role_retired")]


def test_checkout_role_pausing_scope_changes_and_deletion(tmp_path, monkeypatch):
    folder = checkout(tmp_path / "repo", "git@github.com:Org/Fixture.git")
    source = Github()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    data = tmp_path / "host"
    with client(data) as http:
        p = post(http, "/projects", {"path": str(folder)})
        pid = p["id"]
        def checked():
            active = current(http, pid)
            return active and active[0].get("account") and active[0]
        contributor = eventually(checked)
        assert contributor["repository"] == "org/fixture" and contributor["inbox_mode"] == "contributor"
        assert contributor["account"] == "owner"
        http.patch("/api/watches/" + contributor["id"], json={"enabled": False}).raise_for_status()
    with client(data) as http:
        assert not current(http, pid)[0]["enabled"]
        http.patch("/api/projects/" + pid, json={"role": "Maintainer"}).raise_for_status()
        def changed():
            active = current(http, pid)
            return active and active[0].get("inbox_mode") == "maintainer" and active[0].get("account") and active[0]
        maintainer = eventually(changed)
        assert maintainer["enabled"] and maintainer["id"] != contributor["id"]
        command = {"image": "sha256:" + "a" * 64, "argv": ["pytest"], "output": "text"}
        configured = post(http, "/watches", {"project_id": pid, "kind": "github_notifications",
                          "repository": "org/fixture", "inbox_mode": "maintainer", "project_check": command})
        assert configured["id"] == maintainer["id"] and configured["project_check"] == command
        retired = post(http, "/watches/" + contributor["id"] + "/check")
        assert retired["status"] == "paused"
        http.delete("/api/watches/" + maintainer["id"]).raise_for_status()
        assert http.get("/api/projects/" + pid).json()["github_role_watch"] is False
    with client(data) as http:
        assert not current(http, pid)
        http.patch("/api/projects/" + pid, json={"github_role_watch": True}).raise_for_status()
        assert eventually(changed)["id"] != maintainer["id"]


def test_role_discovery_never_inherits_the_desktop_parent_pipe(tmp_path, monkeypatch):
    folder = checkout(tmp_path / "watch", "https://github.com/org/fixture.git")
    run = subprocess.run

    def detached(*args, **kwargs):
        assert kwargs.get("stdin") == subprocess.DEVNULL
        return run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", detached)
    assert role_watches.github_remotes({"path": str(folder)}) == {"origin": "org/fixture"}


def test_checked_remote_identity(tmp_path):
    folder = checkout(tmp_path / "repo", "ssh://git@github.com/My-Org/My-Repo.git")
    git = ["git", "-C", str(folder), "remote"]
    subprocess.run([*git, "add", "upstream", "https://example.org/intruder/repo"], check=True)
    assert role_watches.github_remotes({"path": str(folder)}) == {"origin": "my-org/my-repo"}
    subprocess.run([*git, "set-url", "origin", "https://github.com.example.org/trick/org"], check=True)
    assert role_watches.github_remotes({"path": str(folder)}) == {}
    subprocess.run([*git, "remove", "upstream"], check=True)
    subprocess.run([*git, "rename", "origin", "team.github"], check=True)
    subprocess.run([*git, "set-url", "team.github", "https://github.com/org/fixture.git"], check=True)
    assert role_watches.github_remotes({"path": str(folder)}) == {"origin": "org/fixture"}
    subprocess.run([*git, "add", "personal", "https://github.com/other/fork"], check=True)
    assert role_watches.github_remotes({"path": str(folder)}) == {}


def test_sidebar_knows_the_checkout_and_fork_with_watches_off(tmp_path):
    folder = checkout(tmp_path / "service", "git@github.com:owner/fork.git")
    git = ["git", "-C", str(folder), "remote"]
    subprocess.run([*git, "add", "upstream", "https://github.com/team/main.git"], check=True)
    with closing(Store(tmp_path / "host")) as store:
        project = store.add("project", name="Service", path=str(folder), github_role_watch=False)
        watches = role_watches.RoleWatches()

        def refresh(stamp):
            asyncio.run(watches.refresh(store, {project["id"]: project}, stamp))
            return project_sidebar.inventory(store)[0][0]

        item = refresh(1)
        assert (item["repository"], item["upstream"]) == ("owner/fork", "team/main")
        offline = folder.rename(tmp_path / "offline")
        assert refresh(301) == item
        offline.rename(folder)
        subprocess.run([*git, "remove", "origin"], check=True)
        assert refresh(601)["repository"] == "team/main"
        subprocess.run([*git, "remove", "upstream"], check=True)
        assert "repository" not in refresh(901)
        assert store.get("project", project["id"])["updated_at"] == project["updated_at"]
        assert not store.items("watch")


def test_scheduler_delivers_each_review_across_restart(tmp_path, monkeypatch):
    source = Github()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    folder = checkout(tmp_path / "repo", "https://github.com/org/fixture.git")
    (folder / "sample.json").write_bytes(source.content)
    data = tmp_path / "host"
    def feedback(number, by, when):
        return {"id": number, "user": {"login": by}, "state": "COMMENTED", "submitted_at": stamp(when),
                "body": "Please validate the captured revision.", "commit_id": source.head}
    def observed(http):
        return [run for run in http.app.state.host.store.items("run") if run.get("review_id")]
    def due(http, identifier):
        def advance():
            host = http.app.state.host
            host.store.update("watch", identifier, next_check_at=stamp(-30))
            host.wake.set()
        http.portal.call(advance)
    with client(data) as http:
        p = post(http, "/projects", {"path": str(folder)})
        active = eventually(lambda: next((w for w in current(http, p["id"]) if w.get("account")), None))
        wid = active["id"]
        source.reviews.append(feedback(20, "copilot-pull-request-reviewer[bot]", 60))
        due(http, wid)
        eventually(lambda: len(observed(http)) == 1)
        assert observed(http)[0]["reviewer"] == "copilot-pull-request-reviewer[bot]"
    # Two actual GitHub review IDs appear after an overnight gap on exactly the same PR head.
    source.reviews.extend((feedback(21, "maintainer", 3600), feedback(22, "another-reviewer", 86400)))
    with client(data) as http:
        due(http, wid)
        eventually(lambda: len(observed(http)) == 3)
        events = observed(http)
        assert sorted(run["review_id"] for run in events) == [20, 21, 22]
        assert len({run["chat_id"] for run in events}) == 3
        assert {run["revision"] for run in events} == {source.head}
        assert all(run["project_id"] == p["id"] for run in events)
        assert all(http.app.state.host.store.get("chat", run["chat_id"])["origin"] == "watch" for run in events)
        previous = current(http, p["id"])[0]["last_checked_at"]
        due(http, wid)
        eventually(lambda: current(http, p["id"])[0]["last_checked_at"] != previous)
        assert len(observed(http)) == 3
        assert (folder / "sample.json").read_bytes() == source.content


def test_parallel_checkouts_deliver_distinct_reviews_once_across_restart(tmp_path, monkeypatch):
    from test_core_roles import published

    source = Github()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    data = tmp_path / "host"
    remotes = ("https://github.com/org/fixture.git", "git@github.com:Org/Fixture.git")

    async def poll(store, ids):
        watches = Watches(store)
        return await asyncio.gather(*(watches.check(wid) for wid in ids))

    def sensors(store):
        return [r for r in store.items("run") if r.get("github_event") == "pr_review"]

    with closing(Store(data)) as store:
        ids = []
        for role, origin in zip(("Maintainer", "Contributor"), remotes):
            folder = checkout(tmp_path / role, origin)
            project = store.add("project", path=str(folder), role=role)
            role_watches.reconcile(store, project, role_watches._read_remotes(project))
            watch, = store.items("watch", project_id=project["id"])
            ids.append(watch["id"])
        asyncio.run(poll(store, ids))
        source.reviews.append(published(20, "copilot", stamp(20)))
        # Simulate a receipt written by a previously installed, checkout-scoped build.
        asyncio.run(Watches(store).check(ids[0], manual=True))
        assert [r["review_id"] for r in sensors(store)] == [20]
    with closing(Store(data)) as store:
        source.reviews.append(published(21, "maintainer", stamp(86400)))
        asyncio.run(poll(store, ids))
        events = sensors(store)
        assert sorted(r["review_id"] for r in events) == [20, 21]
        assert len({r["chat_id"] for r in events}) == 2
        assert {r["revision"] for r in events} == {source.head}
        event_ids = {r["id"] for r in events}
        writers = [r for r in store.items("run") if r.get("source_run_id") in event_ids]
        assert sorted(r["source_run_id"] for r in writers) == sorted(event_ids)
        # Another checkout can discover a late-indexed inline comment first.
        source.inline = [{"id": 81, "pull_request_review_id": 20, "user": {"login": "copilot"},
                          "updated_at": stamp(86410), "path": "sample.json", "line": 2,
                          "body": "One more finding on this review."}]
        asyncio.run(poll(store, ids[1:]))
        prior, late = sorted((r for r in sensors(store) if r["review_id"] == 20),
                             key=lambda r: r["finished_at"])
        assert prior["chat_id"] == late["chat_id"] and prior["watch_id"] == late["watch_id"] == ids[0]
        # Explicit owner work remains available in an individual checkout.
        source.reviews.append(published(22, "another-reviewer", stamp(88200)))
        for wid in ids:
            asyncio.run(Watches(store).check(wid, manual=True))
        manual = [r for r in sensors(store) if r["review_id"] == 22]
        assert {r["watch_id"] for r in manual} == set(ids)
        asyncio.run(poll(store, ids))
        assert len(sensors(store)) == 5
