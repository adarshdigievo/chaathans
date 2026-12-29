import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from chaathans import auto_archive, github_inbox
from test_core_api import client, post
from test_native_pull_requests import copilot_index


def earlier(days):
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def test_daily_rules_keep_pins_work_drafts_and_recently_restored_chats(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        def old(**fields):
            return store.add("chat", title="History", archived=False, created_at=earlier(25), **fields)["id"]

        ordinary = old()
        imported = old(native_import={"last_activity_at": earlier(60)})
        keep = [old(top_pinned=True), old(sidebar_pinned=True), old(initial_draft="Work"),
                old(native_import={}), old(restored_at=earlier(2))]
        for kind, status in (("run","running"), ("goal","active"), ("visual_reminder","scheduled"), ("approval","pending"),
                             ("approval", "preparing")):
            keep.append(old())
            store.add(kind, chat_id=keep[-1], status=status)
        keep.append(old())
        store.add("watch", chat_id=keep[-1], enabled=True, project_id=None)
        keep.append(old())
        store.add("chat", parent_chat_id=keep[-1], title="Work in progress", archived=False)
        keep.append(old())
        drafts = store.directory / "desktop" / "composer-drafts"
        drafts.mkdir(parents=True)
        (drafts / (keep[-1] + ".draft")).write_text("unsent")
        keep.append(old())
        (drafts / (keep[-1] + ".draft-context")).write_text('["related"]')
        cleared = old()
        (drafts / (cleared + ".draft-context")).write_text("[]")
        assert http.get("/api/auto-archive").json() == []
        for days in (0, -1, 1.5, 3651, True):
            assert http.patch("/api/preferences", json={"auto_archive":{"inactive_days":days}}).status_code == 422
        prefs = http.patch("/api/preferences", json={"auto_archive":{"inactive":True, "inactive_days":30}}).json()
        assert prefs["auto_archive"]["merged_days"] == 14 and not prefs["auto_archive"]["merged"]
        assert [m["id"] for m in http.get("/api/auto-archive").json()] == [imported]
        assert http.patch("/api/preferences", json={"auto_archive":{"inactive_days":14}}).is_success
        matches = {m["id"] for m in http.get("/api/auto-archive").json()}
        assert cleared in matches and keep[-1] not in matches
        stamp = datetime.now(UTC).isoformat()
        asyncio.run(auto_archive.daily(store,stamp))
        assert not store.get("chat", ordinary)["archived"]
        store.set_setting("archive-checked-inactive", earlier(2))
        asyncio.run(auto_archive.daily(store,stamp))
        assert store.get("chat", ordinary)["archived"]
        assert store.get("chat", cleared)["archived"]
        assert store.get("chat", ordinary)["archive_reason"].startswith("Auto-archived \u00b7 ")
        assert store.get("chat", imported)["archived"]
        assert [c for c in keep if store.get("chat", c)["archived"]] == []
        assert http.patch("/api/chats/"+imported, json={"archived":False}).is_success
        assert http.get("/api/auto-archive").json() == []


def test_confirmed_archive_skips_drafts_published_during_final_scan(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        fields = ("draft", "attachments", "draft-context", "draft.tmp", "attachments.tmp", "draft-context.tmp")
        chats = [store.add("chat", title=field, archived=False, created_at=earlier(45)) for field in fields]
        cleared = store.add("chat", title="Cleared", archived=False, created_at=earlier(45))
        drafts = store.directory / "desktop" / "composer-drafts"
        drafts.mkdir(parents=True)
        (drafts / (cleared["id"] + ".draft-context")).write_text("[]")
        ids = [m["id"] for m in http.get("/api/auto-archive").json()]
        assert ids == [c["id"] for c in chats] + [cleared["id"]]
        eligible = auto_archive.eligible
        checks = 0

        def publish(store, settings, instant, chat, active, current):
            nonlocal checks
            result = eligible(store, settings, instant, chat, active, current)
            if chat["id"] == cleared["id"]:
                checks += 1
                if checks == 2:
                    # Earlier rows passed their final checks. Model both stages of
                    # composer-drafts.cjs writing a temporary file and renaming it.
                    for row, field in zip(chats, fields):
                        path = drafts / (row["id"] + "." + field.removesuffix(".tmp"))
                        temp = path.with_name(path.name + ".tmp")
                        temp.write_bytes(b'["unsent"]')
                        if not field.endswith(".tmp"):
                            temp.replace(path)
            return result

        monkeypatch.setattr(auto_archive, "eligible", publish)
        assert post(http, "/auto-archive", ids) == {"archived": 1}
        assert store.get("chat", cleared["id"])["archived"]
        assert all(store.get("chat", c["id"]) == c for c in chats)
        assert http.get("/api/auto-archive").json() == []


def test_daily_archive_preserves_draft_saved_while_writing_later_chat(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        store.set_setting("archive-checked-inactive", earlier(2))
        first, last = [store.add("chat", title=title, archived=False, created_at=earlier(45))
                       for title in ("First", "Last")]
        drafts = store.directory / "desktop" / "composer-drafts"
        drafts.mkdir(parents=True)
        draft = drafts / (first["id"] + ".draft")
        update = store.update

        def publish(collection, identifier, **changes):
            if identifier == last["id"] and changes.get("archived") and not draft.exists():
                temp = draft.with_suffix(".draft.tmp")
                temp.write_text("Unsent")
                temp.replace(draft)
            return update(collection, identifier, **changes)

        monkeypatch.setattr(store, "update", publish)
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert draft.read_text() == "Unsent"
        assert store.get("chat", first["id"]) == first
        assert store.get("chat", last["id"])["archived"]


def test_draft_saved_at_archive_commit_keeps_chat_without_overwriting_newer_edits(tmp_path, monkeypatch):
    from contextlib import closing, contextmanager
    from chaathans.store import Store

    with closing(Store(tmp_path)) as store:
        first, edited, last = [store.add("chat", title=name, archived=False) for name in ("First", "Edited", "Last")]
        drafts = store.directory / "desktop" / "composer-drafts"
        drafts.mkdir(parents=True)
        transaction = store.transaction

        @contextmanager
        def publish_at_commit():
            monkeypatch.setattr(store, "transaction", transaction)
            with transaction():
                yield
                # Both drafts become visible after all in-transaction reads.
                for chat in (first, edited):
                    temp = drafts / (chat["id"] + ".draft.tmp")
                    temp.write_text("Unsent")
                    temp.replace(temp.with_suffix(""))
            store.update("chat", edited["id"], title="New title", touch=False)

        targets = [{"id": c["id"], "reason": "Old"} for c in (first, edited, last)]
        monkeypatch.setattr(store, "transaction", publish_at_commit)
        assert auto_archive.archive(store, earlier(0), targets) == 2
        assert store.get("chat", first["id"]) == first
        assert store.get("chat", edited["id"])["title"] == "New title"
        assert store.get("chat", edited["id"])["archived"]
        assert store.get("chat", last["id"])["archived"]


def test_only_verified_merges_age_and_new_activity_invalidates_preview(tmp_path,monkeypatch):
    calls = []
    def read(path):
        calls.append(path)
        n = int(path.rsplit("/",1)[1])
        if n == 5:
            raise OSError("offline")
        return {"number":n, "title":"Update", "state":"open" if n == 2 else "closed",
                "html_url":f"https://github.com/acme/api/pull/{n}",
                "merged_at":earlier(16) if n == 1 else earlier(2) if n == 3 else None}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        def linked(n, days=40):
            return store.add("chat", title="Review", archived=False, created_at=earlier(days),
                             github_work_item={"repository":"Acme/API", "number":n, "kind":"pr"})["id"]
        first, second, third = linked(1), linked(1), linked(1)
        keep = [linked(1, 1), linked(2), linked(3), linked(4), linked(5)]
        assert http.patch("/api/preferences", json={"auto_archive":{"inactive":True}}).is_success
        assert http.get("/api/auto-archive").json() == [] and not calls
        assert http.patch("/api/preferences", json={"auto_archive":{"merged":True}}).is_success
        assert [m["id"] for m in http.get("/api/auto-archive").json()] == [first, second, third]
        assert calls.count("/repos/acme/api/pulls/1") == 1
        store.update("chat", second, title="Reopened")
        assert post(http, "/auto-archive", [first,second]) == {"archived":1}
        assert store.get("chat", first)["archived"]
        assert all(not store.get("chat", c)["archived"] for c in [second,third,*keep])


def test_archive_and_delete_requires_confirmation_and_rolls_back_a_block(tmp_path):
    with client(tmp_path) as http:
        chat = post(http, "/chats")
        identifier = chat["id"]
        url = "/api/chats/"+identifier
        assert http.delete(url+"?archive_first=true").status_code == 422
        store = http.app.state.host.store
        receipt = store.add("approval", chat_id=identifier, status="preparing")
        confirmed = url+"?archive_first=true&confirm="+identifier
        assert http.delete(confirmed).status_code == 409
        assert not store.get("chat", identifier)["archived"]
        store.update("approval", receipt["id"], status="approved")
        assert http.delete(confirmed).status_code == 409
        assert not store.get("chat", identifier)["archived"]
        store.remove("approval", receipt["id"])
        assert http.delete(confirmed).is_success
        assert http.get(url).status_code == 404


def test_inbox_merge_waits_for_retention_and_never_hides_mixed_threads(tmp_path, monkeypatch):
    from chaathans.github_task_status import resolve

    def read(endpoint):
        assert endpoint == "/repos/acme/api/pulls/9"
        return {"number": 9, "title": "Fix", "state": "closed",
                "html_url": "https://github.com/acme/api/pull/9", "merged_at": earlier(18)}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        assert http.patch("/api/preferences", json={"auto_archive":{"merged": True, "merged_days": 21}}).is_success
        watch = store.add("watch", enabled=False, project_id=None)
        def delivery(title, multiple):
            chat = store.add("chat", title=title, origin="watch", archived=False, project_id=None, created_at=earlier(60))
            for number in ([8, 9] if multiple else [9]):
                sensor = store.add("run", chat_id=chat["id"], project_id=None, watch_id=watch["id"],
                                   provider="github-inbox", origin="watch", status="completed",
                                   repository="acme/api", remote_kind="pr", subject_number=number)
            resolve(store, sensor, "Pull request merged on GitHub.", earlier(18), closed_pr=True)
            return chat["id"]

        for reason, args in [
            ("Pull request closed on GitHub.", {"closed_pr": True}),
            ("Replaced", {"replacement": "b" * 40}),
            ("Already reviewed", {}),
        ]:
            chat = store.add("chat", title=reason, origin="watch", archived=False, project_id=None, created_at=earlier(2))
            sensor = store.add("run", chat_id=chat["id"], project_id=None, watch_id=watch["id"],
                               provider="github-inbox", origin="watch", status="completed", revision="a" * 40,
                               repository="acme/api", remote_kind="pr", subject_number=7)
            resolve(store, sensor, reason, earlier(1), **args)
            assert not store.get("chat", chat["id"])["archived"]

        one = delivery("Single", False)
        mixed = delivery("Two reviews", True)
        assert not store.get("chat", one)["archived"]
        assert http.get("/api/auto-archive").json() == []
        assert http.patch("/api/preferences", json={"auto_archive":{"merged_days": 14}}).is_success
        assert post(http, "/auto-archive", [one, mixed]) == {"archived": 1}
        assert store.get("chat", one)["archived"]
        assert not store.get("chat", mixed)["archived"]


def test_enabled_schedule_bindings_and_last_delivery_are_protected(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        for field in ("schedule_chat_id", "watch_chat_id", "last_run_id"):
            chat = store.add("chat", title=field, project_id=None, origin="watch", archived=False, created_at=earlier(45))
            watch = store.add("watch", kind="schedule", enabled=True, project_id=None)
            run = store.add("run", chat_id=chat["id"], watch_id=watch["id"], status="completed", project_id=None)
            store.update("watch", watch["id"], **{field: run["id"] if field == "last_run_id" else chat["id"]})
        assert http.get("/api/auto-archive").json() == []


def test_inbox_url_and_live_copilot_link_override_old_history(tmp_path, monkeypatch):
    from chaathans import native_pull_requests
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    (tmp_path / "data.db").touch()
    current = ("acme/api", 2)

    def read(path):
        n = int(path.rsplit("/", 1)[1])
        return {"number": n, "title": "Fix", "state": "closed" if n == 1 else "open",
                "html_url": f"https://github.com/acme/api/pull/{n}", "merged_at": earlier(45) if n == 1 else None}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    monkeypatch.setattr(native_pull_requests, "imported_pull_request", lambda source, **kwargs: current)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True, "merged": True}}).raise_for_status()
        for saved in ({}, {"pull_request": {"repository": "acme/api", "number": 1}}):
            store.add("chat", title="Copilot", archived=False, created_at=earlier(50),
                      native_import={"provider": "copilot", "last_activity_at": earlier(50), **saved})
        for repo in ("acme/api", "wrong/project"):
            chat = store.add("chat", origin="watch", title=repo, archived=False, created_at=earlier(50))
            store.add("run", chat_id=chat["id"], origin="watch", provider="github-inbox", status="completed",
                      repository="acme/api", evidence=[{"content": f"https://github.com/{repo}/pull/1"}])
        assert [c["title"] for c in http.get("/api/auto-archive").json()] == ["acme/api"]
        current = ("acme/api", 1)
        assert len(http.get("/api/auto-archive").json()) == 3
        current = False
        assert [c["title"] for c in http.get("/api/auto-archive").json()] == ["acme/api"]


@pytest.mark.parametrize("case", ["workspace", "repository", "both_context_links", "workspace_url", "context_url"])
def test_retention_never_hides_an_unverified_second_or_partial_copilot_pr(tmp_path, monkeypatch, copilot_index, case):
    session = str(uuid4())
    incomplete = "https://github.com/acme/api/pull/9"
    created = case in ("workspace", "repository")
    copilot_index.execute("INSERT INTO workspaces VALUES ('w', ?, ?, ?, ?, ?, ?, NULL)", (
        session, "acme/api" if created else None, 8 if created else None,
        incomplete if case == "workspace_url" else None,
        "acme/api" if case == "workspace" else None, 9 if case == "workspace" else None,
    ))
    if case in ("repository", "both_context_links", "context_url"):
        copilot_index.execute("INSERT INTO workspace_repo_contexts VALUES ('w', 'acme/api', ?, ?, NULL, ?)", (
            8 if case == "both_context_links" else None, 9 if case != "context_url" else None,
            incomplete if case == "context_url" else None,
        ))
    calls = []

    def read(path):
        calls.append(path)
        assert path.endswith("/pulls/8")
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True, "merged": True}}).raise_for_status()
        chat = store.add("chat", title="Imported", archived=False, created_at=earlier(50),
                         native_import={"provider": "copilot", "session_id": session, "last_activity_at": earlier(50)})
        assert http.get("/api/auto-archive?details=true").json() == {"matches": [], "incomplete": False}
        assert post(http, "/auto-archive", [chat["id"]]) == {"archived": 0}
        for rule in ("inactive", "merged"):
            store.set_setting("archive-checked-" + rule, earlier(2))
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert not calls and not store.get("chat", chat["id"])["archived"]


