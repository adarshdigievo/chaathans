import asyncio
from contextlib import closing
import json
import subprocess

import pytest

from chaathans import github_inbox, github_task_status, suggestion_freshness, suggestion_planner, suggestions
from chaathans.github_source import SourceError
from chaathans.store import Store, now
from test_core_api import client, post, project
from test_suggestions import idea


@pytest.mark.parametrize("remote,reason", [
    ("merged", "Pull request merged"), ("closed", "Pull request closed"),
    ("new_head", "newer commit"), ("reviewed", "You reviewed"),
    ("open", None), ("no_access", None), ("wrong_account", None), ("wrong_target", None),
    ("older_review", None), ("comment_only", None), ("other_reviewer", None),
    ("recent_page", "You reviewed"), ("malformed_date", None), ("rerequested", None),
])
def test_unattended_pr_refresh_uses_live_identity_and_preserves_history(tmp_path, monkeypatch, remote, reason):
    with client(tmp_path / "data") as h:
        s = h.app.state.host.store
        p = project(h, tmp_path)["id"]
        c = s.add("chat", origin="watch", archived=False, project_id=p)
        w = s.add("watch", kind="github_notifications", enabled=True, account="owner", project_id=p,
                  repository="org/lib", next_check_at="2999", interval_seconds=60, name="Reviews")
        sensor = s.add("run", chat_id=c["id"], watch_id=w["id"], project_id=p, provider="github-inbox",
                       remote_kind="pr", github_work="pr_review", repository="org/lib", subject_number=12, revision="a"*40)
        writer = s.add("run", chat_id=c["id"], project_id=p, status="completed", source_run_id=sensor["id"])
        card = s.add("approval", chat_id=c["id"], project_id=p, run_id=writer["id"], kind="workspace_change",
                     tool="draft_github_reply", status="pending")
        trail = []
        def read(endpoint):
            trail.append(endpoint)
            if endpoint == "/user":
                return {"login": "other" if remote == "wrong_account" else "owner"}, {}
            if remote == "no_access":
                raise SourceError("Offline")
            if "/reviews?" in endpoint:
                if remote == "recent_page" and "&page=" not in endpoint:
                    return [], {"link": '<https://api.github.com/example?page=2>; rel="next", <https://api.github.com/example?page=6>; rel="last"'}
                return [{"user":{"login":"peer" if remote == "other_reviewer" else "OWNER"},
                         "state":"COMMENTED" if remote in {"comment_only","open"} else "APPROVED",
                         "commit_id":"a"*40,"submitted_at": {"older_review":"2000-01-01T00:00:00Z","malformed_date":"invalid"}.get(remote,now())}], {}
            assert endpoint == "/repos/org/lib/pulls/12"
            return {"number":12,"html_url":"https://github.com/org/lib/pull/" + ("13" if remote=="wrong_target" else "12"),
                    "state":"closed" if remote in {"merged","closed"} else "open",
                    "requested_reviewers":[{"login":"owner"}] if remote=="rerequested" else [],
                    "merged_at":now() if remote=="merged" else None, "head":{"sha":("b" if remote=="new_head" else "a")*40}}, {}
        monkeypatch.setattr(github_inbox, "gh_json", read)
        asyncio.run(github_task_status.refresh(s, now()))
        assert s.get("chat", c["id"])["archived"] == bool(reason)
        assert s.get("approval", card["id"])["status"] == ("stale" if reason else "pending")
        if reason:
            assert reason in s.get("chat", c["id"])["archive_reason"]
            assert s.get("run", writer["id"])["status"] == "completed"
            assert post(h,"/approvals/"+card["id"]+"/approve",{})["status"] == "stale"
            assert h.patch("/api/chats/"+c["id"],json={"archived":False}).is_success
            asyncio.run(github_task_status.refresh(s, now()))
            assert not s.get("chat",c["id"])["archived"]
        if remote=="wrong_account":
            assert trail == ["/user"]


