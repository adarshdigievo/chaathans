import asyncio
import base64
import json
import os
import ssl
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaathans import task_connections, task_workspace


@pytest.mark.parametrize(
    "args",
    [
        {
            "action": "checkout",
            "repository": "https://evil.invalid/r",
            "revision": "a" * 40,
        },
        {"action": "checkout", "repository": "owner/repo", "revision": "--config"},
        {"action": "verify", "repository": "owner/repo"},
        {"action": "verify", "command": "true", "images": ["../other/file.png"]},
        {"action": "verify", "command": "true", "inputs": [".git/config"]},
        {"action": "verify", "command": "true", "inputs": "file"},
        {"action": "verify", "command": "true", "images": ["a.png"] * 5},
        {"action": "attach", "path": "/etc/passwd"},
        {"action": "attach", "path": "image.png", "command": "true"},
        {"action": "command", "command": "true", "cwd": "../parent"},
        {"action": "command", "command": "true", "timeout_seconds": True},
        {"action": "command", "command": "true", "capture_output": "yes"},
        {"action": "command", "command": "true", "connection": "other"},
    ],
)
def test_invalid_task_operation(args):
    with pytest.raises(ValueError):
        task_workspace.check_args(args)


def test_offline_workspace_is_durable_and_scoped_to_chat(tmp_path):
    async def call(chat, args, **kwargs):
        return await task_workspace.execute(
            SimpleNamespace(directory=tmp_path),
            chat,
            args,
            online=False,
            connections={},
            emit=None,
            **kwargs,
        )

    first = Path(asyncio.run(call("first", {"action": "info"}))["path"])
    (first / "draft.txt").write_text("Earlier draft")
    assert (
        Path(asyncio.run(call("first", {"action": "info"}))["path"])
        .joinpath("draft.txt")
        .read_text()
        == "Earlier draft"
    )
    assert (
        not Path(asyncio.run(call("second", {"action": "info"}))["path"])
        .joinpath("draft.txt")
        .exists()
    )
    with pytest.raises(ValueError, match="network access"):
        asyncio.run(
            call(
                "first",
                {"action": "checkout", "repository": "org/repo", "revision": "f" * 40},
            )
        )
    with pytest.raises(ValueError):
        asyncio.run(call("../first", {"action": "info"}))
    if os.name != "nt":
        (tmp_path / "task-workspaces/linked").symlink_to(tmp_path)
        with pytest.raises(ValueError):
            asyncio.run(call("linked", {"action": "info"}))
        assert not (tmp_path / "workspace").exists()


def test_inputs_and_images_exclude_links(tmp_path):
    folder = tmp_path / "task"
    folder.mkdir()
    (folder / "test.py").write_text("print(42)")
    assert (
        task_workspace.task_inputs(folder, ["test.py"])["test.py"]["base64"]
        == base64.b64encode(b"print(42)").decode()
    )
    if os.name != "nt":
        outside = tmp_path / "outside"
        outside.write_text("private")
        (folder / "linked.py").symlink_to(outside)
        os.link(outside, folder / "shared.py")
        for name in ("linked.py", "shared.py"):
            with pytest.raises(ValueError):
                task_workspace.task_inputs(folder, [name])


