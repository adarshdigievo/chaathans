import asyncio
from datetime import UTC, datetime, timedelta

from chaathans import auto_archive, github_inbox
from test_core_api import client, post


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
        for kind, status in (("run","running"), ("goal","active"), ("visual_reminder","scheduled"), ("approval","pending")):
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
        assert http.get("/api/auto-archive").json() == []
        for days in (0, -1, 1.5, 3651, True):
            assert http.patch("/api/preferences", json={"auto_archive":{"inactive_days":days}}).status_code == 422
        prefs = http.patch("/api/preferences", json={"auto_archive":{"inactive":True, "inactive_days":30}}).json()
        assert prefs["auto_archive"]["merged_days"] == 14 and not prefs["auto_archive"]["merged"]
        assert [m["id"] for m in http.get("/api/auto-archive").json()] == [imported]
        assert http.patch("/api/preferences", json={"auto_archive":{"inactive_days":14}}).is_success
        stamp = datetime.now(UTC).isoformat()
        asyncio.run(auto_archive.daily(store,stamp))
        assert not store.get("chat", ordinary)["archived"]
        store.set_setting("archive-checked", earlier(2))
        asyncio.run(auto_archive.daily(store,stamp))
        assert store.get("chat", ordinary)["archived"]
        assert store.get("chat", imported)["archived"]
        assert [c for c in keep if store.get("chat", c)["archived"]] == []
        assert http.patch("/api/chats/"+imported, json={"archived":False}).is_success
        assert http.get("/api/auto-archive").json() == []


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
        receipt = store.add("approval", chat_id=identifier, status="approved")
        confirmed = url+"?archive_first=true&confirm="+identifier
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
            resolve(store, sensor, "Pull request merged on GitHub.", earlier(18), merged=True)
            return chat["id"]

        one = delivery("Single", False)
        mixed = delivery("Two reviews", True)
        assert not store.get("chat", one)["archived"]
        assert http.get("/api/auto-archive").json() == []
        assert http.patch("/api/preferences", json={"auto_archive":{"merged_days": 14}}).is_success
        assert post(http, "/auto-archive", [one, mixed]) == {"archived": 1}
        assert store.get("chat", one)["archived"]
        assert not store.get("chat", mixed)["archived"]
