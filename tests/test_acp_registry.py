import asyncio
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import threading
import time
import zipfile
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError
from urllib.response import addinfourl

import pytest

from chaathans import acp_registry as registry
from chaathans import acp_registry_install as install
from test_core_api import client


def archive(entries):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        for name, content in entries:
            package.writestr(name, content)
    return data.getvalue()


def agent(version, data):
    return {
        "id": "sample", "name": "Example ACP", "description": "A test agent", "version": version,
        "distribution": {"binary": {install.platform_target(): {
            "cmd": "./bundle/agent", "archive": "https://example.test/agent.zip",
            "sha256": hashlib.sha256(data).hexdigest(), "args": ["--acp"], "env": {"SAMPLE_MODE": "1"},
        }}},
    }


def index_response(entries, headers=None):
    data = json.dumps({"version": "1.0.0", "agents": entries}).encode()
    return addinfourl(io.BytesIO(data), headers or {}, registry.INDEX_URL, 200)


def test_registry_connect_is_pinned_and_offline_updates_preserve_previous_install(tmp_path, monkeypatch):
    payload = archive([("bundle/agent", b"sample")])
    catalog = [agent("1.1.0", payload)]
    calls = []

    def download(url, **options):
        calls.append(url)
        if url == registry.INDEX_URL:
            return index_response(catalog)
        return io.BytesIO(payload)

    monkeypatch.setattr(install, "open_download", download)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        route = "/api/acp-registry/sample/connect"
        entry, = http.get("/api/acp-registry").json()["agents"]
        assert entry["distribution"] == "binary" and entry["provider_id"] is None
        assert http.get("/api/acp-registry").status_code == 200
        assert calls == [registry.INDEX_URL]
        assert http.post(route, json={"version": "1.0.0"}).status_code == 409
        assert http.post(route, json={"version": "1.1.0", "source": "/tmp/arbitrary"}).status_code == 422
        response = http.post(route, json={"version": "1.1.0"})
        assert response.json()["provider_id"] == "registry-sample", response.text
        registered = store.get("registry_agent", "registry-sample")
        path = Path(registered["path"])
        assert path.read_bytes() == b"sample" and path.is_relative_to(tmp_path)
        assert registered["env"] == {"SAMPLE_MODE": "1"} and registered["argv"] == ["--acp"]
        assert Path(registered["install_dir"]).is_dir()
        assert http.post(route, json={"version": "1.1.0"}).status_code == 200
        assert calls.count("https://example.test/agent.zip") == 1
        catalog[:] = [agent("1.2.0", archive([("bundle/agent", b"changed")]))]
        rows = http.get("/api/acp-registry?refresh=true").json()["agents"]
        assert (rows[0]["version"], rows[0]["connected_version"]) == ("1.2.0", "1.1.0")
        assert http.post(route, json={"version": "1.2.0"}).status_code == 502
        assert store.get("registry_agent", "registry-sample")["version"] == "1.1.0"
        assert list((tmp_path / "registry-agents").iterdir()) == [path.parents[2]]
    with client(tmp_path) as http:
        def offline(url, **options):
            raise OSError("offline")

        monkeypatch.setattr(install, "open_download", offline)
        stale = http.get("/api/acp-registry?refresh=true").json()
        assert stale["stale"] and stale["agents"][0]["provider_id"] == "registry-sample"
        store = http.app.state.host.store
        run = store.add("run", provider="registry-sample", status="waiting")
        remove = "/api/acp-registry/sample/connection"
        assert http.delete(remove).status_code == 409 and path.is_file()
        store.update("run", run["id"], status="completed")
        assert http.delete(remove).status_code == 200
        assert not path.exists() and not store.items("registry_agent")