@pytest.mark.parametrize("user_action", ["message", "approved", "rejected", "deferred", "draft", "side_chat"])
def test_refresh_during_owner_reply_expires_only_the_github_action(tmp_path, monkeypatch, user_action):
    with closing(Store(tmp_path)) as s:
        c = s.add("chat", project_id="proj", origin="watch", archived=False)
        w = s.add("watch", project_id="proj", repository="org/lib", account="me", enabled=True)
        sensor = s.add("run", provider="github-inbox", chat_id=c["id"], project_id="proj", remote_kind="issue",
                       watch_id=w["id"], repository="org/lib", subject_number=3, status="completed")
        a = s.add("approval", chat_id=c["id"], run_id=sensor["id"], status="pending", tool="draft_github_reply")
        def read(url):
            if url=="/user":
                return {"login":"me"}, {}
            return {"number":3,"html_url":"https://github.com/org/lib/issues/3","state":"closed"}, {}
        if user_action == "message":
            s.add("message", chat_id=c["id"], role="user", content="Keep these notes for our migration.")
        elif user_action == "draft":
            drafts = tmp_path / "desktop" / "composer-drafts"
            drafts.mkdir(parents=True)
            (drafts / f"{c['id']}.draft").write_text("My response")
        elif user_action == "side_chat":
            s.add("chat", parent_chat_id=c["id"], origin="user")
        else:
            s.add("approval", chat_id=c["id"], status=user_action, decided_at=now())
        monkeypatch.setattr(github_inbox,"gh_json",read)
        asyncio.run(github_task_status.refresh(s,now()))
        assert s.get("approval",a["id"])["status"]=="stale"
        assert not s.get("chat",c["id"])["archived"]


def test_reopen_recovers_chained_reassessments_without_inheriting_old_resolution(tmp_path, monkeypatch):
    with closing(Store(tmp_path)) as s:
        chat = s.add("chat", origin="watch", project_id="p", archived=False)
        watch = s.add("watch", project_id="p", enabled=True, account="me", repository="org/lib")
        scope = dict(chat_id=chat["id"], project_id="p", watch_id=watch["id"], origin="watch",
                     repository="org/lib", remote_kind="pr", subject_number=7, github_work="feedback_fix")
        original = s.add("run", **scope, provider="github-inbox", revision="a"*40, github_resolved="Replaced")
        first = s.add("run", **scope, reassessment_of=original["id"], revision="b"*40)
        latest = s.add("run", **scope, reassessment_of=first["id"], revision="c"*40)
        unrelated = s.add("run", **{**scope, "subject_number": 8}, reassessment_of=first["id"])
        writer = s.add("run", chat_id=chat["id"], project_id="p", source_run_id=latest["id"],
                       status="completed", manual_trigger=True)
        def card(**data):
            return s.add("approval", chat_id=chat["id"], run_id=writer["id"], status="pending", **data)["id"]
        reply = card(tool="draft_github_reply")
        edit = card(feedback_target={"revision": latest["revision"]})
        local = card(kind="file_edit")
        busy = card(feedback_target={"revision": latest["revision"]}, applying=True)
        s.set_setting("morning_digest", {"projects":[{"items":[{"id":i} for i in (reply,edit,local)]}], "count":3})

    def read(url):
        if url == "/user":
            return {"login":"me"}, {}
        assert url == "/repos/org/lib/pulls/7"
        return {"number":7, "html_url":"https://github.com/org/lib/pull/7", "state":"closed", "merged_at":now()}, {}
    with closing(Store(tmp_path)) as s:
        assert s.get("run", original["id"]) == original
        assert not s.get("run", unrelated["id"]).get("provider")
        assert s.get("run", first["id"]) == first
        assert s.get("run", latest["id"]) == latest
        monkeypatch.setattr(github_inbox, "gh_json", lambda url: ({"login":"different"}, {}))
        asyncio.run(github_task_status.refresh(s, "2026-01-01T00:00:00+00:00"))
        assert [s.get("approval", i)["status"] for i in (reply,edit)] == ["pending","pending"]
        monkeypatch.setattr(github_inbox, "gh_json", read)
        asyncio.run(github_task_status.refresh(s, "2026-01-01T00:11:00+00:00"))
        assert [s.get("approval", i)["status"] for i in (reply,edit,local,busy)] == ["stale","stale","pending","pending"]
        assert s.setting("morning_digest", {})["projects"][0]["items"] == [{"id":local}]
        assert not s.get("chat", chat["id"])["archived"]