def test_relinked_copilot_workspace_during_final_batch_stays_open(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    from chaathans import native_pull_requests

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    dbfile = tmp_path / "data.db"
    with closing(sqlite3.connect(dbfile)) as db:
        db.execute("CREATE TABLE links (pr INTEGER)")
        db.execute("INSERT INTO links VALUES (8)")
        db.commit()
    calls = []

    def link(source, **kwargs):
        calls.append(source["id"])
        with closing(sqlite3.connect(dbfile)) as db:
            if len(calls) == 4:
                # First candidate was sampled before Copilot changed the link.
                db.execute("UPDATE links SET pr=9")
                db.commit()
            return ("acme/api", db.execute("SELECT pr FROM links").fetchone()[0])

    def read(path):
        assert path.endswith("/pulls/8")
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(native_pull_requests, "imported_pull_request", link)
    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"merged": True}}).raise_for_status()
        ids = [store.add("chat", title="Import", archived=False, created_at=earlier(50),
                         native_import={"provider": "copilot", "id": n, "last_activity_at": earlier(50)})["id"]
               for n in (1, 2)]
        assert post(http, "/auto-archive?details=true", ids) == {"archived": 0, "incomplete": True}
        assert len(calls) == 4
        assert not any(store.get("chat", i)["archived"] for i in ids)


