import io
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
from argparse import Namespace
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from chaathans import cli, host_updates, maintenance
from chaathans.api import create_app
from chaathans.store import Store
from test_core_api import Runtime, client, eventually, post


def test_check_only_reads_stable_pypi_metadata_without_opening_a_workspace(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(host_updates, "__version__", "1.9.9")
    monkeypatch.setattr(sys, "argv", ["chaathans", "upgrade", "--check", "--data-dir", str(tmp_path / "unused")])
    info = {"name": "chaathans", "version": "1.10.0", "yanked": False}

    def read(request, timeout):
        assert request.full_url == "https://pypi.org/pypi/chaathans/json" and timeout <= 10
        return io.BytesIO(json.dumps({"info": info}).encode())

    monkeypatch.setattr(host_updates, "urlopen", read)
    cli.main()
    assert "Update available" in capsys.readouterr().out
    for change in ({"name": "unrelated"}, {"version": "2.0.0rc1"}, {"version": "1.1.0\n"}, {"yanked": True}):
        original = info.copy()
        info.update(change)
        with pytest.raises(SystemExit) as stopped:
            cli.main()
        assert stopped.value.code == 1 and "Could not verify" in capsys.readouterr().err
        info.update(original)
    info["version"] = "1.9.8"
    cli.main()
    assert "No newer stable release" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_automatic_checks_are_batched_cached_and_opt_out_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(host_updates, "installation", lambda: "uv-tool")
    monkeypatch.setattr(host_updates, "__version__", "0.1.0")
    calls = []
    release = threading.Event()

    def read():
        calls.append(1)
        release.wait(5)
        return "0.1.1"

    monkeypatch.setattr(host_updates, "latest_release", read)
    with client(tmp_path) as http:
        first = http.get("/api/state").json()["host_update"]
        assert first["automatic"] and not first["available"]
        eventually(lambda: calls)
        assert http.get("/api/state").status_code == 200
        release.set()
        eventually(lambda: http.get("/api/state").json()["host_update"]["available"])
        assert len(calls) == 1
    with client(tmp_path) as http:
        assert http.get("/api/state").json()["host_update"]["latest"] == "0.1.1"
        assert http.post("/api/host/updates/automatic", json={"enabled": "false"}).status_code == 422
        store = http.app.state.host.store
        report = store.setting("host-release", {})
        report["checked_at"] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        store.set_setting("host-release", report)
        http.get("/api/state")
        eventually(lambda: len(calls) == 2)
        assert not post(http, "/host/updates/automatic", {"enabled": False})["automatic"]
    with client(tmp_path) as http:
        assert not http.get("/api/state").json()["host_update"]["automatic"]
        assert len(calls) == 2

        def offline():
            raise RuntimeError("private networking details")

        monkeypatch.setattr(host_updates, "latest_release", offline)
        report = post(http, "/host/updates/check")
        assert report["checked_at"] and report["latest"] == "0.1.1" and report["available"]
        assert report["check_failed"]
        assert "private networking details" not in str(report)
    with client(tmp_path) as http:
        assert http.get("/api/state").json()["host_update"]["available"]
        monkeypatch.setattr(host_updates, "latest_release", lambda: "0.1.0")
        report = post(http, "/host/updates/check")
        assert not report["available"] and report["latest"] == "0.1.0" and not report["check_failed"]


def test_checkout_without_installed_metadata(tmp_path, monkeypatch):
    from importlib.metadata import PackageNotFoundError

    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(host_updates, "distribution", missing)
    with client(tmp_path) as http:
        update = http.get("/api/state").json()["host_update"]
        assert update["installation"] == "source" and not update["automatic"]
        assert "command" not in update


def test_python_checks_require_authentication_and_are_disabled_for_desktop(tmp_path):
    app = create_app(tmp_path, "token", runtime=Runtime(), desktop_child=True)
    with TestClient(app, base_url="http://127.0.0.1", headers={"authorization": "Bearer token"}) as http:
        assert "host_update" not in http.get("/api/state").json()
        assert http.post("/api/host/updates/check").status_code in (404, 405)
    with client(tmp_path) as http:
        http.headers.clear()
        assert http.post("/api/host/updates/check").status_code == 401
        assert http.post("/api/host/updates/automatic", json={"enabled": True}).status_code == 401


def test_upgrade_locks_and_backs_up_then_refreshes_adapters_with_the_new_package(tmp_path, monkeypatch):
    args = Namespace(check=False, data_dir=tmp_path)
    monkeypatch.setattr(host_updates, "installation", lambda: "uv-tool")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "tools" / "chaathans"))
    monkeypatch.delenv("CHAATHANS_AGENTS_DIR", raising=False)
    monkeypatch.setattr(maintenance, "adapters_ready", lambda path: True)
    calls = []

    def inspect(argv, **kwargs):
        if argv == ["uv", "tool", "dir", "--bin"]:
            return str(tmp_path / "bin")
        if argv == ["uv", "tool", "dir"]:
            return str(tmp_path / "tools")
        assert argv == [sys.executable, "-I", "-m", "chaathans", "--version"]
        return "0.1.1"

    def run(argv):
        with pytest.raises(RuntimeError, match="Another Chaathans host"):
            Store(tmp_path)
        [snapshot] = (tmp_path / "backups").glob("*.sqlite3")
        with closing(sqlite3.connect(snapshot)) as db:
            assert db.execute("SELECT data FROM settings WHERE id='example'").fetchone()[0] == '"kept"'
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "check_output", inspect)
    monkeypatch.setattr(subprocess, "run", run)
    with closing(Store(tmp_path)) as store:
        store.set_setting("example", "kept")
        with pytest.raises(RuntimeError, match="Another Chaathans host"):
            maintenance.upgrade(args)
        assert not calls
    maintenance.upgrade(args)
    assert calls == [["uv", "tool", "upgrade", "chaathans>=" + maintenance.__version__],
                     [sys.executable, "-I", "-m", "chaathans", "agents", "install"]]


