import asyncio
from contextlib import closing

import pytest

from chaathans import desktop_notices, experiment_results, proactive_freshness
from chaathans.github_task_status import resolve
from chaathans.paths import digest
from chaathans.store import Problem, Store, now


def setup(store, root, kind="initiative", **fields):
    root.mkdir()
    project = store.add("project", path=str(root))
    chat = store.add("chat", project_id=project["id"], origin="watch", archived=False)
    watch = store.add("watch", kind=kind, project_id=project["id"], enabled=True)
    scope = dict(chat_id=chat["id"], project_id=project["id"], watch_id=watch["id"], origin="watch")
    sensor = store.add("run", **scope, status="completed", revision="first", manual_trigger=False)
    run = store.add("run", **scope, source_run_id=sensor["id"], experiment=kind=="initiative",
                    status="completed", experiment_result={"checks":[]}, **fields)
    store.update("chat", chat["id"], latest_result_id=run["id"])
    return project, chat, watch, sensor, run


def proposal(store, run, **fields):
    return store.add("approval", project_id=run["project_id"], chat_id=run["chat_id"], run_id=run["id"],
                     status="pending", **fields)


@pytest.mark.parametrize("case", ["changed_input", "changed_file", "current", "unavailable", "manual", "owner",
                                  "approved_sibling", "in_flight", "owner_during_check", "no_proposals"])
def test_unanswered_experiment_cleanup(tmp_path, monkeypatch, case):
    root = tmp_path / "repo"
    with closing(Store(tmp_path / "state")) as store:
        _, chat, _, sensor, run = setup(store, root, manual_trigger=case=="manual")
        (root/"run.py").write_text("old" if case in {"current","changed_input","no_proposals"} else "new")
        if case != "no_proposals":
            card = proposal(store, run, kind="file_edit", path="run.py", base_sha256=digest(b"old"))
        if case in {"changed_input","no_proposals"}:
            (root/"check.py").write_text("updated")
            store.set_setting("experiment-inputs:"+run["id"], {"hashes":{"check.py":digest(b"old")}})
        if case == "unavailable":
            root.rename(tmp_path / "unmounted")
        if case == "owner":
            store.add("message", chat_id=chat["id"], role="user")
        if case == "approved_sibling":
            store.update("approval", proposal(store, run)["id"], status="approved")
        if case == "in_flight":
            store.update("approval", card["id"], applying=True)
        if case == "owner_during_check":
            read = proactive_freshness.local_evidence
            def owner_reply(*args):
                store.add("message", chat_id=chat["id"], role="user")
                return read(*args)
            monkeypatch.setattr(proactive_freshness, "local_evidence", owner_reply)
        store.set_setting("proactive-notices",[{"kind":"finding","id":"finding-"+sensor["id"],"run":run["id"],"target":chat["id"]}])
        store.set_setting("morning_digest", {"projects":[{"items":[{"id":run["id"]},{"id":"other"}]}],"count":2})
        asyncio.run(proactive_freshness.refresh(store, now()))
        expired = case in {"changed_input","changed_file","no_proposals"}
        result = store.get("run",run["id"])
        assert bool(result.get("proactive_outdated")) == expired
        assert result["status"] == "completed" and result["experiment_result"] == run["experiment_result"]
        assert (store.get("chat",chat["id"])["latest_result_id"] is None) == expired
        if case != "no_proposals":
            assert store.get("approval",card["id"])["status"] == ("stale" if expired else "pending")
        assert bool(desktop_notices.proactive_targets(store)) != expired
        assert store.setting("morning_digest",{})["count"] == (1 if expired else 2)
        if expired:
            with pytest.raises(Problem):
                experiment_results.feedback(store,run["id"],"skip")


def test_watch_revision_covers_sensor_queued_assessment_and_followup(tmp_path):
    with closing(Store(tmp_path/"data")) as s:
        _, _, watch, sensor, run = setup(s,tmp_path/"repo","local")
        first = proposal(s,sensor,revision="first",watch_id=watch["id"])
        second = proposal(s,run,kind="workspace_change",tool="propose_watch")
        watch = s.update("watch",watch["id"],last_hash="first",last_run_id=sensor["id"])
        assert not proactive_freshness.queued_reason(s,run,watch)
        watch = s.update("watch",watch["id"],last_hash="second",last_run_id="next")
        assert proactive_freshness.queued_reason(s,run,watch)
        assert not proactive_freshness.queued_reason(s,{**run,"manual_trigger":True},watch)
        asyncio.run(proactive_freshness.refresh(s,now()))
        assert all(s.get("approval",a["id"])["status"]=="stale" for a in (first,second))


def test_existing_watch_retires_only_the_proposal(tmp_path):
    with closing(Store(tmp_path/"data")) as s:
        p, _, _, _, run = setup(s,tmp_path/"repo")
        card = proposal(s,run,followup_watch={"source":{}},value={"repository":"org/repo"})
        s.add("watch",project_id=p["id"],kind="github_release",repository="org/repo")
        asyncio.run(proactive_freshness.refresh(s,now()))
        assert s.get("approval",card["id"])["status"] == "stale"
        assert not s.get("run",run["id"]).get("proactive_outdated")


def test_verified_closed_issue_retires_automatic_changes_only(tmp_path):
    with closing(Store(tmp_path/"data")) as s:
        _, chat, _, sensor, run = setup(s,tmp_path/"repo","github_notifications",github_work="issue_fix")
        sensor = s.update("run",sensor["id"],provider="github-inbox",remote_kind="issue")
        card = proposal(s,run,kind="file_edit",github_work="issue_fix")
        other = proposal(s,{**run,"id":"other"},kind="file_edit")
        with s.transaction():
            resolve(s,sensor,"Issue closed on GitHub.",now())
        assert s.get("approval",card["id"])["status"]=="stale"
        assert s.get("run",run["id"])["proactive_outdated"]=="Issue closed on GitHub."
        assert s.get("approval",other["id"])["status"]=="pending"
        assert not s.get("chat",chat["id"])["archived"]


def test_independent_file_proposals_can_expire_separately(tmp_path):
    with closing(Store(tmp_path/"data")) as s:
        root = tmp_path/"repo"
        _, chat, _, _, run = setup(s,root,"local")
        (root/"old.py").write_text("changed")
        (root/"valid.py").write_text("base")
        stale, valid = [proposal(s,run,kind="file_edit",path=name,base_sha256=digest(b"base"))
                        for name in ("old.py","valid.py")]
        asyncio.run(proactive_freshness.refresh(s,now()))
        assert s.get("approval",stale["id"])["status"]=="stale"
        assert s.get("approval",valid["id"])["status"]=="pending"
        assert s.get("chat",chat["id"])["latest_result_id"]==run["id"]