@pytest.mark.parametrize("rule", ["merged", "inactive"])
def test_locked_initial_copilot_read_retries_only_possible_rules(tmp_path, monkeypatch, copilot_index, rule):
    session = str(uuid4())
    source = {"provider": "copilot", "session_id": session, "last_activity_at": earlier(50)}
    copilot_index.execute("INSERT INTO workspaces(id, session_id) VALUES ('w', ?)", (session,))
    if rule == "merged":
        source["pull_request"] = {"repository": "acme/api", "number": 8}
        copilot_index.execute("UPDATE workspaces SET created_pr_repo_full_name='acme/api', created_pr_number=8")
    # A matching context is the same PR. A plain repository has no link.
    copilot_index.execute("INSERT INTO workspace_repo_contexts(workspace_id, repo_full_name, source_pr_number) "
                          "VALUES ('w', 'Acme/API', ?)", (8 if rule == "merged" else None,))

    def read(path):
        assert rule == "merged" and path.endswith("/pulls/8")
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        settings = {"merged": True, "inactive": True, "merged_days": 14 if rule == "merged" else 90}
        http.patch("/api/preferences", json={"auto_archive": settings}).raise_for_status()
        chat = store.add("chat", title="Import", archived=False, created_at=earlier(50), native_import=source)
        local = store.add("chat", title="Local", archived=False, created_at=earlier(50))
        previous = earlier(2)
        for name in ("merged", "inactive"):
            store.set_setting("archive-checked-" + name, previous)
        now = datetime.now(UTC)
        copilot_index.execute("BEGIN EXCLUSIVE")
        try:
            preview = http.get("/api/auto-archive?details=true").json()
            assert [c["id"] for c in preview["matches"]] == [local["id"]]
            assert preview["incomplete"]
            assert post(http, "/auto-archive?details=true", [chat["id"]]) == {"archived": 0, "incomplete": True}
            asyncio.run(auto_archive.daily(store, now.isoformat()))
        finally:
            copilot_index.rollback()
        assert store.get("chat", local["id"])["archived"]
        assert store.setting("archive-checked-" + rule, None) == previous
        other = "inactive" if rule == "merged" else "merged"
        assert store.setting("archive-checked-" + other, None) == now.isoformat()
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=1)).isoformat()))
        assert not store.get("chat", chat["id"])["archived"]
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=6)).isoformat()))
        assert store.get("chat", chat["id"])["archived"]


