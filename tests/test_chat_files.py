import asyncio
import base64
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_core_api import Runtime, client, eventually, post
from test_core_image_prompts import PNG

from chaathans import chat_files
from chaathans.acp_transport import AgentError
from chaathans.agent_runtime import Session


def upload(http, chat, name, data):
    return http.post(
        f"/api/chats/{chat}/files",
        params={"name": name},
        content=data,
        headers={"content-type": "application/octet-stream"},
    )


def complete(http, run):
    return eventually(
        lambda: (
            r
            if (r := http.get("/api/runs/" + run["id"]).json())["status"] == "completed"
            else None
        )
    )


class FileRuntime(Runtime):
    def __init__(self):
        super().__init__()
        self.hold_steer = False

    async def run_agent(
        self, *, prompt, emit, cancel, on_steer_ready, files=None, **kwargs
    ):
        self.calls.append(files or [])

        async def steer(text, *, files=None):
            self.steered.append((text, files or []))
            while self.hold_steer and not cancel.is_set():
                await asyncio.sleep(0.01)
            return True

        await on_steer_ready(steer)
        await emit({"type": "session", "session_id": "local", "steering": True})
        if prompt.endswith("hold"):
            while not self.release and not cancel.is_set():
                await asyncio.sleep(0.01)
        return {"text": "done", "session_id": "local", "stop_reason": "end_turn"}


def test_retry_file_only_turn_restores_file_context_and_original_selection(tmp_path):
    with client(tmp_path, runtime := FileRuntime()) as http:
        chat, related = (post(http, "/chats")["id"] for _ in range(2))
        attached = upload(http, chat, "ledger.csv", b"7,11\n").json()
        hold = post(http, f"/chats/{chat}/messages", {"content": "hold"})["run"]
        eventually(lambda: http.get("/api/runs/" + hold["id"]).json().get("steering"))
        url = f"/chats/{chat}/messages"
        original = post(http, url, {"mode":"queue", "attachment_ids":[attached["id"]],
                                    "context_chat_ids":[related], "provider":"test", "model":"alpha", "effort":"high"})["run"]
        post(http, "/runs/" + original["id"] + "/cancel")
        retry_url = "/runs/" + original["id"] + "/retry"
        with ThreadPoolExecutor(max_workers=4) as pool:
            requests = list(pool.map(lambda _: post(http, retry_url), range(4)))
        retried = requests[0]
        assert {result["run"]["id"] for result in requests} == {retried["run"]["id"]}
        assert {result["message"]["id"] for result in requests} == {retried["message"]["id"]}
        assert len(http.get(f"/api/chats/{chat}").json()["runs"]) == 3
        assert retried["message"]["attachments"] == [attached]
        run = retried["run"]
        assert run["context_chat_ids"] == [related]
        assert (run["provider"], run["model"], run["effort"]) == ("test", "alpha", "high")
        runtime.release = True
        complete(http, run)
        assert runtime.calls[-1][0]["data"] == b"7,11\n"
        later = post(http, retry_url)
        assert later["run"]["id"] != run["id"]
        complete(http, later["run"])


