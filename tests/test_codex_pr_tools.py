import os
import tomllib
from pathlib import Path

import pytest

from chaathans import acp_codex


@pytest.mark.parametrize("layout", ["codex-path", "path", "npm", "missing", "outside"])
def test_background_search_uses_only_ripgrep_from_selected_codex_release(tmp_path, monkeypatch, layout):
    release = tmp_path / "installed" / "release"
    name = "rg.exe" if os.name == "nt" else "rg"
    cli = release / "bin" / ("codex.exe" if os.name == "nt" else "codex")
    if layout == "npm":
        monkeypatch.setattr(acp_codex.sys, "platform", "darwin")
        monkeypatch.setattr(acp_codex.platform, "machine", lambda: "arm64")
        scope = tmp_path / "node_modules/@openai"
        cli = scope / "codex/bin/codex.js"
        release = scope / "codex-darwin-arm64/vendor/aarch64-apple-darwin"
    cli.parent.mkdir(parents=True)
    cli.touch(mode=0o755)
    rg = release / ("path" if layout == "path" else "codex-path") / name
    rg.parent.mkdir(parents=True)
    if layout == "outside":
        if os.name == "nt":
            pytest.skip("Symlinks may require Developer Mode on Windows")
        ambient = tmp_path / name
        ambient.touch(mode=0o755)
        rg.symlink_to(ambient)
    elif layout != "missing":
        rg.touch(mode=0o755)
    home = tmp_path / "session/codex"
    home.mkdir(parents=True)
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kw: True)
    acp_codex.configure(cli, home, {}, review=False)
    cfg = tomllib.loads((home / "config.toml").read_text())
    fs = cfg["permissions"][acp_codex.PROFILE]["filesystem"]
    path = cfg["shell_environment_policy"]["set"]["PATH"].split(os.pathsep)
    if layout in {"codex-path", "path", "npm"}:
        assert str(rg.parent) in path and fs[str(rg)] == "read"
    else:
        assert str(rg.parent) not in path and str(rg.resolve()) not in fs
    assert str(rg.parent) not in fs and str(release) not in fs
    assert cfg["permissions"][acp_codex.PROFILE]["network"] == {"enabled":False}


def test_pr_test_timeout_uses_authorized_capability_on_launch(tmp_path, monkeypatch):
    home = tmp_path / "codex"
    home.mkdir()
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kw: True)
    server = {"name":"chaathans-workspace", "command":"fixture"}
    def settings(enabled):
        acp_codex.configure(Path("/fake/codex"),home,{},review=False,servers=[(server,False)],pr_tests=enabled)
        return tomllib.loads((home/"config.toml").read_text())["mcp_servers"]["chaathans-workspace"]
    assert settings(True)["tool_timeout_sec"] == acp_codex.TOOL_TIMEOUT_SECONDS
    markers = tmp_path / "workspace-proposals"
    markers.mkdir()
    (markers / "pr-tests-capable").touch()
    assert "tool_timeout_sec" not in settings(False)