def test_ineligible_or_invalid_imports_are_not_copilot_outages(tmp_path, copilot_index):
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()

        def imported(session, days=50, **fields):
            store.add("chat", title="Import", archived=False, created_at=earlier(50), **fields,
                      native_import={"provider": "copilot", "session_id": session, "last_activity_at": earlier(days)})

        imported("not-a-uuid")
        imported(str(uuid4()), days=1)
        imported(str(uuid4()), top_pinned=True)
        copilot_index.execute("BEGIN EXCLUSIVE")
        try:
            assert http.get("/api/auto-archive?details=true").json() == {"matches": [], "incomplete": False}
        finally:
            copilot_index.rollback()
        session = str(uuid4())
        imported(session)
        copilot_index.execute("INSERT INTO workspaces(id, session_id, created_pr_number) VALUES ('w', ?, -1)", (session,))
        assert http.get("/api/auto-archive?details=true").json() == {"matches": [], "incomplete": False}


@pytest.mark.parametrize("rule", ["merged", "inactive"])
def test_unstable_copilot_links_retry_only_the_affected_daily_rule(tmp_path, monkeypatch, rule):
    import sqlite3
    from contextlib import closing
    from chaathans import native_pull_requests

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    dbfile = tmp_path / "data.db"
    with closing(sqlite3.connect(dbfile)) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    calls = []

    def link(source, **kwargs):
        calls.append(source)
        if len(calls) in (2, 4):
            with closing(sqlite3.connect(dbfile)) as db:
                db.execute("INSERT INTO unrelated VALUES (1)")
                db.commit()
        return ("acme/api", 8) if rule == "merged" else None

    def read(path):
        assert path.endswith("/pulls/8")
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(native_pull_requests, "imported_pull_request", link)
    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True, "merged": True}}).raise_for_status()
        chat = store.add("chat", title="Import", archived=False, created_at=earlier(50),
                         native_import={"provider": "copilot", "last_activity_at": earlier(50)})
        local = store.add("chat", title="Local", archived=False, created_at=earlier(50))
        preview = http.get("/api/auto-archive?details=true").json()
        assert [c["id"] for c in preview["matches"]] == [local["id"]]
        assert preview["incomplete"]
        previous = earlier(2)
        for name in ("merged", "inactive"):
            store.set_setting("archive-checked-" + name, previous)
        now = datetime.now(UTC)
        asyncio.run(auto_archive.daily(store, now.isoformat()))
        assert store.get("chat", local["id"])["archived"]
        assert not store.get("chat", chat["id"])["archived"]
        assert store.setting("archive-checked-" + rule, None) == previous
        other = "inactive" if rule == "merged" else "merged"
        assert store.setting("archive-checked-" + other, None) == now.isoformat()
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=1)).isoformat()))
        assert len(calls) == 4
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=6)).isoformat()))
        assert store.get("chat", chat["id"])["archived"]


