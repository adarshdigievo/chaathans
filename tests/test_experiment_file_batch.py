import os
from pathlib import Path

import pytest

from chaathans import desktop_notices, drafts, goals
from test_core_api import client, eventually, post, project


def seed(http, tmp_path):
    p = project(http, tmp_path)
    chat = post(http, "/chats", {"project_id":p["id"]})
    store = http.app.state.host.store
    def setup():
        run = store.add("run", project_id=p["id"], chat_id=chat["id"], experiment=True, origin="watch",
                        status="completed", title="Improve parser tests", evidence=[])
        files = [drafts.create_draft(store, run, {"path":path,"base_sha256":None,"content":"candidate\n"})["id"]
                 for path in ("first.py", "second.py", "third.py")]
        rule = store.add("approval", project_id=p["id"], chat_id=chat["id"], run_id=run["id"],
                         kind="workspace_change", status="pending", tool="propose_rule")
        return "/api/runs/" + run["id"] + "/experiment-files", files, rule["id"]
    return (*http.portal.call(setup), Path(p["path"]))


@pytest.mark.skipif(os.name != "nt", reason="Windows folders without hard link support")
def test_approved_files_do_not_require_windows_hard_links(tmp_path, monkeypatch):
    with client(tmp_path/"data") as http:
        url, files, _, root = seed(http, tmp_path)

        def unavailable(*args, **kwargs):
            raise PermissionError("Hard links unavailable")

        monkeypatch.setattr(os, "link", unavailable)
        response = http.post(url, json={"decision":"approve", "approval_ids":files})
        assert response.status_code == 200, response.text
        assert (root/"first.py").read_bytes() == b"candidate\n"


@pytest.mark.parametrize("verb,status", [("approve", "approved"), ("reject", "closed")])
def test_batch_decides_only_named_files_and_replays(verb, status, tmp_path):
    with client(tmp_path/"data") as http:
        url, files, rule, root = seed(http, tmp_path)
        def choose(ids):
            return http.post(url, json={"decision":verb, "approval_ids":ids})
        assert choose([files[0], rule]).status_code == 422
        assert choose([files[0], files[0]]).status_code == 422
        assert choose([files[0], "unknown"]).status_code == 404
        assert not (root/"first.py").exists()
        expect = {"status":status, "count":2}
        assert choose(files[:2]).json() == expect
        assert choose(files[:2]).json() == expect
        assert (root/"first.py").exists() == (root/"second.py").exists() == (verb == "approve")
    with client(tmp_path/"data") as http:
        rows = {r["id"]: r["status"] for r in http.get("/api/state").json()["approvals"]}
        assert rows[files[0]] == rows[files[1]] == ("approved" if verb == "approve" else "rejected")
        assert rows[files[2]] == rows[rule] == "pending"


def test_batch_checks_every_file_before_writing_any_and_protects_late_edits(tmp_path, monkeypatch):
    with client(tmp_path/"data") as http:
        url, files, _, root = seed(http, tmp_path)
        (root/"second.py").write_text("owner\n")
        response = http.post(url, json={"decision":"approve","approval_ids":files})
        assert response.status_code == 409 and "No new files" in response.json()["detail"]
        assert not (root/"first.py").exists() and not (root/"third.py").exists()
        assert (root/"second.py").read_text() == "owner\n"
        apply_one = drafts.decide_draft
        def change_during_apply(store, identifier, *, approve):
            result = apply_one(store, identifier, approve=approve)
            if identifier == files[0]:
                (root/"third.py").write_text("later owner edit\n")
            return result
        monkeypatch.setattr(drafts, "decide_draft", change_during_apply)
        response = http.post(url, json={"decision":"approve","approval_ids":[files[0],files[2]]})
        assert response.status_code == 409 and "Applied 1 of 2 files. Stopped at third.py." in response.json()["detail"]
        assert (root/"first.py").read_text() == "candidate\n"
        assert (root/"third.py").read_text() == "later owner edit\n"
    with client(tmp_path/"data") as http:
        rows = {r["id"]:r["status"] for r in http.get("/api/state").json()["approvals"]}
        assert [rows[file] for file in files] == ["approved", "stale", "stale"]


