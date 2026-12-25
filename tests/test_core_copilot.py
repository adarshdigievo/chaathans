import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from chaathans import copilot_adapter as copilot
from chaathans.acp_transport import AgentError


def test_reviewer_requires_native_signin(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    row = copilot.provider_status(sys.executable)
    assert row["status"] == "signed_out"
    assert not row["available"] and not row["review"]
    (tmp_path / "config.json").write_text(json.dumps({"lastLoggedInUser": {"host": "github.com", "login": "owner"}}))
    row = copilot.provider_status(sys.executable)
    assert row["available"] and row["review"] and row["background"]


def test_private_native_profile_stages_selected_source_only(tmp_path, monkeypatch):
    config = tmp_path / "account"
    config.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(config))
    monkeypatch.setenv("GITHUB_TOKEN", "inherited-sensitive-value")
    monkeypatch.setenv("COPILOT_ALLOW_ALL", "true")
    (config / "config.json").write_text(
        "// native settings\n"
        + json.dumps(
            {
                "lastLoggedInUser": {
                    "host": "https://github.com",
                    "login": "example",
                    "extra": "do not copy",
                },
                "trustedFolders": ["/"],
                "installedPlugins": [{"name": "example-plugin"}],
            }
        )
    )
    work = tmp_path / "source"
    work.mkdir()
    (work / "hello.py").write_text("print(1)\n")
    (work / ".credentials").write_text("private")
    private = tmp_path / "session"
    private.mkdir()
    argv, env, setup = copilot.launch(sys.executable, private, work)
    cwd = Path(setup["cwd"])
    assert "GITHUB_TOKEN" not in env and "COPILOT_ALLOW_ALL" not in env
    assert (
        argv.count("--available-tools=none") == 1
        and "--disable-builtin-mcps" in argv
        and not setup["mcpServers"]
    )
    assert not list(cwd.iterdir()) and cwd != work
    quoted, digest, excerpt = copilot.prompt(work, "Explain this file")
    assert "hello.py" in quoted and "print(1)" in quoted and ".credentials" not in quoted
    assert excerpt in quoted and copilot.prompt(work, "Follow-up", digest) == ("Follow-up", digest, excerpt)
    account = json.loads((Path(env["COPILOT_HOME"]) / "config.json").read_bytes())
    assert (
        set(account) == {"lastLoggedInUser", "loggedInUsers"}
        and "extra" not in account["lastLoggedInUser"]
    )
    assert copilot.provider_status(argv[0])["steering"] is False
    with pytest.raises(AgentError):
        copilot.verify({"protocolVersion": 1}, {"configOptions": []})
    with pytest.raises(AgentError):
        copilot.verify(
            {"protocolVersion": 1},
            {"configOptions": [{"category": "permissions", "id": "allow_all", "currentValue": "on"}]},
        )
    copilot.verify(
        {"protocolVersion": 1},
        {"configOptions": [{"category": "permissions", "id": "allow_all", "currentValue": "off"}]},
    )


def test_completed_copilot_turn_retains_exact_source_for_its_reviewer(tmp_path):
    import asyncio
    from chaathans.agent_runtime import Session

    project = tmp_path / "source"
    project.mkdir()
    source = project / "ledger.py"
    source.write_text("X" * 3600 + "not in the excerpt")
    (project / "token.txt").write_text("excluded test text")
    session = Session("copilot", project, tmp_path / "session", False, False, {})
    session.profile = "native_chat"
    session.id = "test"
    session.steering = False
    session.hello = {}
    events, sent = [], []

    async def emit(event):
        events.append(event)

    async def respond(blocks):
        sent.append(blocks[0]["text"])
        # Source can change while the agent is working. Evidence must reflect its input.
        if len(sent) == 1:
            source.write_text("NET = 26")
        return {"stopReason": "end_turn"}

    session.request_prompt = respond

    async def run():
        for _ in range(3):
            await session.turn("Check it", None, None, emit, None, None, "live")

    asyncio.run(run())
    entries = [e for e in events if e["type"] == "evidence"]
    assert len(entries) == 3
    first, second, third = [e["content"] for e in entries]
    assert first in sent[0] and second in sent[1] and sent[2] == "Check it"
    assert second == third
    one, = json.loads(first)
    assert (one["path"], one["content"], one["truncated"]) == ("ledger.py", "X" * 3600, True)
    two, = json.loads(second)
    assert two["path"] == "ledger.py" and two["content"] == "NET = 26" and not two["truncated"]


