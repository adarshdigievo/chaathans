import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from chaathans import github_inbox, github_roles, github_task_status
from chaathans.store import now
from test_core_api import Runtime, client, post, project
from test_core_orchestration import done


def stamp(delta=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Github:
    def __init__(self):
        self.repo = "org/fixture"
        self.head = "a" * 40
        self.base = "d" * 40
        self.actor = "owner"
        self.new = stamp(4)
        self.created = stamp(-3600)
        self.content = b'{"revision":"at-pr-head"}'
        self.blob = hashlib.sha1(f"blob {len(self.content)}\0".encode() + self.content).hexdigest()
        self.sha = self.blob
        self.reviews = []
        self.inline = []
        self.discussion = []
        self.calls = []
        self.changed = False

    def __call__(self, url, modified=None):
        self.calls.append(url)
        parsed = urlsplit(url)
        path = parsed.path
        query = parse_qs(parsed.query)
        repo = self.repo
        if path == "/user":
            return {"login": "owner"}, {}
        if path == "/orgs/org":
            return {"login": "org"}, {}
        if path == f"/repos/{repo}":
            return {"full_name": repo}, {}
        if path == f"/repos/{repo}/commits/{self.head}/check-runs":
            return {"total_count": 0, "check_runs": []}, {}
        if path == f"/repos/{repo}/commits/{self.head}/status":
            return {"sha": self.head, "total_count": 0, "statuses": []}, {}
        if path == "/search/issues":
            if "is:issue" in query["q"][0]:
                return {"items": []}, {}
            stamp = self.new if self.changed else self.created
            row = {
                "number": 7,
                "repository_url": "https://api.github.com/repos/" + repo,
                "user": {"login": self.actor},
                "pull_request": {"url": "ignored"},
                "updated_at": stamp,
                "created_at": stamp,
            }
            wrong = {**row, "repository_url": "https://api.github.com/repos/other/foreign"}
            return {"items": [row, wrong]}, {}
        if path == f"/repos/{repo}/pulls/7":
            return {
                "number": 7,
                "user": {"login": self.actor},
                "title": "Improve parser",
                "state": "open",
                "body": "Try this fixture.",
                "html_url": f"https://github.com/{repo}/pull/7",
                "head": {"sha": self.head},
                "base": {"sha": self.base},
            }, {}
        if path.endswith("/pulls/7/files"):
            return [
                {
                    "filename": "sample.json",
                    "status": "modified",
                    "sha": self.blob,
                    "patch": "@@ -1 +1 @@\n-old\n+new",
                }
            ], {}
        if path.endswith("/contents/sample.json"):
            assert query == {"ref": [self.head]}
            return {
                "path": "sample.json",
                "type": "file",
                "sha": self.sha,
                "size": len(self.content),
                "encoding": "base64",
                "content": base64.b64encode(self.content).decode(),
            }, {}
        if path.endswith("/pulls/7/reviews"):
            return self.reviews, {}
        if path.endswith("/pulls/7/comments"):
            return self.inline, {}
        if path.endswith("/issues/7/comments"):
            return self.discussion, {}
        raise AssertionError(url)


def test_maintainer_pins_pr_fixture_runs_and_deduplicates(tmp_path, monkeypatch):
    source = Github()
    source.actor = "contributor"
    monkeypatch.setattr(github_inbox, "gh_json", source)
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        (Path(p["path"]) / "sample.json").write_text('{"wrong":"checkout"}')
        watch = post(
            http,
            "/watches",
            {
                "kind": "github_notifications",
                "inbox_mode": "maintainer",
                "organization": "org",
                "project_id": p["id"],
            },
        )
        assert watch["last_status"] == "baseline"
        source.changed = True
        result = post(http, "/watches/" + watch["id"] + "/check")
        assert result["run"]["revision"] == source.head
        assert any(e["kind"] == "check" and "passed" in e["content"] for e in result["run"]["evidence"])
        done(http, result["agent_run"])
        work = Path(runtime.calls[-1]["cwd"])
        assert work != Path(p["path"]) and json.loads((work / "sample.json").read_text()) == {
            "revision": "at-pr-head"
        }
        assert post(http, "/watches/" + watch["id"] + "/check")["status"] == "unchanged"
        assert not any("foreign" in url for url in source.calls)
        source.calls.clear()
        http.portal.call(github_task_status.refresh, http.app.state.host.store, stamp(601))
        assert any("/pulls/7/reviews?" in url for url in source.calls)


def test_mismatched_blob_is_withheld_and_never_uses_checkout(tmp_path, monkeypatch):
    source = Github()
    source.sha = "f" * 40
    monkeypatch.setattr(github_inbox, "gh_json", source)
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        Path(p["path"], "unrelated.py").write_text("print('checkout')")
        watch = post(
            http,
            "/watches",
            {
                "kind": "github_notifications",
                "inbox_mode": "maintainer",
                "repository": source.repo,
                "project_id": p["id"],
                "backfill_days": 1,
            },
        )
        assert watch["last_status"] == "requests"
        result = http.get("/api/runs/" + watch["last_run_id"]).json()
        assert not any(e["kind"] == "check" for e in result["evidence"])
        assert any("0 verified source files" in e["content"] for e in result["evidence"])
        run = next(
            r for r in http.get("/api/state").json()["runs"] if r.get("source_run_id") == result["id"]
        )
        done(http, run)
        assert not list(Path(runtime.calls[-1]["cwd"]).iterdir())


def test_contributor_filters_own_activity_and_records_real_review(tmp_path, monkeypatch):
    source = Github()
    monkeypatch.setattr(github_inbox, "gh_json", source)
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        watch = post(
            http,
            "/watches",
            {
                "kind": "github_notifications",
                "inbox_mode": "contributor",
                "repository": source.repo,
                "project_id": p["id"],
            },
        )
        source.changed = True
        source.reviews = [
            {
                "id": 1,
                "state": "COMMENTED",
                "user": {"login": "owner"},
                "submitted_at": source.new,
                "body": "My own response.",
            },
            {
                "id": 2,
                "state": "CHANGES_REQUESTED",
                "user": {"login": "reviewer"},
                "submitted_at": source.new,
                "commit_id": "b" * 40,
                "body": "Clarify the example.",
            },
        ]
        result = post(http, "/watches/" + watch["id"] + "/check")
        feedback = [e for e in result["run"]["evidence"] if e["kind"] == "feedback"]
        assert (
            len(feedback) == 1
            and "reviewer" in feedback[0]["title"]
            and "CHANGES_REQUESTED" in feedback[0]["title"]
        )
        assert "b" * 40 in feedback[0]["content"] and "Clarify" in feedback[0]["content"]
        assert (
            "author:owner"
            in parse_qs(urlsplit(next(u for u in source.calls if "/search/issues?" in u)).query)["q"][0]
        )
        done(http, result["agent_run"])
        source.new = stamp(8)
        assert post(http, "/watches/" + watch["id"] + "/check")["status"] == "unchanged"


def test_new_issues_capture_reporter_and_never_read_attached_checkout(tmp_path, monkeypatch):
    stub = Github()

    def read(url, modified=None):
        query = parse_qs(urlsplit(url).query).get("q", [""])[0]
        if "/search/issues?" in url:
            row = {
                "number": 3,
                "repository_url": "https://api.github.com/repos/" + stub.repo,
                "user": {"login": "reporter"},
                "created_at": stub.created,
            }
            return {"items": [row] if "is:issue" in query else []}, {}
        if url == "/repos/org/fixture/issues/3":
            return {
                "number": 3,
                "user": {"login": "reporter"},
                "title": "Update example",
                "body": "Please clarify the sample.",
                "html_url": "https://github.com/org/fixture/issues/3",
            }, {}
        return stub(url, modified)

    monkeypatch.setattr(github_inbox, "gh_json", read)
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        Path(p["path"], "checkout.py").write_text("private_checkout = True")
        watch = post(
            http,
            "/watches",
            {
                "kind": "github_notifications",
                "inbox_mode": "maintainer",
                "repository": stub.repo,
                "project_id": p["id"],
                "backfill_days": 1,
            },
        )
        sensor = http.get("/api/runs/" + watch["last_run_id"]).json()
        assert sensor["title"].startswith("New issue") and "Opened by reporter" in str(sensor["evidence"])
        done(
            http,
            next(
                r for r in http.get("/api/state").json()["runs"] if r.get("source_run_id") == sensor["id"]
            ),
        )
        assert not list(Path(runtime.calls[-1]["cwd"]).iterdir())


def test_scoped_search_resumes_tied_pages_without_following_external_links(monkeypatch):
    from chaathans.github_roles import search_page

    calls = []
    boundary = stamp(-60)

    def page(url):
        calls.append(parse_qs(urlsplit(url).query))
        return {"items": [], "incomplete_results": False}, {
            "link": '<https://unrelated.example/anything>; rel="next"'
        }

    monkeypatch.setattr(github_inbox, "gh_json", page)
    watch = {"inbox_mode": "maintainer", "organization": "owner"}
    rows, cursor, more = search_page(watch, "me", "pr", [boundary, 1])
    assert (rows, cursor, more) == ([], [boundary, 2], True)
    assert search_page(watch, "me", "pr", cursor)[1] == [boundary, 3]
    assert [c["page"][0] for c in calls] == ["1", "2"]
    assert all("org:owner " in c["q"][0] for c in calls)


def published(identifier, actor, when, body="Please validate the parser.", state="CHANGES_REQUESTED"):
    return {
        "id": identifier,
        "user": {"login": actor},
        "submitted_at": when,
        "body": body,
        "state": state,
        "commit_id": "a" * 40,
    }


def test_late_same_head_reviews_after_restart_each_open_a_chat(tmp_path, monkeypatch):
    gh = Github()
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    directory = tmp_path / "host"
    with client(directory, Runtime()) as http:
        p = project(http, tmp_path)
        # Keep the automated writer out of this ingestion test.
        http.patch("/api/preferences", json={"availability": "sleeping"})
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications",
                inbox_mode="contributor",
                repository=gh.repo,
                project_id=p["id"],
            ),
        )
        check = "/watches/" + w["id"] + "/check"
        # GitHub's searchable updated_at stays older than the watch throughout.
        gh.reviews = [published(20, "copilot-pull-request-reviewer[bot]", stamp(2))]
        gh.inline = [
            {
                "id": 21,
                "pull_request_review_id": 20,
                "user": gh.reviews[0]["user"],
                "updated_at": stamp(2),
                "path": "sample.json",
                "line": 8,
                "body": "Check the field.",
            }
        ]
        got = post(http, check)["results"]
        assert len(got) == 1
        bot = got[0]
        assert bot["run"]["review_id"] == 20 and bot["run"]["github_work"] == "feedback_fix"
        assert "sample.json:8" in str(bot["run"]["evidence"])
    with client(directory, Runtime()) as http:
        gh.reviews.extend(
            [
                published(22, "maintainer", stamp(6 * 3600)),
                published(23, "outside-contributor", stamp(24 * 3600)),
                published(24, "owner", stamp(24 * 3600)),
                published(25, "unsubmitted", stamp(24 * 3600), state="PENDING"),
            ]
        )
        result = post(http, check)["results"]
        assert [e["run"]["review_id"] for e in result] == [22, 23]
        assert len({e["chat"]["id"] for e in [bot, *result]}) == 3
        assert all(e["run"]["revision"] == gh.head and e["chat"]["project_id"] == p["id"] for e in result)
        assert "Check the field" not in str(result)
        assert post(http, check)["status"] == "unchanged"
        # A late-indexed annotation stays with its review. A new user's reply
        # on that same annotation is a separate piece of work.
        gh.inline.extend(
            [
                {**gh.inline[0], "id": 26, "body": "Second inline note.", "line": 11},
                {
                    **gh.inline[0],
                    "id": 27,
                    "in_reply_to_id": 21,
                    "user": {"login": "teammate"},
                    "body": "This also affects imports.",
                    "updated_at": stamp(86420),
                },
            ]
        )
        late, reply = post(http, check)["results"]
        assert late["chat"]["id"] == bot["chat"]["id"]
        assert reply["chat"]["id"] not in {r["chat"]["id"] for r in [bot, *result]}
        assert reply["run"]["reviewer"] == "teammate"
        assert post(http, check)["status"] == "unchanged"
        gh.actor = "someone-else"
        # The independent freshness poll can still check the PR already in this chat.
        with patch.object(github_roles, "collect_subject", wraps=github_roles.collect_subject) as collect:
            assert post(http, check)["status"] == "unchanged"
            collect.assert_not_awaited()


