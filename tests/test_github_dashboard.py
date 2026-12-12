"""Account-scoped GitHub Watcher queries and authenticated CLI failure modes."""

import asyncio
import subprocess
import threading
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from chaathans import github_dashboard as dashboard, github_inbox
from chaathans.github_source import SourceError
from chaathans.store import Problem


def example(account="me", *, repo="private/fixture", number=1, kind="issue", state="open"):
    return {
        "number": number,
        "user": {"login": account},
        "state": state,
        "created_at": "2026-11-22T10:00:00Z",
        "updated_at": "2026-11-23T11:00:00Z",
        "assignees": [{"login": account}],
        "title": "Update models",
        "repository_url": "https://api.github.com/repos/" + repo,
        "html_url": f"https://github.com/{repo}/{'pull' if kind == 'pr' else 'issues'}/{number}",
        "labels": [{"name": "feature"}],
        "comments": 4,
        "body": "private body not returned",
        **({"pull_request": {"merged_at": None}, "draft": True} if kind == "pr" else {}),
    }


@pytest.mark.parametrize(
    ("view", "kind", "needle"),
    [
        ("assigned", "all", "assignee:me is:issue"),
        ("reviews", "all", "review-requested:me is:pr"),
        ("authored", "all", "author:me is:pr"),
        ("mentions", "issue", "mentions:me is:issue"),
        ("mentions", "pr", "mentions:me is:pr"),
    ],
)
def test_five_authenticated_queues_filter_sort_paginate_and_minimize_results(
    monkeypatch, view, kind, needle
):
    gh_calls = []
    eligible = example(kind="issue" if "is:issue" in needle else "pr")
    other_kind = example(kind="pr" if "is:issue" in needle else "issue")

    def read(endpoint):
        if endpoint == "/user":
            return {"login": "me", "id": 1}, {}
        gh_calls.append(parse_qs(urlsplit(endpoint).query))
        return {
            "total_count": 1032,
            "incomplete_results": True,
            "items": [
                eligible,
                other_kind,
                {**eligible, "html_url": "https://external.invalid/anything"},
                example(repo="wrong/target"),
            ],
        }, {"link": '<unused>; rel="next"'}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    got = asyncio.run(
        dashboard.Dashboard().page(
            view,
            kind=kind,
            repository="PRIVATE/fixture",
            search="new OR author:eve",
            sort="comments",
            order="asc",
            page=2,
        )
    )
    (query,) = gh_calls
    assert needle in query["q"][0] and "repo:private/fixture" in query["q"][0]
    assert "author:eve" not in query["q"][0] and '"OR"' in query["q"][0]
    assert {key: query[key] for key in ("sort", "order", "page", "per_page")} == {
        "sort": ["comments"],
        "order": ["asc"],
        "page": ["2"],
        "per_page": ["25"],
    }
    assert got["status"] == "ready" and got["account"] == "me" and got["next_page"] == 3
    assert got["total"] == 1032 and got["limited"] and got["incomplete"]
    (item,) = got["items"]
    assert (
        item["labels"] == ["feature"]
        and item["comments"] == 4
        and item["kind"] == ("issue" if "is:issue" in needle else "pr")
    )
    assert item["url"] == eligible["html_url"] and "body" not in item


def test_authored_filter_drops_changed_owner_and_final_page_is_bounded(monkeypatch):
    rows = [
        {**example(kind="pr", state="closed"), "pull_request": {"merged_at": "2026-01-01"}},
        example(account="someone-else", kind="pr", state="closed"),
    ]
    monkeypatch.setattr(
        github_inbox,
        "gh_json",
        lambda url: (
            ({"login": "me"}, {})
            if url == "/user"
            else ({"total_count": 1005, "items": rows}, {"link": '<unused>; rel="next"'})
        ),
    )
    got = asyncio.run(dashboard.Dashboard().page("authored", state="closed", page=40))
    assert [x["state"] for x in got["items"]] == ["merged"] and got["next_page"] is None
    monkeypatch.setattr(
        github_inbox, "gh_json", Mock(side_effect=AssertionError("Invalid input reached GitHub"))
    )
    for params in (
        dict(page=41),
        dict(order="sideways"),
        dict(repository="org/.."),
        dict(owner="org/other"),
        dict(owner="a//"),
        dict(owner="/"),
        dict(owner="someone OR org:other"),
        dict(owner="my-org", repository="other/repo"),
        dict(view="authored", kind="issue"),
    ):
        with pytest.raises(Problem) as caught:
            asyncio.run(dashboard.Dashboard().page(**params))
        assert caught.value.status == 422