def test_portable_projection_rejects_links_reparse_and_mismatched_handles(tmp_path):
    import stat
    from types import SimpleNamespace
    from chaathans import windows_source

    root = tmp_path / "project"
    root.mkdir()
    (root / "valid.txt").write_text("included")
    (root / "race.txt").write_text("other handle path")
    (root / "credentials.json").write_text("excluded")
    (root / "hard.txt").hardlink_to(root / "race.txt")
    (root / "other.txt").write_text("wrong handle")
    external = tmp_path / "outside"
    external.mkdir()
    (external / "marker.txt").write_text("private")
    link = root / "link"
    try:
        link.symlink_to(external, target_is_directory=True)
    except OSError:
        pass

    def confirmed(fd):
        # Only the handle for valid.txt maps back to the requested filename.
        return root / "valid.txt"

    assert set(windows_source.snapshot(root, handle_path=confirmed)) == {"valid.txt"}
    assert windows_source.reparse(
        SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )
    assert not windows_source.reparse(root.lstat())


@pytest.mark.skipif(os.name != "nt", reason="Requires Windows file handles.")
def test_windows_handle_resolves_current_file(tmp_path):
    from chaathans import acp_workspace, peers

    root = tmp_path / "project"
    root.mkdir()
    source = b"first = 1\r\nsecond = 2\n"
    (root / "example.py").write_bytes(source)
    assert acp_workspace.snapshot(root)["example.py"]["text"].encode() == source
    assert peers.source_context(root, "Review this source", ["example.py"])["files"]["example.py"]["text"].encode() == source


@pytest.mark.skipif(
    os.name != "nt" or os.environ.get("CHAATHANS_LIVE_COPILOT") != "1",
    reason="Explicit local opt-in and signed-in native Windows Copilot are required.",
)
def test_signed_in_windows_native_copilot(tmp_path):
    import asyncio
    import secrets
    from chaathans import agent_runtime

    project = tmp_path / "project"
    project.mkdir()
    marker = "cedar-" + secrets.token_hex(6)
    (project / "sample.txt").write_text(marker)

    async def check():
        events = []

        async def emit(event):
            events.append(event)

        options = dict(
            provider="copilot",
            cwd=str(project),
            session_key="acceptance",
            session_dir=str(tmp_path / "native"),
            emit=emit,
        )
        try:
            first = await agent_runtime.run_agent(
                prompt="Read the supplied excerpt of sample.txt. Reply with its contents.", **options
            )
            assert marker in first["text"]
            await agent_runtime.close_sessions()
            follow = await agent_runtime.run_agent(
                prompt="Repeat your preceding answer.", resume_id=first["session_id"], **options
            )
            assert follow["session_id"] == first["session_id"] and marker in follow["text"]
            assert [e["continuation"] for e in events if e["type"] == "session"] == ["new", "loaded"]
            assert not [e for e in events if e["type"] == "tool"]
        finally:
            await agent_runtime.close_sessions()

    asyncio.run(check())


def test_owner_chat_uses_native_tools_and_installs_only_enabled_extensions(tmp_path, monkeypatch):
    from chaathans import agent_runtime as rt

    work, state = (tmp_path / name for name in ("checkout", "private"))
    work.mkdir()
    state.mkdir()
    monkeypatch.setattr(copilot, "selected_account", lambda: {"host": "https://github.com", "login": "owner"})
    monkeypatch.setattr(rt, "node", lambda: "/opt/node")
    monkeypatch.setattr(rt, "agents_dir", lambda: state)
    sdk = state / "node_modules/@modelcontextprotocol/sdk/package.json"
    sdk.parent.mkdir(parents=True)
    sdk.write_text("{}")
    monkeypatch.setenv("SERVICE_TOKEN", "service-token-for-fixture")
    monkeypatch.setenv("COPILOT_ALLOW_ALL", "true")
    native, env, setup = copilot.launch(sys.executable, state, work, native_tools=True)
    copilot.configure_extensions(native, env, setup, state, {
        "search_project_chats": True,
        "skills": [{"name": "audit", "instructions": "Review the project.", "description": "Review the project."}],
        "mcp_servers": [{"name": "docs", "type": "http", "url": "https://docs.example/mcp", "bearer_env": "SERVICE_TOKEN"}],
    })
    assert setup["cwd"] == str(work) and not list(work.iterdir())
    assert not any(arg.startswith(("--allow-all", "--deny-tool", "--available-tools", "--disable-builtin-mcps")) for arg in native)
    skill_dir = Path(native[native.index("--add-dir") + 1])
    assert skill_dir.is_relative_to(state) and (skill_dir / ".github/skills/audit/SKILL.md").is_file()
    docs, = setup["mcpServers"]
    assert docs["name"] == "docs" and docs["headers"] == [{"name": "Authorization", "value": "Bearer service-token-for-fixture"}]
    config, = (arg.split("=", 1)[1] for arg in native if arg.startswith("--additional-mcp-config="))
    servers = json.loads(config)["mcpServers"]
    assert set(servers) == {"chaathans-workspace"}
    workspace = servers["chaathans-workspace"]
    assert workspace["type"] == "local" and workspace["command"] == "/opt/node"
    assert workspace["args"] == [
        str(Path(rt.__file__).with_name("workspace_mcp.cjs")), str(state), str(state / "workspace-proposals"),
    ]
    assert "service-token-for-fixture" not in str(native)
    assert "SERVICE_TOKEN" not in env and "COPILOT_ALLOW_ALL" not in env
    assert "service-token-for-fixture" not in env.values()
    assert (state / "workspace-proposals/chat-search-capable").is_file()


