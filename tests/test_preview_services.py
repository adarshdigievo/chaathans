import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaathans.preview_services import PreviewServices, recovery_policy
from chaathans.store import Store
from test_core_api import client, eventually, post, project
from test_desktop_terminal import DESKTOP, TerminalRuntime
from chaathans.agent_runtime import agents_dir, node

SERVER = """from pathlib import Path
import sys
attempts = Path("attempts")
count = int(attempts.read_text()) + 1 if attempts.exists() else 1
attempts.write_text(str(count))
if count <= int(sys.argv[1]):
    raise SystemExit(7)
from http.server import BaseHTTPRequestHandler, HTTPServer
class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'preview available')
server = HTTPServer(('127.0.0.1', 0), Page)
print(f"http://127.0.0.1:{server.server_port}/?test=unshared", flush=True)
Path("port.tmp").write_text(str(server.server_port))
Path("port.tmp").replace("port")
server.serve_forever()
"""


async def until(check):
    async with asyncio.timeout(15):
        while not (value := check()):
            await asyncio.sleep(.03)
        return value


async def health(project):
    port = int((project / "port").read_text())
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
        await writer.drain()
        assert (await reader.read()).endswith(b"preview available")
    finally:
        writer.close()
        await writer.wait_closed()


def test_server_recovers_repeatedly_restores_after_host_restart_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr("chaathans.preview_services.DEFAULT_DELAY", .08)
    (tmp_path / "serve.py").write_text(SERVER)
    profile = tmp_path / "store"

    async def check():
        store = Store(profile)
        chat = store.add("chat")
        preview = PreviewServices(store)
        try:
            args = ({"chat_id": chat["id"]}, tmp_path.resolve(), [sys.executable, "serve.py", "3"],
                    {"name": "Dashboard"})
            receipt = preview.ensure(*args)
            assert receipt["id"] == preview.ensure(*args)["id"]
            # Bound each real PTY restart separately on slower hosts and emulators.
            for attempt in range(1, 4):
                await until(lambda attempt=attempt: store.get("preview", receipt["id"])["restarts"] >= attempt)
            await until(lambda: (tmp_path / "port").is_file())
            await health(tmp_path)
            assert preview.list(chat["id"])[0]["restarts"] == 3
        finally:
            await preview.close()
            store.close()
        old_port = int((tmp_path / "port").read_text())
        with pytest.raises(OSError):
            await asyncio.open_connection("127.0.0.1", old_port)
        (tmp_path / "port").unlink()
        store = Store(profile)
        preview = PreviewServices(store)
        try:
            preview.restore()
            await until(lambda: (tmp_path / "attempts").read_text() == "5")
            await until(lambda: (tmp_path / "port").exists() and (tmp_path / "port").read_text().isdigit())
            await health(tmp_path)
            assert (await preview.stop(chat["id"], receipt["id"]))["status"] == "stopped"
            assert not preview.list(chat["id"])
            messages = store.items("message", chat_id=chat["id"])
            assert len(messages) == 2
            assert "will retry" in messages[0]["content"] and "Stopped" in messages[1]["content"]
        finally:
            await preview.close()
            store.close()

    asyncio.run(check())


@pytest.mark.parametrize("policy, result", [({"max_restarts": 1}, "failed"), ({"max_restarts": None}, "stopped"), ({"max_restarts": 50}, "expired")])
def test_exit_budget_stop_and_expiry_during_backoff(tmp_path, monkeypatch, policy, result):
    monkeypatch.setattr("chaathans.preview_services.DEFAULT_DELAY", .15 if result == "failed" else 5)
    (tmp_path / "fail.py").write_text("raise SystemExit(4)")

    async def check():
        store = Store(tmp_path / "workspace")
        preview = PreviewServices(store)
        chat = store.add("chat")
        p = dict(name="Books", **policy)
        if result == "expired":
            p["until"] = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
        try:
            identifier = preview.ensure({"chat_id": chat["id"]}, tmp_path.resolve(), [sys.executable, "fail.py"], p)["id"]
            entry = lambda: store.get("preview", identifier)
            await until(lambda: entry()["status"] == "retrying")
            if result == "expired":
                # Cross the deadline during backoff, independent of PTY startup time.
                clock = SimpleNamespace(time=lambda: datetime.now(UTC).timestamp() + 120)
                monkeypatch.setattr("chaathans.preview_services.time", clock)
            if result == "stopped":
                await preview.stop(chat["id"], identifier)
            await until(lambda: entry()["status"] == result)
            assert entry()["restarts"] == int(result == "failed")
            assert entry()["exit_code"] == 4
            assert store.items("message", chat_id=chat["id"])[0]["content"].startswith("Books:")
        finally:
            await preview.close()
            store.close()

    asyncio.run(check())


def test_owner_approval_covers_only_the_specific_preview_and_survives_turn(tmp_path, monkeypatch):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP test.")
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])
    monkeypatch.setattr("chaathans.preview_services.DEFAULT_DELAY", .05)
    argv = [sys.executable, "serve.py", "1"]
    policy = {"name": "Local catalog", "max_restarts": 3}
    runtime = TerminalRuntime({"action": "run_command", "argv": argv, "keep_alive": policy})
    with client(tmp_path / "host", runtime) as http:
        repo = project(http, tmp_path)
        folder = Path(repo["path"])
        (folder / "serve.py").write_text(SERVER)
        chat = post(http, "/chats", {"project_id": repo["id"]})
        endpoint = "/api/chats/" + chat["id"]
        for option in ("reject_once", "allow_once"):
            run = http.post(endpoint + "/messages", headers=DESKTOP, json={"content": "Keep the catalog running."}).json()["run"]
            run_path = "/api/runs/" + run["id"]
            question = eventually(lambda: http.get(run_path).json().get("question"))
            assert json.loads(question["tool"]["input"]) == {"directory": str(folder), "argv": argv, "keep_alive": {**policy, "until": None}}
            assert http.post(run_path + "/answer", json={"question_id": question["id"], "values": {"option": option}}).is_success
            eventually(lambda: http.get(run_path).json()["status"] == "completed")
            if option == "reject_once":
                assert not (folder / "attempts").exists()
                assert http.get(endpoint).json()["previews"] == []
        eventually(lambda: (folder / "port").exists())
        asyncio.run(health(folder))
        eventually(lambda: http.get(endpoint).json()["previews"][0]["reported_origin"] == "http://127.0.0.1:" + (folder / "port").read_text())
        preview = http.get(endpoint).json()["previews"][0]
        assert preview["restarts"] == 1
        assert http.post("/api/chats/other/previews/" + preview["id"] + "/stop").status_code == 404
        assert http.post(endpoint + "/previews/" + preview["id"] + "/stop").json()["status"] == "stopped"
        assert http.get(endpoint).json()["previews"] == []


@pytest.mark.parametrize("policy", [{"max_restarts": -1}, {"max_restarts": True}, {"until": "tomorrow"},
                                    {"until": "2100-01-01T00:00:00"}, {"until": "2000-01-01T00:00:00Z"}])
def test_invalid_recovery_policy(policy):
    with pytest.raises(ValueError):
        recovery_policy({"name": "preview", **policy})