def test_registry_revalidates_across_restarts_and_recovers_after_offline_backoff(tmp_path, monkeypatch):
    etag = '"registry-v1"'
    modified = "Mon, 23 Nov 2026 23:44:28 GMT"
    catalog = [agent("1", b"fixture")]
    calls = []
    def fetch(url, *, headers, timeout):
        calls.append(headers)
        if len(calls) == 1:
            return index_response(catalog, {"Cache-Control": "public, max-age=300", "Age": "10",
                                            "ETag": etag, "Last-Modified": modified})
        assert headers == {"If-None-Match": etag, "If-Modified-Since": modified}
        if len(calls) == 2:
            raise HTTPError(url, 304, "Not modified", {}, io.BytesIO())
        if len(calls) == 3:
            raise IncompleteRead(b"{")
        return index_response([agent("2", b"fixture")], {"Cache-Control": "no-store"})
    monkeypatch.setattr(install, "open_download", fetch)
    route = "/api/acp-registry"
    with client(tmp_path) as http:
        assert not http.get(route).json()["stale"]
        store = http.app.state.host.store
        cached = store.setting(registry.CACHE_KEY, {})
        assert cached["fresh_until"] - cached["fetched_at"] == 290
        # Simulate expiration without waiting for the CDN's TTL.
        store.set_setting(registry.CACHE_KEY, {**cached, "fresh_until": 0})
    with client(tmp_path) as http:
        result = http.get(route).json()
        assert not result["stale"] and result["agents"][0]["version"] == "1"
        store = http.app.state.host.store
        assert store.setting(registry.CACHE_KEY, {})["fresh_until"] > time.time()
        assert http.get(route+"?refresh=true").json()["stale"]
        assert http.get(route).json()["stale"]
        assert len(calls) == 3
        assert http.get(route+"?refresh=true").json()["agents"][0]["version"] == "2"
        assert not store.setting(registry.CACHE_KEY, {})


def test_registry_probes_tools_once_per_list_and_sees_new_installations(tmp_path, monkeypatch):
    entries = [{"id": f"agent-{i}", "name": "Agent", "version": "1", "distribution": {
        "npx": {"package": "fixture"}, "uvx": {"package": "fixture"},
    }} for i in range(20)]
    monkeypatch.setattr(install, "open_download", lambda *a, **kw: index_response(entries))
    available, calls = {"npm": None, "uv": "/tmp/uv"}, []
    def lookup(name):
        calls.append(name)
        return available.get(name)
    monkeypatch.setattr(install, "command_path", lookup)
    monkeypatch.setattr(install.agent_runtime, "node", lambda: "node")
    with client(tmp_path) as http:
        assert all(a["distribution"] == "uvx" for a in http.get("/api/acp-registry").json()["agents"])
        assert calls == ["npm", "uv"]
        available["npm"] = "/tmp/npm"
        assert all(a["distribution"] == "npx" for a in http.get("/api/acp-registry").json()["agents"])
        assert calls == ["npm", "uv", "npm"]


def test_overlapping_explicit_refreshes_share_the_download(tmp_path, monkeypatch):
    release = threading.Event()
    downloads = []
    def fetch(url, **options):
        downloads.append(url)
        assert release.wait(5)
        return index_response([agent("1", b"fixture")])
    monkeypatch.setattr(install, "open_download", fetch)
    with client(tmp_path) as http:
        endpoint = next(route.endpoint for route in http.app.routes if route.path == "/api/acp-registry")
        async def simultaneous():
            first = asyncio.create_task(endpoint(refresh=True))
            second = asyncio.create_task(endpoint(refresh=True))
            await asyncio.sleep(0)
            release.set()
            return await asyncio.gather(first, second)
        first, second = http.portal.call(simultaneous)
        assert first == second
        assert downloads == [registry.INDEX_URL]