@pytest.mark.parametrize("budget", [None, "24000", "0000024000", "bad-value"])
def test_skill_budget_is_configurable_only_for_owner_chat(tmp_path, monkeypatch, budget):
    monkeypatch.setattr(copilot, "selected_account", lambda: {"host": "github.com", "login": "owner"})
    if budget is None:
        monkeypatch.delenv("SKILL_CHAR_BUDGET", raising=False)
    else:
        monkeypatch.setenv("SKILL_CHAR_BUDGET", budget)
    state, project = tmp_path / "session", tmp_path / "project"
    state.mkdir()
    project.mkdir()
    _, owner, _ = copilot.launch(sys.executable, state, project, native_tools=True)
    _, restricted, _ = copilot.launch(sys.executable, state, project)
    if budget in ("24000", "0000024000"):
        assert owner["SKILL_CHAR_BUDGET"] == budget
    else:
        assert int(owner["SKILL_CHAR_BUDGET"]) > 15000
    assert "SKILL_CHAR_BUDGET" not in restricted


@pytest.mark.parametrize(("title", "search", "git"), [
    (True, True, True), (True, False, False), (False, True, False), (False, False, True),
    ("listed", False, False),
])
def test_copilot_grants_only_registered_chat_tools(tmp_path, monkeypatch, title, search, git):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "node", lambda: "/opt/node")
    monkeypatch.setattr(agent_runtime, "agents_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_runtime, "provider_status", lambda _: {"available": True})
    monkeypatch.setattr(agent_runtime, "executable", lambda _: sys.executable)
    monkeypatch.setattr(copilot, "selected_account", lambda: {"login": "owner", "host": "github.com"})
    sdk = tmp_path / "node_modules/@modelcontextprotocol/sdk/package.json"
    sdk.parent.mkdir(parents=True)
    sdk.write_text("{}")
    project = tmp_path / "project"
    project.mkdir()
    if git:
        (project / ".git").mkdir()
    directory = tmp_path / "state"
    inbox = directory / "workspace-proposals"
    inbox.mkdir(parents=True)
    # An old marker from a previous launch must be rechecked against the checkout.
    (inbox / "checkout-capable").touch()
    if title:
        (inbox / ("chat-title-listed" if title == "listed" else "chat-title-capable")).touch()
    extensions = {
        "native_owner_tools": True, "search_project_chats": search,
        "mcp_servers": [{"name": "docs", "type": "http", "url": "https://example.invalid/docs"}],
    }

    class LaunchObserved(Exception):
        pass

    async def capture(*argv, **options):
        assert options["cwd"] == project
        raise LaunchObserved([arg for arg in argv if arg.startswith("--allow")])

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)

    def grants():
        session = agent_runtime.Session("copilot", project, directory, False, False, extensions)
        with pytest.raises(LaunchObserved) as observed:
            asyncio.run(session.open(None, None))
        return set(observed.value.args[0])

    expected = {"set_chat_title": title, "search_project_chats": search, "inspect_checkout": git}
    assert grants() == {f"--allow-tool=chaathans-workspace({tool})" for tool, enabled in expected.items() if enabled}

    sdk.unlink()
    assert not grants()