@pytest.mark.parametrize("kind", ["uv", "pip", "uv-tool", "pipx", "source", "project", "wheel", "uv-wheel", "managed"])
def test_install_method_from_distribution_and_environment(tmp_path, monkeypatch, kind):
    prefix = tmp_path / {"project": ".venv", "uv-tool": "chaathans", "uv-wheel": "chaathans"}.get(kind, "env")
    site = prefix / "site-packages"
    metadata = site / "chaathans-1.0.0.dist-info"
    metadata.mkdir(parents=True)
    (metadata / "METADATA").write_text("Name: chaathans\nVersion: 1.0.0\n")
    (metadata / "INSTALLER").write_text("uv" if kind in {"uv", "project", "uv-tool", "uv-wheel"} else "pip")
    if kind in {"uv-tool", "uv-wheel"}:
        (prefix / "uv-receipt.toml").touch()
    if kind == "pipx":
        (prefix / "pipx_metadata.json").touch()
    if kind == "project":
        (tmp_path / "uv.lock").touch()
    if kind in {"source", "wheel", "uv-wheel"}:
        origin = {"dir_info": {"editable": True}} if kind == "source" else {"archive_info": {}}
        (metadata / "direct_url.json").write_text(json.dumps(origin))
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    if kind == "managed":
        monkeypatch.setattr(sys, "base_prefix", str(prefix))
    assert host_updates.installation() == kind


def test_upgrade_refuses_other_tools_and_user_managed_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: str(tmp_path / "other-tools"))
    for kind in ("uv-tool", "source", "uv-wheel", "wheel", "managed", "project", "pipx"):
        monkeypatch.setattr(host_updates, "installation", lambda: kind)
        with pytest.raises(RuntimeError):
            maintenance.upgrade(Namespace(check=False, data_dir=tmp_path))
    assert not list(tmp_path.iterdir())


