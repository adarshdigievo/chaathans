import json
import os
import subprocess
from pathlib import Path

import pytest

from chaathans import provider_commands as commands
from chaathans.store import Problem
from test_core_api import Runtime, client


def tool(path, *, contents=""):
    if os.name == "nt" and path.name in {"gh","brew","npm","copilot","claude","codex","sudo","apt-get"}:
        path = path.with_suffix(".exe")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    path.chmod(0o755)
    return path


def fake_tools(monkeypatch, bins):
    monkeypatch.setattr(commands, "locate", bins.get)


def test_signin_actions_resolve_only_reviewed_commands_and_home(tmp_path, monkeypatch):
    gh = tool(tmp_path / "space here" / "gh")
    fake_tools(monkeypatch, {"gh": gh})
    expected = "gh auth login --hostname github.com"
    assert commands.command_info("gh.signin") == {"id":"gh.signin", "command":expected, "runnable":True}
    assert commands.resolve_command("gh.signin", expected) == ([str(gh), "auth", "login", "--hostname", "github.com"], Path.home())
    for value in ("gh auth logout", expected + " --with-token", ""):
        with pytest.raises(Problem) as exc:
            commands.resolve_command("gh.signin", value)
        assert exc.value.status == 409
    with pytest.raises(Problem) as exc:
        commands.resolve_command("custom.foo", "echo")
    assert exc.value.status == 404
    assert not commands.command_info("gh.install")["runnable"]
    fake_tools(monkeypatch, {})
    assert not commands.command_info("claude.signin")["runnable"]


def test_missing_cli_install_matches_host_and_stale_suggestion_cannot_launch(tmp_path, monkeypatch):
    brew = tool(tmp_path / "bin" / "brew")
    npm = tool(tmp_path / "bin" / "npm")
    bins = {"brew":brew, "npm":npm}
    fake_tools(monkeypatch, bins)
    monkeypatch.setattr(commands.sys, "platform", "darwin")
    assert commands.resolve_command("gh.install", "brew install gh")[0] == [str(brew), "install", "gh"]
    before = commands.command_info("claude.install")
    assert before["command"] == "brew install --cask claude-code"
    del bins["brew"]
    assert commands.command_info("claude.install")["command"] == "npm install --global @anthropic-ai/claude-code"
    with pytest.raises(Problem, match="changed"):
        commands.resolve_command("claude.install", before["command"])
    monkeypatch.setattr(commands.sys, "platform", "win32")
    bins["winget"] = tool(tmp_path / "winget.exe")
    assert commands.command_info("gh.install")["command"] == "winget install --id GitHub.cli --exact"


def test_upgrades_follow_installed_manager_and_release_channel(tmp_path, monkeypatch):
    brew = tool(tmp_path / "brew")
    npm = tool(tmp_path / "npm")
    prefix = tmp_path / "node global"
    folder = prefix / "lib/node_modules/@openai/codex"
    codex = tool(folder / "bin/codex.js")
    (folder / "package.json").write_text(json.dumps({"name":"@openai/codex", "version":"0.9.0-alpha.1"}))
    claude = tool(tmp_path / "Caskroom/claude-code@latest/2.1.0/claude")
    copilot = tool(tmp_path / "copilot")
    bins = {"brew":brew, "npm":npm, "codex":codex, "claude":claude, "copilot":copilot}
    fake_tools(monkeypatch, bins)
    assert commands.command_info("claude.update")["command"] == "brew upgrade --cask claude-code@latest"
    preview = commands.command_info("codex.update")
    expected_argv = [str(npm), "install", "--global", "--prefix", str(prefix), "@openai/codex@alpha"]
    assert commands.resolve_command("codex.update", preview["command"])[0] == expected_argv
    assert not commands.command_info("copilot.update")["runnable"]
    (folder / "package.json").write_text(json.dumps({"name":"different", "version":"9.9.9"}))
    assert not commands.command_info("codex.update")["runnable"]


def test_native_upgrade_requires_the_installed_binary_to_advertise_update(tmp_path, monkeypatch):
    codex = tool(tmp_path / "packages/standalone/releases/0.1/bin/codex")
    fake_tools(monkeypatch, {"codex":codex})
    calls = []
    def probe(argv, **kwargs):
        assert argv == [str(codex), "--help"]
        assert kwargs["stdin"] == subprocess.DEVNULL
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=b"  update        Install update\n")
    monkeypatch.setattr(commands.subprocess, "run", probe)
    assert commands.command_info("codex.update")["command"] == "codex update"
    assert commands.resolve_command("codex.update", "codex update")[0] == [str(codex), "update"]
    assert len(calls) == 1
    codex.write_text("different binary")
    monkeypatch.setattr(commands.subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=b"no update"))
    assert not commands.command_info("codex.update")["runnable"]


