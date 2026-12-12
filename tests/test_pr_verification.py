import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from chaathans import pr_review, pr_verification
from chaathans.store import Store


SHA = "a" * 40
COMMAND = {"argv": ["node", "--test"]}
OFFLINE = {"outcome": "incomplete", "retryable": True, "content": "Runner unavailable."}


def advance(minutes=1):
    return (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


def setup(store):
    project = store.add("project", name="Example", role="Maintainer")
    chat = store.add("chat", project_id=project["id"], origin="watch", archived=False)
    scope = {"chat_id": chat["id"], "project_id": project["id"]}
    watch = store.add("watch", **scope, enabled=True, inbox_mode="maintainer", account="owner")
    sensor = store.add("run", **scope, watch_id=watch["id"], remote_kind="pr", revision=SHA,
                       repository="example/tools", subject_number=7)
    writer = store.add("run", **scope, source_run_id=sensor["id"], watch_id=watch["id"], origin="watch",
                       github_work="pr_review", status="completed", pr_review_revision=SHA)
    return writer, sensor


def test_restarted_host_retires_target_only_check_without_selecting_a_command(tmp_path, monkeypatch):
    store = Store(tmp_path)
    writer, sensor = setup(store)
    selection = {"targets": ["checks/sample.py::test_example"]}
    historical = {**OFFLINE, "kind": "check", "source": "pr_project_check",
                  "revision": SHA, "selection": selection}
    for run in (writer, sensor):
        store.update("run", run["id"], evidence=[historical])
    pr_verification.record(store, writer, sensor, selection, OFFLINE)
    store.close()

    store = Store(tmp_path)
    try:
        monkeypatch.setattr(pr_review, "execute_selected_check", lambda *_args, **_kwargs: pytest.fail("Legacy check executed"))
        for _ in range(2):
            asyncio.run(pr_verification.refresh(store, advance(2)))
        assert not store.items("review_check") and store.get("run", writer["id"])["pending_verification"] == 0
        message, = store.items("message", chat_id=writer["chat_id"])
        assert SHA[:12] in message["content"] and "without a command" in message["content"]
        for run in (writer, sensor):
            receipt, = store.get("run", run["id"])["evidence"]
            assert receipt["selection"] == selection and receipt["outcome"] == "incomplete"
            assert receipt["content"].startswith(OFFLINE["content"]) and not receipt.get("retryable")
    finally:
        store.close()


@pytest.mark.parametrize("outcome", ["passed", "failed", "incomplete", "obsolete"])
def test_restarted_host_posts_one_deferred_result_and_keeps_other_check_pending(tmp_path, monkeypatch, outcome):
    store = Store(tmp_path)
    writer, sensor = setup(store)
    for _ in range(2):
        pr_verification.record(store, writer, sensor, COMMAND, OFFLINE)
    other = {"runner": "configured"}
    pr_verification.record(store, writer, sensor, other, OFFLINE)
    assert len(store.items("review_check")) == store.get("run", writer["id"])["pending_verification"] == 2
    store.close()
    store = Store(tmp_path)
    calls = []
    async def execute(actual_store, run, arguments, *, retry):
        assert actual_store is store and run["id"] == writer["id"] and retry
        calls.append(arguments)
        return {"outcome": outcome} if arguments == COMMAND else OFFLINE
    monkeypatch.setattr(pr_review, "execute_selected_check", execute)
    try:
        asyncio.run(pr_verification.refresh(store, advance(2)))
        asyncio.run(pr_verification.refresh(store, advance(2)))
        assert calls == [COMMAND, other]
        assert store.get("run", writer["id"])["pending_verification"] == 1
        messages = store.items("message", chat_id=writer["chat_id"])
        assert len(messages) == 1 and SHA[:12] in messages[0]["content"]
        assert messages[0]["role"] == "system"
        if outcome in {"passed", "failed"}:
            assert outcome in messages[0]["content"]
        assert not store.items("approval")
        pr_verification.record(store, writer, sensor, other, {"outcome": "passed"})
        assert not store.items("review_check")
        assert store.get("run", writer["id"])["pending_verification"] == 0
    finally:
        store.close()


@pytest.mark.parametrize("change", ["new_head","resolved","archived","moved_chat","paused","deleted_watch","cancelled","failed","requested_stop","account","repository"])
def test_obsolete_or_disabled_job_never_starts(tmp_path, monkeypatch, change):
    store = Store(tmp_path)
    try:
        writer, sensor = setup(store)
        pr_verification.record(store, writer, sensor, COMMAND, OFFLINE)
        if change == "new_head":
            store.update("run", sensor["id"], revision="b" * 40)
        elif change == "resolved":
            store.update("run", sensor["id"], github_resolved="Merged")
        elif change == "archived":
            store.update("chat", writer["chat_id"], archived=True)
        elif change == "moved_chat":
            store.update("chat", writer["chat_id"], project_id="other")
        elif change == "paused":
            store.update("watch", writer["watch_id"], enabled=False)
        elif change == "deleted_watch":
            store.remove("watch", writer["watch_id"])
        elif change == "requested_stop":
            store.update("run", writer["id"], stop_requested=True)
        elif change in {"account", "repository"}:
            store.update("watch", writer["watch_id"], **{change:"other"})
        else:
            store.update("run", writer["id"], status=change)
        async def forbidden(*args, **kwargs):
            pytest.fail("Stale or disabled work reached the command runner")
        monkeypatch.setattr(pr_review, "execute_selected_check", forbidden)
        asyncio.run(pr_verification.refresh(store, advance(2)))
        assert not store.items("review_check") and not store.items("message")
        assert store.get("run", writer["id"])["pending_verification"] == 0
    finally:
        store.close()


@pytest.mark.parametrize("later", ["online", "changed_head", "changed_recipe"])
def test_configured_check_follows_actual_retry_path_after_review(tmp_path, monkeypatch, later):
    from chaathans import github_inbox, pr_checks

    store = Store(tmp_path)
    writer, sensor = setup(store)
    repo = sensor["repository"]
    recipe = {"argv": ["npm", "test"], "image": "sha256:" + "c" * 64, "output": "text"}
    store.update("watch", writer["watch_id"], repository=repo, project_check=recipe)
    grant = {"watch_id": writer["watch_id"], "recipe": recipe, "revision": SHA}
    writer = store.update("run", writer["id"], status="running", pr_check_grant=grant)
    head = SHA
    def read(path):
        if path == "/user":
            return {"login":"owner"}, {}
        assert path == f"/repos/{repo}/pulls/7"
        return {"number":7, "html_url":f"https://github.com/{repo}/pull/7", "head":{"sha":head}, "state":"open"}, {}
    attempts = []
    async def stage(project, repository, pull, revision, source):
        assert repository == repo and revision == SHA
        source.mkdir()
        (source / "package.json").write_text("{}")
        return {"files": 1, "omitted": 0}
    async def checked(command, source):
        assert command == recipe and (source / "package.json").is_file()
        attempts.append(command)
        if len(attempts) == 1:
            raise pr_checks.RunnerUnavailable("Local Docker engine unavailable")
        return 0, b"project tests passed", b""
    monkeypatch.setattr(github_inbox, "gh_json", read)
    monkeypatch.setattr(pr_checks, "stage_review_tree", stage)
    monkeypatch.setattr(pr_checks, "container_check", checked)
    try:
        result = asyncio.run(pr_review.execute_selected_check(store, writer, {"runner":"configured"}))
        assert result.get("retryable") and store.get("run", writer["id"])["pending_verification"] == 1
        store.update("run", writer["id"], status="completed")
        if later == "changed_head":
            head = "d" * 40
        if later == "changed_recipe":
            store.update("watch", writer["watch_id"], project_check={**recipe, "argv":["other"]})
        asyncio.run(pr_verification.refresh(store, advance(2)))
        asyncio.run(pr_verification.refresh(store, advance(3)))
        assert len(attempts) == (2 if later == "online" else 1)
        writer = store.get("run", writer["id"])
        assert writer["status"] == "completed" and writer["pending_verification"] == 0
        assert len(store.items("message", chat_id=writer["chat_id"])) == 1
        if later == "online":
            receipts = [e for e in writer["evidence"] if e.get("source") == "pr_project_check"]
            assert [(e["revision"],e["outcome"]) for e in receipts] == [(SHA,"passed")]
    finally:
        store.close()
