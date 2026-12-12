import asyncio

import pytest

from chaathans import github_inbox, pr_ci
from chaathans.github_source import SourceError
from chaathans.store import Store


REPO = "pallets/click"
SHA = "a" * 40


def fetch(monkeypatch, runs, statuses=(), *, incomplete=False, login_after="Owner", status_sha=SHA, total=None):
    calls = []
    def read(path):
        calls.append(path)
        if path == "/user":
            return {"login": "owner" if len(calls) == 1 else login_after}, {}
        prefix = f"/repos/{REPO}/commits/{SHA}/"
        assert path.startswith(prefix)
        if path == prefix + "check-runs?filter=latest&per_page=100":
            return {"total_count": len(runs) if total is None else total, "check_runs": runs}, {}
        assert path == prefix + "status?per_page=100"
        if incomplete:
            raise SourceError("forbidden")
        return {"sha": status_sha, "total_count": len(statuses), "statuses": list(statuses)}, {}
    monkeypatch.setattr(github_inbox, "gh_json", read)
    result = asyncio.run(pr_ci.collect(REPO, SHA, "OWNER"))
    assert len(calls) == 4 and calls[0] == calls[-1] == "/user"
    return result


def job(state, name="suite"):
    if state in {"queued", "in_progress"}:
        return {"head_sha": SHA, "name": name, "status": state}
    return {"head_sha": SHA, "name": name, "status": "completed", "conclusion": state}


@pytest.mark.parametrize("runs,statuses,expected", [
    ([], [], "missing"),
    ([job("success")], [], "passed"),
    ([], [{"context":"external-ci","state":"pending"}], "pending"),
    ([job("queued")], [{"context":"external-ci","state":"success"}], "pending"),
    ([job("in_progress")], [{"context":"external-ci","state":"error"}], "failed"),
    ([job("neutral"),job("skipped")], [], "not_run"),
    ([job("cancelled"),job("success")], [], "incomplete"),
    ([job("invented")], [], "incomplete"),
    ([job("failure")], [], "failed"),
])
def test_check_runs_and_commit_status_conclusions(monkeypatch, runs, statuses, expected):
    result = fetch(monkeypatch, runs, statuses)
    assert result["outcome"] == expected and result["revision"] == SHA
    assert result["url"] == f"https://github.com/{REPO}/commit/{SHA}/checks"


def test_missing_partial_wrong_revision_or_account_never_reports_pass(monkeypatch):
    assert fetch(monkeypatch, [job("success")], incomplete=True)["outcome"] == "incomplete"
    assert fetch(monkeypatch, [job("success")], total=101)["outcome"] == "incomplete"
    assert fetch(monkeypatch, [job("success")], status_sha="b"*40)["outcome"] == "incomplete"
    wrong = fetch(monkeypatch, [{**job("failure", "wrong head"), "head_sha":"b"*40}])
    assert wrong["outcome"] == "unavailable" and "wrong head" not in wrong["content"]
    other = fetch(monkeypatch, [job("success", "private job")], login_after="other")
    assert other["outcome"] == "unavailable" and "private job" not in other["content"]


def test_only_sanitized_job_names_and_host_generated_links_reach_agent(monkeypatch):
    key = "ghp_" + "x"*30
    entries = [job("success", f"test-{i}") for i in range(20)] + [
        {**job("failure", f"test\n{key} https://private.test/opaque"), "details_url":"https://third-party.test/?token=opaque", "output":{"summary":key}}]
    result = fetch(monkeypatch, entries, [{"state":"success", "context":"deploy", "description": key, "target_url":"https://untrusted.test/"}])
    assert result["outcome"] == "failed" and "Checks · test [redacted] [link omitted] · failure" in result["content"]
    assert key not in str(result) and "third-party" not in str(result) and "untrusted" not in str(result)
    assert "private.test" not in str(result)
    assert "6 additional entries" in result["content"]


def test_invalid_scope_rejects_without_querying(monkeypatch):
    monkeypatch.setattr(github_inbox, "gh_json", lambda *_: pytest.fail("unexpected GitHub request"))
    for repo, sha, login in [("pallets/..", SHA, "owner"), (REPO, "main", "owner"), (REPO, SHA, "")]:
        assert asyncio.run(pr_ci.collect(repo, sha, login))["outcome"] == "unavailable"


