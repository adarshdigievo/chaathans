import asyncio
import json
import sys
import tomllib

import pytest

from chaathans import acp_codex, agent_runtime


def prepare(tmp_path, provider, **kwargs):
    project = tmp_path / "project"
    directory = tmp_path / "session"
    project.mkdir(exist_ok=True)
    (directory / "workspace-proposals").mkdir(parents=True, exist_ok=True)
    return agent_runtime.prepare(
        provider, directory, sys.executable, project,
        kwargs.pop("background", False), kwargs.pop("review", False),
        {"native_owner_tools": True, "native_web_search": True, **kwargs},
    )


@pytest.mark.parametrize("mode", ["auto", "ask", "full"])
def test_claude_owner_inherits_native_tools_and_user_settings(tmp_path, mode):
    _, setup = prepare(tmp_path, "claude", permission_mode=mode,
                       skills=[{"name": "fixture", "instructions": "Read the fixture."}])
    opts = setup["_meta"]["claudeCode"]["options"]
    assert "tools" not in opts and "restricted" not in opts["extraArgs"]
    assert "disable-slash-commands" not in opts["extraArgs"] and opts["plugins"]
    assert opts["settingSources"] == ["user"] and opts["strictMcpConfig"]
    assert opts["allowDangerouslySkipPermissions"] == (mode == "full")
    assert opts["allowedTools"] == [f"mcp__{s['name']}__*" for s in setup["mcpServers"]]
    if mode == "ask":
        assert {"Write", "Bash", "Edit"} <= set(opts["settings"]["permissions"]["ask"])


@pytest.mark.parametrize("constrained", [{"review": True}, {"background": True}, {"review_edits": True}])
def test_claude_constrained_jobs_keep_their_tool_catalog(tmp_path, constrained):
    _, setup = prepare(tmp_path, "claude", **constrained)
    opts = setup["_meta"]["claudeCode"]["options"]
    assert "Agent" not in opts["tools"] and "WebFetch" not in opts["tools"]
    assert opts["settingSources"] == [] and "restricted" in opts["extraArgs"]


@pytest.mark.parametrize("protected", [True, False])
def test_codex_preserves_native_feature_choices_only_in_owner_workspace(tmp_path, monkeypatch, protected):
    personal = tmp_path / "personal"
    personal.mkdir()
    (personal / "config.toml").write_text('web_search = "cached"\n[features]\nmulti_agent = false\ngoals = false\n'
                                          '[mcp_servers.other]\ncommand = "never-launch"\n')
    monkeypatch.setenv("CODEX_HOME", str(personal))
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    if protected:
        local = tmp_path / "project" / ".codex"
        local.mkdir(parents=True)
        (local / "config.toml").write_text('approval_policy = "never"')
    env, spec = prepare(tmp_path, "codex")
    assert (spec["cwd"] == str(tmp_path / "project")) != protected
    cfg = tomllib.loads((tmp_path / "session" / "codex" / "config.toml").read_text())
    assert not acp_codex.goals_enabled(tmp_path / "session" / "codex")
    assert cfg["features"]["multi_agent"] is False
    assert cfg["features"]["request_permissions_tool"] is (not protected)
    assert cfg["permissions"][acp_codex.PROFILE]["network"] == {"enabled": False}
    assert "other" not in cfg["mcp_servers"] and env["INITIAL_AGENT_MODE"] == acp_codex.MODE
    if protected:
        assert cfg["features"]["view_image"] is False
    else:
        assert "view_image" not in cfg["features"] and cfg["web_search"] == "cached"
        assert cfg["approval_policy"] == "on-request" and cfg["approvals_reviewer"] == "auto_review"