def test_reconnect_repairs_missing_npm_entry_when_shared_node_still_exists(tmp_path, monkeypatch):
    from chaathans import registry_runtime
    entry = {"id": "fixture", "name": "Fixture", "version": "1", "distribution": {"npx": {"package": "fixture"}}}
    monkeypatch.setattr(install, "open_download", lambda *a, **kw: index_response([entry]))
    monkeypatch.setattr(install, "command_path", lambda _: "npm")
    monkeypatch.setattr(install.agent_runtime, "node", lambda: sys.executable)
    def prepare(base, item, plan):
        folder = Path(tempfile.mkdtemp(dir=base, prefix="fixture-"))
        script = folder / "cli.js"
        script.touch()
        return dict(path=sys.executable, argv=[str(script)], env={}, install_dir=str(folder), registry_id="fixture",
                    name="Fixture", version="1", distribution="npx", source=plan["source"])
    monkeypatch.setattr(install, "prepare", prepare)
    with client(tmp_path) as http:
        store = http.app.state.host.store
        (store.directory / "registry-agents").mkdir()
        route, identifier = "/api/acp-registry/fixture/connect", "registry-fixture"
        assert http.post(route, json={"version": "1"}).status_code == 200
        original = store.get("registry_agent", identifier)
        assert registry_runtime.launcher_available(original)
        Path(original["argv"][0]).unlink()
        assert not next(p for p in http.get("/api/providers").json() if p["id"] == identifier)["available"]
        with pytest.raises(registry_runtime.AgentError, match="Reconnect"):
            registry_runtime.launch(original)
        assert http.post(route, json={"version": "1"}).status_code == 200
        assert not Path(original["install_dir"]).exists()
        assert registry_runtime.launcher_available(store.get("registry_agent", identifier))


@pytest.mark.parametrize("invalid", ["../escape", "C:/outside.exe", "/tmp/outside", "bundle/../../bad", "..\\outside"])
def test_binary_install_refuses_unsafe_archive_members(tmp_path, monkeypatch, invalid):
    payload = archive([("bundle/agent", "ok"), (invalid, "error")])
    item = agent("1.0.0", payload)
    plan, _ = install.select_distribution(item, install.platform_target())
    monkeypatch.setattr(install, "open_download", lambda url: io.BytesIO(payload))
    with pytest.raises(ValueError, match="outside|unsupported|invalid"):
        install.prepare(tmp_path / "registry-agents", item, plan)
    assert list((tmp_path / "registry-agents").iterdir()) == []