@pytest.mark.parametrize("sensor_sha,draft_sha,state", [
    ("a", "a", "open"), ("a", "A", "open"), ("A", "a", "open"),
    ("b", "a", "closed"), ("b", "a", "merged"),
])
def test_revised_pr_drafts_expire_only_for_the_verified_target(tmp_path, monkeypatch, sensor_sha, draft_sha, state):
    from chaathans import reviewers
    with closing(Store(tmp_path)) as s:
        chat = s.add("chat", origin="watch", project_id="p", archived=False)
        watch = s.add("watch", project_id="p", enabled=True, account="me", repository="org/lib")
        scope = dict(chat_id=chat["id"], project_id="p", watch_id=watch["id"], revision=sensor_sha*40,
                     repository="org/lib", remote_kind="pr", subject_number=7)
        s.add("run", **scope, provider="github-inbox", origin="watch", github_work="pr_review")
        def revision(**changes):
            source = s.add("github_feedback_source", **{**scope, "account":"me", **changes})
            writer = s.add("run", chat_id=chat["id"], project_id="p", origin="user", status="completed",
                           source_run_id=source["id"], github_feedback_approval_id="original", github_work="feedback_fix")
            return s.add("approval", chat_id=chat["id"], run_id=writer["id"], status="preparing", tool="draft_github_reply")
        held = revision(revision=draft_sha*40)
        other = [revision(subject_number=8), revision(account="other"), revision(revision="invalid"),
                 revision(watch_id="other"), revision(repository="org/another")]
        same_head = revision(revision="b"*40)
        def read(url):
            if url == "/user":
                return {"login":"me"}, {}
            if "/reviews?" in url:
                return [], {}
            return {"number":7, "html_url":"https://github.com/org/lib/pull/7",
                    "state":"open" if state == "open" else "closed", "merged_at":now() if state == "merged" else None,
                    "head":{"sha":"b"*40}}, {}
        monkeypatch.setattr(github_inbox, "gh_json", read)
        asyncio.run(github_task_status.refresh(s, now()))
        assert s.get("approval", same_head["id"])["status"] == ("preparing" if state == "open" else "stale")
        assert s.get("approval", held["id"])["status"] == "stale"
        reviewers.finish_github_proposals(s, s.get("run", held["run_id"]))
        assert s.get("approval", held["id"])["status"] == "stale"
        assert all(s.get("approval", item["id"]) == item for item in other)


@pytest.mark.parametrize("observed", ["B", "c", "closed"])
def test_feedback_dispatch_reconciles_a_poll_during_material_fetch(tmp_path, monkeypatch, observed):
    from chaathans import github_roles, pr_checks, proactive_freshness

    with closing(Store(tmp_path)) as s:
        chat = s.add("chat", origin="watch", project_id="p", archived=False)
        watch = s.add("watch", project_id="p", enabled=True, account="me", repository="org/lib")
        scope = dict(chat_id=chat["id"], watch_id=watch["id"], origin="watch", github_work="feedback_fix")
        source = s.add("run", **scope, project_id="p", provider="github-inbox", status="completed",
                       repository="org/lib", remote_kind="pr", subject_number=7, revision="a"*40, evidence=[])
        writer = s.add("run", **scope, project_id="p", source_run_id=source["id"], status="running")
        row = {"number":7, "html_url":"https://github.com/org/lib/pull/7", "state":"open", "head":{"sha":"b"*40}}

        def read(url):
            if url == "/user":
                return {"login":"me"}, {}
            assert url == "/repos/org/lib/pulls/7"
            return dict(row), {}

        async def prepare():
            loop = asyncio.get_running_loop()

            def fetch(*args, **kwargs):
                if observed == "closed":
                    row["state"] = "closed"
                else:
                    row["head"] = {"sha":observed*40}
                poll = github_task_status.refresh(s, now())
                asyncio.run_coroutine_threadsafe(poll, loop).result(timeout=10)
                return [], {}, "b"*40

            async def skip_checkout(*args):
                pass

            monkeypatch.setattr(github_inbox, "gh_json", read)
            monkeypatch.setattr(github_roles, "pull_material", fetch)
            monkeypatch.setattr(pr_checks, "prepare_review_source", skip_checkout)
            await pr_checks.prepare(s, writer)

        if observed == "B":
            asyncio.run(prepare())
            saved = s.get("run", source["id"])
            assert saved["revision"] == "b"*40
            assert not proactive_freshness.revision_reason(saved, watch)
        else:
            with pytest.raises(SourceError):
                asyncio.run(prepare())
            saved = s.get("run", source["id"])
            assert saved["revision"] == "a"*40
            assert proactive_freshness.revision_reason(saved, watch)