def test_codex_respects_an_owner_who_disables_permission_requests(tmp_path, monkeypatch):
    personal = tmp_path / "personal"
    personal.mkdir()
    (personal / "config.toml").write_text("[features]\nrequest_permissions_tool = false\n")
    monkeypatch.setenv("CODEX_HOME", str(personal))
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    prepare(tmp_path, "codex")
    cfg = tomllib.loads((tmp_path / "session/codex/config.toml").read_text())
    assert cfg["features"]["request_permissions_tool"] is False
    assert cfg["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False


def test_codex_ask_keeps_owner_review_and_a_read_only_project(tmp_path, monkeypatch):
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    env, _ = prepare(tmp_path, "codex", permission_mode="ask")
    cfg = tomllib.loads((tmp_path / "session/codex/config.toml").read_text())
    profile = cfg["permissions"][acp_codex.PROFILE]
    assert env["INITIAL_AGENT_MODE"] == acp_codex.MODE
    assert cfg["approval_policy"] == "on-request" and cfg["approvals_reviewer"] == "user"
    assert profile["filesystem"][":workspace_roots"]["."] == "read"
    assert profile["network"]["enabled"] is False


def test_codex_disposable_experiment_can_dispatch_mcp_from_read_only_cwd(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_runtime.experiment_shell, "supported", lambda: True)
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    _, setup = prepare(tmp_path, "codex", background=True, maintainer_experiment=True)
    directory = tmp_path / "session"
    cfg = tomllib.loads((directory / "codex" / "config.toml").read_text())
    assert setup["cwd"] == str(directory / "experiment-agent")
    flags = cfg["features"]
    assert flags.get("code_mode_host") is not False and flags.get("code_mode") is not False
    assert flags["shell_tool"] is False and flags["unified_exec"] is False
    assert cfg["permissions"][acp_codex.PROFILE]["filesystem"][":workspace_roots"]["."] == "read"
    assert cfg["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False
    server = cfg["mcp_servers"]["chaathans-workspace"]
    assert server["default_tools_approval_mode"] == "approve" and server["tool_timeout_sec"] >= 120


@pytest.mark.parametrize("provider", ["claude", "codex", "copilot"])
def test_native_approval_shows_upstream_arguments_and_limits_owner_decision(tmp_path, provider):
    async def scenario():
        session = agent_runtime.Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work = "owner", tmp_path
        forms = []

        async def ask(form):
            forms.append(form)
            return {"option": "once"}

        async def emit(_):
            pass

        session.ask, session.emit = ask, emit
        call = {"toolCallId": "test", "name": "WebFetch", "kind": "fetch", "title": "Fetch example",
                "rawInput": {"url": "https://example.com", "prompt": "Read the title"}}
        request = {"sessionId": session.id, "toolCall": call, "options": [
            {"optionId": "always", "kind": "allow_always"}, {"optionId": "once", "kind": "allow_once"},
            {"optionId": "deny", "kind": "reject_once"}]}
        result = await session.handle("session/request_permission", request)
        assert result["outcome"] == {"outcome": "selected", "optionId": "once"}
        assert json.loads(forms[0]["tool"]["input"]) == call["rawInput"]
        assert forms[0]["requestedSchema"]["properties"]["option"]["enum"] == ["once", "deny"]
        denied = {"outcome": {"outcome": "cancelled"}}
        call["rawInput"] = {"Authorization": "Bearer harmlessFakeFixtureValue"}
        assert await session.handle("session/request_permission", request) == denied
        call["rawInput"] = {"url": "https://example.com"}
        session.background = True
        assert await session.handle("session/request_permission", request) == denied
        assert len(forms) == 1

    asyncio.run(scenario())


def test_live_command_updates_respect_native_mode_and_goal_availability(tmp_path):
    async def scenario():
        s = agent_runtime.Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        s.id, s.work = "owner", tmp_path
        s.expected_permission = s.reported_permission = acp_codex.MODE
        s.goal_command = False
        cancellations = []

        class Connection:
            prompt_open = True

            async def send(self, message):
                cancellations.append(message)

        s.conn = Connection()

        async def update(**fields):
            await s.notify("session/update", {"sessionId": s.id, "update": fields})

        await update(sessionUpdate="available_commands_update", availableCommands=[{"name": "status"}, {"name": "goal"}])
        assert await s.native_command_blocks("/status") == [{"type": "text", "text": "/status"}]
        with pytest.raises(agent_runtime.AgentError, match="does not offer"):
            await s.native_command_blocks("/goal investigate")
        await update(sessionUpdate="config_option_update", configOptions=[{"id":"mode","currentValue":acp_codex.FULL_MODE}])
        assert cancellations == [{"method": "session/cancel", "params": {"sessionId": "owner"}}]
        with pytest.raises(agent_runtime.AgentError, match="widened"):
            await s.request_prompt([{"type": "text", "text": "another turn"}])
        with pytest.raises(agent_runtime.AgentError, match="changed its permission mode"):
            await s.native_command_blocks("/status")
        await update(sessionUpdate="current_mode_update", currentModeId=acp_codex.MODE)
        assert await s.native_command_blocks("/status")
        await update(sessionUpdate="available_commands_update", availableCommands=[])
        with pytest.raises(agent_runtime.AgentError, match="does not offer"):
            await s.native_command_blocks("/status")

    asyncio.run(scenario())
