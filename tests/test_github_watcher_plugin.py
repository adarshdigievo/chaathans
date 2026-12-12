"""The account dashboard belongs to the local owner, and only runs while enabled."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from test_core_api import client

API = "/api/builtins/github-watcher"


def test_opt_in_and_persistence(tmp_path, monkeypatch):
    from chaathans.github_dashboard import Dashboard
    calls = []
    async def setup(_):
        calls.append("setup")
        return {"status": "ready", "account": "fixture"}
    monkeypatch.setattr(Dashboard, "setup", setup)
    with client(tmp_path) as http:
        assert http.get(API).json() == {"enabled": False}
        assert http.get("/api/state").json()["github_watcher_enabled"] is False
        assert http.get(API + "/setup").status_code == 409
        assert http.get(API + "/items", params={"view": "authored"}).status_code == 409
        assert not calls
        assert http.patch(API, json={"enabled": "yes"}).status_code == 422
        assert http.patch(API, json={"enabled": True}).json() == {"enabled": True}
        assert http.get(API + "/setup").json()["account"] == "fixture"
    with client(tmp_path) as http:
        assert http.get("/api/state").json()["github_watcher_enabled"] is True
        assert http.get(API + "/setup", headers={"authorization": "Bearer invalid"}).status_code == 401
        assert http.patch(API, json={"enabled": False}).json() == {"enabled": False}
    with client(tmp_path) as http:
        assert http.get(API).json() == {"enabled": False}


def test_disable_and_reenable_discards_inflight_response(tmp_path, monkeypatch):
    from chaathans.github_dashboard import Dashboard
    started, release = Event(), Event()
    async def page(_, **params):
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return {"status": "ready", "account": "previous-account", "items": []}
    monkeypatch.setattr(Dashboard, "page", page)
    with client(tmp_path) as http, ThreadPoolExecutor(max_workers=1) as executor:
        http.patch(API, json={"enabled": True}).raise_for_status()
        pending = executor.submit(http.get, API + "/items?view=assigned")
        try:
            assert started.wait(3)
            for flag in (False, True):
                http.patch(API, json={"enabled": flag}).raise_for_status()
        finally:
            release.set()
        response = pending.result()
        assert response.status_code == 409 and "previous-account" not in response.text
        assert response.headers["cache-control"] == "no-store"


def test_setup_offers_only_the_matching_github_command(tmp_path, monkeypatch):
    from chaathans import github_inbox

    failure = github_inbox.MissingCLI("Install GitHub CLI")
    def offline(*_):
        raise failure
    monkeypatch.setattr(github_inbox, "gh_json", offline)
    with client(tmp_path) as http:
        http.patch(API, json={"enabled": True}).raise_for_status()
        missing = http.get(API + "/setup").json()
        assert (missing["status"], missing["setup_action"]["id"]) == ("missing_cli", "gh.install")
        failure = github_inbox.AccountError("Sign in", status="signed_out")
        expired = http.get(API + "/setup").json()
        assert expired["status"] == "signed_out" and expired["setup_action"]["id"] == "gh.signin"
        failure = github_inbox.AccountError("Try again", status="rate_limited")
        limit = http.get(API + "/setup").json()
        assert limit["status"] == "rate_limited" and "setup_action" not in limit
