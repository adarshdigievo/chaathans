from test_core_api import Runtime, client, post


def test_response_bell_only_lists_delivered_replies_across_visible_chats(tmp_path):
    with client(tmp_path / "state", Runtime()) as http:
        store = http.app.state.host.store
        folder = tmp_path / "catalog"
        folder.mkdir()
        project = post(http, "/projects", {"path": str(folder)})
        first = post(http, "/chats", {"title": "Review schema", "project_id": project["id"]})
        other = post(http, "/chats", {"title": "One-time question"})
        archived = post(http, "/chats", {"title": "Archived"})
        store.update("chat", archived["id"], archived=True)
        partial = store.add("run", chat_id=first["id"], status="running")
        streamed = store.add("message", role="assistant", content="partial", chat_id=first["id"], run_id=partial["id"])
        a = store.add("message", role="assistant", content="A" * 500, chat_id=first["id"])
        b = store.add("message", role="assistant", content="Second answer", chat_id=other["id"])
        store.add("message", role="assistant", content="Imported", chat_id=first["id"], imported=True)
        store.add("message", role="assistant", content="Archived", chat_id=archived["id"])
        store.add("message", role="user", content="Another question", chat_id=other["id"])
        def recent():
            return http.get("/api/responses/recent").json()
        rows = recent()
        assert [row["id"] for row in rows] == [b["id"], a["id"]]
        assert rows[1]["preview"] == "A" * 200
        store.update("message", streamed["id"], content="Now ready")
        store.update("run", partial["id"], status="completed", finished_at="2099-01-01T00:00:00+00:00")
        assert recent()[0]["id"] == streamed["id"]