def test_refresh_does_not_retire_a_reassessment_that_changed_head_during_poll(tmp_path, monkeypatch):
    with closing(Store(tmp_path)) as s:
        chat = s.add("chat", origin="watch", project_id="p", archived=False)
        watch = s.add("watch", project_id="p", enabled=True, account="me", repository="org/lib")
        source = s.add("run", chat_id=chat["id"], project_id="p", watch_id=watch["id"], provider="github-inbox",
                       repository="org/lib", remote_kind="pr", subject_number=7, revision="a"*40, github_work="feedback_fix")
        def read(url):
            if url == "/user":
                return {"login":"me"}, {}
            s.update("run", source["id"], revision="b"*40)
            s.add("approval", chat_id=chat["id"], run_id=source["id"], status="pending", tool="draft_github_reply")
            return {"number":7, "html_url":"https://github.com/org/lib/pull/7", "state":"open",
                    "head":{"sha":"b"*40}}, {}
        monkeypatch.setattr(github_inbox, "gh_json", read)
        asyncio.run(github_task_status.refresh(s, now()))
        assert s.items("approval")[0]["status"] == "pending"
        assert not s.get("run", source["id"]).get("github_outdated_reason")


def test_suggestions_disappear_on_new_evidence_and_recheck_on_click(tmp_path):
    with client(tmp_path) as h:
        s = h.app.state.host.store
        c = post(h,"/chats",{"title":"Retry transport"})
        suggestion = idea(s,chat_id=c["id"])
        s.add("message",chat_id=c["id"],role="assistant",content="The retry tests now pass.")
        asyncio.run(suggestion_freshness.refresh_projects(s))
        saved = s.get("suggestion", suggestion["id"])
        assert saved["status"] == "pending" and saved["recheck_reason"]
        assert h.post("/api/suggestions/"+suggestion["id"]+"/start").is_success
        assert s.get("suggestion", suggestion["id"])["status"] == "started"


def test_draft_checks_actual_checkout_and_can_recover_when_repo_returns(tmp_path):
    with client(tmp_path / "data") as h:
        s = h.app.state.host.store
        p = project(h, tmp_path)
        c = post(h, "/chats", {"project_id":p["id"]})
        root = tmp_path / "project"
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "notes.txt").write_text("Pending design")
        stamp = suggestion_freshness.checkout(root)["fingerprint"]
        i = idea(s, project_id=p["id"], chat_id=c["id"], checkout_fingerprint=stamp)
        path = "/api/suggestions/" + i["id"] + "/start"
        root.rename(tmp_path / "unmounted")
        assert h.post(path).status_code == 409
        assert s.get("suggestion", i["id"])["status"] == "pending"
        (tmp_path / "unmounted").rename(root)
        (root / "notes.txt").write_text("Completed design and tests")
        assert h.post(path).is_success
        assert s.get("suggestion", i["id"])["status"] == "started"