def test_imports_in_a_separate_worktree_are_not_ordinary_inactive_chats(tmp_path):
    from test_chat_pull_requests import git, make_repo

    folder = tmp_path / "project"
    make_repo(folder)
    linked = tmp_path / "review"
    git(folder, "worktree", "add", "-q", "-b", "review", str(linked))
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        project = post(http, "/projects", {"path": str(folder)})
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        for provider, cwd in (("codex", linked), ("claude", linked), ("codex", folder)):
            store.add("chat", project_id=project["id"], title=cwd.name, archived=False, created_at=earlier(45),
                      native_import={"provider": provider, "cwd": str(cwd), "last_activity_at": earlier(45)})
        assert [c["title"] for c in http.get("/api/auto-archive").json()] == ["project"]


def test_unreadable_checkout_marker_protects_only_the_affected_import(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / "project"
    nested = root / "checkout" / "src"
    nested.mkdir(parents=True)
    marker = nested.resolve().parent / ".git"
    lstat = Path.lstat
    inspected = []

    def denied(path, *args, **kwargs):
        if path == marker:
            inspected.append(path)
            raise PermissionError("Cannot inspect nested checkout")
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", denied)
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        project = store.add("project", path=str(root))
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        imported = store.add("chat", title="Import", project_id=project["id"], archived=False, created_at=earlier(50),
                             native_import={"provider": "codex", "cwd": str(nested), "last_activity_at": earlier(50)})
        local = store.add("chat", title="Local", archived=False, created_at=earlier(50))
        assert post(http, "/auto-archive", [imported["id"], local["id"]]) == {"archived": 1}
        assert inspected
        assert not store.get("chat", imported["id"])["archived"]
        assert store.get("chat", local["id"])["archived"]


def test_preview_and_daily_honor_inbox_rate_limit_without_blocking_local_chats(tmp_path, monkeypatch):
    calls = []

    def read(path):
        calls.append(path)
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"merged": True, "inactive": True}}).raise_for_status()
        linked = store.add("chat", title="Linked", archived=False, created_at=earlier(50),
                           github_work_item={"kind": "pr", "repository": "acme/api", "number": 8})
        local = store.add("chat", title="Local", archived=False, created_at=earlier(50))
        now = datetime.now(UTC)
        resume = now + timedelta(minutes=10, microseconds=1)
        store.set_setting("github-role-retry-at", resume.isoformat())
        preview = http.get("/api/auto-archive?details=true").json()
        assert preview["incomplete"] and [m["id"] for m in preview["matches"]] == [local["id"]]
        assert post(http, "/auto-archive?details=true", [linked["id"]]) == {"archived": 0, "incomplete": True}
        store.set_setting("archive-checked-merged", earlier(2))
        store.set_setting("archive-checked-inactive", earlier(2))
        asyncio.run(auto_archive.daily(store, now.isoformat()))
        assert not calls and not store.get("chat", linked["id"])["archived"]
        assert store.get("chat", local["id"])["archived"]
        assert datetime.fromisoformat(store.setting("archive-sweep-retry", None)) >= resume
        asyncio.run(auto_archive.daily(store, (resume + timedelta(seconds=1)).isoformat()))
        assert calls == ["/repos/acme/api/pulls/8"] and store.get("chat", linked["id"])["archived"]