def test_owner_scope_is_applied_to_all_queues_and_pages_and_survives_case_changes(monkeypatch):
    queries = []
    def read(url):
        if url == "/user":
            return {"login": "alice", "id": 1}, {}
        params = parse_qs(urlsplit(url).query)
        query = params["q"][0]
        queries.append((query, params["page"][0]))
        kind = "pr" if "is:pr" in query else "issue"
        owners = ("Some-Org", "alice", "Some-Org-Else")
        rows = [example(account="alice", repo=o+"/repo", kind=kind) for o in owners]
        return {"total_count": 28, "items": rows}, {"link": '<unused>; rel="next"'}
    monkeypatch.setattr(github_inbox, "gh_json", read)

    async def check():
        watcher = dashboard.Dashboard()
        for view, kind in (("authored","pr"), ("assigned","issue"), ("reviews","pr"), ("mentions","pr"), ("mentions","issue")):
            result = await watcher.page(view, kind=kind, owner=" Some-Org/ ", page=2)
            assert [item["repository"] for item in result["items"]] == ["Some-Org/repo"]
            assert queries[-1] == (f"{dashboard.VIEWS[view]}:alice is:{kind} is:open user:some-org", "2")
        assert await watcher.page("mentions", kind="issue", owner="some-org", page=2) == result
        assert len(queries) == 5
        personal = await watcher.page("assigned", owner="Alice")
        assert [item["repository"] for item in personal["items"]] == ["alice/repo"]
        narrowed = await watcher.page("assigned", owner="ALICE/", repository="Alice/Repo")
        assert "repo:alice/repo" in queries[-1][0]
        assert [item["repository"] for item in narrowed["items"]] == ["alice/repo"]

    asyncio.run(check())


def test_live_identity_required_for_cache_and_refresh(monkeypatch):
    account = "me"
    problem = None
    searches = 0

    def read(url):
        nonlocal searches
        if url == "/user":
            if problem:
                raise problem
            return {"login": account, "id": 1 if account == "me" else 2}, {}
        searches += 1
        return {"total_count": 1, "items": [example(account, repo=account + "/only")]}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    d = dashboard.Dashboard()

    async def check():
        nonlocal account, problem
        first, second = await asyncio.gather(d.page(), d.page())
        assert searches == 1 and first == second
        assert (await d.page(refresh=True))["items"] == first["items"] and searches == 1
        problem = github_inbox.AccountError("Signed out", status="signed_out")
        signed_out = await d.page()
        assert signed_out["status"] == "signed_out" and not signed_out["items"] and not d._cache
        problem = None
        account = "other"
        assert [x["repository"] for x in (await d.page())["items"]] == ["other/only"] and searches == 2
        problem = SourceError("Offline")
        assert (await d.page())["items"] == []

    asyncio.run(check())


@pytest.mark.parametrize("change", ["switch", "disable"])
def test_inflight_reads_cannot_return_old_account_or_repopulate_disabled_plugin(monkeypatch, change):
    search_started, release = threading.Event(), threading.Event()
    account = "me"

    def read(url):
        if url == "/user":
            return {"login": account}, {}
        search_started.set()
        assert release.wait(4)
        return {"total_count": 1, "items": [example()]}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)

    async def check():
        nonlocal account
        d = dashboard.Dashboard()
        in_flight = asyncio.create_task(d.page(view="mentions"))
        assert await asyncio.to_thread(search_started.wait, 3)
        if change == "switch":
            account = "other"
        else:
            d.clear()
        release.set()
        if change == "switch":
            result = await in_flight
            assert result["status"] == "unavailable" and not result["items"]
        else:
            with pytest.raises(Problem) as caught:
                await in_flight
            assert caught.value.status == 409
        assert not d._cache

    asyncio.run(check())