def test_paginated_review_summaries_and_inline_notes_resume_together(tmp_path, monkeypatch):
    gh = Github()
    old = [published(i, "old-reviewer", stamp(-3 * 86400)) for i in range(1, 101)]
    recent = [published(i, "reviewer", stamp(1)) for i in range(101, 108)]
    gh.reviews = [*old[:50], recent[0], *old[50:], *recent[1:]]
    calls = []

    def read(url, modified=None):
        parsed = urlsplit(url)
        if parsed.path.endswith("/pulls/7/reviews"):
            page = int(parse_qs(parsed.query)["page"][0])
            calls.append(page)
            return gh.reviews[(page - 1) * 50 : page * 50], {
                "link": '<unused>; rel="next"'
            } if page < 3 else {}
        return gh(url, modified)

    gh.inline = [
        {
            "id": 9,
            "pull_request_review_id": 101,
            "user": {"login": "reviewer"},
            "created_at": stamp(1),
            "path": "sample.json",
            "body": "Inline on second page.",
        }
    ]
    monkeypatch.setattr(github_inbox, "gh_json", read)
    directory = tmp_path / "host"
    with client(directory, Runtime()) as http:
        p = project(http, tmp_path)
        http.patch("/api/preferences", json={"availability": "sleeping"})
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications",
                inbox_mode="contributor",
                repository=gh.repo,
                project_id=p["id"],
                backfill_days=1,
            ),
        )
        check = "/watches/" + w["id"] + "/check"
        assert w.get("coverage") and calls == [1, 2]
    with client(directory, Runtime()) as http:
        first = post(http, check)["results"]
        second = post(http, check)["results"]
        runs = [r["run"] for r in first + second]
        assert [r["review_id"] for r in runs] == list(range(101, 108))
        assert sum("Inline on second page." in str(r["evidence"]) for r in runs) == 1
        assert calls == [1, 2, 3]
        assert post(http, check)["status"] == "unchanged"