def test_archive_rechecks_shared_rate_limit_between_batches(tmp_path, monkeypatch):
    calls = []
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"merged": True}}).raise_for_status()
        for number in range(1, 6):
            store.add("chat", title="Linked", archived=False, created_at=earlier(50),
                      github_work_item={"kind": "pr", "repository": "acme/api", "number": number})

        def read(path):
            calls.append(path)
            number = int(path.rsplit("/", 1)[1])
            if number == 1:
                store.set_setting("github-role-retry-at", earlier(-1))
            return {"number": number, "title": "Done", "state": "closed", "merged_at": earlier(34),
                    "html_url": f"https://github.com/acme/api/pull/{number}"}, {}

        monkeypatch.setattr(github_inbox, "gh_json", read)
        preview = http.get("/api/auto-archive?details=true").json()
        assert preview["incomplete"] and len(preview["matches"]) == len(calls) == 4


def test_failed_preview_retries_after_backoff_without_completing_the_day(tmp_path, monkeypatch):
    from chaathans.role_watches import active_github_retry

    calls = []
    elapsed = 0
    monkeypatch.setattr(auto_archive, "monotonic", lambda: elapsed, raising=False)

    def read(path):
        nonlocal elapsed
        if not calls:
            elapsed += 30
        calls.append(path)
        raise github_inbox.AccountError("Rate limited", retry_after=900, status="rate_limited")

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"merged": True}}).raise_for_status()
        chat = store.add("chat", title="Check later", archived=False, created_at=earlier(50),
                         github_work_item={"kind": "pr", "repository": "acme/api", "number": 4})
        previous = earlier(2)
        store.set_setting("archive-checked-merged", previous)
        now = datetime.now(UTC)
        asyncio.run(auto_archive.daily(store, now.isoformat()))
        assert store.setting("archive-checked-merged", None) == previous
        assert datetime.fromisoformat(store.setting("archive-retry-at", None)) >= now + timedelta(seconds=930)
        assert active_github_retry(store, now.isoformat()) == store.setting("archive-retry-at", None)
        assert http.get("/api/auto-archive?details=true").json() == {"matches": [], "incomplete": True}
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=5)).isoformat()))
        assert len(calls) == 1 and not store.get("chat", chat["id"])["archived"]
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=16)).isoformat()))
        assert len(calls) == 2
        # Repeated failures must not sweep every linked PR at the original interval.
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=32)).isoformat()))
        assert len(calls) == 2
        asyncio.run(auto_archive.daily(store, (now + timedelta(minutes=47)).isoformat()))
        assert len(calls) == 3


