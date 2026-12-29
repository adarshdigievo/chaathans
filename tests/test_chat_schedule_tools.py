import asyncio
import sys
import tomllib

import pytest

from chaathans import acp_codex, agent_runtime, serpapi_plugin
from chaathans.native_extensions import record_proposal
from test_core_api import client, post


def test_research_proposal_belongs_to_its_one_off_chat_and_requires_approval(tmp_path):
    with client(tmp_path / "state") as http:
        store = http.app.state.host.store
        chat = post(http, "/chats", {"title": "Competitor research"})
        other = post(http, "/chats", {"title": "Unrelated"})
        run = {"origin": "user", "project_id": None, "chat_id": chat["id"], "id": "writer"}
        args = {"kind": "schedule", "name": "Weekly competitor report", "cron": "0 9 * * 1",
                "timezone": "Asia/Kolkata", "prompt": "Compare Acme and Northwind pricing with a link for each change."}

        def propose(**changes):
            return record_proposal(store, run, {"tool": "propose_watch", "arguments": {**args, **changes}})

        assert "error" in propose(kind="local", path="some-file.txt")
        assert "error" in propose(chat_id=other["id"])
        assert "error" in propose(project_id="another-project")
        denied = propose()["approval_id"]
        assert store.get("approval", denied)["value"]["chat_id"] == chat["id"]
        post(http, f"/approvals/{denied}/reject")
        assert not store.items("watch")
        run["id"] = "next-writer"
        draft = propose()["approval_id"]
        assert propose()["approval_id"] == draft
        assert not store.items("watch")
        approved = post(http, f"/approvals/{draft}/approve")
        assert post(http, f"/approvals/{draft}/approve")["watch_id"] == approved["watch_id"]
        watch, = store.items("watch")
        assert watch["id"] == approved["watch_id"] and watch["chat_id"] == chat["id"]
        assert watch.get("project_id") is None
        assert (watch["cron"], watch["timezone"], watch["prompt"]) == (args["cron"], args["timezone"], args["prompt"])

        run["id"] = "writer-before-move"
        pending = propose(name="Monthly comparison")["approval_id"]
        folder = tmp_path / "project"
        folder.mkdir()
        project = post(http, "/projects", {"path": str(folder)})
        http.patch("/api/chats/" + chat["id"], json={"project_id": project["id"]}).raise_for_status()
        assert http.post(f"/api/approvals/{pending}/approve").status_code == 409
        assert store.get("approval", pending)["status"] == "stale"
        assert len(store.items("watch")) == 1


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_scheduled_research_exposes_native_web_tools_and_the_configured_search_service(tmp_path, monkeypatch, provider):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    monkeypatch.setattr(serpapi_plugin, "load_key", lambda ref, storage: "synthetic-secret")
    builtin = {"name": serpapi_plugin.NAME, "url": serpapi_plugin.ENDPOINT, "type": "http",
               "_serpapi_ref": "receipt", "_serpapi_storage": "session"}
    other = {"name": "other", "type": "http", "url": "https://example.invalid/mcp"}
    for enabled in (False, True):
        session = tmp_path / str(enabled)
        env, setup = agent_runtime.prepare(provider, session, sys.executable, root, True, False, {
            "scheduled_research": enabled, "scheduled_serpapi": builtin, "mcp_servers": [other],
            "skills": [{"name": "ignore", "instructions": "Irrelevant"}], "native_shell": True,
        })
        if provider == "codex":
            config = tomllib.loads((session / "codex/config.toml").read_text())
            assert config["web_search"] == ("live" if enabled else "disabled")
            assert config["permissions"][acp_codex.PROFILE]["network"] == {"enabled": False}
            servers = config["mcp_servers"]
            assert (serpapi_plugin.NAME in servers) is enabled and "other" not in servers
            if enabled:
                search = servers[serpapi_plugin.NAME]
                assert search["url"] == serpapi_plugin.ENDPOINT and search["enabled_tools"] == ["search"]
                assert env[search["bearer_token_env_var"]] == "synthetic-secret"
                assert search["default_tools_approval_mode"] == "approve"
                assert config["shell_environment_policy"]["inherit"] == "none"
        else:
            opts = setup["_meta"]["claudeCode"]["options"]
            assert ("WebSearch" in opts["allowedTools"]) is enabled
            assert ("WebFetch" in opts["allowedTools"]) is enabled
            assert ("WebFetch" in opts["tools"]) is enabled
            assert ("Agent(web-fetch)" in opts.get("settings", {}).get("permissions", {}).get("deny", [])) is enabled
            assert not {"Bash", "Write", "Edit", "Skill"}.intersection(opts["tools"])
            assert "plugins" not in opts and opts["strictMcpConfig"]
            servers = {s["name"]: s for s in setup["mcpServers"]}
            assert (serpapi_plugin.NAME in servers) is enabled and "other" not in servers
            if enabled:
                assert servers[serpapi_plugin.NAME]["url"] == serpapi_plugin.ENDPOINT
                assert servers[serpapi_plugin.NAME]["headers"] == [{"name": "Authorization", "value": "Bearer synthetic-secret"}]
                assert f"mcp__{serpapi_plugin.NAME}__*" in opts["settings"]["permissions"]["ask"]
                assert f"mcp__{serpapi_plugin.NAME}__*" not in opts["allowedTools"]
    with pytest.raises(agent_runtime.AgentError, match="Invalid scheduled search"):
        agent_runtime.prepare(provider, tmp_path / "invalid", sys.executable, root, True, False, {
            "scheduled_research": True, "scheduled_serpapi": {**builtin, "url": other["url"]},
        })


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_foreground_native_search_coexists_with_configured_mcp_in_each_permission_mode(tmp_path, monkeypatch, provider):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    plugin = {"name": "catalog", "type": "http", "url": "https://example.invalid/catalog"}
    for mode in ("auto", "ask", "full"):
        session = tmp_path / mode
        _, setup = agent_runtime.prepare(provider, session, sys.executable, project, False, False,
                                         {"native_web_search": True, "permission_mode": mode, "mcp_servers": [plugin]})
        if provider == "codex":
            config = tomllib.loads((session / "codex/config.toml").read_text())
            assert config["web_search"] == "live"
            assert config["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False
            assert config["mcp_servers"]["catalog"]["default_tools_approval_mode"] == "prompt"
        else:
            options = setup["_meta"]["claudeCode"]["options"]
            assert "WebSearch" in options["tools"] and "WebSearch" in options["allowedTools"]
            assert "WebFetch" not in options["tools"]
            assert "mcp__catalog__*" in options["settings"]["permissions"]["ask"]
            assert plugin in setup["mcpServers"]


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_native_search_is_available_only_for_explicit_public_research(tmp_path, monkeypatch, provider):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    cases = (
        ("experiment", True, False, False, False),
        ("review", False, True, False, False),
        ("watch", True, False, False, False),
        ("planner", True, True, True, False),
        ("public", True, True, True, True),
    )
    for name, background, review, planning, public in cases:
        session = tmp_path / name
        session.mkdir()
        extensions = {} if planning else {"native_web_search": True, "maintainer_experiment": name == "experiment"}
        _, setup = agent_runtime.prepare(provider, session, sys.executable, empty, background, review, extensions,
                                         planning=planning, public_research=public)
        if provider == "codex":
            config = tomllib.loads((session / "codex/config.toml").read_text())
            assert config["web_search"] == ("live" if public else "disabled")
            if public:
                assert not config.get("mcp_servers")
                assert config["permissions"][acp_codex.PROFILE]["network"]["enabled"] is False
                assert all(not config["features"][f] for f in ("shell_tool", "unified_exec", "code_mode"))
        else:
            options = setup["_meta"]["claudeCode"]["options"]
            assert ("WebSearch" in options["tools"]) is public
            if public:
                assert options["tools"] == ["WebSearch", "WebFetch"] and not setup["mcpServers"]
                assert options["settings"]["permissions"]["deny"] == ["Agent(web-fetch)"]


def test_claude_background_permission_only_allows_the_named_search(tmp_path):
    server_name = serpapi_plugin.NAME
    session = agent_runtime.Session("claude", tmp_path, tmp_path, True, False,
                                    {"scheduled_research": True, "scheduled_serpapi": {"name": server_name}})
    session.id = "scheduled-turn"
    events = []
    async def record(event):
        events.append(event)
    session.emit = record
    session.ask = lambda *args: pytest.fail("An unattended search opened a user prompt")
    def decision(server, tool, *, tool_id, sid="scheduled-turn"):
        call = {"kind": "other", "_meta": {"claudeCode": {"toolName": tool, "mcpServer": {"name": server}}}}
        if tool_id is not None:
            call["toolCallId"] = tool_id
        return asyncio.run(session.handle("session/request_permission", {
            "sessionId": sid, "toolCall": call, "options": [
                {"kind": "allow_once", "optionId": "once"}, {"kind": "allow_always", "optionId": "always"}],
        }))["outcome"]

    search = f"mcp__{server_name}__search"
    for invalid in (None, "", "  ", 1):
        assert decision(server_name, search, tool_id=invalid)["outcome"] == "cancelled"
    assert decision(server_name, search, tool_id="allowed") == {"outcome": "selected", "optionId": "once"}
    assert decision("other", search, tool_id="wrong-server")["outcome"] == "cancelled"
    assert decision(server_name, "future_tool", tool_id="future-tool")["outcome"] == "cancelled"
    assert decision(server_name, search, tool_id="other-session", sid="different")["outcome"] == "cancelled"
    session.extensions.pop("scheduled_research")
    assert decision(server_name, search, tool_id="disabled")["outcome"] == "cancelled"
    assert len(events) == 1
    assert events[0]["source"] == "background_policy" and events[0]["title"] == "Tool request"
    assert "future_tool" not in str(events) and server_name not in str(events)