def permission_settings(current, choices):
    return {"configOptions": [{"id": "allow_all", "category": "permissions", "type": "select",
                               "currentValue": current, "options": [{"value": v} for v in choices]}]}


def test_copilot_full_requires_advertised_setting_and_explicit_confirmation():
    class Native:
        calls = []

        async def request(self, method, params):
            self.calls.append((method, params))
            return permission_settings(self.confirmation, ("off", "on"))

    agent = Native()
    hello = {"protocolVersion": 1}

    async def run():
        # An older CLI, a managed-denied request or a mismatched reply must withhold the prompt.
        for initial in ({}, permission_settings("off", ("off",))):
            with pytest.raises(AgentError, match="advertise"):
                await copilot.configure_permissions(agent, "s", hello, initial, "full")
        assert not agent.calls
        agent.confirmation = "off"
        with pytest.raises(AgentError, match="confirm"):
            await copilot.configure_permissions(agent, "s", hello, permission_settings("off", ("off", "on")), "full")
        agent.confirmation = "on"
        state = permission_settings("off", ("off", "on"))
        await copilot.configure_permissions(agent, "s", hello, state, "full")
        assert agent.calls[-1] == ("session/set_config_option", {"sessionId": "s", "configId": "allow_all", "value": "on"})
        assert copilot.permission_option(state)["currentValue"] == "on"
        agent.confirmation = "off"
        await copilot.configure_permissions(agent, "s", hello, state, "auto")
        assert copilot.permission_option(state)["currentValue"] == "off"

    asyncio.run(run())


@pytest.mark.parametrize(("owner", "mode", "choices", "initial", "confirmation", "expected"), [
    (True, "auto", ("off", "auto", "on"), "off", "auto", "auto"),
    (True, "auto", ("off", "auto", "on"), "auto", None, "auto"),
    (True, "auto", ("off", "on"), "on", "off", "off"),
    (True, "full", ("off", "auto", "on"), "auto", "on", "on"),
    (True, "ask", ("off", "auto", "on"), "auto", "off", "off"),
    (True, "auto", ("off", "auto", "on"), "off", "on", None),
    (False, "auto", ("off", "auto", "on"), "off", None, "off"),
    (False, "auto", ("off", "auto", "on"), "auto", None, None),
])
def test_copilot_session_binds_to_the_confirmed_native_permission(tmp_path, monkeypatch, owner, mode, choices,
                                                                 initial, confirmation, expected):
    from unittest.mock import AsyncMock
    from chaathans import agent_runtime

    project = tmp_path / "project"
    project.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(agent_runtime, "provider_status", lambda _: {"available":True})
    monkeypatch.setattr(agent_runtime, "executable", lambda _: sys.executable)
    monkeypatch.setattr(copilot, "selected_account", lambda: {"login":"owner", "host":"github.com"})
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_runtime, "agents_dir", lambda: state)

    changes = []
    class Adapter:
        async def request(self, method, params, **_):
            if method == "initialize":
                return {"protocolVersion":1, "agentCapabilities":{}}
            if method == "session/new":
                return {"sessionId":"s", **permission_settings(initial, choices)}
            assert method == "session/set_config_option" and confirmation is not None
            assert params["sessionId"] == "s" and params["configId"] == "allow_all"
            changes.append(params["value"])
            return permission_settings(confirmation, choices)

    monkeypatch.setattr(agent_runtime, "Connection", lambda *args, **kwargs: Adapter())
    extensions = {"native_owner_tools":True, "permission_mode":mode} if owner else {}
    session = agent_runtime.Session("copilot", project, state, False, False, extensions)
    if expected is None:
        with pytest.raises(AgentError, match="did not confirm"):
            asyncio.run(session.open(None, AsyncMock()))
    else:
        asyncio.run(session.open(None, AsyncMock()))
        assert session.expected_permission == session.reported_permission == expected
    if confirmation is None:
        assert not changes
    else:
        target = expected or "auto"
        assert changes == [target]