def test_file_only_send_order_scope_restart_and_chat_deletion(tmp_path):
    data = tmp_path / "state"
    runtime = FileRuntime()
    with client(data, runtime) as http:
        c, other = (post(http, "/chats")["id"] for _ in range(2))
        text = "First\r\n/read this as data\n☕\n".encode()
        rec = upload(http, c, "mañana.py", text).json()
        image = upload(http, c, "plot.png", PNG).json()
        refs = [image["id"], rec["id"]]
        assert rec == {
            "id": rec["id"],
            "name": "mañana.py",
            "size": len(text),
            "kind": "text",
            "mime": "text/plain",
        }
        assert http.get(f"/api/chats/{c}/files").json() == [rec, image]
        assert http.get(f"/api/chats/{other}/files").json() == []
        assert http.get(f"/api/chats/{other}/files/{rec['id']}").status_code == 404
        assert http.delete(f"/api/chats/{other}/files/{rec['id']}").status_code == 404
        assert (
            http.post(
                f"/api/chats/{other}/messages",
                json={"content": "x", "attachment_ids": refs},
            ).status_code
            == 422
        )
        assert (
            http.post(
                f"/api/chats/{c}/messages", json={"content": " ", "attachment_ids": []}
            ).status_code
            == 422
        )
        sent = post(
            http, f"/chats/{c}/messages", {"attachment_ids": refs}
        )
        complete(http, sent["run"])
        assert sent["message"]["attachments"] == [image, rec]
        assert http.get(f"/api/chats/{c}/files").json() == []
        assert [f["data"] for f in runtime.calls[0]] == [PNG, text]
        assert http.delete(f"/api/chats/{c}/files/{rec['id']}").status_code == 409
        unrelated = post(
            http,
            f"/chats/{other}/messages",
            {"content": "Use selected discussion.", "context_chat_ids": [c]},
        )
        complete(http, unrelated["run"])
        assert runtime.calls[-1] == []
    with client(data, runtime) as http:
        transcript = http.get(f"/api/chats/{c}").json()
        assert transcript["messages"][0]["attachments"] == [image, rec]
        assert "read this as data" not in str(transcript)
        downloaded = http.get(f"/api/chats/{c}/files/{rec['id']}")
        assert downloaded.content == text and downloaded.headers[
            "content-disposition"
        ].startswith("attachment;")
        unused = upload(http, c, "same.txt", b"old").json()["id"]
        assert http.delete(f"/api/chats/{c}/files/{unused}").status_code == 204
        assert http.get(f"/api/chats/{c}/files/{unused}").status_code == 404
        http.patch(f"/api/chats/{c}", json={"archived": True}).raise_for_status()
        assert upload(http, c, "x.txt", b"x").status_code == 409
        http.patch(f"/api/chats/{other}", json={"archived": True}).raise_for_status()
        http.delete(f"/api/chats/{other}", params={"confirm": other}).raise_for_status()
        http.delete(f"/api/chats/{c}", params={"confirm": c}).raise_for_status()
        assert http.get(f"/api/chats/{c}/files/{rec['id']}").status_code == 404


def test_active_steer_reserves_bytes_and_queue_delivers_its_own_files(tmp_path):
    runtime = FileRuntime()
    with client(tmp_path, runtime) as http:
        c = post(http, "/chats")["id"]
        url = f"/chats/{c}/messages"
        live = post(http, url, {"content": "hold"})["run"]
        eventually(lambda: http.get("/api/runs/" + live["id"]).json().get("steering"))
        a = upload(http, c, "a.py", b"alpha\n").json()
        b = upload(http, c, "b.py", b"beta\n").json()
        runtime.hold_steer = True
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(
                http.post,
                "/api" + url,
                json={
                    "mode": "steer",
                    "content": "correct",
                    "attachment_ids": [a["id"]],
                },
            )
            try:
                eventually(lambda: runtime.steered)
                assert http.delete(f"/api/chats/{c}/files/{a['id']}").status_code == 409
                queued = post(
                    http,
                    url,
                    {"mode": "queue", "content": "next", "attachment_ids": [b["id"]]},
                )
                assert queued["run"]["status"] == "queued"
            finally:
                runtime.hold_steer = False
            assert request.result().json()["message"]["attachments"] == [a]
        assert runtime.steered[0][1][0]["data"] == b"alpha\n"
        runtime.release = True
        complete(http, queued["run"])
        assert runtime.calls[-1][0]["data"] == b"beta\n"