def test_missing_pr_does_not_hide_later_reports_or_defer_other_rule(tmp_path, monkeypatch):
    from chaathans.github_source import SourceMissing

    def read(path):
        n = int(path.rsplit("/", 1)[1])
        if n == 1:
            raise SourceMissing("Unavailable")
        return {"number": n, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": f"https://github.com/acme/api/pull/{n}"}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        def update(**delta):
            http.patch("/api/preferences", json={"auto_archive": delta}).raise_for_status()

        update(merged=True, inactive=True)
        watch = store.add("watch", kind="github_notifications", inbox_mode="maintainer", enabled=True, project_id=None)
        for n in range(1, 7):
            chat = store.add("chat", title=str(n), origin="watch", archived=False, project_id=None, created_at=earlier(50))
            store.add("run", chat_id=chat["id"], watch_id=watch["id"], provider="github-inbox",
                      status="completed", origin="watch", remote_kind="pr", subject_number=n, repository="acme/api",
                      github_resolved="Merged")
        store.update("watch", watch["id"], watch_chat_id=chat["id"])
        ordinary = store.add("chat", title="Old chat", created_at=earlier(40), archived=False)
        assert len(http.get("/api/auto-archive").json()) == 6
        previous = earlier(2)
        store.set_setting("archive-checked-merged", previous)
        update(inactive_days=7)
        update(merged_days=14)
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert store.get("chat", chat["id"])["archived"]
        assert not store.get("chat", ordinary["id"])["archived"]
        store.set_setting("archive-checked-inactive", previous)
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert store.get("chat", ordinary["id"])["archived"]


def test_keep_unresolved_deliveries_and_offer_recheck_after_verification_fails(tmp_path, monkeypatch):
    def read(path):
        raise OSError("Offline")

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True, "merged": True}}).raise_for_status()
        watch = store.add("watch", kind="github_notifications", inbox_mode="assigned", enabled=True, project_id=None)
        chat = store.add("chat", origin="watch", title="Assigned issue", archived=False, project_id=None, created_at=earlier(40))
        source = store.add("run", chat_id=chat["id"], watch_id=watch["id"], provider="github-inbox", origin="watch",
                           remote_kind="issue", subject_number=3, repository="acme/api", status="completed")
        assert http.get("/api/auto-archive").json() == []
        store.update("run", source["id"], github_resolved="Closed", touch=False)
        linked = store.add("chat", title="Check PR", archived=False, created_at=earlier(50),
                           github_work_item={"kind": "pr", "repository": "acme/api", "number": 7})
        assert http.get("/api/auto-archive").headers["X-Archive-Incomplete"] == "true"
        result = post(http, "/auto-archive?details=true", [chat["id"], linked["id"]])
        assert result == {"archived": 1, "incomplete": True}
        assert not store.get("chat", linked["id"])["archived"]