@pytest.mark.parametrize("guard", ["unfinished", "ordinary", "github", "different run", "evaluation changed"])
def test_batch_excludes_other_actions_and_unverified_evaluation(tmp_path, guard):
    with client(tmp_path/"data") as http:
        url, files, _, root = seed(http, tmp_path)
        run_id = url.split("/")[-2]
        store = http.app.state.host.store
        def adjust():
            if guard == "unfinished":
                store.update("run", run_id, status="waiting")
            elif guard == "ordinary":
                store.update("run", run_id, experiment=False)
            elif guard == "github":
                store.update("approval", files[1], feedback_target={"branch":"example"})
            elif guard == "different run":
                store.update("approval", files[1], run_id="other")
            else:
                from chaathans import acp_workspace, experiment_workspace
                (root/"eval.py").write_text("print(1)")
                snapshot = acp_workspace.snapshot(root)
                store.set_setting("experiment-inputs:" + run_id, experiment_workspace.evaluation_inputs(snapshot))
                (root/"eval.py").write_text("print(2)")
        http.portal.call(adjust)
        result = http.post(url, json={"decision":"approve", "approval_ids":files})
        assert result.status_code == (422 if guard in ("different run", "github") else 409)
        assert all(not (root/p).exists() for p in ("first.py","second.py","third.py"))
        if guard == "evaluation changed":
            assert (root/"eval.py").read_text() == "print(2)"
            assert {store.get("approval", identifier)["status"] for identifier in files} == {"stale"}


@pytest.mark.parametrize("approve_again", [True, False])
def test_batch_recovers_interrupted_file_before_retry_or_decline(tmp_path, approve_again):
    with client(tmp_path/"data") as http:
        url, files, _, root = seed(http, tmp_path)
        def interrupted_write():
            http.app.state.host.store.update("approval", files[0], applying=True)
            (root/"first.py").write_bytes(b"candidate\n")
        http.portal.call(interrupted_write)
    with client(tmp_path/"data") as http:
        response = http.post(url, json={"decision":"approve" if approve_again else "reject", "approval_ids":files})
        assert response.status_code == (200 if approve_again else 409)
        rows = {r["id"]:r for r in http.get("/api/state").json()["approvals"]}
        assert rows[files[0]]["status"] == "approved" and not rows[files[0]].get("applying")
        assert (root/"second.py").exists() == (root/"third.py").exists() == approve_again


@pytest.mark.parametrize("work", ["goal", "tonight"])
def test_later_work_waits_for_a_real_decision_but_leaves_optional_files_for_the_owner(tmp_path, work):
    from test_goals import GoalAgent, goal_state
    from test_tonight import Research, later, plans

    agent = GoalAgent() if work == "goal" else Research()
    if work == "goal":
        agent.complete = True
    with client(tmp_path/"data", agent) as http:
        _, files, rule, root = seed(http, tmp_path)
        host = http.app.state.host
        chat_id = host.store.get("approval", rule)["chat_id"]
        if work == "goal":
            goal = post(http, f"/chats/{chat_id}/goals", {"objective":"Check the parser", "provider":"test"})
            http.portal.call(goals.queue_due, host, goals.now())
            assert not host.store.items("run", goal_id=goal["id"])
            status = lambda:goal_state(http, goal["id"])["status"]
        else:
            post(http, "/tonight", {"instruction":"Check the parser", "ends_at":later(hours=1), "chat_id":chat_id})
            eventually(lambda:plans(http)[0]["status"] == "queued")
            assert plans(http)[0]["pending_approvals"] == 1
            assert plans(http)[0]["pending_approval_id"] == rule
            status = lambda:plans(http)[0]["status"]
        assert not agent.calls
        post(http, f"/approvals/{rule}/reject")
        host.wake.set()
        eventually(lambda:status() == "completed")
        assert len(agent.calls) == 1
        assert all(host.store.get("approval", identifier)["status"] == "pending" for identifier in files)
        assert not (root/"first.py").exists()


@pytest.mark.parametrize("changes", [
    {"applying":True}, {"status":"unconfirmed"}, {"github_work":"feedback_fix"},
    {"project_id":None}, {"project_id":"another"}, {"run_id":"missing"}, {"feedback_target":{"branch":"shared"}},
    {"path":None}, {"path":""},
])
def test_only_confirmed_optional_file_reviews_bypass_the_checkpoint_gate(tmp_path, changes):
    with client(tmp_path/"data") as http:
        _, files, rule, _ = seed(http, tmp_path)
        store = http.app.state.host.store
        chat_id = store.get("approval", rule)["chat_id"]
        post(http, f"/approvals/{rule}/reject")
        assert not goals.has_work(store, "approval", chat_id, goals.DECISIONS)
        store.update("approval", files[0], **changes)
        assert goals.has_work(store, "approval", chat_id, goals.DECISIONS)
        notices = desktop_notices.pending(store, {"desktop_notifications":True})
        # The desktop and digest intentionally list only owner-actionable pending rows.
        if changes.get("status") != "unconfirmed":
            assert [n["id"] for n in notices] == ["approval-" + files[0]]
            digest = http.app.state.host.digest("2099-01-01")
            items = [i for group in digest["projects"] for i in group["items"]]
            assert [i["id"] for i in items if i["kind"] == "approval"] == [files[0]]
            assert len([i for i in items if i["kind"] == "experiment_changes"]) == 1