def test_archive_integrity_internal_links_and_exec_modes(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path in ("bin/agent", "bin/helper"):
            record = tarfile.TarInfo(path)
            record.size = 1
            record.mode = 0o755
            tar.addfile(record, io.BytesIO(b"x"))
        link = tarfile.TarInfo("root-link")
        link.type = tarfile.SYMTYPE
        link.linkname = "bin/agent"
        tar.addfile(link)
    raw = buf.getvalue()
    if os.name != "nt":
        item = agent("1.0.0", raw)
        options = item["distribution"]["binary"][install.platform_target()]
        options.update(cmd="./root-link", archive="https://example.test/agent.tar.gz")
        plan, _ = install.select_distribution(item, install.platform_target())
        monkeypatch.setattr(install, "open_download", lambda url: io.BytesIO(raw))
        result = install.prepare(tmp_path, item, plan)
        entry = Path(result["path"])
        assert entry.read_bytes() == b"x" and os.access(entry.parent / "helper", os.X_OK)
        plan["sha256"] = "0" * 64
        with pytest.raises(ValueError, match="SHA-256"):
            install.prepare(tmp_path, item, plan)
    sym = zipfile.ZipInfo("x")
    sym.create_system = 3
    sym.external_attr = (stat.S_IFLNK | 0o777) << 16
    bad = archive([("bundle/agent", b"x"), (sym, "../outside")])
    item = agent("1.0.0", bad)
    plan, _ = install.select_distribution(item, install.platform_target())
    monkeypatch.setattr(install, "open_download", lambda url: io.BytesIO(bad))
    with pytest.raises(ValueError, match="outside"):
        install.prepare(tmp_path, item, plan)


def test_distribution_fallback_and_package_pins(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "command_path", lambda name: str(tmp_path / name))
    monkeypatch.setattr(install.agent_runtime, "node", lambda: str(tmp_path / "node"))
    item = {"id": "new", "name": "New", "version": "2.0.0", "distribution": {
        "binary": {"linux-x86_64": {"archive":"https://example.test/pkg.zip", "cmd":"./agent"}},
        "npx": {"package":"@scope/work@2.0.0", "args":["--acp"]},
        "uvx": {"package": "python-agent@2.0.0"},
    }}
    assert install.select_distribution(item, "linux-x86_64")[0]["kind"] == "binary"
    plan, _ = install.select_distribution(item, "linux-x86_64-musl")
    assert (plan["kind"], plan["source"]) == ("npx", "@scope/work@2.0.0")
    item["distribution"]["npx"]["package"] = "@scope/work@1.0.0"
    assert install.select_distribution(item, "unknown")[0]["source"] == "python-agent==2.0.0"
    item["distribution"]["uvx"]["package"] = "https://example.test/install"
    assert install.select_distribution(item, "unknown")[0] is None


def test_npm_package_can_launch_with_its_registry_arguments(tmp_path, monkeypatch):
    import subprocess
    if not install.command_path("npm") or not install.agent_runtime.node():
        pytest.skip("Node.js and npm are required for the local package-manager test.")
    local = tmp_path / "local.tgz"
    meta = {"name": "@fixture/local-agent", "version": "1.0.0", "bin": {"entry": "cli.js"}}
    files = {"package.json": json.dumps(meta).encode(), "cli.js": b'#!/usr/bin/env node\nconsole.log(process.argv[2])\n'}
    with tarfile.open(local, "w:gz") as package:
        for name, content in files.items():
            member = tarfile.TarInfo("package/" + name)
            member.size = len(content)
            member.mode = 0o755
            package.addfile(member, io.BytesIO(content))
    install_process = install.install_process
    def use_local_package(argv, cwd):
        assert argv[-1] == "@fixture/local-agent@1.0.0"
        install_process([*argv[:-1], str(local)], cwd, {
            "npm_config_cache": str(tmp_path / "cache"), "npm_config_offline": "true",
        })
    monkeypatch.setattr(install, "install_process", use_local_package)
    entry = {"id": "fixture", "name": "Fixture", "version": "1.0.0", "distribution": {
        "npx": {"package": "@fixture/local-agent@1.0.0", "args": ["--acp"]}}}
    plan, _ = install.select_distribution(entry, install.platform_target())
    registered = install.prepare(tmp_path / "installed", entry, plan)
    assert subprocess.check_output([registered["path"], *registered["argv"]], text=True).strip() == "--acp"
    assert registered["source"] == "@fixture/local-agent@1.0.0"


def test_uv_package_uses_private_tools_directory_and_declared_env(tmp_path, monkeypatch):
    import subprocess
    import sys
    if not install.command_path("uv"):
        pytest.skip("uv is required for the local package-manager test.")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    meta = "fixture_agent-1.0.0.dist-info/"
    files = {
        "fixture_agent.py": "import os,sys\ndef main():print(sys.argv[1],os.environ['DEMO_MODE'])\n",
        meta + "METADATA": "Metadata-Version: 2.1\nName: fixture-agent\nVersion: 1.0.0\n",
        meta + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        meta + "entry_points.txt": "[console_scripts]\nfixture-agent = fixture_agent:main\n",
    }
    record = meta + "RECORD"
    files[record] = "".join(name + ",,\n" for name in [*files, record])
    (wheels / "fixture_agent-1.0.0-py3-none-any.whl").write_bytes(archive(files.items()))
    environment = {**install.shell_environment(), "UV_NO_INDEX": "true", "UV_FIND_LINKS": str(wheels),
                   "UV_CACHE_DIR": str(tmp_path / "cache"), "UV_PYTHON_DOWNLOADS": "never", "UV_PYTHON": sys.executable}
    monkeypatch.setattr(install, "shell_environment", lambda: environment.copy())
    install_process = install.install_process
    def use_local_index(argv, cwd, overrides):
        install_process([*argv[:-1], "--offline", "--no-index", "--find-links", str(wheels), argv[-1]], cwd, overrides)
    monkeypatch.setattr(install, "install_process", use_local_index)
    entry = {"id": "fixture", "name": "Fixture", "version": "1.0.0", "distribution": {
        "uvx": {"package": "fixture-agent==1.0.0", "args": ["serve"], "env": {"DEMO_MODE":"on"}}}}
    plan, _ = install.select_distribution(entry, install.platform_target())
    registered = install.prepare(tmp_path / "installed", entry, plan)
    assert Path(registered["path"]).is_relative_to(registered["install_dir"])
    assert subprocess.check_output([registered["path"], *registered["argv"]],
                                   env={**environment, **registered["env"]}, text=True).strip() == "serve on"