def test_scoped_dismissal_feedback_reaches_planner_and_survives_restart(tmp_path):
    with client(tmp_path) as h:
        s = h.app.state.host.store
        c = post(h,"/chats",{})
        i = idea(s,chat_id=c["id"])
        scope_activity = [{"id":c["id"],"kind":"chat"}]
        reason = "We measure queue latency in CI already."
        path = "/api/suggestions/"+i["id"]+"/dismiss"
        assert h.post(path).is_success
        assert h.post(path,json={"feedback":reason}).is_success
        foreign = post(h,"/chats",{})
    with client(tmp_path) as h:
        s=h.app.state.host.store
        feedback=[]
        titles=suggestion_planner.prior_titles(s,None,scope_activity,feedback=feedback)
        prompt=suggestion_planner.plan_input(scope_activity,titles,[],feedback=feedback)
        assert reason in prompt
        notes=[]
        suggestion_planner.prior_titles(s,None,[{"kind":"chat","id":foreign["id"]}],feedback=notes)
        assert not notes
        assert not suggestions.pending(s)


def test_only_cited_github_targets_are_verified_and_closure_blocks_start(tmp_path,monkeypatch):
    url="https://github.com/org/lib/pull/123"
    record={"kind":"task","title":"Review the open patch","reason":"The release is waiting.",
            "prompt":"Review the tests.","sources":["r"],"requires_open_url":url}
    assert not list(suggestion_planner.parse(json.dumps([record]),[{"kind":"run","id":"r","request":url+"4"}]))
    parsed,=suggestion_planner.parse(json.dumps([record]),[{"kind":"run","id":"r","request":f"Review [PR]({url})."}])
    assert parsed["requires_open_url"]==url
    with client(tmp_path) as h:
        s=h.app.state.host.store
        i=idea(s,requires_open_url=url)
        path="/api/suggestions/"+i["id"]+"/start"
        s.update("suggestion",i["id"],github_checked_at="2000-01-01T00:00:00+00:00",touch=False)
        assert not suggestions.pending(s)
        async def opened(_): return "open"
        monkeypatch.setattr(suggestion_freshness,"github_status",opened)
        asyncio.run(suggestion_freshness.refresh_projects(s))
        assert [item["id"] for item in suggestions.pending(s)] == [i["id"]]
        async def unknown(_): return "unknown"
        monkeypatch.setattr(suggestion_freshness,"github_status",unknown)
        assert h.post(path).status_code==409
        assert s.get("suggestion",i["id"])["status"]=="pending"
        async def merged(_): return "merged"
        monkeypatch.setattr(suggestion_freshness,"github_status",merged)
        assert h.post(path).status_code==409
        assert s.get("suggestion",i["id"])["status"]=="outdated"
        assert not s.items("chat")


def test_periodic_review_backfills_old_cards_and_checks_without_an_open_tab(tmp_path, monkeypatch):
    from contextlib import closing
    from chaathans.store import Store

    url = "https://github.com/org/sdk/pull/42"
    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", project_id=None, title="SDK review", archived=False)
        store.add("message", chat_id=chat["id"], role="user", content=f"Please review {url}.")
        def legacy(title):
            return store.add("suggestion", status="pending", title=title, reason="From review.", kind="task",
                             prompt=title, project_id=None, chat_id=chat["id"], sources=[
                                 {"kind":"chat", "id":chat["id"], "title":"SDK review"}])
        review = legacy("Finish review of PR #42")
        branch = legacy("On the branch for draft PR #42, update the docs.")
        followup = legacy("Triage follow-up issues for PR #42")
        dismissed = legacy("Review PR #42")
        calls = []
        async def read(target):
            assert target == url
            calls.append(target)
            suggestions.dismiss(store, dismissed["id"])
            return "merged"
        monkeypatch.setattr(suggestion_freshness, "github_status", read)
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert calls == [url]
        for card in (review, branch):
            saved = store.get("suggestion", card["id"])
            assert saved["status"] == "outdated" and "merged" in saved["outdated_reason"]
        assert store.get("suggestion", dismissed["id"])["status"] == "dismissed"
        assert store.get("suggestion", followup["id"])["status"] == "pending"
        store.add("message", chat_id=chat["id"], role="assistant", content="Here are the triage results.")
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert store.get("suggestion", followup["id"])["recheck_reason"]
    with closing(Store(tmp_path)) as store:
        assert [r["id"] for r in store.items("suggestion", status="pending")] == [followup["id"]]