def test_saved_update_report_uses_current_installation_commands(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAATHANS_AGENT_UPDATE_CHECKS", "0")
    fake_tools(monkeypatch, {"brew":tool(tmp_path / "brew"), "claude":tool(tmp_path / "Caskroom/claude-code/1.2.3/claude")})
    stored = {"checked_at":"2023-01-01T00:00:00+00:00", "agents":[{"provider":"claude", "status":"update_available"}]}
    with client(tmp_path / "profile", Runtime()) as http:
        store = http.app.state.host.store
        store.set_setting("agent-release-report", stored)
        row = http.get("/api/agents/updates").json()["agents"][0]
        assert row["update_action"]["command"] == "brew upgrade --cask claude-code"
        assert store.setting("agent-release-report", {}) == stored


@pytest.mark.parametrize("provider", ["codex", "claude", "copilot", "npm"])
def test_windows_npm_launchers_bind_package_entrypoint(tmp_path, provider, monkeypatch):
    shim = tool(tmp_path / "bin" / (provider + ".cmd"))
    node = tool(tmp_path / "node.exe")
    package = commands.PACKAGES.get(provider, provider)
    directory = shim.parent / "node_modules" / package
    script = tool(directory / "dist/tool.js")
    manifest = directory / "package.json"
    manifest.write_text(json.dumps({"name":package, "bin":{provider:"dist/tool.js"}}))
    fake_tools(monkeypatch, {"node":node})
    monkeypatch.setattr("chaathans.copilot_adapter.native_binary", lambda cli:None)
    assert commands.windows_argv(provider, shim) == [str(node), str(script)]
    binary = tool(directory / "dist/tool.exe")
    manifest.write_text(json.dumps({"name":package, "bin":"dist/tool.exe"}))
    assert commands.windows_argv(provider, shim) == [str(binary)]
    manifest.write_text(json.dumps({"name":package, "bin":str(node)}))
    assert commands.windows_argv(provider, shim) == []
    manifest.write_text(json.dumps({"name":"other", "bin":"dist/tool.js"}))
    assert commands.windows_argv(provider, shim) == []


def test_linuxbrew_and_npm_install_and_linux_gh(tmp_path, monkeypatch):
    bins = {"brew":tool(tmp_path / "brew"), "npm":tool(tmp_path / "npm")}
    fake_tools(monkeypatch, bins)
    monkeypatch.setattr(commands.sys, "platform", "linux")
    assert commands.command_info("codex.install")["command"] == "npm install --global @openai/codex"
    assert commands.command_info("gh.install")["command"] == "brew install gh"
    del bins["brew"]
    bins.update({"apt-get":tool(tmp_path / "apt-get"), "sudo":tool(tmp_path / "sudo")})
    monkeypatch.setattr(commands.os, "geteuid", lambda:1000, raising=False)
    assert commands.resolve_command("gh.install", "sudo apt-get install gh")[0] == [str(bins["sudo"]), str(bins["apt-get"]), "install", "gh"]


@pytest.mark.skipif(os.name == "nt", reason="Homebrew executable layout")
def test_homebrew_upgrade_targets_the_prefix_owning_the_active_cli(tmp_path, monkeypatch):
    prefix = tmp_path / "Intel Homebrew"
    own = tool(prefix / "bin/brew")
    other = tool(tmp_path / "arm64/bin/brew")
    cli = tool(prefix / "Caskroom/codex/0.2/codex")
    fake_tools(monkeypatch, {"codex": cli, "brew": other})
    action = commands.command_info("codex.update")
    assert str(own) in action["command"]
    assert commands.resolve_command(action["id"], action["command"])[0] == [str(own), "upgrade", "--cask", "codex"]


def test_new_signin_action_and_check_are_available_before_any_success(tmp_path, monkeypatch):
    from test_provider_signin import LoginRuntime

    fake_tools(monkeypatch, {"codex":tool(tmp_path / "bin/codex")})
    runtime = LoginRuntime()
    with client(tmp_path / "profile", runtime) as http:
        row = http.get("/api/providers").json()[0]
        assert "auth_recovery" not in row
        assert row["signin_action"] == {"id":"codex.signin", "command":"codex login", "runnable":True}
        runtime.status = "ready"
        assert http.post("/api/providers/codex/check-sign-in", json={}).json() == {"connected":True}
        assert "signin_action" not in http.get("/api/providers").json()[0]
