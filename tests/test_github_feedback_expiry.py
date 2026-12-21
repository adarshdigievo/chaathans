import asyncio
from contextlib import closing
from types import SimpleNamespace

import pytest

from chaathans import github_inbox, github_task_status
from chaathans.store import Store, now


@pytest.mark.parametrize("case", ["merged", "new_head", "open", "owner", "pin", "manual", "wrong_account", "permission", "unrelated"])
def test_only_obsolete_unanswered_automatic_questions_expire(tmp_path, monkeypatch, case):
    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", origin="watch", project_id="project", archived=False, sidebar_pinned=case == "pin")
        watch = store.add("watch", kind="github_notifications", project_id="project", repository="org/lib",
                          enabled=True, account="me")
        scope = dict(project_id="project", chat_id=chat["id"], watch_id=watch["id"], origin="watch", github_work="feedback_fix")
        sensor = store.add("run", **scope, status="completed", provider="github-inbox", repository="org/lib",
                           remote_kind="pr", subject_number=12, revision="a"*40)
        if case == "owner":
            store.add("message", role="user", chat_id=chat["id"], content="Keep the local follow-up")
        question = {"id": "request", "kind": "permission" if case == "permission" else "elicitation"}
        active = store.add("run", **scope, status="waiting", detached=True, question=question,
                           source_run_id="other" if case == "unrelated" else sensor["id"], manual_trigger=case == "manual")

        def read(endpoint):
            if endpoint == "/user":
                return {"login": "other" if case == "wrong_account" else "me"}, {}
            assert endpoint == "/repos/org/lib/pulls/12"
            merged = case not in ("open", "new_head")
            return {"state": "closed" if merged else "open", "number": 12,
                    "merged_at": now() if merged else None, "head": {"sha": ("b" if case == "new_head" else "a")*40},
                    "html_url": "https://github.com/org/lib/pull/12"}, {}

        monkeypatch.setattr(github_inbox, "gh_json", read)
        retired = asyncio.run(github_task_status.refresh(store, now()))
        result = store.get("run", active["id"])
        if case in ("merged", "new_head"):
            assert retired == [active["id"]]
            assert result["status"] == "cancelled" and result["question"] is None and not result["detached"]
            assert store.get("chat", chat["id"])["archived"]
            assert result["proactive_outdated"] == store.get("run", sensor["id"])["github_resolved"]
            assert store.events(active["id"])[-1]["status"] == "cancelled"
        else:
            assert result["status"] == "waiting" and result["question"] == question
            assert not store.get("chat", chat["id"])["archived"]


def test_live_waiting_task_closes_only_after_retirement_is_saved(tmp_path, monkeypatch):
    from chaathans.host import Host

    async def exercise(store):
        host = Host(store, SimpleNamespace())
        chat = store.add("chat", project_id="project", origin="watch", archived=False)
        watch = store.add("watch", kind="github_notifications", repository="org/lib", enabled=True,
                          project_id="project", account="me")
        scope = dict(project_id="project", chat_id=chat["id"], watch_id=watch["id"], origin="watch", github_work="feedback_fix")
        sensor = store.add("run", **scope, status="completed", provider="github-inbox", remote_kind="pr",
                           subject_number=12, revision="a" * 40, repository="org/lib")
        run = store.add("run", **scope, status="waiting", source_run_id=sensor["id"], manual_trigger=False,
                        question={"id": "request", "kind": "elicitation"}, detached=False)
        reason = "Pull request merged on GitHub."

        def read(endpoint):
            if endpoint == "/user":
                return {"login": "me"}, {}
            assert endpoint == "/repos/org/lib/pulls/12"
            return {"number": 12, "state": "closed", "merged_at": now(),
                    "html_url": "https://github.com/org/lib/pull/12"}, {}

        async def suspended():
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                assert not store.db.in_transaction
                assert store.get("chat", chat["id"])["archived"]
                host.finish(run, "cancelled", "You stopped this run.")

        monkeypatch.setattr(github_inbox, "gh_json", read)
        task = asyncio.create_task(suspended())
        host.active[run["id"]] = task
        await asyncio.sleep(0)
        await host.refresh_task_status(now())
        await asyncio.wait_for(asyncio.shield(task), 2)
        assert store.get("run", run["id"])["summary"] == reason
        assert [e["text"] for e in store.events(run["id"]) if e["type"] == "status"] == [reason]

    with closing(Store(tmp_path)) as store:
        asyncio.run(exercise(store))