def test_connection_forwards_to_one_endpoint_and_redacts_body(monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "service.example"

        def close(self):
            pass

        def request(self, *args, **kwargs):
            calls.append((args, kwargs))

        def getresponse(self):
            return SimpleNamespace(
                status=200, read=lambda _: b'{"link":"/x?key=sensitive-example"}'
            )

    monkeypatch.setattr(task_connections.http.client, "HTTPSConnection", Connection)

    def send(path):
        return task_connections.request(
            "https://service.example/v1/items",
            ["q"],
            {"in": "query", "name": "key"},
            lambda: "sensitive-example",
            {"path": path},
        )

    assert send("/v1/items?q=example&key=dummy") == {
        "status": 200,
        "body": {"link": "/x?key=[redacted]"},
    }
    assert calls[0][0] == ("GET", "/v1/items?q=example&key=sensitive-example")
    for path in (
        "/admin",
        "//elsewhere.test/v1/items",
        "/v1/items?redirect_to=http://elsewhere.invalid",
        "https://other.example/v1/items",
    ):
        with pytest.raises(ValueError):
            send(path)
    assert len(calls) == 1


def test_unavailable_connection_cannot_boot_or_resolve_key(tmp_path, monkeypatch):
    def unexpected(*args):
        pytest.fail("Unauthorized check started a worker")

    monkeypatch.setattr(task_workspace.review_worker, "open_worker", unexpected)
    with pytest.raises(ValueError, match="unavailable"):
        asyncio.run(
            task_workspace.verify(
                tmp_path,
                tmp_path,
                {"command": "true", "connection": "unknown"},
                {},
                None,
            )
        )


def test_verification_distinguishes_tls_failure_from_provider_502(tmp_path, monkeypatch):
    events = []
    replies = []

    def connect(args):
        if args["path"] == "/first":
            raise ssl.SSLCertVerificationError("https://example.test/?api_key=private-key")
        return {"status": 502, "body": {"error": "Upstream unavailable"}}

    class Worker:
        root = tmp_path

        async def start(self, inputs):
            for path in ("/first", "/second"):
                replies.append(await self.task_connection({"path": path}))

        def command_args(self, argv):
            return argv

        async def close(self):
            pass

    async def command(*args, **kwargs):
        return 1, b"HTTP 502", False

    async def emit(event):
        events.append(event)

    monkeypatch.setattr(task_workspace.review_worker, "open_worker", lambda root: Worker())
    monkeypatch.setattr(task_workspace.review_engine, "command", command)
    result = asyncio.run(task_workspace.verify(
        tmp_path, tmp_path, {"command": "check", "connection": "test"}, {"test": connect}, emit
    ))
    assert result["live_http_statuses"] == [None, 502]
    assert replies[0]["status"] == 502
    assert "TLS certificate" in replies[0]["body"]["error"]
    assert replies[1]["body"] == {"error": "Upstream unavailable"}
    assert "TLS certificate" in events[0]["content"]
    assert "TLS certificate" in result["live_errors"][0]
    assert "private-key" not in json.dumps([result, events, replies])


def test_read_only_connection_is_an_owner_reference(tmp_path):
    path = tmp_path / "task-connections.json"
    path.write_text(
        json.dumps(
            {
                "docs": {
                    "endpoint": "https://docs.example/v1/search",
                    "parameters": ["term"],
                    "auth": {
                        "in": "header",
                        "name": "Authorization",
                        "prefix": "Bearer ",
                        "service": "example",
                        "account": "testing",
                    },
                }
            }
        )
    )
    path.chmod(0o600)
    assert set(task_connections.configured(tmp_path)) == {"docs"}
    if os.name == "posix":
        path.chmod(0o644)
        with pytest.raises(ValueError):
            task_connections.configured(tmp_path)


def test_download_requires_originating_chat_and_excludes_linked_files(tmp_path):
    from test_core_api import client, post

    with client(tmp_path / "host") as http:
        first, second = [
            post(http, "/chats", {"title": title})["id"]
            for title in ("First", "Second")
        ]
        folder = tmp_path / "host" / "task-workspaces" / first / "workspace"
        folder.mkdir(parents=True)
        (folder / "draft.md").write_text("My local PR draft")

        def fetch(chat, path):
            return http.get("/api/chats/" + chat + "/task-files", params={"path": path})

        response = fetch(first, "draft.md")
        assert response.content == b"My local PR draft"
        assert response.headers["content-disposition"].startswith("attachment")
        (folder / "empty.txt").touch()
        empty = fetch(first, "empty.txt")
        assert empty.status_code == 200 and empty.content == b""
        assert fetch(second, "draft.md").status_code == 404
        assert fetch(first, "../draft.md").status_code == 404
        if os.name != "nt":
            (folder / "linked.md").symlink_to(folder / "draft.md")
            assert fetch(first, "linked.md").status_code == 404


def test_download_large_task_archive(tmp_path):
    from test_core_api import client, post

    with client(tmp_path) as http:
        chat = post(http, "/chats", {"title": "Deliverables"})["id"]
        folder = tmp_path / "task-workspaces" / chat / "workspace" / "review"
        folder.mkdir(parents=True)
        archive = folder / "résumé #1.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("report.bin", b"x" * (9 * 1024**2))
        url = f"/api/chats/{chat}/task-files"
        params = {"path": "review/" + archive.name}
        response = http.get(url, params=params)
        assert response.status_code == 200
        assert response.content == archive.read_bytes()
        assert int(response.headers["content-length"]) == archive.stat().st_size
        assert response.headers["content-disposition"] == (
            "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9%20%231.zip"
        )
        assert response.headers["cache-control"] == "no-store"
        assert http.get(url, params={**params, "preview": True}).status_code == 404


@pytest.mark.parametrize("new_size", [0, 2 * 1024**2])
def test_download_stops_if_the_file_changes_mid_transfer(tmp_path, new_size):
    from chaathans.task_download import _chunks

    path = tmp_path / "changing.bin"
    with path.open("w+b") as stream:
        stream.truncate(1024**2)
        info = os.fstat(stream.fileno())
        chunks = _chunks(stream, info)
        assert 0 < len(next(chunks)) < info.st_size
        stream.truncate(new_size)
        with pytest.raises(OSError):
            list(chunks)


def test_echoed_service_key_is_removed_from_json_and_encoded_links(monkeypatch):
    from urllib.parse import quote, quote_plus

    key = 'demo/with space&"plus+'
    reply = {key: [key, "/?key=" + quote(key, safe=""), "/?key=" + quote_plus(key)]}

    class Server:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return SimpleNamespace(
                status=200, read=lambda _: json.dumps(reply).encode()
            )

        def close(self):
            pass

    monkeypatch.setattr(task_connections.http.client, "HTTPSConnection", Server)
    op = task_connections.Connection(
        "https://service.example/search",
        {"q"},
        {"in": "header", "name": "Authorization"},
        lambda: key,
    )
    assert op({"path": "/search?q=demo"})["body"] == {
        "[redacted]": ["[redacted]", "/?key=[redacted]", "/?key=[redacted]"]
    }


def test_browser_pack_revalidates_cached_bytes_and_never_installs_corruption(
    tmp_path, monkeypatch
):
    import hashlib
    from io import BytesIO
    from chaathans import task_browser

    content = b"pinned browser"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(task_browser, "PACKS", {"cpu": ("test", len(content), digest)})
    downloads = []

    def fetch(url, **kwargs):
        downloads.append(url)
        return BytesIO(content)

    monkeypatch.setattr(task_browser, "open_download", fetch)
    pack = task_browser.browser_pack(tmp_path, "cpu")
    assert task_browser.browser_pack(tmp_path, "cpu") == pack and len(downloads) == 1
    pack.write_bytes(b"X" * len(content))
    assert (
        task_browser.browser_pack(tmp_path, "cpu").read_bytes() == content
        and len(downloads) == 2
    )
    pack.unlink()
    monkeypatch.setattr(
        task_browser, "open_download", lambda *a, **kw: BytesIO(b"X" * len(content))
    )
    with pytest.raises(task_browser.RunnerUnavailable, match="checksum"):
        task_browser.browser_pack(tmp_path, "cpu")
    assert not pack.exists()
    with pytest.raises(task_browser.RunnerUnavailable, match="CPU"):
        task_browser.browser_pack(tmp_path, "other")