def test_maintainers_also_receive_external_feedback_on_their_own_pr(tmp_path, monkeypatch):
    gh = Github()
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    with client(tmp_path / "host", Runtime()) as http:
        p = project(http, tmp_path)
        http.patch("/api/preferences", json={"availability": "sleeping"})
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications", inbox_mode="maintainer", repository=gh.repo, project_id=p["id"]
            ),
        )
        gh.changed = True
        gh.reviews = [published(77, "reviewer", stamp(3))]
        result = post(http, "/watches/" + w["id"] + "/check")["results"]
        assert [r["run"]["github_work"] for r in result] == ["pr_review", "feedback_fix"]
        assert result[0]["chat"]["id"] != result[1]["chat"]["id"]
        gh.reviews.append(published(78, "copilot[bot]", stamp(600)))
        later = post(http, "/watches/" + w["id"] + "/check")["results"]
        assert len(later) == 1 and later[0]["run"]["review_id"] == 78
        gh.calls.clear()
        http.portal.call(github_task_status.refresh, http.app.state.host.store, stamp(601))
        assert f"/repos/{gh.repo}/pulls/7" in gh.calls
        assert not any("/pulls/7/reviews?" in url for url in gh.calls)


def test_managed_fork_resolves_upstream_and_discards_review_if_role_is_changed(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from chaathans import github_roles, role_watches
    from chaathans.store import Store

    store = Store(tmp_path / "host")
    try:
        project = store.add("project", path=str(tmp_path), name="Fork", role="Contributor")
        role_watches.reconcile(store, project, {"origin": "owner/fork"})
        (watch,) = store.items("watch")
        gh = Github()
        gh.reviews = [published(90, "copilot[bot]", stamp(2))]
        gh.changed = True
        change_role = False

        def read(url, modified=None):
            nonlocal change_role
            if url == "/repos/owner/fork":
                return {"full_name": "owner/fork", "fork": True, "parent": {"full_name": gh.repo}}, {}
            if change_role and urlsplit(url).path.endswith("/pulls/7/reviews"):
                store.update("project", project["id"], role="Maintainer")
                change_role = False
            return gh(url, modified)

        monkeypatch.setattr(github_inbox, "gh_json", read)

        def check():
            return asyncio.run(
                github_roles.check(
                    SimpleNamespace(store=store),
                    store.get("watch", watch["id"]),
                    store.get("project", project["id"]),
                )
            )

        result = check()
        assert (
            result["watch"]["repository"] == gh.repo
            and result["watch"]["checkout_repository"] == "owner/fork"
        )
        assert [r["run"]["review_id"] for r in result["results"]] == [90]
        gh.reviews.append(published(91, "third-party", stamp(5)))
        change_role = True
        assert check()["status"] == "superseded"
        assert [r["review_id"] for r in store.items("run") if r.get("github_event")] == [90]
        assert all("owner/fork" not in u for u in gh.calls)
        store.update("project", project["id"], role="Contributor")

        def pause(url, modified=None):
            if urlsplit(url).path.endswith("/pulls/7/reviews"):
                store.set_setting("preferences", {"initiative": "no"})
            return gh(url, modified)

        monkeypatch.setattr(github_inbox, "gh_json", pause)
        assert check()["status"] == "superseded"
        store.set_setting("preferences", {"initiative": "medium"})
        monkeypatch.setattr(github_inbox, "gh_json", read)
        resumed = check()
        assert [r["run"]["review_id"] for r in resumed["results"]] == [91]
        assert resumed["agent_run"]

    finally:
        store.close()


def test_late_indexed_issues_and_unavailable_subjects_do_not_block_a_repository(tmp_path, monkeypatch):
    from chaathans.github_source import SourceMissing

    gh = Github()
    visible = {1: stamp(-120), 2: stamp(-60)}

    def read(url, modified=None):
        parsed = urlsplit(url)
        if parsed.path == "/search/issues":
            query = parse_qs(parsed.query)["q"][0]
            if "is:issue" not in query:
                return {"items": []}, {}
            floor = query.partition("created:>=")[2].split()[0]
            return {
                "items": [
                    dict(number=n, repository_url=f"https://api.github.com/repos/{gh.repo}", created_at=at)
                    for n, at in visible.items()
                    if at >= floor
                ]
            }, {}
        if parsed.path.startswith(f"/repos/{gh.repo}/issues/"):
            number = int(parsed.path.rsplit("/", 1)[-1])
            if number == 1:
                raise SourceMissing("Gone")
            return {
                "number": number,
                "html_url": f"https://github.com/{gh.repo}/issues/{number}",
                "user": {"login": "reporter"},
                "title": f"Issue {number}",
                "state": "open",
            }, {}
        return gh(url, modified)

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "host", Runtime()) as http:
        p = project(http, tmp_path)
        http.patch("/api/preferences", json={"availability": "sleeping"})
        w = post(
            http,
            "/watches",
            dict(
                kind="github_notifications",
                inbox_mode="maintainer",
                repository=gh.repo,
                project_id=p["id"],
                backfill_days=1,
            ),
        )
        sensor = http.get("/api/runs/" + w["last_run_id"]).json()
        assert sensor["subject_number"] == 2 and "could not be read" in w["coverage"]
        # #3 becomes searchable *after* the newer #2 was already delivered.
        visible[3] = stamp(-180)
        results = post(http, "/watches/" + w["id"] + "/check")["results"]
        assert [r["run"]["subject_number"] for r in results] == [3]
        assert post(http, "/watches/" + w["id"] + "/check")["status"] == "unchanged"