def test_doctor_reports_missing_adapters_and_does_not_require_optional_clients(tmp_path, monkeypatch, capsys):
    from chaathans import agent_runtime
    monkeypatch.setattr(agent_runtime, "agents_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_runtime, "executable", lambda _: None)
    monkeypatch.setattr(agent_runtime, "node", lambda: "node")
    monkeypatch.setattr(maintenance.shutil, "which", lambda _: "npm")
    monkeypatch.setattr(maintenance, "check_node", lambda _: "v22")
    assert not maintenance.doctor()
    assert "chaathans agents install" in capsys.readouterr().out
    for provider in ("codex", "claude"):
        path = agent_runtime.entry(provider)
        path.parent.mkdir(parents=True)
        path.touch()
    assert maintenance.doctor()


def test_adapter_setup_uses_packaged_manifest_only_and_refreshes_clients(tmp_path, monkeypatch):
    from chaathans import adapter_install, agent_runtime
    from pathlib import Path

    monkeypatch.setenv("CHAATHANS_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("CHAATHANS_AGENTS_DIR", raising=False)
    target = tmp_path / "adapters"
    monkeypatch.setattr(adapter_install, "installed_agents_directory", lambda: target)
    monkeypatch.setattr(agent_runtime, "agents_dir", lambda: target)
    calls = []

    def install():
        calls.append("install")
        for provider in ("codex", "claude"):
            path = agent_runtime.entry(provider)
            path.parent.mkdir(parents=True)
            path.touch()

    monkeypatch.setattr(adapter_install, "install", install)
    runtime = Runtime()
    runtime.refresh_providers = lambda: calls.append("refresh") or runtime.providers()
    with client(tmp_path, runtime) as http:
        route = "/api/host/adapters/install"
        assert http.post(route).status_code == 409  # A checkout has no embedded manifest.
        monkeypatch.setattr(adapter_install, "manifest_directory",
                            lambda: Path(adapter_install.__file__).with_name("adapter-manifest"))
        assert http.get("/api/host/adapters").json() == {"managed": True, "ready": False}
        assert http.post(route, headers={"authorization": ""}).status_code == 401
        monkeypatch.setenv("CHAATHANS_AGENTS_DIR", str(target))
        assert http.post(route).status_code == 409
        assert not calls
        monkeypatch.delenv("CHAATHANS_AGENTS_DIR")
        assert http.post(route, json={}).json()["ready"]
        assert calls == ["install", "refresh"]


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("pwsh"), reason="Requires PowerShell on Windows")
def test_powershell_upgrade_paths_with_smart_quotes_are_single_arguments(tmp_path, monkeypatch):
    executable = str(tmp_path / "O’Brien & Sons" / "python.exe")
    folder = tmp_path / "Team‘s ‚archive‛; Bob's $data"
    monkeypatch.setattr(sys, "executable", executable)
    command = host_updates.upgrade_steps("pip", folder)["command"]
    # Parse the actual command without executing any part of it.
    parser = r"""
        [Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        $statement = [Console]::In.ReadToEnd()
        $errors = $null
        $ast = [System.Management.Automation.Language.Parser]::ParseInput($statement,[ref]$null,[ref]$errors)
        if ($errors.Count -or $ast.EndBlock.Statements.Count -ne 1) { exit 1 }
        $argsList = $ast.EndBlock.Statements[0].PipelineElements[0].CommandElements
        @($argsList[0].Value, $argsList[-1].Value) | ConvertTo-Json -Compress
    """
    paths = subprocess.check_output(["pwsh", "-NoProfile", "-NonInteractive", "-Command", parser],
                                    input=command, text=True, encoding="utf-8", timeout=20)
    assert json.loads(paths) == [executable, str(folder)]


def test_custom_workspace_upgrade_steps_keep_the_path_as_one_argument(tmp_path, monkeypatch):
    import shlex

    monkeypatch.setattr(host_updates, "installation", lambda: "uv-tool")
    monkeypatch.setattr(host_updates, "latest_release", lambda: "0.1.0")
    folder = tmp_path / "Adarsh's test & workspace"
    with client(folder) as http:
        command = http.get("/api/state").json()["host_update"]["command"]
        if sys.platform == "win32":
            assert command == ("& '" + sys.executable.replace("'", "''") + "' -I -m chaathans upgrade --data-dir '"
                               + str(folder.resolve()).replace("'", "''") + "'")
        else:
            assert shlex.split(command) == ["chaathans", "upgrade", "--data-dir", str(folder.resolve())]


def test_failed_upgrade_keeps_backup_and_releases_workspace_without_installing_adapters(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "env"))
    with closing(Store(tmp_path)) as store:
        store.set_setting("important", "saved")
    monkeypatch.setattr(host_updates, "installation", lambda: "uv")
    calls = []

    def fail(argv):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="package manager"):
        maintenance.upgrade(Namespace(check=False, data_dir=tmp_path))
    assert len(calls) == 1 and sys.executable in calls[0]
    assert list((tmp_path / "backups").glob("*.sqlite3"))
    with closing(Store(tmp_path)) as store:
        assert store.setting("important", None) == "saved"
