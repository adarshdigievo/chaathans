"""Exercise real console launchers and package managers against an offline wheel directory."""

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import chaathans


def wheel(directory, version):
    source = Path(chaathans.__file__).parent
    info = f"chaathans-{version}.dist-info"
    with zipfile.ZipFile(directory / f"chaathans-{version}-py3-none-any.whl", "w") as package:
        for name in ("__init__", "__main__", "cli", "maintenance", "host_updates", "store", "adapter_install"):
            package.write(source / f"{name}.py", f"chaathans/{name}.py")
        package.writestr("chaathans/adapter-manifest/package-lock.json", "{}")
        package.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: chaathans\nVersion: {version}\n")
        package.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        package.writestr(f"{info}/entry_points.txt", "[console_scripts]\nchaathans = chaathans.cli:main\n")
        package.writestr(f"{info}/RECORD", "".join(f"{name},,\n" for name in [*package.namelist(), f"{info}/RECORD"]))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows locks running console launchers")
@pytest.mark.parametrize("installer", ["uv-tool", "uv", "pip"])
def test_upgrade_running_launcher(tmp_path, installer):
    if installer != "pip" and not shutil.which("uv"):
        pytest.skip("uv not installed")
    index = tmp_path / "wheels"
    index.mkdir()
    wheel(index, "1.0.0")
    data = tmp_path / "workspace"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CHAATHANS_", "UV_", "PIP_", "PYTHON", "VIRTUAL_ENV"))}
    env.update(UV_TOOL_DIR=str(tmp_path / "tools"), UV_TOOL_BIN_DIR=str(tmp_path / "bin"),
               UV_CACHE_DIR=str(tmp_path / "cache"), UV_NO_INDEX="1", UV_FIND_LINKS=str(index),
               UV_PYTHON=sys.executable, UV_OFFLINE="1", PIP_NO_INDEX="1", PIP_FIND_LINKS=str(index),
               PIP_CONFIG_FILE=os.devnull, CHAATHANS_DATA_DIR=str(data), PYTHONUTF8="1")

    def run(*args):
        result = subprocess.run(args, env=env, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout

    if installer == "uv-tool":
        run("uv", "tool", "install", "chaathans")
        prefix = tmp_path / "tools/chaathans"
        exe = tmp_path / "bin/chaathans.exe"
    else:
        prefix = tmp_path / "env"
        python = prefix / "Scripts/python.exe"
        exe = prefix / "Scripts/chaathans.exe"
        if installer == "pip":
            run(sys.executable, "-m", "venv", prefix)
            run(python, "-m", "pip", "install", "chaathans")
        else:
            run("uv", "venv", prefix)
            run("uv", "pip", "install", "--python", python, "chaathans")
    adapters = data / "agents" / hashlib.sha256(b"{}").hexdigest()[:20] / "node_modules/@agentclientprotocol"
    for name in ("claude-agent-acp", "codex-acp"):
        entry = adapters / name / "dist/index.js"
        entry.parent.mkdir(parents=True)
        entry.touch()
    assert run(exe, "--version").strip() == "1.0.0"
    wheel(index, "1.1.0")
    # A second holder prevents replacing the launcher. No package files may
    # be uninstalled and no background upgrade may outlive the failed call.
    module = [prefix / "Scripts/python.exe", "-I", "-m", "chaathans"]
    with exe.open("rb"):
        for command in ([exe], module):
            blocked = subprocess.run([*command, "upgrade"], env=env, cwd=tmp_path, capture_output=True, timeout=60)
            assert blocked.returncode != 0
            assert b"chaathans.exe" in blocked.stderr
    assert run(exe, "--version").strip() == "1.0.0"
    direct = subprocess.run([exe, "upgrade"], env=env, cwd=tmp_path, capture_output=True, timeout=60)
    assert direct.returncode != 0 and b"PowerShell" in direct.stderr and b"-I -m chaathans upgrade" in direct.stderr
    output = run(*module, "upgrade")
    assert "Restart chaathans serve" in output and "Installed ACP adapters" in output
    assert run(exe, "--version").strip() == "1.1.0"
    assert "still at 1.1.0" in run(*module, "upgrade")
    assert run(exe, "--version").strip() == "1.1.0"