def test_gh_cli_uses_correct_conditional_header(monkeypatch):
    import subprocess

    calls = []
    monkeypatch.setattr(github_inbox.shutil, "which", lambda _: "/usr/bin/gh")

    def request(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, b"HTTP/2.0 304 Not Modified\r\n\r\n", b"")

    monkeypatch.setattr(subprocess, "run", request)
    for conditional, expected in (
        ('W/"eabc"', 'If-None-Match: W/"eabc"'),
        ("Mon, 23 Nov 2026 12:00:00 GMT", "If-Modified-Since: Mon, 23 Nov 2026 12:00:00 GMT"),
    ):
        assert github_inbox.gh_json("/user", conditional)[0] is None
        assert expected in calls[-1]


def test_multiple_repos_share_github_backoff_without_delaying_other_watches(tmp_path, monkeypatch):
    import asyncio
    from chaathans import role_watches
    from chaathans.store import Store, now
    from chaathans.watches import Watches

    profile = tmp_path / "host"
    store = Store(profile)
    try:
        watches = []
        for name in ("one", "two"):
            project = store.add("project", path=str(tmp_path / name), name=name, role="Contributor")
            role_watches.reconcile(store, project, {"origin": "owner/" + name})
            watches.append(store.items("watch", project_id=project["id"])[0])
        polls = role_watches.RoleWatches()
        assert polls.reserve_poll(store, watches[0], now(), 100)
        assert not polls.reserve_poll(store, watches[1], now(), 101)
        assert polls.reserve_poll(store, {"kind": "local"}, now(), 101)
        reads = []

        def limited(route):
            reads.append(route)
            raise github_inbox.AccountError("Slow down", 120, status="rate_limited")

        monkeypatch.setattr(github_inbox, "gh_json", limited)
        assert asyncio.run(Watches(store).check(watches[0]["id"]))["status"] == "error"
        assert reads == ["/user"]
    finally:
        store.close()

    store = Store(profile)
    try:
        polls = role_watches.RoleWatches()
        resume = store.setting("github-role-retry-at", "")
        assert resume > now()
        assert not polls.reserve_poll(store, watches[1], now(), 200)
        assert polls.reserve_poll(store, {"kind": "schedule"}, now(), 200)
        assert asyncio.run(Watches(store).check(watches[1]["id"], manual=True))["status"] == "backoff"
        assert reads == ["/user"]
        assert polls.reserve_poll(store, watches[1], resume, 320)
        assert "role_cursors" not in store.get("watch", watches[1]["id"])
    finally:
        store.close()