def test_project_change_aborts_daily_without_completing_inactivity(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        previous = earlier(2)
        store.set_setting("archive-checked-inactive", previous)
        old = store.add("chat", title="Old", created_at=earlier(40), archived=False)
        original = auto_archive.live_links

        def move(chats, projects):
            store.add("project", path=str(tmp_path / "new"))
            return original(chats, projects)

        with monkeypatch.context() as patch:
            patch.setattr(auto_archive, "live_links", move)
            asyncio.run(auto_archive.daily(store, earlier(0)))
        assert not store.get("chat", old["id"])["archived"]
        assert store.setting("archive-checked-inactive", None) == previous
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert store.get("chat", old["id"])["archived"]


def test_paused_watch_requires_verified_merge_for_a_single_finished_pr(tmp_path, monkeypatch):
    calls = []

    def read(path):
        calls.append(path)
        return {"number": 8, "title": "Done", "state": "closed", "merged_at": earlier(34),
                "html_url": "https://github.com/acme/api/pull/8"}, {}

    monkeypatch.setattr(github_inbox, "gh_json", read)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        watch = store.add("watch", kind="github_notifications", inbox_mode="maintainer", enabled=False, project_id=None)

        def report(**fields):
            chat = store.add("chat", origin="watch", title="PR", archived=False, project_id=None, created_at=earlier(50))
            for number in fields.pop("numbers", [8]):
                store.add("run", chat_id=chat["id"], watch_id=watch["id"], provider="github-inbox",
                          origin="watch", status="completed", project_id=None, remote_kind="pr",
                          subject_number=number, repository="acme/api", **fields)
            return chat["id"]

        single = report()
        report(numbers=[8, 9])
        other = report()
        store.update("chat", other, sidebar_pinned=True, touch=False)
        http.patch("/api/preferences", json={"auto_archive": {"inactive": True}}).raise_for_status()
        assert http.get("/api/auto-archive").json() == [] and not calls
        http.patch("/api/preferences", json={"auto_archive": {"merged": True}}).raise_for_status()
        assert [m["id"] for m in http.get("/api/auto-archive").json()] == [single]
        assert len(calls) == 1
        store.update("watch", watch["id"], enabled=True)
        assert post(http, "/auto-archive", [single])["archived"] == 0
        store.update("watch", watch["id"], enabled=False)
        assert post(http, "/auto-archive", [single])["archived"] == 1
        orphan = report()
        store.remove("watch", watch["id"])
        assert [m["id"] for m in http.get("/api/auto-archive").json()] == [orphan]


def test_reenabled_rule_keeps_its_preview_day_during_a_sweep(tmp_path, monkeypatch):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        def toggle(enabled):
            http.patch("/api/preferences", json={"auto_archive": {"inactive": enabled}}).raise_for_status()

        toggle(True)
        chat = store.add("chat", title="Hold", archived=False, created_at=earlier(50))
        store.set_setting("archive-checked-inactive", earlier(2))
        scan = auto_archive.scan
        stamps = []

        async def reenable(*args, **kwargs):
            result = await scan(*args, **kwargs)
            toggle(False)
            toggle(True)
            stamps.append(store.setting("archive-checked-inactive", None))
            return result

        monkeypatch.setattr(auto_archive, "scan", reenable)
        asyncio.run(auto_archive.daily(store, earlier(0)))
        assert stamps and store.setting("archive-checked-inactive", None) == stamps[0]
        assert not store.get("chat", chat["id"])["archived"]