def test_reviewed_revision_requires_an_exact_source_and_verified_head(tmp_path, monkeypatch):
    from contextlib import closing
    from chaathans.store import Store

    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Feedback", project_id=None, archived=False)
        store.add("run", chat_id=chat["id"], project_id=None, provider="github-inbox", remote_kind="pr",
                  repository="org/sdk", subject_number=2, revision="a"*40)
        report = store.add("run", chat_id=chat["id"], project_id=None, title="Inspector",
                           summary="Verified against published head aaaaaaa.")
        card = idea(store, kind="task", chat_id=chat["id"], title="Verify the remaining findings",
                    sources=[{"kind":"run", "id":report["id"]}])
        assert card["source_review"]["revision"] == "a"*40
        for state, head in (("unknown", None), ("open", None), ("open", "a"*40), ("open", "b"*40)):
            async def read(target):
                assert target == "https://github.com/org/sdk/pull/2"
                return state, head
            monkeypatch.setattr(suggestion_freshness, "github_observation", read)
            store.update("suggestion", card["id"], github_checked_at=None, touch=False)
            asyncio.run(suggestion_freshness.refresh_projects(store))
            saved = store.get("suggestion", card["id"])
            assert saved["status"] == "pending"
            assert bool(saved.get("recheck_reason")) == (head == "b"*40)
            if not head:
                assert saved["github_state"] == "unknown"


def test_imported_review_tracks_the_quoted_line_in_its_registered_worktree(tmp_path):
    from contextlib import closing
    from chaathans.store import Store

    project_dir = tmp_path / "checkout"
    subprocess.run(["git", "init", "-q", str(project_dir)], check=True)
    file = project_dir / "parser.py"
    quote = "return parse(original_input)"
    file.write_text(quote + "\n")
    git = ["git", "-C", str(project_dir), "-c", "user.name=Test", "-c", "user.email=test@example.org"]
    subprocess.run([*git, "add", "parser.py"], check=True)
    subprocess.run([*git, "commit", "-qm", "Initial parser"], check=True)
    worktree = tmp_path / "review"
    subprocess.run([*git, "worktree", "add", "--detach", str(worktree)], check=True, capture_output=True)
    with closing(Store(tmp_path / "workspace")) as store:
        project = store.add("project", path=str(project_dir), name="Test")
        chat = store.add("chat", title="Code review", project_id=project["id"], archived=False,
                         native_import={"cwd":str(worktree)})
        store.add("message", role="assistant", chat_id=chat["id"], content=json.dumps(
            {"findings":[{"file":"parser.py", "line":1, "quote":quote}]}))
        card = idea(store, project_id=project["id"], chat_id=chat["id"], kind="task", prompt="Fix parser.py:1.")
        assert card["source_review"]["finding"]["file"] == "parser.py"
        file.write_text("Unrelated change in main checkout")
        (worktree/"parser.py").write_text("\n" + quote)
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert store.get("suggestion", card["id"])["status"] == "pending"
        (worktree/"parser.py").write_text("return parse(normalized_input)")
        store.update("suggestion", card["id"], finding_checked_at=None, touch=False)
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert "parser.py" in store.get("suggestion", card["id"])["recheck_reason"]


def test_open_pr_inference_requires_unambiguous_cited_evidence(tmp_path):
    from contextlib import closing
    from chaathans.store import Store

    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", project_id=None, title="Release comparison")
        store.add("message", role="user", chat_id=chat["id"],
                  content="Compare https://github.com/org/sdk/pull/3 and https://github.com/team/api/pull/3.")
        def offer(title):
            return idea(store, chat_id=chat["id"], kind="task", title=title, prompt=title, dedupe_key=title)
        assert not offer("Review PR #3").get("requires_open_url")
        assert not offer("Review PR #30").get("requires_open_url")
        assert not offer("Review PR org/sdk#3 after it merges").get("requires_open_url")
        target = "https://github.com/org/sdk/pull/3"
        assert offer("Review " + target)["requires_open_url"] == target