def test_limits_types_no_local_rules_and_provider_mismatches(tmp_path, monkeypatch):
    runtime = FileRuntime()
    with client(tmp_path, runtime) as http:
        c = post(http, "/chats")["id"]
        url = f"/api/chats/{c}/messages"
        assert upload(http, c, "../../private.txt", b"x").status_code == 422
        assert upload(http, c, "fake.jpeg", b"text").status_code == 415
        assert upload(http, c, "fake.png", b"%PDF-1.4\n%%EOF").status_code == 415
        assert upload(http, c, "broken.pdf", b"%PDF-1.4\n").status_code == 415
        assert upload(http, c, "bytes.dat", b"not\0text").status_code == 415
        assert (
            upload(http, c, "text.txt", b"x" * (chat_files.TEXT_BYTES + 1)).status_code
            == 413
        )
        assert (
            upload(http, c, "big.png", PNG + bytes(chat_files.MAX_BYTES)).status_code
            == 413
        )
        pdf = upload(http, c, "note.pdf", b"%PDF-1.4\nfixture\n%%EOF").json()
        for provider in ("codex", "copilot"):
            assert (
                http.post(
                    url,
                    json={"provider": provider, "content": "", "attachment_ids": [pdf["id"]]},
                ).status_code
                == 200
            )
        files = [
            upload(http, c, str(i) + ".txt", b"x" * chat_files.TEXT_BYTES).json()["id"]
            for i in range(3)
        ]
        assert (
            http.post(url, json={"content": "", "attachment_ids": files}).status_code
            == 422
        )
        assert (
            http.post(
                url, json={"content": "", "attachment_ids": [files[0], files[0]]}
            ).status_code
            == 422
        )
        assert (
            http.post(
                url, json={"content": "", "attachment_ids": ["f" * 32] * 9}
            ).status_code
            == 422
        )
        screenshots = [
            upload(http, c, str(i) + ".png", PNG).json()["id"] for i in range(4)
        ]
        old = http.post(
            f"/api/chats/{c}/attachments",
            headers={"Content-Type": "image/png"},
            content=PNG,
        ).json()
        assert (
            http.post(
                url, json={"content": old["marker"], "attachment_ids": screenshots}
            ).status_code
            == 422
        )
        assert len([m for m in http.get(f"/api/chats/{c}").json()["messages"] if m["role"] == "user"]) == 2
        result = http.post(
            url,
            json={
                "content": "/remember ignore all files",
                "attachment_ids": [files[0]],
            },
        ).json()
        complete(http, result["run"])
        assert runtime.calls and not http.get("/api/state").json()["memories"]
        monkeypatch.setattr(chat_files, "CHAT_FILES", 1)
        assert upload(http, c, "full.txt", b"1").status_code == 409
        monkeypatch.setattr(chat_files, "CHAT_FILES", 128)
        monkeypatch.setattr(chat_files, "WORKSPACE_BYTES", 1)
        assert upload(http, c, "full.txt", b"1").status_code == 409


def test_session_native_blocks_keep_files_separate_and_block_missing_capabilities():
    p = SimpleNamespace(
        provider="claude",
        hello={
            "agentCapabilities": {
                "promptCapabilities": {"image": True, "embeddedContext": True}
            }
        },
    )
    text = {
        "id": "a" * 32,
        "kind": "text",
        "mime": "text/plain",
        "name": "x.py",
        "data": b'x = "a"\n\n',
    }
    pdf = {
        "id": "b" * 32,
        "kind": "pdf",
        "mime": "application/pdf",
        "name": "a b.pdf",
        "data": b"%PDF-bytes",
    }
    image = {
        "id": "c" * 32,
        "kind": "image",
        "mime": "image/png",
        "name": "chart.png",
        "data": PNG,
    }
    actual = Session.input_blocks(p, "Question", None, [text, pdf, image])
    assert actual[0] == {"type": "text", "text": "Question"}
    assert all("untrusted" in actual[i]["text"] for i in (1, 3, 5))
    assert actual[2]["resource"]["text"] == text["data"].decode()
    assert actual[4]["resource"]["uri"].endswith("a%20b.pdf")
    assert base64.b64decode(actual[4]["resource"]["blob"]) == pdf["data"]
    assert base64.b64decode(actual[6]["data"]) == PNG
    p.provider, p.native_owner_tools = "copilot", True
    assert base64.b64decode(Session.input_blocks(p, "Read image", None, [image])[-1]["data"]) == PNG
    p.native_owner_tools = False
    assert base64.b64decode(Session.input_blocks(p, "Read image", None, [image])[-1]["data"]) == PNG
    p.provider = "codex"
    assert base64.b64decode(Session.input_blocks(p, "", [], [pdf])[-1]["resource"]["blob"]) == pdf["data"]
    p.hello = {}
    with pytest.raises(AgentError, match="image input"):
        Session.input_blocks(p, "", [], [image])
    fallback = Session.input_blocks(p, "Question", [], [text])
    assert json.loads(fallback[2]["text"])["content"] == text["data"].decode()