def test_response_bell_tracks_each_watch_result_through_review_and_revision(tmp_path):
    with client(tmp_path / "state", Runtime()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats", {"title": "Daily integrations"})["id"]

        def deliver(text, **fields):
            run = store.add("run", chat_id=chat, status="completed", **fields)
            msg = store.add("message", chat_id=chat, run_id=run["id"], role="assistant", content=text)
            return store.update("run", run["id"], final_message_id=msg["id"], finished_at=msg["created_at"])

        def feed():
            return {r["preview"]: r for r in http.get("/api/responses/recent").json()}

        watch = {"origin": "watch", "schedule_owner_chat_id": chat}
        deliver("Yesterday's result", **watch)
        writer = deliver("Today's draft", **watch)
        automatic = {"origin": "review", "auto_review": True, "review_of": writer["id"]}
        opus = deliver("Check the citations", **automatic)
        neon = deliver("Correct the count", **automatic)
        assert set(feed()) == {"Yesterday's result", "Today's draft"}
        detail = http.get("/api/chats/" + chat).json()
        assert {opus["final_message_id"], neon["final_message_id"]} <= {m["id"] for m in detail["messages"]}

        revision = store.add("run", chat_id=chat, status="running", revision_of=writer["id"], **watch)
        store.update("run", writer["id"], revision_run_id=revision["id"])
        msg = store.add("message", chat_id=chat, run_id=revision["id"], role="assistant", content="Revised result")
        assert set(feed()) == {"Yesterday's result", "Today's draft"}
        store.update("run", revision["id"], status="failed", finished_at=msg["created_at"], summary="Could not revise")
        assert feed()["Could not revise"]["result_run_id"] == revision["id"]
        assert "Today's draft" not in feed()
        store.update("run", revision["id"], status="completed", final_message_id=msg["id"])
        assert set(feed()) == {"Yesterday's result", "Revised result"}
        assert feed()["Revised result"]["result_run_id"] == revision["id"]

        deliver("Requested second opinion", **automatic, owner_requested=True)
        deliver("My follow-up", origin="user")
        assert set(feed()) == {"Yesterday's result", "Revised result", "Requested second opinion", "My follow-up"}


def test_response_bell_keeps_failed_experiments_and_labels_only_the_report(tmp_path):
    with client(tmp_path, Runtime()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats", {"title": "Evaluate shipping"})
        def create(status, summary, stamp):
            return store.add("run", chat_id=chat["id"], experiment=True, status=status, summary=summary, finished_at=stamp)
        def message(run, content):
            return store.add("message", chat_id=chat["id"], run_id=run["id"], role="assistant", content=content)
        failed = create("failed", "The agent disconnected.", "2026-02-01")
        message(failed, "An unfinished answer")
        completed = create("completed", "Score improved", "2026-02-02")
        message(completed, "Measuring")
        final = message(completed, "Two extra cases pass")
        store.update("run", completed["id"], final_message_id=final["id"])
        followup = store.add("run", chat_id=chat["id"], status="completed", finished_at="2026-02-03")
        ordinary = message(followup, "Answer to your question")
        rows = http.get("/api/responses/recent").json()
        assert [r["id"] for r in rows] == [ordinary["id"], final["id"], failed["id"]]
        assert [r.get("experiment_run_id") for r in rows] == [None, completed["id"], failed["id"]]
        assert rows[-1]["preview"] == "The agent disconnected."
        store.update("chat", chat["id"], archived=True)
        assert http.get("/api/responses/recent").json() == []


def test_workspace_polls_defer_patches_and_reuse_unchanged_transcripts(tmp_path):
    runtime = Runtime()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"title": "Review retries"})
        store = http.app.state.host.store
        patch = {"kind": "diff", "title": "Retry patch", "content": "+ retry implementation\n" * 1800}
        for number in range(40):
            run = store.add("run", status="completed", chat_id=chat["id"], evidence=[patch], summary=str(number))
        store.add("message", chat_id=chat["id"], role="assistant", content="Retry with jitter.")
        headers = {"X-Chaathans-View": "summary"}
        path = "/api/chats/" + chat["id"]
        for url in ("/api/state", path):
            full = http.get(url)
            compact = http.get(url, headers=headers)
            assert compact.is_success and len(compact.content) < len(full.content) / 10
            assert all(r["evidence_count"] == 1 and r["evidence"] == [] for r in compact.json()["runs"])
            assert full.json()["runs"][0]["evidence"] == [patch]
            again = http.get(url, headers={**headers, "If-None-Match": compact.headers["etag"]})
            assert again.status_code == 304 and again.content == b""
        if_unchanged = {**headers, "If-None-Match": compact.headers["etag"]}
        other = post(http, "/chats", {"title":"Elsewhere"})
        assert http.get(path, headers=if_unchanged).status_code == 304
        store.add("message", chat_id=chat["id"], role="user", content="Show the exact change.")
        changed = http.get(path, headers=if_unchanged)
        assert changed.status_code == 200 and changed.json()["messages"][-1]["content"] == "Show the exact change."
        assert http.get("/api/runs/" + run["id"] + "/evidence").json() == [patch]
        assert http.get("/api/chats/" + other["id"], headers=if_unchanged).json()["messages"] == []


def test_slow_login_does_not_block_the_workspace_or_duplicate_probes(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started, release = Event(), Event()

    class SlowLogin(Runtime):
        probe_count = 0

        def providers(self):
            self.probe_count += 1
            started.set()
            assert release.wait(8)
            return [{"id": "fixture", "available": True}]

    monkeypatch.setenv("CHAATHANS_AGENT_UPDATE_CHECKS", "0")
    runtime = SlowLogin()
    headers = {"X-Chaathans-View": "summary"}
    with client(tmp_path / "state", runtime) as http, ThreadPoolExecutor(max_workers=3) as pool:
        chat = http.app.state.host.store.add("chat", title="Available at startup")
        try:
            requests = [pool.submit(http.get, "/api/state", headers=headers) for _ in range(3)]
            assert started.wait(2)
            summaries = [request.result(timeout=2) for request in requests]
            for response in summaries:
                pending = response.json()
                assert pending["providers_pending"] and pending["providers"] == []
                assert pending["chats"][0]["id"] == chat["id"]
            assert runtime.probe_count == 1
        finally:
            release.set()
        complete = http.get("/api/state", headers={**headers, "If-None-Match": summaries[0].headers["etag"]})
        assert complete.status_code == 200
        assert not complete.json().get("providers_pending")
        assert complete.json()["providers"] == [
            {"id": "fixture", "available": True, "permission_modes": ["auto"], "connection_test": False}
        ]
        assert complete.headers["etag"] != summaries[0].headers["etag"]
        assert not http.get("/api/state").json().get("providers_pending")