def test_workspace_and_manual_checks_report_shared_reset_without_moving_other_cursors(tmp_path, monkeypatch):
    from chaathans import api
    from chaathans.upstream import next_time

    def limited(*args):
        raise github_inbox.AccountError("GitHub is limiting requests.", 120, status="rate_limited")

    monkeypatch.setattr(github_inbox, "gh_json", limited)
    with client(tmp_path / "data", Runtime()) as http:
        http.patch("/api/preferences", json={"initiative": "no"}).raise_for_status()
        owner = project(http, tmp_path)
        watches = [post(http, "/watches", {
            "kind": "github_notifications", "inbox_mode": mode, "repository": "owner/" + mode,
            "project_id": owner["id"],
        }) for mode in ("contributor", "maintainer", "mentions", "assigned")]
        first, sibling, mentions, later = (watch["id"] for watch in watches)
        db = http.app.state.host.store
        cursor = {"issue": ["2026-01-10T12:30:00Z", 2]}
        original = db.update("watch", sibling, next_check_at=next_time(-60), role_cursors=cursor)
        far_future = next_time(900)
        db.update("watch", later, next_check_at=far_future)
        # Registering the first watch performs its initial check through the normal API.
        assert db.get("watch", first)["last_status"] == "error"
        reset = db.setting("github-role-retry-at", "")
        headers = {"X-Chaathans-View": "summary"}
        response = http.get("/api/state", headers=headers)
        response.raise_for_status()
        rows = {watch["id"]: watch for watch in response.json()["watches"]}
        assert rows[sibling]["github_retry_at"] == rows[sibling]["next_check_at"] == reset
        assert rows[later]["github_retry_at"] == reset and rows[later]["next_check_at"] == far_future
        assert "github_retry_at" not in rows[mentions]
        retry = post(http, "/watches/" + sibling + "/check", {})
        assert retry["status"] == "backoff" and retry["retry_at"] == reset and "GitHub" in retry["error"]
        assert retry["watch"]["next_check_at"] == reset
        assert db.get("watch", sibling) == original
        monkeypatch.setattr(api, "now", lambda: far_future)
        refreshed = http.get("/api/state", headers={**headers, "If-None-Match": response.headers["ETag"]})
        assert refreshed.status_code == 200
        restored = next(w for w in refreshed.json()["watches"] if w["id"] == sibling)
        assert "github_retry_at" not in restored and restored["next_check_at"] == original["next_check_at"]
        assert restored["role_cursors"] == cursor


