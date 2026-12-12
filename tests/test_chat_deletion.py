import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from test_core_api import client, eventually, post, project


def delete(http, chat):
    return http.delete("/api/chats/" + chat["id"], params={"confirm": chat["id"]})


def test_confirmed_deletion_cleans_history_images_search_and_private_cache_after_restart(tmp_path):
    root = tmp_path / "host"
    with client(root) as http:
        source = project(http, tmp_path)
        keep = Path(source["path"]) / "source.txt"
        keep.write_text("Owner project")
        a = post(http, "/chats", {"title": "Remove", "project_id": source["id"]})
        b = post(http, "/chats", {"title": "Keep", "project_id": source["id"]})
        run = post(http, "/chats/" + a["id"] + "/messages", {"content": "turnipsilo"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert http.get("/api/search/messages?q=turnipsilo").json()[0]["chat_id"] == a["id"]
        assert delete(http, a).status_code == 409
        store = http.app.state.host.store
        store.set_setting("experiment-inputs:" + run["id"], {"entries": ["test_check.py"]})
        store.db.execute("INSERT INTO chat_images VALUES(?,?,?,?)", (a["id"], "123", "image/png", b"fixture"))
        store.db.execute("INSERT INTO released_chat_images VALUES(?,?)", (a["id"], "123"))
        store.db.execute(
            "INSERT INTO run_images VALUES(?,?,?,?)", (run["id"], "456", "image/png", b"fixture")
        )
        store.db.execute("INSERT INTO chat_images VALUES(?,?,?,?)", (b["id"], "123", "image/png", b"keep"))
        store.add("memory", scope="chat", chat_id=a["id"], content="private rule", active=True)
        store.add("approval", status="rejected", chat_id=a["id"])
        store.set_setting(
            "morning_digest",
            {"projects": [{"items": [{"chat_id": a["id"]}, {"chat_id": b["id"]}]}], "count": 2},
        )
        store.set_setting("github-role:example:opened", run["id"])
        store.set_setting("morning_pending", {"checks": {}, "runs": [run["id"]]})
        binding = store.get("run", run["id"])["session_key"]
        cache = root / "sessions" / a["id"] / binding / "private.json"
        cache.write_text("Private cached record")
        response = http.patch("/api/chats/" + a["id"], json={"archived": True})
        assert response.is_success
        assert http.delete("/api/chats/" + a["id"], params={"confirm": b["id"]}).status_code == 422
        assert delete(http, a).json() == {"deleted": True}
        assert not cache.exists()
    with client(root) as http:
        store = http.app.state.host.store
        assert http.get("/api/chats/" + a["id"]).status_code == 404
        assert http.get("/api/chats/" + b["id"]).is_success
        assert http.get("/api/runs/" + run["id"]).status_code == 404
        assert not store.events(run["id"])
        assert not store.items("message", chat_id=a["id"])
        assert not store.items("memory", chat_id=a["id"])
        assert not store.items("approval", chat_id=a["id"])
        assert not store.setting("native:" + binding, None)
        assert store.setting("experiment-inputs:" + run["id"], None) is None
        assert store.db.execute("SELECT chat_id FROM chat_images").fetchall() == [(b["id"],)]
        assert not store.db.execute("SELECT 1 FROM run_images").fetchall()
        assert not store.db.execute("SELECT 1 FROM released_chat_images").fetchall()
        assert http.get("/api/search/messages?q=turnipsilo").json() == []
        if store.uses_fts5:
            assert (
                store.db.execute(
                    "SELECT count(*) FROM message_index WHERE message_index MATCH 'turnipsilo'"
                ).fetchone()[0]
                == 0
            )
        assert store.setting("morning_digest", {})["count"] == 1
        assert store.setting("github-role:example:opened", None) is True
        assert store.setting("morning_pending", {})["runs"] == []
        assert keep.read_text() == "Owner project"


@pytest.mark.parametrize("block", ["citation", "check", "rule", "receipt", "pending", "waiting", "reminder"])
def test_archived_chat_keeps_pending_or_linked_history(tmp_path, block):
    with client(tmp_path / "host") as http:
        a = post(http, "/chats")
        b = post(http, "/chats")
        assert http.patch("/api/chats/" + a["id"], json={"archived": True}).is_success
        store = http.app.state.host.store
        original = store.add("run", chat_id=a["id"], status="completed")
        if block == "citation":
            store.add("run", chat_id=b["id"], status="completed", context_chat_ids=[a["id"]])
        elif block == "check":
            store.add("run", chat_id=b["id"], status="completed", history_example={"run_id": original["id"]})
        elif block == "rule":
            store.add("memory", scope="global", chat_id=None, source_chat_id=a["id"])
        elif block in ("receipt", "pending"):
            store.add("approval", chat_id=a["id"], status="approved" if block == "receipt" else "pending")
        elif block == "waiting":
            store.update("run", original["id"], status="waiting")
        else:
            store.add("visual_reminder", chat_id=a["id"], status="scheduled", due_at="2099-01-01")
        assert delete(http, a).status_code == 409
        assert store.get("chat", a["id"])["archived"]
        assert store.get("run", original["id"])


@pytest.mark.parametrize(("change", "expected"), [("delete", 404), ("archive", 409), ("remove-project", 410)])
def test_context_source_must_still_be_available_when_enqueuing(tmp_path, monkeypatch, change, expected):
    with client(tmp_path / "host") as http:
        host = http.app.state.host
        folder = project(http, tmp_path)
        source = post(http, "/chats", {"project_id": folder["id"]})
        destination = post(http, "/chats")
        host.store.add("message", chat_id=source["id"], role="user", content="Selected source excerpt")

        started, resume = Event(), Event()

        async def slow_lookup():
            started.set()
            assert await asyncio.to_thread(resume.wait, 5)
            return {"provider": "test"}

        monkeypatch.setattr(host, "model_defaults", slow_lookup)
        with ThreadPoolExecutor(max_workers=1) as pool:
            sent = pool.submit(
                http.post,
                f"/api/chats/{destination['id']}/messages",
                json={"content": "Read the selected chat.", "context_chat_ids": [source["id"]]},
            )
            try:
                assert started.wait(5)
                if change == "remove-project":
                    http.delete("/api/projects/" + folder["id"]).raise_for_status()
                else:
                    http.patch("/api/chats/" + source["id"], json={"archived": True}).raise_for_status()
                    if change == "delete":
                        delete(http, source).raise_for_status()
            finally:
                resume.set()
            response = sent.result(timeout=5)
        assert response.status_code == expected, response.text
        assert not host.store.items("message", chat_id=destination["id"])
        assert not host.store.items("run", chat_id=destination["id"])
        assert host.store.get("chat", destination["id"])["title"] == destination["title"]


def test_enqueued_source_reference_survives_archive_and_project_reopen(tmp_path):
    with client(tmp_path / "host") as http:
        folder = project(http, tmp_path)
        source = post(http, "/chats", {"project_id": folder["id"]})
        destination = post(http, "/chats")
        message = http.app.state.host.store.add(
            "message", chat_id=source["id"], role="user", content="Original source excerpt"
        )
        body = {"content": "Compare this source.", "context_chat_ids": [source["id"], source["id"]]}
        route = f"/chats/{destination['id']}/messages"
        run = post(http, route, body)["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert run["context_chat_ids"] == [source["id"]]
        assert run["context"][0]["messages"][0]["message_id"] == message["id"]

        http.delete("/api/projects/" + folder["id"]).raise_for_status()
        assert http.get("/api/runs/" + run["id"]).json()["context"] == run["context"]
        assert http.post("/api" + route, json=body).status_code == 410
        assert delete(http, source).status_code == 409

        restored = post(http, "/projects", {"path": folder["path"], "mode": "open"})
        assert restored["id"] == folder["id"]
        assert post(http, route, body)["run"]["context"] == run["context"]