def pending_review(store):
    project = store.add("project", role="maintainer")
    watch = store.add("watch", kind="github_notifications", inbox_mode="maintainer", project_id=project["id"],
                      account="Owner", enabled=True, repository=REPO)
    chat = store.add("chat", project_id=project["id"])
    fields = dict(project_id=project["id"], watch_id=watch["id"], chat_id=chat["id"], github_work="pr_review",
                  origin="watch", status="completed")
    sensor = store.add("run", **fields, remote_kind="pr", subject_number=5, repository=REPO, revision=SHA)
    writer = store.add("run", **fields, source_run_id=sensor["id"])
    pending = {"source": "github_ci", "outcome": "pending", "has_pending": True, "revision": SHA}
    with store.transaction():
        pr_ci.record(store, writer, sensor, pending, "Owner")
        pr_ci.record(store, writer, sensor, pending, "Owner")
    assert store.get("run", writer["id"])["github_ci_pending"]
    return writer


def test_pending_checks_survive_restart_and_deliver_once_in_the_review_chat(tmp_path, monkeypatch):
    store = Store(tmp_path)
    writer = pending_review(store)
    store.close()
    store = Store(tmp_path)
    status, login = "pending", "owner"
    calls = []
    def gh(endpoint):
        calls.append(endpoint)
        base = f"/repos/{REPO}/commits/{SHA}/"
        if endpoint == "/user":
            return {"login": login}, {}
        if endpoint == f"/repos/{REPO}/pulls/5":
            return {"number": 5, "html_url": f"https://github.com/{REPO}/pull/5", "state":"open","head":{"sha":SHA}}, {}
        if endpoint == base + "status?per_page=100":
            return {"sha": SHA, "total_count": 0, "statuses":[]}, {}
        assert endpoint == base + "check-runs?filter=latest&per_page=100"
        return {"total_count":1, "check_runs": [job("queued" if status == "pending" else status)]}, {}
    monkeypatch.setattr(github_inbox, "gh_json", gh)
    try:
        due = store.get("github_ci_poll", writer["id"])["next_at"]
        login = "someone-else"
        asyncio.run(pr_ci.refresh_pending(store, due))
        assert calls == ["/user"] and not store.items("message")
        later = store.get("github_ci_poll", writer["id"])["next_at"]
        assert later > due
        login = "owner"
        asyncio.run(pr_ci.refresh_pending(store, later))
        assert not store.items("message")
        status = "failure"
        due = store.get("github_ci_poll", writer["id"])["next_at"]
        async def overlap():
            await asyncio.gather(pr_ci.refresh_pending(store, due), pr_ci.refresh_pending(store, due))
        asyncio.run(overlap())
        assert not store.get("run", writer["id"])["github_ci_pending"] and not store.items("github_ci_poll")
        for key in (writer["id"], writer["source_run_id"]):
            assert [item["outcome"] for item in store.get("run", key)["evidence"]] == ["failed"]
        [message] = store.items("message")
        assert message["chat_id"] == writer["chat_id"] and "GitHub CI failed" in message["content"]
        assert f"/{SHA}/checks" in message["content"]
    finally:
        store.close()


@pytest.mark.parametrize("change", ["archived", "watch_paused", "watch_scope", "sensor_revision", "pr_closed", "pr_updated"])
def test_pending_checks_stop_silently_when_scope_is_obsolete(tmp_path, monkeypatch, change):
    store = Store(tmp_path)
    try:
        writer = pending_review(store)
        if change == "archived":
            store.update("chat", writer["chat_id"], archived=True)
        if change.startswith("watch"):
            store.update("watch", writer["watch_id"], **({"enabled":False} if change == "watch_paused" else {"repository":"elsewhere/repo"}))
        if change == "sensor_revision":
            store.update("run", writer["source_run_id"], revision="f"*40)
        def gh(endpoint):
            assert change.startswith("pr_")
            if endpoint == "/user":
                return {"login":"Owner"}, {}
            if endpoint.endswith("/pulls/5"):
                return {"state":"closed" if change == "pr_closed" else "open", "head":{"sha": "f"*40},
                        "number":5,"html_url":f"https://github.com/{REPO}/pull/5"}, {}
            return {"check_runs":[],"statuses":[], "total_count":0,"sha":SHA}, {}
        monkeypatch.setattr(github_inbox, "gh_json", gh)
        due = store.get("github_ci_poll", writer["id"])["next_at"]
        asyncio.run(pr_ci.refresh_pending(store, due))
        assert not store.get("run", writer["id"])["github_ci_pending"]
        assert not store.items("message") and not store.items("github_ci_poll")
    finally:
        store.close()