@pytest.mark.parametrize("retired_question", [False, True])
def test_reassess_feedback_fetches_reviewer_commit_and_discussion_without_overwriting_original(tmp_path, monkeypatch, retired_question):
    gh = Github()
    author = {"login": "reviewer"}
    discussion = f"https://api.github.com/repos/{gh.repo}/issues/7"
    gh.discussion = [{"id": 10, "issue_url": discussion, "user": {"login": "owner"}, "body": "Back button loses state",
                      "created_at": gh.created, "updated_at": gh.created}]
    def read(endpoint, modified=None):
        if endpoint == f"/repos/{gh.repo}/commits/{gh.head}":
            return {"sha": gh.head, "author": author, "commit": {"message": "Retain history state"},
                    "files": [{"filename": "sample.json", "patch": "+preserve state"}]}, {}
        row, headers = gh(endpoint, modified)
        if endpoint == f"/repos/{gh.repo}/pulls/7":
            row.update(commits=1, comments=len(gh.discussion))
            row["head"].update(ref="feature", repo={"full_name":gh.repo})
        return row, headers
    monkeypatch.setattr(github_inbox, "gh_json", read)

    class Reassessment(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            if self.calls:
                await emit({"type": "experiment_edit", "path": "sample.json",
                            "base_sha256": hashlib.sha256(gh.content).hexdigest(), "content": "{}"})
                await emit({"type": "workspace_proposal", "proposal": {"tool": "draft_github_reply",
                            "arguments": {"action": "comment", "repository": gh.repo, "number": 7,
                                          "body": "Verified this revision."}}})
            return await super().run_agent(emit=emit, **kwargs)

    runtime = Reassessment()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        watch = post(http, "/watches", {"kind": "github_notifications", "inbox_mode": "contributor",
                                         "repository": gh.repo, "project_id": p["id"]})
        gh.discussion.append({"id": 11, "issue_url": discussion, "user": author, "body": "Fixed.",
                              "created_at": stamp(2), "updated_at": stamp(2)})
        result = post(http, "/watches/" + watch["id"] + "/check")
        first = done(http, result["agent_run"])
        sensor_path = "/api/runs/" + first["source_run_id"]
        original = http.get(sensor_path).json()
        gh.head = "e" * 40
        if retired_question:
            store = http.app.state.host.store
            store.update("run", first["source_run_id"], manual_trigger=False)
            store.update("run", first["id"], status="waiting", manual_trigger=False,
                         question={"kind": "elicitation", "id": "question"})
            http.portal.call(github_task_status.refresh, store, now())
            assert store.get("run", first["id"])["status"] == "cancelled"
            assert store.get("run", original["id"])["github_resolved"]
            http.patch(f"/api/chats/{first['chat_id']}", json={"archived":False}).raise_for_status()
        rerun = post(http, f"/runs/{first['id']}/retry")["run"]
        assert rerun["source_run_id"] != first["source_run_id"]
        assert post(http, f"/runs/{first['id']}/retry")["run"]["id"] == rerun["id"]
        done(http, rerun)
        fresh = http.get("/api/runs/" + rerun["source_run_id"]).json()
        assert fresh["verified_source_revision"] == gh.head
        assert original["revision"] != gh.head and http.get(sensor_path).json()["revision"] == original["revision"]
        items = fresh["evidence"]
        assert any(e["kind"] == "history" and "by reviewer" in e["content"] and gh.head in e["content"] for e in items)
        assert any(e["kind"] == "discussion" and "Back button loses state" in e["content"] for e in items)

        store = http.app.state.host.store
        def decisions():
            return {a["kind"]: a["status"] for a in store.items("approval", run_id=rerun["id"])}
        # The original head is obsolete. The reassessment is still current.
        http.portal.call(github_task_status.refresh, store, now())
        assert decisions() == {"file_edit": "pending", "workspace_change": "pending"}
        def merged(endpoint):
            row, headers = read(endpoint)
            if endpoint.endswith("/pulls/7"):
                row.update(state="closed", merged_at=now())
            return row, headers
        monkeypatch.setattr(github_inbox, "gh_json", merged)
        http.portal.call(github_task_status.refresh, store, stamp(601))
        assert decisions() == {"file_edit": "stale", "workspace_change": "stale"}
        assert not store.get("chat", first["chat_id"])["archived"]
        assert store.get("run", fresh["id"])["evidence"] == items