@pytest.mark.parametrize("remote,expected", [("open","pending"), ("merged","outdated"), ("closed","outdated"), ("unknown","pending")])
def test_review_finding_triage_rechecks_the_cited_pr_even_after_an_empty_legacy_check(tmp_path, monkeypatch, remote, expected):
    from contextlib import closing
    from chaathans.store import Store

    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Async support", project_id=None)
        url = "https://github.com/org/sdk/pull/50"
        store.add("message", chat_id=chat["id"], role="user",
                  content=f"Review {url}. The other SDK has https://github.com/other/sdk/pull/50.")
        for _ in range(35):
            store.add("message", chat_id=chat["id"], role="assistant", content="Continued the review.")
        card = idea(store, kind="task", chat_id=chat["id"], title="Triage review findings F6 and F9 for follow-up issues",
                    prompt="For PR #50 in org/sdk, list review findings and draft follow-up issues.")
        assert card["requires_open_url"] == url
        store.update("suggestion", card["id"], source_review={}, requires_open_url=None, touch=False)
        checked = []
        async def observe(target):
            checked.append(target)
            return remote
        monkeypatch.setattr(suggestion_freshness, "github_status", observe)
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert checked == [url]
        result = store.get("suggestion", card["id"])
        assert result["status"] == expected
        assert [s["id"] for s in suggestions.pending(store)] == ([card["id"]] if remote == "open" else [])
        asyncio.run(suggestion_freshness.refresh_projects(store))
        assert checked == [url]


def test_implicit_reviewer_reply_requires_one_cited_pr_and_respects_post_merge_work(tmp_path):
    from contextlib import closing
    from chaathans.store import Store

    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Review fixes", project_id=None)
        url = "https://github.com/org/sdk/pull/7"
        store.add("message", chat_id=chat["id"], role="assistant", content=f"Review thread at {url}.")
        def offer(title, prompt):
            return idea(store, kind="task", chat_id=chat["id"], title=title, prompt=prompt, dedupe_key=title)
        assert offer("Finish reviewer reply","Draft a reply to the reviewer on this PR.")["requires_open_url"] == url
        assert not offer("After merge","Once the PR is merged, triage review findings from this PR.").get("requires_open_url")
        assert not offer("After landing","After PR #7 lands, triage review findings.").get("requires_open_url")
        assert not offer("Issue review","Triage review findings for issue org/sdk#7.").get("requires_open_url")
        assert not offer("Find different review","For PR #7 in another/sdk, triage review findings.").get("requires_open_url")
        assert not offer("Review another number","Triage review findings for PR #8.").get("requires_open_url")
        store.add("message", chat_id=chat["id"], role="user", content="Also see https://github.com/org/sdk/pull/8.")
        assert not offer("Reply to the reviewer","Draft a reply to the reviewer on this PR.").get("requires_open_url")


def test_start_rechecks_an_unmigrated_review_card_before_opening_a_draft(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        chat = store.add("chat", project_id=None, title="PR feedback", archived=False,
                         native_import={"pull_request":{"repository":"org/sdk","number":7}})
        card = idea(store, kind="task", chat_id=chat["id"], title="Triage review findings",
                    prompt="Draft a reply to the reviewer on the PR.")
        store.update("suggestion", card["id"], source_review={}, requires_open_url=None, touch=False)
        async def merged(url):
            assert url == "https://github.com/org/sdk/pull/7"
            return "merged"
        monkeypatch.setattr(suggestion_freshness, "github_status", merged)
        assert http.post("/api/suggestions/"+card["id"]+"/start").status_code == 409
        assert store.get("suggestion",card["id"])["status"] == "outdated"
        assert [c["id"] for c in store.items("chat")] == [chat["id"]]