@pytest.mark.parametrize(
    ("stdout", "stderr", "code"),
    [
        (b"", b"To get started with GitHub CLI, please run: gh auth login", "signed_out"),
        (b"HTTP/2.0 401 Unauthorized\r\n\r\n", b"", "signed_out"),
        (b"HTTP/2.0 403 Forbidden\r\n\r\n", b"Resource access is denied", "forbidden"),
        (
            b"HTTP/2.0 403 Forbidden\r\nRetry-After: 75\r\n\r\n",
            b"Synthetic secret diagnostic",
            "rate_limited",
        ),
        (b"", b"dial tcp: connection refused", "unavailable"),
        (b"HTTP/2.0 502 Bad Gateway\r\n\r\n", b"Bad gateway", "unavailable"),
    ],
)
def test_cli_setup_distinguishes_auth_permissions_rate_limits_and_transport(
    monkeypatch, stdout, stderr, code
):
    monkeypatch.setattr(github_inbox, "gh_executable", lambda: "/bin/gh")
    perform = Mock(return_value=subprocess.CompletedProcess([], 1, stdout, stderr))
    monkeypatch.setattr(github_inbox.subprocess, "run", perform)
    d = dashboard.Dashboard()
    result = asyncio.run(d.page("reviews"))
    assert result["status"] == code and result["account"] is None and not result["items"]
    assert "Synthetic secret diagnostic" not in str(result)
    if code == "rate_limited":
        assert result["retry_after"] == 75 and asyncio.run(d.setup())["status"] == "rate_limited"
        assert perform.call_count == 1


def test_missing_gh_and_gui_fallback(monkeypatch):
    from chaathans import agent_runtime

    monkeypatch.setattr(github_inbox.shutil, "which", lambda *_args, **_kw: None)
    monkeypatch.setattr(agent_runtime, "executable", lambda _: None)
    result = asyncio.run(dashboard.Dashboard().setup())
    assert result["status"] == "missing_cli" and result["account"] is None
    monkeypatch.setattr(agent_runtime, "executable", lambda name: "/opt/homebrew/bin/" + name)
    assert github_inbox.gh_executable() == "/opt/homebrew/bin/gh"


def test_enterprise_managed_personal_repos_and_safe_namespace_boundaries(monkeypatch):
    from chaathans.github_source import repo_name

    account = "dev-alice_abc123"
    repo = account + "/private-repo"
    assert repo_name(repo) == repo
    assert repo_name("a" * 35 + "_abc/x").endswith("/x")
    for invalid in (
        "a" * 36 + "_abc/x",
        "_abc/x",
        "user__abc/x",
        "user_ab/x",
        "user_012345678/x",
        "evil_acme/..",
        "dev_acme/issue/pulls",
        "dev_acme/repo?token=x",
        "dev%2facme/x",
        "dev_acme@github.com/x",
        "dev_acme:/r",
        "dev_acme/hi\nrepo",
    ):
        with pytest.raises(Problem):
            repo_name(invalid)
    queries = []

    def read(url):
        if url == "/user":
            return {"login": account, "id": 99}, {}
        queries.append(parse_qs(urlsplit(url).query)["q"][0])
        return {"items": [example(account, repo=repo, kind="pr")], "total_count": 1}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    data = asyncio.run(dashboard.Dashboard().page("authored", repository=repo))
    assert data["status"] == "ready" and data["items"][0]["repository"] == repo
    assert f"author:{account}" in queries[0] and f"repo:{repo}" in queries[0]


def test_org_sso_partial_results_are_visible_without_returning_org_ids(monkeypatch):
    monkeypatch.setattr(
        github_inbox,
        "gh_json",
        lambda url: (
            ({"login": "me"}, {})
            if url == "/user"
            else (
                {"total_count": 1, "items": [example()]},
                {"x-github-sso": "partial-results; organizations=12345678"},
            )
        ),
    )
    result = asyncio.run(dashboard.Dashboard().page())
    assert result["status"] == "ready" and result["items"] and result["incomplete"]
    assert "SSO" in result["message"] and "12345678" not in str(result)