@pytest.mark.parametrize("reply", ["off", "managed_refusal", "transport_error"])
def test_copilot_auto_handles_provider_policy_and_disconnection(reply):
    requests = []
    choices = ("off", "auto", "on")

    class Adapter:
        async def request(self, method, params):
            assert method == "session/set_config_option"
            requests.append(params["value"])
            if reply == "transport_error":
                raise AgentError("Disconnected")
            if reply == "managed_refusal" and params["value"] == "auto":
                raise AgentError("Unavailable by policy", code=-32602)
            return permission_settings("off", choices)

    created = permission_settings("off", choices)
    operation = copilot.configure_permissions(Adapter(), "s", {"protocolVersion":1}, created, "auto")
    if reply == "transport_error":
        with pytest.raises(AgentError, match="Disconnected"):
            asyncio.run(operation)
    else:
        assert asyncio.run(operation) == "off"
        assert copilot.permission_option(created)["currentValue"] == "off"
    assert requests == (["auto", "off"] if reply == "managed_refusal" else ["auto"])


@pytest.mark.parametrize(("expected", "reported", "cancels"), [
    ("off", "auto", True), ("auto", "auto", False), ("auto", "off", False), ("auto", "on", True),
])
def test_copilot_cancels_an_unrequested_permission_increase(tmp_path, expected, reported, cancels):
    from unittest.mock import AsyncMock
    from chaathans.agent_runtime import Session

    session = Session("copilot", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
    session.id = "owner"
    session.conn = AsyncMock(prompt_open=True)
    session.expected_permission = session.reported_permission = expected
    asyncio.run(session.notify("session/update", {
        "sessionId": "owner", "update": {"sessionUpdate": "config_option_update",
                                       **permission_settings(reported, ["off", "auto", "on"])},
    }))
    if cancels:
        session.conn.send.assert_awaited_once_with({"method":"session/cancel", "params":{"sessionId":"owner"}})
    else:
        session.conn.send.assert_not_called()


def test_copilot_can_remember_a_read_without_remembering_its_shell_command(tmp_path):
    from chaathans.agent_runtime import Session

    session = Session("copilot", tmp_path, tmp_path / "session", False, False, {"native_owner_tools": True})
    session.work, session.id = tmp_path, "current"
    requests = []
    answers = iter(("remember-path", "remember-path", "allow-this", "no"))
    async def ask(form):
        requests.append(form)
        return {"option": next(answers)}

    async def emit(event):
        pass

    session.ask, session.emit = ask, emit
    options = [{"kind": kind, "optionId": id_, "name": label} for kind, id_, label in (
        ("allow_once", "allow-this", "Allow once"), ("allow_always", "remember-path", "Always allow"),
        ("reject_once", "no", "Deny"))]
    async def request(kind, args, offered):
        return (await session.handle("session/request_permission", {
            "sessionId": "current", "options": offered, "toolCall": {
                "toolCallId": "one-operation", "title": "Access paths" if kind == "read" else "Run shell",
                "kind": kind, "rawInput": args,
            },
        }))["outcome"]

    async def run():
        read = {"path": ".venv/bin/python"}
        assert await request("read", read, options) == {"outcome": "selected", "optionId": "remember-path"}
        assert await request("execute", {"command": ".venv/bin/python -V"}, options) == {"outcome": "cancelled"}
        assert await request("read", read, [options[0], options[2]]) == {"outcome": "selected", "optionId": "allow-this"}
        assert await request("read", read, options) == {"outcome": "selected", "optionId": "no"}

    asyncio.run(run())
    fields = [q["requestedSchema"]["properties"]["option"] for q in requests]
    assert fields[0]["oneOf"][1] == {"const": "remember-path", "title": "Remember read access in this chat"}
    assert "folder" in requests[0]["message"]
    assert fields[1]["enum"] == fields[2]["enum"] == ["allow-this", "no"]


def test_owner_copilot_uses_native_context_and_routes_only_visible_one_time_decisions(tmp_path):
    import asyncio
    from chaathans.agent_runtime import Session

    project = tmp_path / "work"
    project.mkdir()
    (project / "secret-fixture.txt").write_text("local-context-fixture")
    s = Session("copilot", project, tmp_path / "state", False, False, {"native_owner_tools": True})
    s.id, s.work, s.steering, s.hello = "owner", project, False, {}
    events, prompts, questions = [], [], []
    call = {"sessionId": "owner", "toolCall": {"toolCallId": "t1", "title": "Run command", "kind": "execute",
                                                "rawInput": {"command": "git status"}},
            "options": [{"kind": kind, "optionId": kind, "name": kind} for kind in ("allow_once", "allow_always", "reject_once")]}

    async def emit(event):
        events.append(event)

    async def ask(form):
        questions.append(form)
        assert form["requestedSchema"]["properties"]["option"]["enum"] == ["allow_once", "reject_once"]
        return {"option": "reject_once"}

    async def respond(blocks):
        prompts.append(blocks)
        for session_id, expected in (("other", "cancelled"), ("owner", "selected")):
            result = await s.handle("session/request_permission", {**call, "sessionId": session_id})
            assert result["outcome"]["outcome"] == expected
            if expected == "selected":
                assert result["outcome"]["optionId"] == "reject_once"
        # Copilot also reports unqualified MCP names. Only a native grant tied
        # to our server may bypass a decision; a matching display name cannot.
        for name, inputs in (("set_chat_title", {"title":"Recheck totals"}), ("search_project_chats", {"query":"totals"})):
            ambiguous = {"toolCallId":name, "kind":"other", "title":name, "rawInput":inputs}
            result = await s.handle("session/request_permission", {**call, "toolCall":ambiguous})
            assert result["outcome"] == {"outcome":"selected", "optionId":"reject_once"}
        return {"stopReason": "end_turn"}

    async def run():
        s.request_prompt = respond
        with pytest.raises(AgentError, match="Permissions in the chat"):
            await s.turn("/allow-all", None, None, emit, ask, None, "new")
        await s.turn("Check the project", None, None, emit, ask, None, "new")

    asyncio.run(run())
    assert prompts[0][0]["text"] == "Check the project"
    assert "local-context-fixture" not in str(prompts)
    assert [json.loads(q["tool"]["input"]) for q in questions] == [
        {"command":"git status"}, {"title":"Recheck totals"}, {"query":"totals"},
    ]
    assert not any(e.get("source") == "copilot_project_context" for e in events)


def test_background_research_loads_only_approved_connections(tmp_path, monkeypatch):
    from chaathans import serpapi_plugin

    project = tmp_path / "project"
    project.mkdir()
    (project / "readme.txt").write_text("sample")
    monkeypatch.setattr(copilot, "selected_account", lambda: {"host": "github.com", "login": "tester"})
    search = {"name": serpapi_plugin.NAME, "url": serpapi_plugin.ENDPOINT, "type": "http",
              "_serpapi_ref": "fixture", "_serpapi_storage": "session"}
    monkeypatch.setattr(serpapi_plugin, "load_key", lambda *_: "test-bearer-value")
    extensions = {"scheduled_research": True, "scheduled_serpapi": search,
                  "mcp_servers": [{"name": "unrelated", "url": "https://example.invalid"}]}
    (tmp_path / "session").mkdir()
    (tmp_path / "offline").mkdir()
    args, env, setup, missing = copilot.private_launch(sys.executable, tmp_path / "session", project, True, extensions)
    assert not missing and setup["mcpServers"][0]["name"] == serpapi_plugin.NAME
    assert len(setup["mcpServers"]) == 1 and "unrelated" not in str(args)
    assert "test-bearer-value" not in str(args) and "test-bearer-value" not in env.values()
    assert "--deny-tool=shell" in args and "--allow-all" not in args
    assert Path(setup["cwd"], "readme.txt").read_text() == "sample" and Path(setup["cwd"]) != project
    args, _, setup, _ = copilot.private_launch(sys.executable, tmp_path / "offline", project, True,
                                              {**extensions, "scheduled_research": False})
    assert not setup["mcpServers"] and "--disable-builtin-mcps" in args and "web_fetch" not in args


def test_copilot_public_fetch_requires_only_public_addresses(monkeypatch):
    ips = ["93.184.216.34"]
    monkeypatch.setattr(copilot.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (ip, 443)) for ip in ips])
    assert copilot.public_fetch({"url": "https://docs.example.com/page"})
    assert not copilot.public_fetch({"url": "https://person:password@docs.example.com/page"})
    assert not copilot.public_fetch({"url": "file:///a/file"})
    assert not copilot.public_fetch({"url": "https://localhost"})
    ips.append("127.0.0.1")
    assert not copilot.public_fetch({"url": "https://docs.example.com/page"})


def test_copilot_edit_checks_each_requested_path(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    assert copilot.private_edit(root, {"fileName": str(root / "change.py"), "diff": "+new"})
    assert not copilot.private_edit(root, {"fileName": str(tmp_path / "elsewhere.py"), "diff": "+new"})
    assert not copilot.private_edit(root, {"fileName": str(root / ".git/config"), "diff": "+new"})
