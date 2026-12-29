import asyncio
import json
import os
import sys
import shutil

import pytest

from chaathans import agent_runtime as runtime
from chaathans.acp_transport import AgentError
from chaathans.acp_workspace import snapshot

# A separate stdio process exercises both JSON-RPC directions and process cleanup.
ADAPTER = """
import json,os,sys,uuid
from pathlib import Path
def send(**body): print(json.dumps({"jsonrpc":"2.0",**body}),flush=True)
def update(event_type,**event): send(method="session/update",params={"sessionId":sid,"update":{"sessionUpdate":event_type,**event}})
def chunk(text): update("agent_message_chunk",content={"type":"text","text":text})
def finish():
    send(id=prompt_id,result={"stopReason":"end_turn","usage":{"totalTokens":14}})
sid=None
for line in sys.stdin:
    m=json.loads(line); ident=m.get("id"); p=m.get("params",{}); method=m.get("method")
    root=Path(os.environ["SESSION_STORE"])
    catalogs=root/"handshakes.json"
    if catalogs.exists():
        with (root/"wire.jsonl").open("a") as log:
            print(json.dumps({"method":method,"id":p.get("sessionId"),"cwd":p.get("cwd"),"value":p.get("value")}),file=log)
    if method=="initialize":
        if catalogs.exists():
            openings=sum(json.loads(row)["method"]=="initialize" for row in (root/"wire.jsonl").read_text().splitlines())
            profiles=json.loads(catalogs.read_text());handshake=profiles[min(openings-1,len(profiles)-1)]
        caps={"loadSession":True,"promptCapabilities":{"image":(root.parent/"images-enabled").exists()}}
        restore=root/"restore.json"
        if restore.exists():caps.update(json.loads(restore.read_text())["capabilities"])
        send(id=ident,result={"protocolVersion":1,"authMethods":[{"id":"api-key"}],"agentCapabilities":caps,"_meta":{"steering":{"supported":True}}})
    elif method=="authenticate":
        assert p["methodId"]=="api-key" and p["_meta"]["api-key"]["apiKey"].startswith("fixture-")
        assert "OPENAI_API_KEY" not in os.environ
        if p["_meta"]["api-key"]["apiKey"] == "fixture-rejected":
            send(id=ident,error={"message":"Adapter rejected fixture-rejected"})
            continue
        send(id=ident,result={})
    elif method in ("session/new","session/load","session/resume"):
        if (root/"legacy-claude").exists():
            assert any(server["name"]=="chaathans-workspace" for server in p["mcpServers"])
            options=p["_meta"]["claudeCode"]["options"]
            if options.get("mcpServersDelivery", "argv")=="initialize":
                expected=json.loads((root/"expected-server.json").read_text())
                server,=[entry for entry in p["mcpServers"] if entry["name"]==expected["name"]]
                assert server["headers"]==[{"name":"Authorization","value":expected["authorization"]}]
                assert all(expected["authorization"] not in arg for arg in sys.argv)
                delivery=(root/"legacy-claude").read_text() or "from the initialize request"
                details=f"This Claude Code is too old to read MCP servers {delivery}. Private diagnostic. {server['headers']}"
                send(id=ident,error={"code":-32603,"message":"Internal error","data":{"details":details}})
                continue
        if restore.exists():
            with (root/"lifecycle").open("a") as log:print(method,file=log)
            code=json.loads(restore.read_text()).get("error")
            if code and method=="session/resume":
                send(id=ident,error={"code":code,"message":"Restore failed"});continue
        setup=p
        sid=p.get("sessionId") or str(uuid.uuid4())
        if "ANTHROPIC_API_KEY" in os.environ:
            assert os.environ["ANTHROPIC_API_KEY"].startswith("fixture-")
            assert "bare" in p["_meta"]["claudeCode"]["options"]["extraArgs"]
        state=Path(os.environ["SESSION_STORE"])/("history-"+sid)
        if method!="session/new":
            if not state.exists():send(id=ident,error={"code":-32002,"message":"unknown session"});continue
            if method=="session/load":chunk("replayed old content")
        else:state.touch()
        claude="CLAUDE_CODE_EXECUTABLE" in os.environ
        mode="auto" if claude else os.environ["INITIAL_AGENT_MODE"]
        if not claude and (state.parent/"refuse-mode").exists(): mode="auto"
        if (state.parent/"command-catalog").exists():
            update("available_commands_update", availableCommands=[{"name":"status"},{"name":"logout"},{"name":"$fixture"}])
        model_option={"id":"model","category":"model","currentValue":"default","options":[{"value":"fixture","name":"Fixture Model"}]}
        if catalogs.exists():
            model_option["options"]=[{"value":name,"name":name} for name in handshake["models"]]
            mode=handshake.get("mode",mode)
        config=[] if catalogs.exists() and handshake.get("missingSelector") else [model_option]
        supported_modes=handshake.get("permissionChoices",[]) if catalogs.exists() else []
        mode_option={"id":"mode","category":"mode","currentValue":mode,"options":[{"value":v,"name":v} for v in supported_modes]}
        if supported_modes: config.append(mode_option)
        if catalogs.exists() and handshake.get("effortError") is not None:
            config.append({"id":"depth","category":"thought_level","currentValue":"medium","options":[{"value":"medium"},{"value":"high"}]})
        send(id=ident,result={"sessionId":sid,"modes":{"currentModeId":mode},"configOptions":config})
    elif method=="session/set_config_option":
        if p["configId"]=="mode":
            assert claude and p["value"] in ("default","bypassPermissions",*supported_modes) and p["sessionId"]==sid
            if p["value"]=="auto" and handshake.get("refuseAuto"):
                send(id=ident,error={"code":-32602,"message":"Managed permission policy"});continue
            if not (state.parent/"refuse-mode").exists(): mode=p["value"]
            if mode=="auto" and supported_modes: mode=handshake.get("effectiveAuto",{}).get(model_option["currentValue"],mode)
            mode_option["currentValue"]=mode
            send(id=ident,result={"configOptions":[mode_option,model_option]})
        elif p["configId"]=="depth":
            send(id=ident,error={"code":handshake["effortError"],"message":"This setting is unavailable."})
        else:
            assert p["value"] in [o["value"] for o in model_option["options"]]
            model_option["currentValue"]=p["value"]
            if mode=="auto" and supported_modes:
                mode=handshake.get("effectiveAuto",{}).get(p["value"],mode)
                mode_option["currentValue"]=mode
            send(id=ident,result={"configOptions":config})
    elif method=="session/prompt":
        if claude: assert mode in ("default","bypassPermissions",*supported_modes)
        if catalogs.exists() and handshake.get("promptError"):
            send(id=ident,error={"code":-32001,"message":handshake["promptError"]});continue
        prompt_id=ident; text=p["prompt"][0]["text"]
        scripted=root/"review-responses.json"
        if scripted.exists():
            answers=json.loads(scripted.read_text());chunk(answers.pop(0));scripted.write_text(json.dumps(answers));finish()
        elif text=="config-selection":
            update("config_option_update", configOptions=config)
            chunk("done");finish()
        elif text=="tool-config-payload":
            update("tool_call",toolCallId="fixture",kind="read",title="Read",
                   rawInput={"configOptions":[{"id":"id"},{"configOptions":{"id":"x"}},{"options":[{"value":"x"}]}]})
            chunk("done");finish()
        elif text=="inspect-mode":
            (root/"observed-mode").write_text(mode);chunk(mode);finish()
        elif text=="inspect-blocks" or text.startswith("/status") or text.startswith("$fixture"):chunk(json.dumps(p["prompt"]));finish()
        elif text.startswith("wire-messages "):
            notes = []
            for item in json.loads(text.removeprefix("wire-messages ")):
                if item is None:
                    msg = {"id":ident,"result":{"stopReason":"end_turn"}}
                else:
                    message, value = item
                    msg = {"method":"session/update","params":{"sessionId":sid,"update":{
                        "sessionUpdate":"agent_message_chunk","messageId":message,
                        "content":{"type":"text","text":value}}}}
                notes.append(json.dumps({"jsonrpc":"2.0",**msg}))
            print(chr(10).join(notes),flush=True)
        elif text=="wait":chunk("Waiting")
        elif text=="ask":
            send(id="q",method="elicitation/create",params={"sessionId":sid,"mode":"form","message":"Which colour?","requestedSchema":{"type":"object","properties":{"colour":{"type":"string"}}}})
        elif text.startswith("protected-"):
            raw={"file_path":str(Path.cwd()/"a.txt"),"content":"[redacted]" if text=="protected-literal" else "fixture-private-colour"}
            call={"toolCallId":"t","kind":"edit","title":"Write File"}
            if text in ("protected-cached","protected-updated"):
                update("tool_call",**call,rawInput=raw if text=="protected-cached" else {})
                if text=="protected-updated":update("tool_call_update",toolCallId="t",rawInput=raw)
                update("tool_call_update",toolCallId="t",status="pending")
            else:
                call["rawInput"]=raw
            send(id="perm",method="session/request_permission",params={"sessionId":sid,"toolCall":call,"options":[{"kind":"allow_once","name":"Allow once","optionId":"accept"},{"kind":"reject_once","name":"Reject","optionId":"deny"}]})
        elif text=="permission":
            (root/"observed-mode").write_text(mode)
            send(id="perm",method="session/request_permission",params={"sessionId":sid,"toolCall":{"toolCallId":"t","kind":"edit","title":"Write File","rawInput":{"file_path":str(Path.cwd()/"a.txt"),"content":"blue"}},"options":[{"kind":"allow_once","name":"Allow once","optionId":"accept"},{"kind":"allow_always","name":"Always","optionId":"always"},{"kind":"reject_once","name":"Reject","optionId":"deny"}]})
        elif text.splitlines()[0] in {"isolated-command-loop","paired-command-loop"}:
            import subprocess
            assert str(Path.cwd())==setup["cwd"] and not list(Path.cwd().iterdir())
            assert "run_experiment_command" in text
            server=setup["mcpServers"][0]
            child=subprocess.Popen([server["command"],*server["args"]],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            def mcp(method, params, i):
                child.stdin.write(json.dumps({"jsonrpc":"2.0","id":i,"method":method,"params":params})+chr(10))
                child.stdin.flush()
                return json.loads(child.stdout.readline())["result"]
            try:
                mcp("initialize",{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"fixture","version":"1"}},1)
                tools={t["name"]:t["inputSchema"] for t in mcp("tools/list",{},2)["tools"]}
                assert "ask_peer" not in tools
                command_timeout=tools["run_experiment_command"]["properties"]["timeout_seconds"]["maximum"]
                assert command_timeout >= 600
                if text.splitlines()[0]=="paired-command-loop":
                    assert "compare" in tools["run_experiment_command"]["properties"]
                    def run_tool(args,i):
                        out=mcp("tools/call",{"name":"run_experiment_command","arguments":args},i)
                        return json.loads(out["content"][0]["text"])
                    run_tool({"command":"printf '%s' 'int incr(int x) { return x+1; }' > implementation.c"},3)
                    result=run_tool({"command":"make verify-value","compare":{"inputs":["Makefile","verify.c"],
                                                                           "changes":["implementation.c"]}},4)
                    chunk(json.dumps(result));finish();continue
                results=[]
                for i,cmd in enumerate(["test -e renamed.txt","mv original.txt renamed.txt && rm scratch.txt","test -e renamed.txt && cat renamed.txt"]):
                    result=mcp("tools/call",{"name":"run_experiment_command","arguments":{"command":cmd,"timeout_seconds":command_timeout}},i+3)
                    assert not result.get("isError"),result
                    results.append(json.loads(result["content"][0]["text"]))
                chunk(json.dumps(results));finish()
            finally:
                child.terminate();child.wait(timeout=5)
        elif text.splitlines()[0]=="private-candidate-edit":
            path=str(Path.cwd()/"candidate.txt")
            call={"toolCallId":"candidate-edit","kind":"edit"}
            if claude:
                call.update(_meta={"claudeCode":{"toolName":"Write"}},rawInput={"file_path":path,"content":"blue"})
            else:
                update("tool_call",**call,title="Editing files",content=[{"type":"diff","path":path,"oldText":None,"newText":"blue","_meta":{"kind":"add"}}])
                call={"toolCallId":call["toolCallId"],"locations":[{"path":path}]}
            send(id="private-perm",method="session/request_permission",params={"sessionId":sid,"toolCall":call,"options":[{"kind":"allow_always","name":"Always","optionId":"always"},{"kind":"allow_once","name":"Allow once","optionId":"once"}]})
        elif text in ("codex-edit", "codex-edit-inline"):
            change={"type":"diff","path":str(Path.cwd()/"a.txt"),"oldText":None,"newText":"blue"}
            update("tool_call",toolCallId="edit-1",kind="edit",content=[change],title="Edit files")
            call={"toolCallId":"edit-1","locations":[{"path":change["path"]}]}
            if text=="codex-edit-inline":
                call.update(kind="edit",content=[change])
            send(id="perm",method="session/request_permission",params={"sessionId":sid,"toolCall":call,"options":[{"kind":"allow_once","name":"Allow once","optionId":"accept"},{"kind":"reject_once","name":"Reject","optionId":"deny"},{"kind":"allow_always","name":"Always","optionId":"forever"}]})
        elif text=="tool":
            chunk("I will read.");update("agent_thought_chunk",content={"type":"text","text":"Inspect the file."});update("agent_thought_chunk",content={"type":"resource","text":"unsupported"});update("tool_call",toolCallId="t",title="Read",kind="read");chunk("water");chunk("lily");finish()
        elif text=="recall":chunk(state.read_text());finish()
        else:state.write_text(text);chunk(text);finish()
    elif method=="_session/steering":
        assert p["_meta"]["steering"]["idleBehavior"]=="promptRequired"
        send(id=ident,result={"outcome":"injected"})
        if p["prompt"][0]["text"]=="steer-blocks":chunk(json.dumps(p["prompt"]));finish()
    elif ident=="q":chunk(m["result"]["content"]["colour"]);finish()
    elif ident=="private-perm":
        outcome=m["result"]["outcome"].get("optionId")
        if outcome=="once":Path("candidate.txt").write_text("blue")
        chunk(outcome or "denied");finish()
    elif ident=="perm":chunk(m["result"]["outcome"].get("optionId","cancelled"));finish()
"""


@pytest.fixture
def native(tmp_path, monkeypatch):
    # The adapter is a stub. Never link a developer's real Codex account into its session.
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "fixture-codex"))
    project = tmp_path / "project"
    project.mkdir()
    store = tmp_path / "state"
    program = tmp_path / "adapter.py"
    program.write_text(ADAPTER)
    actual = runtime.prepare

    def prepare(*args):
        env, setup = actual(*args)
        env.update(SESSION_STORE=str(store))
        return env, setup

    monkeypatch.setattr(runtime, "prepare", prepare)
    monkeypatch.setattr(runtime, "provider_status", lambda p: {"available": True})
    monkeypatch.setattr(runtime, "node", lambda: sys.executable)
    monkeypatch.setattr(runtime, "entry", lambda p: program)
    monkeypatch.setattr(runtime, "executable", lambda p: sys.executable)
    def configure_codex(_cli, _home, env, **kw):
        env["INITIAL_AGENT_MODE"] = runtime.acp_codex.FULL_MODE if kw["permission_mode"] == "full" else runtime.acp_codex.MODE
    monkeypatch.setattr(runtime.acp_codex, "configure", configure_codex)
    return {
        "provider": "codex",
        "cwd": project,
        "session_key": "main",
        "session_dir": store,
    }


@pytest.mark.parametrize("cancel", [False, True])
def test_claude_connection_retries_only_cleanup_on_windows_sharing_violation(native, monkeypatch, cancel):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    cleanup = runtime.tempfile.TemporaryDirectory.cleanup
    attempts = []

    def locked_once(directory):
        if "chaathans-connection-" in directory.name:
            attempts.append(directory.name)
            if len(attempts) == 1:
                if cancel:
                    asyncio.current_task().cancel()
                error = PermissionError("Sharing violation")
                error.winerror = 32
                raise error
        cleanup(directory)

    monkeypatch.setattr(runtime.tempfile.TemporaryDirectory, "cleanup", locked_once)
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(runtime.inspect_connection("claude"))
    else:
        assert asyncio.run(runtime.inspect_connection("claude"))["models"] == 1
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert not os.path.exists(attempts[0])
    methods = [json.loads(line)["method"] for line in (root / "wire.jsonl").read_text().splitlines()]
    assert methods.count("session/new") == 1


def test_connection_cleanup_failure_keeps_the_pending_cancellation(monkeypatch):
    original = runtime.tempfile.TemporaryDirectory.cleanup
    locked = []

    def fail(directory):
        if not locked:
            asyncio.current_task().cancel()
        locked.append(directory)
        error = PermissionError("Sharing violation")
        error.winerror = 32
        raise error

    async def run():
        async with runtime.connection_directory():
            pass

    monkeypatch.setattr(runtime.tempfile.TemporaryDirectory, "cleanup", fail)
    try:
        with pytest.raises(asyncio.CancelledError) as caught:
            asyncio.run(run())
        assert isinstance(caught.value.__cause__, PermissionError)
    finally:
        if locked:
            original(locked[0])


@pytest.mark.parametrize("secret", ["config", "config_option_update", "sessionUpdate", "update", "sessionId", "acceptEdits"])
def test_redaction_keeps_permission_updates_visible_to_the_session(tmp_path, secret):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def run():
        session = runtime.Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.expected_permission = "default"
        session.id = "fixture"
        session.conn = AsyncMock(prompt_open=True)
        stream = asyncio.StreamReader()
        options = [{"id": "mode", "currentValue": "acceptEdits", "name": secret}]
        params = {"sessionId": session.id, "update": {"sessionUpdate": "config_option_update", "configOptions": options}}
        stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": params}).encode() + b"\n")
        stream.feed_eof()
        decoder = runtime.Connection(SimpleNamespace(stdout=stream), session.notify, None, credential=secret)
        await decoder.reader
        session.conn.send.assert_awaited_once_with({"method": "session/cancel", "params": {"sessionId": session.id}})
        assert session.reported_permission == "acceptEdits"

    asyncio.run(run())


@pytest.mark.parametrize("notification", [
    {"sessionUpdate": "config_option_update"},
    {"sessionUpdate": "config_option_update", "configOptions": None},
    {"sessionUpdate": "current_mode_update", "currentModeId": "default"},
])
def test_credentialed_unchanged_permission_keeps_reader_alive(tmp_path, notification):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def run():
        session = runtime.Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.expected_permission = session.reported_permission = "default"
        session.id = "fixture"
        session.conn = AsyncMock(prompt_open=True)
        stream = asyncio.StreamReader()
        params = {"sessionId": session.id, "update": notification}
        stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": params}).encode() + b"\n")
        stream.feed_data(b'{"jsonrpc":"2.0","id":7,"result":{"text":"ready"}}\n')
        stream.feed_eof()
        decoder = runtime.Connection(SimpleNamespace(stdout=stream), session.notify, None, credential="d")
        pending = asyncio.get_running_loop().create_future()
        decoder.pending[7] = ("session/prompt", pending)
        assert await pending == {"text": "rea[redacted]y"}
        await decoder.reader
        session.conn.send.assert_not_awaited()
        assert session.reported_permission == "default"

    asyncio.run(run())


def test_permission_redaction_still_scrubs_custom_values_and_nested_inputs():
    from chaathans.acp_transport import redact_payload

    message = {"method": "session/update", "params": {
        "sessionId": "fixture", "update": {"sessionUpdate": "current_mode_update", "currentModeId": "private-default"},
    }}
    assert redact_payload(message, "params", None, "private")["update"]["currentModeId"] == "[redacted]-default"
    message = {"method": "session/request_permission", "params": {
        "options": [{"kind": "allow_once", "optionId": "allow_once", "name": "allow_once"}],
        "toolCall": {"rawInput": {"options": [{"kind": "allow_once"}]}},
    }}
    clean = redact_payload(message, "params", None, "allow_once")
    assert clean["options"] == [{"kind": "allow_once", "optionId": "[redacted]", "name": "[redacted]"}]
    assert clean["toolCall"]["rawInput"]["options"] == [{"kind": "[redacted]"}]


def test_claude_load_preserves_required_update_error(native, monkeypatch):
    from chaathans.acp_transport import connection_error

    async def request(*args, **kwargs):
        raise connection_error({"code": -32603, "data": {"details": "This Claude Code is too old to read MCP servers"}})

    async def emit(event):
        pass

    async def run():
        session = runtime.Session("claude", native["cwd"], native["session_dir"], False, False, {})
        monkeypatch.setattr(session, "session_request", request)
        with pytest.raises(AgentError, match="Update Claude Code"):
            await session.restore_session("old", {}, {"resume_session": False, "load_session": True}, emit)

    asyncio.run(run())


def test_claude_full_mode_preserves_startup_connection_error(native, monkeypatch):
    original = runtime.Connection.request

    async def request(connection, method, params, **kwargs):
        if method == "session/set_config_option":
            raise runtime.AgentConnectionFailed("Connection failed.")
        return await original(connection, method, params, **kwargs)

    async def emit(event):
        pass

    async def run():
        try:
            with pytest.raises(runtime.AgentConnectionFailed):
                await runtime.run_agent(**{**native, "provider": "claude"}, prompt="inspect-mode", emit=emit,
                                        extensions={"native_owner_tools": True, "permission_mode": "full"})
        finally:
            await runtime.close_sessions()

    monkeypatch.setattr(runtime.Connection, "request", request)
    asyncio.run(run())


def test_claude_connection_with_older_installed_cli(native, tmp_path):
    from test_core_api import Runtime, client

    class Claude(Runtime):
        def providers(self):
            return [{"id": "claude", "name": "Claude", "available": True, "status": "ready"}]

        inspect_connection = staticmethod(runtime.inspect_connection)

    root = native["session_dir"]
    root.mkdir()
    (root / "legacy-claude").touch()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    with client(tmp_path / "app", Claude()) as http:
        response = http.post("/api/providers/claude/test-connection")
        assert response.is_success, response.text
        assert response.json()["models"] == 1
    methods = [json.loads(line)["method"] for line in (root / "wire.jsonl").read_text().splitlines()]
    assert methods == ["initialize", "session/new", "session/set_config_option"]


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("credential", ["fixture-value", "read", "error", "id", "jsonrpc", "2.0"])
@pytest.mark.parametrize("delivery", ["from the initialize request", "over stdin"])
def test_claude_older_cli_keeps_external_mcp_private(native, monkeypatch, scheduled, credential, delivery):
    root = native["session_dir"]
    root.mkdir()
    (root / "legacy-claude").write_text(delivery)
    plugin = runtime.serpapi_plugin
    (root / "expected-server.json").write_text(json.dumps({
        "name": plugin.NAME, "authorization": "Bearer " + credential,
    }))
    monkeypatch.setattr(plugin, "load_key", lambda ref, storage: credential)
    server = {"name": plugin.NAME, "type": "http", "url": plugin.ENDPOINT,
              "_serpapi_storage": "session", "_serpapi_ref": "fixture"}
    extensions = ({"scheduled_research": True, "scheduled_serpapi": server} if scheduled
                  else {"mcp_servers": [server]})

    async def emit(_event):
        pass

    async def run():
        session = runtime.Session("claude", native["cwd"], root, scheduled, False, extensions)
        try:
            with pytest.raises(AgentError, match="Update Claude Code") as error:
                await session.open(None, emit)
            assert "Private diagnostic" not in str(error.value)
            assert credential not in str(error.value)
        finally:
            await session.close()

    asyncio.run(run())


@pytest.mark.parametrize("scheduled", [False, True])
def test_claude_adapter_keeps_bearer_off_child_command_line(tmp_path, monkeypatch, scheduled):
    """Exercise the pinned ACP adapter and SDK, replacing only Claude Code."""
    from pathlib import Path

    agents = Path(__file__).resolve().parents[1] / "agents"
    monkeypatch.setenv("CHAATHANS_AGENTS_DIR", str(agents))
    if not shutil.which("node") or not runtime.entry("claude").is_file():
        pytest.skip("requires Node and the checkout's agent adapters")
    for key in ("HOME", "USERPROFILE", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(key, str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    cli = tmp_path / "fixture.js"
    cli.write_text(r"""
const fs = require("node:fs");
const path = require("node:path");
if (process.argv.includes("--version")) {
    console.log("2.1.323 (Claude Code)");
    process.exit(0);
}
const token = "fixture-private-value";
const report = path.join(__dirname, "delivery.json");
const inArgs = process.argv.some(arg => arg.includes(token));
fs.writeFileSync(report, JSON.stringify({inArgs}));
require("node:readline").createInterface({input:process.stdin}).once("line", line => {
    const inRequest = line.includes("Bearer " + token);
    fs.writeFileSync(report, JSON.stringify({inArgs, inRequest}));
    process.exit(1);
});
""")
    monkeypatch.setenv("CHAATHANS_NODE", shutil.which("node"))
    monkeypatch.setattr(runtime, "executable", lambda provider: str(cli))
    monkeypatch.setattr(runtime, "provider_status", lambda provider: {"available": True})
    plugin = runtime.serpapi_plugin
    monkeypatch.setattr(plugin, "load_key", lambda ref, storage: "fixture-private-value")
    server = {"name": plugin.NAME, "type": "http", "url": plugin.ENDPOINT,
              "_serpapi_storage": "session", "_serpapi_ref": "fixture"}
    extensions = ({"scheduled_research": True, "scheduled_serpapi": server} if scheduled
                  else {"mcp_servers": [server]})

    async def emit(_event):
        pass

    async def run():
        session = runtime.Session("claude", project, tmp_path / "state", scheduled, False, extensions)
        try:
            with pytest.raises(AgentError) as error:
                await asyncio.wait_for(session.open(None, emit), timeout=20)
            assert (tmp_path / "delivery.json").exists(), str(error.value)
        finally:
            await session.close()

    asyncio.run(run())
    assert json.loads((tmp_path / "delivery.json").read_text()) == {"inArgs": False, "inRequest": True}


@pytest.mark.parametrize(("with_history", "missing_selector"), [(False, False), (True, False), (False, True)])
def test_missing_model_refreshes_before_prompt_and_preserves_history(native, with_history, missing_selector):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([
        {"models": ["old"], "missingSelector": missing_selector}, {"models": ["fixture"]},
    ]))
    events = []

    async def emit(event):
        events.append(event)

    async def run():
        try:
            if with_history:
                first = await runtime.run_agent(**native, prompt="previous turn", emit=emit)
            result = await runtime.run_agent(**native, model="fixture", prompt="recall" if with_history else "new work", emit=emit)
            if with_history:
                assert result["session_id"] == first["session_id"]
            assert result["text"] == ("previous turn" if with_history else "new work")
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    wire = [json.loads(row) for row in (root / "wire.jsonl").read_text().splitlines()]
    methods = [row["method"] for row in wire]
    assert methods.count("initialize") == 2
    assert methods.count("session/prompt") == (2 if with_history else 1)
    assert methods.count("session/load") == int(with_history)
    assert methods[-2:] == ["session/set_config_option", "session/prompt"]
    assert {row["cwd"] for row in wire if row["cwd"]} == {str(native["cwd"])}
    assert not any(event.get("text") == "replayed old content" for event in events)


@pytest.mark.parametrize(("second", "error"), [
    ({"models": ["old"]}, "cannot use model 'fixture'"),
    ({"models": ["fixture"], "mode": "unexpected"}, "did not confirm the requested permission profile"),
])
def test_model_refresh_preserves_real_errors_and_sends_no_prompt(native, second, error):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["old"]}, second]))

    async def emit(_event):
        pass

    async def run():
        try:
            with pytest.raises(AgentError, match=error):
                await runtime.run_agent(**native, model="fixture", prompt="must not run", emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    methods = [json.loads(row)["method"] for row in (root / "wire.jsonl").read_text().splitlines()]
    assert methods == ["initialize", "session/new", "initialize", "session/new"]


def test_catalog_refresh_will_not_replace_an_existing_conversation(native):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["old"]}, {"models": ["fixture"]}]))
    (root / "restore.json").write_text(json.dumps({"capabilities": {"sessionCapabilities": {"resume": {}}}, "error": -32002}))

    async def emit(_event):
        pass

    async def run():
        try:
            await runtime.run_agent(**native, prompt="original", emit=emit)
            with pytest.raises(AgentError, match="could not restore this conversation"):
                await runtime.run_agent(**native, model="fixture", prompt="must not run", emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    methods = [json.loads(row)["method"] for row in (root / "wire.jsonl").read_text().splitlines()]
    assert methods == ["initialize", "session/new", "session/prompt", "initialize", "session/resume"]
    assert [p.read_text() for p in root.glob("history-*")] == ["original"]


@pytest.mark.parametrize(("effort", "expected", "prompts"), [
    ("unknown-effort", "Native model unavailable after dispatch", 1),
    (None, "Native model unavailable after dispatch", 1),
])
def test_effort_and_prompt_errors_do_not_restart_a_turn(native, effort, expected, prompts):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([
        {"models": ["fixture"], "promptError": "Native model unavailable after dispatch"},
    ]))

    async def emit(_event):
        pass

    async def run():
        try:
            with pytest.raises(AgentError, match=expected):
                await runtime.run_agent(**native, prompt="ask once", model="fixture", effort=effort, emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    methods = [json.loads(row)["method"] for row in (root / "wire.jsonl").read_text().splitlines()]
    assert methods.count("initialize") == 1
    assert methods.count("session/prompt") == prompts


def test_optional_effort_rejection_keeps_the_model_on_first_turn_and_restore(native):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models":["fixture"], "effortError":-32603}]))
    (root / "restore.json").write_text(json.dumps({"capabilities":{"sessionCapabilities":{"resume":{}}}}))
    events = []
    async def emit(event):
        events.append(event)
    async def run():
        try:
            first = await runtime.run_agent(**native, model="fixture", effort="high", prompt="first", emit=emit)
            await runtime.close_sessions()
            second = await runtime.run_agent(**native, resume_id=first["session_id"], model="fixture", effort="high",
                                             prompt="recall", emit=emit)
            assert second["text"] == "first"
        finally:
            await runtime.close_sessions()
    asyncio.run(run())
    sessions = [e for e in events if e["type"] == "session"]
    assert [e["continuation"] for e in sessions] == ["new", "resumed"]
    for e in sessions:
        assert e["requested_effort"] == "high" and e["applied_effort"] is None
        assert [(o["category"],o["currentValue"]) for o in e["options"]] == [("model","fixture")]
    methods = [json.loads(row)["method"] for row in (root / "wire.jsonl").read_text().splitlines()]
    assert methods.count("session/prompt") == 2 and methods.count("session/new") == 1
    assert sum(e["type"] == "notice" and "native reasoning setting" in e["text"] for e in events) == 2


def test_native_commands_use_current_advertisement_and_exact_wire_blocks(native):
    async def run():
        state = native["session_dir"]
        state.mkdir()
        (state / "command-catalog").touch()
        events = []

        async def emit(event):
            events.append(event)

        args = {**native, "emit": emit, "extensions": {"native_owner_tools": True}}
        try:
            names = [row["name"] for row in await runtime.discover_commands(native["provider"], native["cwd"], args["extensions"])]
            assert names == ["status", "logout", "$fixture"]
            for invocation in ("/status", "$fixture look up sample"):
                r = await runtime.run_agent(**args, native_command=invocation, prompt="Enriched host context")
                assert json.loads(r["text"]) == [{"type": "text", "text": invocation}]
            assert any(e["type"] == "available_commands" and e["commands"][0]["name"] == "status" for e in events)
            for invalid in ["/unadvertised", "/logout"]:
                with pytest.raises(AgentError, match="does not offer"):
                    await runtime.run_agent(**args, native_command=invalid, prompt="Unused")
            plain = await runtime.run_agent(**args, prompt="/logout")
            assert plain["text"] == "User message:\n/logout"
            with pytest.raises(AgentError, match="interactive owner chat"):
                await runtime.run_agent(**args, native_command="/status", prompt="Unused", background=True)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize(("answers", "outcome"), [
    (['{"outcome":"assessed","assessment":"No findings.","evidence":["The supplied diff preserves the return type."]}'], "assessed"),
    (["I will inspect the files.", '{"outcome":"assessed","assessment":"Return type changed.","evidence":["src/api.py returns None."]}'], "assessed"),
    (['{"outcome":"unavailable","reason":"The generated file is absent from this revision."}'], "unavailable"),
    (["I will inspect the files.", '{"outcome":"assessed","assessment":"All good.","evidence":[]}'], "unconfirmed"),
])
def test_acp_end_turn_requires_a_review_result(native, answers, outcome):
    root = native["session_dir"]
    root.mkdir()
    script = root / "review-responses.json"
    script.write_text(json.dumps(answers))
    events = []

    async def run():
        async def emit(event):
            events.append(event)
        try:
            return await runtime.run_agent(**native, prompt="Review the change.", review=True, emit=emit)
        finally:
            await runtime.close_sessions()

    result = asyncio.run(run())
    assert (result["stop_reason"], result["review_outcome"]) == ("end_turn", outcome)
    assert json.loads(script.read_text()) == []
    assert not any(e["type"] == "delta" for e in events)
    if outcome == "assessed":
        assert json.loads(answers[-1])["evidence"][0] in result["text"]
    assert '"outcome"' not in result["text"]


@pytest.mark.parametrize("answers", [["Result already delivered."], ["", "Recovered report."], [" ", ""]])
def test_scheduled_report_requests_at_most_one_followup_in_the_same_session(native, answers):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    (root / "review-responses.json").write_text(json.dumps(answers))
    events = []
    checks = []

    async def run():
        async def emit(event):
            events.append(event)
        try:
            return await runtime.run_agent(**native, prompt="Prepare today's report.", background=True,
                                           scheduled_report=True, emit=emit, before_prompt=lambda: checks.append(True))
        finally:
            await runtime.close_sessions()

    result = asyncio.run(run())
    assert result["text"].strip() == answers[-1]
    wire = [json.loads(line) for line in (root / "wire.jsonl").read_text().splitlines()]
    assert [entry["id"] for entry in wire if entry["method"] == "session/prompt"] == [result["session_id"]] * len(answers)
    assert len(checks) == len(answers)
    assert sum("returned no report" in e.get("text", "") for e in events) == len(answers) - 1


def test_deep_review_alias_checks_binding(tmp_path):
    from chaathans.orchestration import _windows_review_directory
    from chaathans.store import Problem

    # Simulate the Windows path budget on all hosts, including a surrogate pair.
    padding = 202 - len(str(tmp_path).encode("utf-16-le")) // 2 - 3
    if padding < 0:
        pytest.skip("Temporary root is too deep for a Windows review")
    root = tmp_path / ("d" * padding + "\U0001f4c2")
    directory = root / ("a" * 64)
    if padding > 46:
        existing = tmp_path / ("b" * (padding - 46) + "\U0001f4c2") / directory.name
        existing.mkdir(parents=True)
        assert _windows_review_directory(existing) == existing
        # Frozen Codex reviews launch in experiment-agent, seven units longer.
        with pytest.raises(Problem, match="too long"):
            _windows_review_directory(existing, frozen_codex=True)
        assert not existing.with_name("a" * 32).exists()
        fresh = existing.with_name("b" * 64)
        assert _windows_review_directory(fresh, frozen_codex=True).name == "b" * 32
    alias = _windows_review_directory(directory)
    assert alias.parent == root
    assert _windows_review_directory(directory) == alias
    with pytest.raises(Problem, match="does not match"):
        _windows_review_directory(root / ("a" * 63 + "b"))
    with pytest.raises(Problem, match="too long"):
        _windows_review_directory(root / "too-deep-for-launch" / directory.name)


def test_configured_review_remains_blocked_after_a_plan_only_acp_reply(native, tmp_path):
    from test_core_api import Runtime, client, eventually, post, project

    class WriterAndReviewer(Runtime):
        recommend_review = True

        def providers(self):
            return [*super().providers(), {"id": "codex", "available": True}]

        async def run_agent(self, **kwargs):
            if kwargs["review"]:
                return await runtime.run_agent(**kwargs)
            return await super().run_agent(**kwargs)

    root = native["session_dir"]
    root.mkdir()
    (root / "review-responses.json").write_text(json.dumps(["I'll inspect the files.", "Checking the repository."]))
    data = tmp_path / "app"
    if os.name == "nt":
        # Exercise CreateProcess with the fixture reviewer in a deeply nested workspace.
        data = tmp_path / ("d" * max(3, 159 - len(str(tmp_path).encode("utf-16-le")) // 2))
    with client(data, WriterAndReviewer()) as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"], "provider": "test"})
        http.patch("/api/projects/" + p["id"], json={"reviewer_profiles":[
            {"name":"Independent", "provider":"codex", "automatic":True}
        ]}).raise_for_status()
        writer = post(http, "/chats/" + chat["id"] + "/messages", {"content":"Explain the API."})["run"]
        peer = eventually(lambda: next((r for r in http.get("/api/chats/" + chat["id"]).json()["runs"]
                                       if r.get("review_of") == writer["id"] and r["status"] == "blocked"), None))
        assert (peer["stop_reason"], peer["review_outcome"]) == ("end_turn", "unconfirmed")
        messages = http.get("/api/chats/" + chat["id"]).json()["messages"]
        replies = [m for m in messages if m.get("run_id") == peer["id"] and m["role"] == "assistant"]
        assert [m["id"] for m in replies] == [peer["final_message_id"]]
        assert "inspect the files" in replies[0]["content"]


@pytest.mark.parametrize("change", ["branch", "policy", None])
def test_prompt_guard_runs_after_waiting_for_adapter_stdin(native, monkeypatch, change):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    send = runtime.Connection.send
    waiting = []

    async def contend(conn, message, **kwargs):
        if message.get("method") == "session/prompt":
            await conn.lock.acquire()

            def release():
                waiting.append(conn.prompt_open)
                conn.lock.release()

            asyncio.get_running_loop().call_soon(release)
        await send(conn, message, **kwargs)

    def verify():
        if waiting and change == "branch":
            raise RuntimeError("branch changed")

    def authorize():
        if waiting and change == "policy":
            raise RuntimeError("policy changed")

    async def emit(_event):
        pass

    async def run():
        try:
            await runtime.run_agent(**native, prompt="Inspect files", emit=emit,
                                    before_prompt=runtime.PromptGuard(verify, authorize))
        finally:
            await runtime.close_sessions()

    monkeypatch.setattr(runtime.Connection, "send", contend)
    if change:
        with pytest.raises(RuntimeError, match=change + " changed"):
            asyncio.run(run())
    else:
        asyncio.run(run())
    assert waiting == [False]
    wire = [json.loads(line)["method"] for line in (root / "wire.jsonl").read_text().splitlines()]
    assert wire.count("session/prompt") == int(not change)


@pytest.mark.parametrize("checkout", [False, True])
def test_writer_gate_runs_after_startup_before_prompt_delivery(native, checkout):
    import threading

    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    owner = threading.get_ident()
    verified = []

    async def emit(_event):
        pass

    def verify():
        assert threading.get_ident() != owner
        verified.append(True)

    def revoke():
        assert threading.get_ident() == owner
        assert verified == ([True] if checkout else [])
        raise RuntimeError("Owner disabled revisions")

    guard = runtime.PromptGuard(verify, revoke) if checkout else revoke
    with pytest.raises(RuntimeError, match="Owner disabled revisions"):
        asyncio.run(runtime.run_agent(**native, prompt="Private correction", emit=emit, before_prompt=guard))
    wire = (native["session_dir"] / "wire.jsonl").read_text()
    methods = [json.loads(line)["method"] for line in wire.splitlines()]
    assert "session/new" in methods and "session/prompt" not in methods


@pytest.mark.skipif(os.name != "nt", reason="Git for Windows")
def test_windows_adapter_inherits_chat_checkout_git_settings(native, monkeypatch):
    folder = native["cwd"] / "chat-worktrees" / "0123456789abcdef"
    folder.mkdir(parents=True)
    (folder / ".git").touch()
    native["cwd"] = folder
    spawn = asyncio.create_subprocess_exec
    settings = []

    async def observe(*args, **kwargs):
        if kwargs.get("cwd") == folder:
            settings.append({k: v for k, v in kwargs["env"].items() if k.startswith("GIT_CONFIG_")})
        return await spawn(*args, **kwargs)

    async def emit(_event):
        pass

    async def run():
        try:
            await runtime.run_agent(**native, prompt="Inspect files", emit=emit)
        finally:
            await runtime.close_sessions()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe)
    asyncio.run(run())
    assert settings == [{"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.longpaths", "GIT_CONFIG_VALUE_0": "true"}]


def test_prompt_ownership_on_a_reused_stdio_connection(native):
    async def run():
        session_id = None

        async def prompt(wire, expected_deltas):
            nonlocal session_id
            deltas = []

            async def emit(event):
                if event["type"] == "delta":
                    deltas.append(event["text"])

            result = await runtime.run_agent(**native, prompt="wire-messages " + json.dumps(wire),
                                             resume_id=session_id, emit=emit)
            if session_id is not None:
                assert result["session_id"] == session_id
            session_id = result["session_id"]
            assert deltas == expected_deltas
            return result["text"]

        try:
            assert await prompt([["north", "North."], None, ["north", "Too late."]], ["North."]) == "North."
            assert await prompt([["south", "South"], ["north", "Too late."], ["south", "."], None],
                                ["South", "."]) == "South."
            assert await prompt([["north", "Working."], ["south", "Done."], None],
                                ["Working.", "Done."]) == "Done."
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


def test_native_history_survives_process_restart_and_separate_chats(native):
    async def run():
        events = []

        async def emit(event):
            events.append(event)

        async def turn(prompt, **kwargs):
            return await runtime.run_agent(
                **{**native, **kwargs}, prompt=prompt, emit=emit
            )

        try:
            first = await turn("random-fixture", model="fixture")
            followup = await turn("recall", resume_id=first["session_id"])
            assert followup["text"] == first["text"] == "random-fixture"
            assert first["session_id"] == followup["session_id"]
            await runtime.close_sessions()
            resumed = await turn("recall", resume_id=first["session_id"])
            assert resumed == followup
            distinct = await turn("different", session_key="other")
            assert distinct["session_id"] != first["session_id"]
            assert [e["continuation"] for e in events if e["type"] == "session"] == [
                "new",
                "live",
                "loaded",
                "new",
            ]
            assert "replayed old content" not in [e.get("text") for e in events]
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("resume,load,error,methods", [
    ({}, False, None, ["session/resume"]),
    ({}, True, None, ["session/resume"]),
    (None, True, None, ["session/load"]),
    ({}, True, -32601, ["session/resume", "session/load"]),
    ({}, False, -32601, ["session/resume", "session/new"]),
    ({}, True, -32002, ["session/resume", "session/new"]),
    ({}, True, -32000, ["session/resume"]),
])
def test_restore_uses_advertised_capabilities(native, resume, load, error, methods):
    directory = native["session_dir"]
    directory.mkdir()
    (directory / "restore.json").write_text(json.dumps({
        "capabilities": {"sessionCapabilities": {"resume": resume}, "loadSession": load}, "error": error,
    }))
    events = []

    async def emit(event):
        events.append(event)

    async def exercise():
        try:
            first = await runtime.run_agent(**native, prompt="chat context", emit=emit)
            await runtime.close_sessions()
            second = runtime.run_agent(**native, prompt="recall", emit=emit, resume_id=first["session_id"],
                                       fresh_prompt=lambda: "bounded handoff")
            if error == -32000:
                with pytest.raises(runtime.AgentAuthenticationRequired):
                    await second
            else:
                result = await second
                fresh = methods[-1] == "session/new"
                assert (result["session_id"] != first["session_id"]) == fresh
                assert result["text"] == ("bounded handoff" if fresh else "chat context")
                assert not any(e.get("text") == "replayed old content" for e in events)
            assert (directory / "lifecycle").read_text().splitlines() == ["session/new", *methods]
        finally:
            await runtime.close_sessions()

    asyncio.run(exercise())


@pytest.mark.parametrize("change", ["visual", "model", "restore"])
def test_redacted_session_id_stays_private_across_reopen(native, monkeypatch, change):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["old"]}, {"models": ["fixture"]}]))
    raw = "synthetic-token-one"
    alias = "[redacted]-one"
    program = root.parent / "adapter.py"
    program.write_text(ADAPTER.replace("str(uuid.uuid4())", repr(raw)))
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: ("synthetic-token",))
    events = []

    async def emit(event):
        events.append(event)

    async def run():
        try:
            first = await runtime.run_agent(**native, prompt="previous turn", emit=emit)
            assert first["session_id"] == alias
            record, = root.rglob("native-session")
            assert not record.read_text()
            resume = alias
            if change == "restore":
                # An older record may predate the configured secret.
                await runtime.close_sessions()
                record.write_text(raw)
                resume = raw
            result = await runtime.run_agent(**native, prompt="recall", emit=emit, resume_id=resume,
                                             model="fixture" if change == "model" else None,
                                             extensions={"dynamic_chat_ui": change == "visual"})
            assert result["session_id"] == alias and result["text"] == "previous turn"
            assert raw not in str(events) and not record.read_text()
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    wire = [json.loads(row) for row in (root / "wire.jsonl").read_text().splitlines()]
    assert [row["id"] for row in wire if row["method"] == "session/load"] == [raw]


def test_dynamic_visual_setting_tracks_each_turn_in_the_same_chat(native):
    native["session_dir"].mkdir()
    (native["session_dir"] / "restore.json").write_text('{"capabilities": {}}')

    async def emit(_event):
        pass

    async def run():
        try:
            previous = None
            for enabled in (False, True, True, False):
                result = await runtime.run_agent(**native, prompt="inspect-blocks", emit=emit, resume_id=previous,
                                                 extensions={"dynamic_chat_ui": True} if enabled else {})
                assert ("show_visual" in json.loads(result["text"])[1]["text"]) == enabled
                assert previous is None or result["session_id"] == previous
                previous = result["session_id"]
                assert not list(native["session_dir"].glob("*/workspace-proposals/visual-capable"))
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    assert (native["session_dir"] / "lifecycle").read_text().splitlines() == ["session/new", "session/load", "session/load"]


def test_visual_toggle_bounds_session_restore_and_cleans_up(native, monkeypatch):
    root = native["session_dir"]
    root.mkdir()

    async def emit(_event):
        pass

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    async def run():
        try:
            first = await runtime.run_agent(**native, prompt="inspect-blocks", emit=emit)
            monkeypatch.setattr(runtime.Session, "open", stalled)
            monkeypatch.setattr(runtime, "SESSION_REOPEN_TIMEOUT", 0.05)
            with pytest.raises(AgentError, match="timed out.*visual"):
                await asyncio.wait_for(runtime.run_agent(
                    **native, prompt="inspect-blocks", emit=emit, resume_id=first["session_id"],
                    extensions={"dynamic_chat_ui": True}), 3)
            assert not list(root.glob("*/workspace-proposals/visual-capable"))
            assert not any(directory.is_relative_to(root) for directory in runtime.SESSIONS)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


def test_visual_toggle_without_restore_does_not_advertise_an_uncached_tool(native):
    root = native["session_dir"]
    root.mkdir()
    (root / "restore.json").write_text('{"capabilities":{"loadSession":false}}')

    async def emit(_event):
        pass

    async def run():
        try:
            for enabled in (False, True):
                result = await runtime.run_agent(**native, prompt="inspect-blocks", emit=emit,
                                                 extensions={"dynamic_chat_ui": enabled})
                assert "show_visual" not in json.loads(result["text"])[1]["text"]
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    assert (root / "lifecycle").read_text().splitlines() == ["session/new"]


def test_native_command_does_not_reload_visual_session(native):
    root = native["session_dir"]
    root.mkdir()
    (root / "command-catalog").touch()
    (root / "restore.json").write_text('{"capabilities":{}}')

    async def emit(_event):
        pass

    async def run():
        try:
            options = {"native_owner_tools": True, "dynamic_chat_ui": True}
            for command in (None, "/status", None):
                result = await runtime.run_agent(**native, prompt="inspect-blocks", emit=emit, native_command=command,
                                                 extensions={"native_owner_tools": True} if command else options)
                if not command:
                    assert "show_visual" in json.loads(result["text"])[1]["text"]
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    assert (root / "lifecycle").read_text().splitlines() == ["session/new"]


@pytest.mark.parametrize(("provider", "name"), [("codex", "Codex"), ("claude", "Claude")])
def test_native_turn_reaches_the_adapter_with_host_and_current_agent(native, provider, name):
    async def run():
        async def emit(_event):
            pass

        async def inspect(**options):
            result = await runtime.run_agent(**{**native, "provider": provider}, prompt="inspect-blocks", emit=emit, **options)
            request, context = json.loads(result["text"])
            assert request == {"type": "text", "text": "inspect-blocks"}
            assert context["annotations"]["audience"] == ["assistant"]
            assert "Chaathans" in context["text"] and name in context["text"]
            return result["session_id"], context["text"]

        try:
            session, default = await inspect()
            assert "model selection as" not in default
            _, selected = await inspect(resume_id=session, model="fixture")
            assert '"Fixture Model"' in selected
            await runtime.close_sessions()
            _, restored = await inspect(resume_id=session)
            assert "model selection as" not in restored
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["codex", "claude"])
@pytest.mark.parametrize("scheduled", [False, True])
def test_native_search_survives_locked_builtin_and_recovers_after_reconnect(native, monkeypatch, provider, scheduled):
    plugin = runtime.serpapi_plugin

    class Vault:
        def get_password(self, service, ref):
            if ref == "old-private-reference":
                raise RuntimeError("vault-specific-private-details")
            assert ref == "new-private-reference"
            return "synthetic-only-secret"

    monkeypatch.setattr(plugin, "vault", Vault)
    server = {"name": plugin.NAME, "type": "http", "url": plugin.ENDPOINT,
              "_serpapi_storage": "system", "_serpapi_ref": "old-private-reference"}
    extra = {"name": "docs", "type": "http", "url": "https://example.invalid/mcp"}

    def extensions(builtin):
        if scheduled:
            return {"scheduled_research": True, "scheduled_serpapi": builtin}
        return {"native_web_search": True, "mcp_servers": [builtin, extra]}

    async def run():
        events = []

        async def emit(event):
            events.append(event)

        async def send(config):
            events.clear()
            result = await runtime.run_agent(**{**native, "provider": provider}, prompt="inspect-blocks", emit=emit,
                                             background=scheduled, extensions=config)
            return result["session_id"], json.loads(result["text"])[-1]["text"]

        try:
            with pytest.raises(AgentError, match="Invalid .*configuration|Invalid scheduled search"):
                await send(extensions({**server, "command": "unexpected"}))
            if not scheduled:
                broken = {**extra, "bearer_env": "NONEXISTENT_CHAATHANS_FIXTURE_ENV"}
                with pytest.raises(AgentError, match="needs its configured host environment variable"):
                    await send({"native_web_search": True, "mcp_servers": [server, broken]})
                with pytest.raises(plugin.CredentialUnavailable):
                    await send({"mcp_servers": [server]})

            first, _ = await send(extensions(server))
            reused, guidance = await send(extensions(server))
            assert reused == first and "SerpApi is disconnected" in guidance
            notices = [e["text"] for e in events if e["type"] == "notice" and "SerpApi" in e["text"]]
            assert len(notices) == 1 and "Reconnect" in notices[0]
            assert all(value not in json.dumps(events) for value in
                       ("old-private-reference", "vault-specific-private-details", "synthetic-only-secret"))
            if not scheduled:
                active = next(s for s in runtime.SESSIONS.values() if s.id == first)
                assert active.extensions["mcp_servers"] == [extra]
            restored, guidance = await send(extensions({**server, "_serpapi_ref": "new-private-reference"}))
            assert restored != first and "SerpApi is disconnected" not in guidance
            assert not any(e["type"] == "notice" and "SerpApi" in e["text"] for e in events)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("resume", [False, True])
def test_claude_withholds_prompt_if_native_mode_is_unconfirmed(native, resume):
    async def run():
        native["provider"] = "claude"
        events = []

        async def emit(event):
            events.append(event)

        session_id = None
        try:
            if resume:
                first = await runtime.run_agent(**native, prompt="original", emit=emit)
                session_id = first["session_id"]
                await runtime.close_sessions()
                events.clear()
            native["session_dir"].mkdir(exist_ok=True)
            (native["session_dir"] / "refuse-mode").touch()
            with pytest.raises(AgentError, match="did not confirm the requested permission mode"):
                await runtime.run_agent(**native, prompt="must not run", emit=emit, resume_id=session_id)
            assert not any(event["type"] in ("session", "delta") for event in events)
            histories = [p.read_text() for p in native["session_dir"].glob("history-*")]
            assert histories == (["original"] if resume else [""])
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


def test_claude_auto_follows_model_changes_and_restored_session(native):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{
        "models": ["supported", "other"], "permissionChoices": ["default", "auto", "acceptEdits"],
        "effectiveAuto": {"other": "acceptEdits"},
    }]))
    events = []

    async def emit(event):
        events.append(event)

    async def turn(model, **extra):
        result = await runtime.run_agent(**{**native, "provider": "claude"}, model=model, prompt="inspect-mode",
                                         emit=emit, extensions={"native_owner_tools": True}, **extra)
        return result["text"], result["session_id"]

    async def run():
        try:
            mode, sid = await turn("supported")
            assert mode == "auto"
            assert await turn("other") == ("default", sid)
            assert await turn("other") == ("default", sid)
            assert await turn("supported") == ("auto", sid)
            await runtime.close_sessions()
            assert await turn("other", resume_id=sid) == ("default", sid)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    sessions = [e for e in events if e["type"] == "session"]
    assert [e["native_permission"] for e in sessions] == ["auto", "default", "default", "auto", "default"]
    assert sessions[-1]["continuation"] == "loaded"
    assert len([e for e in events if e["type"] == "notice" and "Manual permissions" in e["text"]]) == 2


@pytest.mark.parametrize(("choices", "policy", "expected"), [
    (["default", "plan"], {}, "default"),
    (["default", "auto"], {"refuseAuto": True}, "default"),
    (["default", "auto"], {"effectiveAuto": {"fixture": "bypassPermissions"}}, None),
])
def test_claude_auto_accepts_only_confirmed_assisted_or_manual_permissions(native, choices, policy, expected):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"], "permissionChoices": choices, **policy}]))
    events = []
    async def emit(event):
        events.append(event)

    async def run():
        try:
            response = runtime.run_agent(**{**native, "provider": "claude"}, model="fixture", prompt="inspect-mode",
                                         extensions={"native_owner_tools": True}, emit=emit)
            if expected is None:
                with pytest.raises(AgentError, match="did not confirm"):
                    await response
            else:
                assert (await response)["text"] == expected
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    wire = [json.loads(line) for line in (root / "wire.jsonl").read_text().splitlines()]
    assert any(r["value"] == "auto" for r in wire) == ("auto" in choices)
    assert any(r["method"] == "session/prompt" for r in wire) == bool(expected)
    assert bool([e for e in events if e["type"] == "notice" and "Manual permissions" in e["text"]]) == bool(expected)


@pytest.mark.parametrize(("access", "options", "expected"), [
    ("ask", {}, "default"), ("full", {}, "bypassPermissions"),
    ("auto", {"background": True}, "default"), ("auto", {"review": True}, "default"),
])
def test_claude_selects_native_auto_only_for_foreground_owner_auto(native, access, options, expected):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"], "permissionChoices": ["default","auto"]}]))
    async def emit(event):
        pass
    async def run():
        try:
            result = await runtime.run_agent(**{**native, "provider": "claude"}, prompt="inspect-mode", emit=emit,
                                             extensions={"native_owner_tools": True, "permission_mode": access}, **options)
            assert (root / "observed-mode").read_text() == expected
        finally:
            await runtime.close_sessions()
    asyncio.run(run())
    assert all(json.loads(line)["value"] != "auto" for line in (root / "wire.jsonl").read_text().splitlines())


@pytest.mark.parametrize(("expected", "reported", "cancel"), [
    ("auto", "auto", False), ("auto", "default", False), ("default", "auto", True),
    ("auto", "acceptEdits", True), ("auto", "bypassPermissions", True), ("auto", "unknown", True),
])
def test_claude_observes_permission_changes_during_prompt(tmp_path, expected, reported, cancel):
    from unittest.mock import AsyncMock

    session = runtime.Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
    session.expected_permission = session.reported_permission = expected
    session.id = "fixture"
    session.conn = AsyncMock(prompt_open=True)
    asyncio.run(session.notify("session/update", {
        "sessionId": session.id, "update": {"sessionUpdate": "config_option_update",
            "configOptions": [{"id": "mode", "currentValue": reported, "options": [{"value": "auto"}]}]},
    }))
    assert session.reported_permission == reported
    if cancel:
        session.conn.send.assert_awaited_once_with({"method": "session/cancel", "params": {"sessionId": session.id}})
    else:
        session.conn.send.assert_not_called()


def test_incompatible_resume_is_an_explicit_handoff(native):
    async def run():
        events = []

        async def emit(e):
            events.append(e)

        try:
            await runtime.run_agent(
                **native, prompt="hello", emit=emit, resume_id="foreign"
            )
            assert events[0]["type"] == "notice"
            assert events[1]["continuation"] == "handoff"
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


def test_native_notification_deltas_and_tool_boundaries(native):
    async def run():
        events = []

        async def emit(e):
            events.append(e)

        try:
            result = await runtime.run_agent(**native, prompt="tool", emit=emit)
            replies = [e for e in events if e["type"] == "delta"]
            assert "".join(e["text"] for e in replies) == "I will read.waterlily"
            assert next(e["text"] for e in replies if e.get("new_message")) == "water"
            assert result["text"] == "waterlily"
            assert [e["text"] for e in events if e["type"] == "reasoning"] == ["Inspect the file."]
            assert result["usage"]["totalTokens"] == 14
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("credential", ["id", "options", "category", "currentValue", "value"])
def test_public_options_preserve_schema_but_scrub_nested_payloads(tmp_path, credential):
    from types import SimpleNamespace

    session = runtime.Session("claude", tmp_path, tmp_path, False, False, {})
    session.conn = SimpleNamespace(credentials=(credential,))
    session.options = [{
        "category": "model", "id": "model", "currentValue": "fixture",
        "options": [{"value": "fixture", "name": credential, "extra": {credential: credential}}],
    }]
    public, = session.public_options()
    assert public["category"] == public["id"] == "model"
    assert public["currentValue"] == "fixture"
    assert public["options"] == [{"value": "fixture", "name": "[redacted]", "extra": {"[redacted]": "[redacted]"}}]
    assert session.options[0]["options"][0]["name"] == credential


def test_confirmed_manual_permission_is_private_to_the_session(native, monkeypatch):
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: ("default",))
    sessions = []

    async def emit(event):
        if event["type"] == "session":
            sessions.append(event)

    async def run():
        try:
            await runtime.run_agent(**{**native, "provider": "claude"}, prompt="hello",
                                    extensions={"native_owner_tools": True, "permission_mode": "ask"}, emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    event, = sessions
    assert event["native_permission"] == "[redacted]"
    assert event["native_manual"] is True


@pytest.mark.parametrize("credential", ["model", "ode"])
def test_model_selector_is_private_to_the_session(native, monkeypatch, credential):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"], "permissionChoices": ["default", "auto"]}]))
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: (credential,))
    events = {}

    async def emit(event):
        if event["type"] in ("session", "config_options"):
            events[event["type"]] = event["options"]

    async def run():
        try:
            await runtime.run_agent(**{**native, "provider": "claude"}, model="fixture", prompt="config-selection",
                                    extensions={"native_owner_tools": True}, emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    assert set(events) == {"session", "config_options"}
    for options in events.values():
        assert credential not in json.dumps(options)
        assert options[0]["category"] == "model".replace(credential, "[redacted]")


def test_tool_input_cannot_claim_the_config_option_id_exception(native, monkeypatch):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"]}]))
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: ("id", "options", "value"))
    inputs = []

    async def emit(event):
        if event["type"] == "tool" and "input" in event:
            inputs.append(json.loads(event["input"]))

    async def run():
        try:
            await runtime.run_agent(**{**native, "provider": "claude"}, model="fixture",
                                    prompt="tool-config-payload", emit=emit)
        finally:
            await runtime.close_sessions()

    asyncio.run(run())
    assert inputs == [{"configOptions": [
        {"[redacted]": "[redacted]"}, {"configOptions": {"[redacted]": "x"}},
        {"[redacted]": [{"[redacted]": "x"}]},
    ]}]


@pytest.mark.parametrize("credential", ["id", "configOptions", "currentValue", "mode", "default", "value", "options",
                                        "optionId", "allow_once", "sessionId", "auto"])
def test_claude_permission_round_trip_with_protocol_key_as_credential(native, monkeypatch, credential):
    root = native["session_dir"]
    root.mkdir()
    (root / "handshakes.json").write_text(json.dumps([{"models": ["fixture"], "permissionChoices": ["default", "auto"]}]))
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: (credential,))

    async def emit(event):
        pass

    async def ask(question):
        assert question["kind"] == "permission"
        return {"option": "accept"}

    async def run():
        try:
            call = runtime.run_agent(**{**native, "provider": "claude"}, model="fixture", prompt="permission",
                                     extensions={"native_owner_tools": True}, emit=emit, ask=ask)
            assert (await asyncio.wait_for(call, timeout=10))["text"] == "accept"
            assert (root / "observed-mode").read_text() == "auto"
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("source", ["direct", "cached", "updated", "literal"])
def test_never_approve_a_scrubbed_tool_input(native, monkeypatch, source):
    monkeypatch.setattr(runtime, "session_secrets", lambda *_: ("fixture-private-colour", "tool_call", "another-secret"))
    shown, events = [], []

    async def emit(event):
        events.append(event)

    async def ask(form):
        shown.append(form)
        return {"option": "accept"}

    async def run():
        try:
            return await runtime.run_agent(**{**native, "provider": "claude"}, prompt="protected-" + source,
                                           extensions={"native_owner_tools": True}, emit=emit, ask=ask)
        finally:
            await runtime.close_sessions()

    result = asyncio.run(run())
    assert "fixture-private-colour" not in json.dumps([events, shown])
    if source == "literal":
        assert result["text"] == "accept" and len(shown) == 1
    else:
        assert not shown and result["text"] == "cancelled"


def test_forms_steering_and_permission_decisions(native):
    async def run():
        steering = []

        async def emit(e):
            pass

        async def ready(callback):
            steering.append(callback)

        async def ask(form):
            if form.get("kind") == "permission":
                assert form["requestedSchema"]["properties"]["option"]["enum"] == [
                    "accept",
                    "deny",
                ]
                return {"option": "accept"}
            assert await steering[-1]("Use blue")
            return {"colour": "blue"}

        try:
            for provider, prompt, background, expected in [
                ("claude", "ask", False, "blue"),
                ("claude", "permission", False, "accept"),
                ("claude", "permission", True, "cancelled"),
                ("codex", "permission", False, "cancelled"),
            ]:
                res = await runtime.run_agent(
                    **{**native, "provider": provider},
                    prompt=prompt,
                    background=background,
                    emit=emit,
                    ask=ask,
                    on_steer_ready=ready,
                )
                assert res["text"] == expected
        finally:
            await runtime.close_sessions()

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_full_access_is_confirmed_and_isolated_from_ordinary_and_automated_turns(native, provider):
    async def emit(event):
        pass

    async def run():
        async def turn(mode, **kw):
            return await runtime.run_agent(**{**native, "provider": provider}, prompt="inspect-mode",
                                           emit=emit, extensions={"permission_mode": mode}, **kw)
        try:
            auto = await turn("auto")
            full = await turn("full", resume_id=auto["session_id"])
            assert full["text"] == ("bypassPermissions" if provider == "claude" else "agent-full-access")
            assert auto["session_id"] != full["session_id"]
            assert auto["session_id"] == (await turn("auto", resume_id=full["session_id"]))["session_id"]
            assert auto["text"] == (await turn("full", background=True))["text"]
            await turn("full", review=True)
            assert (native["session_dir"] / "observed-mode").read_text() == auto["text"]
            await runtime.close_sessions()
            (native["session_dir"] / "refuse-mode").touch()
            with pytest.raises(AgentError, match="did not confirm"):
                await turn("full", resume_id=full["session_id"])
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


def test_ask_uses_correlated_codex_diffs_and_one_time_grants(native):
    async def emit(event):
        pass

    async def run():
        try:
            # Only the first prompt can rely on a cached diff for edit-1.
            # Repeating that ID requires the patch in the request itself.
            shown = []
            for prompt, decision in (("codex-edit", "accept"), ("codex-edit", "cancelled"), ("codex-edit-inline", "deny")):
                async def ask(form):
                    shown.append(prompt)
                    tool = form["tool"]
                    assert tool["kind"] == "edit"
                    preview = json.loads(tool["input"])
                    assert preview["changes"][0]["newText"] == "blue"
                    assert form["requestedSchema"]["properties"]["option"]["enum"] == ["accept", "deny"]
                    return {"option": decision}
                res = await runtime.run_agent(**native, prompt=prompt, extensions={"permission_mode": "ask"}, emit=emit, ask=ask)
                assert res["text"] == decision
            res = await runtime.run_agent(**native, prompt="permission", extensions={"permission_mode": "ask"}, emit=emit, ask=ask)
            assert res["text"] == "cancelled"
            assert shown == ["codex-edit", "codex-edit-inline"]
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


def test_codex_ask_rejects_a_partial_or_outside_patch(tmp_path):
    work = tmp_path / "project"
    work.mkdir()
    first = work / "one.py"
    change = {"type": "diff", "path": str(first), "oldText": None, "newText": "x"}
    locations = [{"path": str(first)}]
    complete = {"locations": locations, "content": [change]}
    assert runtime.acp_codex.edit_preview(work, complete, None)["changes"] == [change]
    partial = {"locations": [*locations, {"path": str(work / "omitted.py")}]}
    assert runtime.acp_codex.edit_preview(work, partial, [change]) is None
    first.symlink_to(tmp_path / "outside.py")
    assert runtime.acp_codex.edit_preview(work, complete, None) is None


@pytest.mark.parametrize("provider", ["codex", "claude"])
@pytest.mark.parametrize("task", ["experiment", "saved_routine", "github_fix", "review_edits"])
def test_private_candidate_edit_completes_over_acp_without_owner_input(native, provider, task, monkeypatch):
    # The portable, restricted fallback uses the native file tool when a local OS command sandbox is unavailable.
    monkeypatch.setattr(runtime.experiment_shell, "supported", lambda:False)
    async def run():
        events = []
        async def emit(event):
            events.append(event)
        try:
            background = task != "review_edits"
            options = {"maintainer_experiment":True} if background else {"review_edits":True}
            (native["cwd"] / "eval.py").write_text("print(42)")
            if task == "github_fix":
                options["github_fix"] = True
            elif task == "saved_routine":
                options["experiment_focus"] = "eval.py"
            result = await runtime.run_agent(**{**native, "provider":provider}, prompt="private-candidate-edit",
                                             background=background, extensions=options, emit=emit)
            assert result["text"] == "once"
            edit, = (event for event in events if event["type"] == "experiment_edit")
            assert edit["path"] == "candidate.txt" and edit["content"] == "blue"
            assert not (native["cwd"] / "candidate.txt").exists()
            auto_checks = [e.get("phase") for e in events if e.get("source") == "experiment_eval"]
            assert auto_checks == (["baseline", "candidate"] if task == "saved_routine" else [])
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_explicit_ask_in_a_private_review_copy_is_respected(native, provider):
    async def run():
        decisions = []
        async def emit(_):
            pass
        async def decide(form):
            decisions.append(form)
            return {}
        try:
            result = await runtime.run_agent(**{**native, "provider":provider}, prompt="private-candidate-edit",
                                             extensions={"review_edits":True, "permission_mode":"ask"}, emit=emit, ask=decide)
            assert result["text"] == "denied"
            assert [form["kind"] for form in decisions] == ["permission"]
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_full_access_refuses_private_copies(native, provider):
    async def emit(event):
        pass
    with pytest.raises(AgentError, match="private review copy"):
        asyncio.run(runtime.run_agent(**{**native, "provider": provider}, prompt="never sent", emit=emit,
                                      extensions={"permission_mode": "full", "review_edits": True}))
    if provider == "codex":
        (native["cwd"] / ".codex").mkdir()
        (native["cwd"] / ".codex" / "config.toml").touch()
        with pytest.raises(AgentError, match="private review copy"):
            asyncio.run(runtime.run_agent(**native, prompt="never sent", emit=emit, extensions={"permission_mode": "full"}))


def test_cancel_and_invalid_model(native):
    async def run():
        stop = asyncio.Event()

        async def emit(e):
            if e["type"] == "delta":
                stop.set()

        try:
            with pytest.raises(asyncio.CancelledError):
                await runtime.run_agent(**native, prompt="wait", emit=emit, cancel=stop)
            with pytest.raises(AgentError, match="Available choices: fixture"):
                await runtime.run_agent(
                    **native, prompt="unsent", emit=emit, model="bad"
                )
        finally:
            await runtime.close_sessions()

    asyncio.run(asyncio.wait_for(run(), 8))


def test_disposable_source_filters_links_private_files_and_credentials(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("outside")
    (p / "linked.py").symlink_to(outside)
    os.link(outside, p / "hard.py")
    if hasattr(os, "mkfifo"):
        os.mkfifo(p / "fifo.txt")
    (p / ".git").mkdir()
    (p / ".git" / "a.txt").write_text("hidden")
    (p / "config.json").write_text(
        json.dumps({"api_key": "abcdefghijklmnopqrstuvwxyz"})
    )
    (p / "sample.py").write_text("hello")
    (p / "escape").symlink_to(tmp_path)
    assert set(snapshot(p)) == {"config.json", "sample.py"}
    assert snapshot(p)["config.json"]["text"] == (p/"config.json").read_text()


def test_verified_account_window_never_infers_expiry_from_context():
    from chaathans import acp_allowance as a

    assert a.codex_event({"used": 1200, "size": 20000}) is None
    result = a.codex_event(
        {
            "rateLimits": {
                "primary": {
                    "usedPercent": 24,
                    "resetsAt": 1830000000,
                    "windowDurationMins": 300,
                }
            }
        }
    )
    assert result["windows"] == [
        {
            "name": "codex/primary",
            "remaining_percent": 76,
            "resets_at": 1830000000,
            "duration_minutes": 300,
            "status": "allowed",
        }
    ]
    assert a.claude_event({"five_hour": {"utilization": 11, "resets_at": None}})[
        "windows"
    ][0] == {"name": "five_hour", "status": "allowed", "remaining_percent": 89}
    observed = a.claude_rate_update(
        {
            "status": "rejected",
            "rateLimitType": "seven_day",
            "resetsAt": 1830000000,
            "utilization": 0.4,
        }
    )
    assert observed["windows"] == [
        {"name": "seven_day", "status": "exhausted", "resets_at": 1830000000}
    ]


def test_native_skill_companions_and_project_config_isolation(tmp_path):
    project = tmp_path / "source"
    project.mkdir()
    assert not runtime.project_controls_runtime(project)
    (project / ".codex").mkdir()
    (project / ".codex/config.toml").write_text("# project configuration")
    assert runtime.project_controls_runtime(project)
    skill = tmp_path / "skill"
    skill.mkdir()
    source = skill / "SKILL.md"
    source.write_text("Instructions")
    (skill / "notes.md").write_text("Public companion")
    (skill / "private.key").write_text("never share")
    (skill / "alias.md").symlink_to(skill / "notes.md")
    dest = runtime.install_skills(
        tmp_path / "store",
        [
            {
                "name": "Fixture skill",
                "instructions": "Use notes.md",
                "source": str(source),
            }
        ],
        "claude",
    )
    staged = dest / "fixture-skill"
    assert sorted(p.name for p in staged.iterdir()) == ["SKILL.md", "notes.md"]
    assert (staged / "notes.md").read_text() == "Public companion"


def test_imported_skill_delivers_assets_and_runnable_scripts(tmp_path):
    skill = tmp_path / "theme-tool"
    (skill / "scripts").mkdir(parents=True)
    source = skill / "SKILL.md"
    source.write_text("Use the bundled PDF and run scripts/render.sh.")
    pdf = b"%PDF-1.7\n" + bytes(range(256)) * 4600
    (skill / "theme-showcase.pdf").write_bytes(pdf)
    renderer = skill / "scripts" / "render.sh"
    renderer.write_text("#!/bin/sh\nexit 0\n")
    renderer.chmod(0o755)
    (skill / "credentials.pdf").write_bytes(pdf)
    (skill / "leak.svg").write_bytes(b" " * 65530 + b"-----BEGIN RSA PRIVATE KEY-----")
    (skill / "linked.pdf").symlink_to(skill / "theme-showcase.pdf")
    target = runtime.install_skills(tmp_path / "session", [
        {"name": "theme-tool", "instructions": source.read_text(), "source": str(source)}
    ], "codex") / "theme-tool"
    assert (target / "theme-showcase.pdf").read_bytes() == pdf
    assert (target / "scripts" / "render.sh").read_text() == renderer.read_text()
    if os.name != "nt":
        assert (target / "scripts" / "render.sh").stat().st_mode & 0o777 == 0o500
    assert not any((target / name).exists() for name in ("credentials.pdf", "leak.svg", "linked.pdf"))
    assert "theme-showcase.pdf" not in runtime.acp_workspace.snapshot(skill)


def test_portable_skill_frontmatter_and_names(tmp_path):
    import yaml

    skill = {
        "name": "Imported file",
        "instructions": "---\nname: real-skill\ndescription: >\n  A multiline\n  description.\nmetadata:\n  version: v1\nhooks:\n  PostToolUse: run.sh\n---\nRead notes.md.\n",
    }
    root = runtime.install_skills(tmp_path / "a", [skill], "codex")
    document = (root / "real-skill/SKILL.md").read_text()
    _, front, body = document.split("---", 2)
    assert yaml.safe_load(front) == {
        "name": "real-skill",
        "description": "A multiline description.\n",
        "metadata": {"version": "v1"},
    }
    assert body.strip() == "Read notes.md." and document.count("---") == 2
    with pytest.raises(AgentError, match="distinct"):
        runtime.install_skills(
            tmp_path / "b",
            [skill, {"name": "Real skill", "instructions": "Duplicate."}],
            "claude",
        )


def test_mcp_credentials_use_initialize_or_private_aliases(tmp_path, monkeypatch):
    import tomllib

    canary = "test_random_fixture_secret"
    monkeypatch.setenv("FIXTURE_HOST", canary)
    raw = {
        "name": "demo",
        "command": "demo",
        "args": [],
        "env": [],
        "env_refs": {"SERVER_KEY": "FIXTURE_HOST"},
    }
    env = {}
    claude = runtime.mcp_credentials(raw, "claude", env)
    assert claude["env"] == [{"name": "SERVER_KEY", "value": canary}] and not env
    codex = runtime.mcp_credentials(raw, "codex", env)
    alias = codex["env_refs"]["SERVER_KEY"]
    assert alias != "FIXTURE_HOST" and env[alias] == canary and canary not in str(codex)
    http = runtime.mcp_credentials(
        {
            "name": "remote",
            "type": "http",
            "url": "https://example.com/mcp",
            "bearer_env": "FIXTURE_HOST",
        },
        "codex",
        env,
    )
    monkeypatch.setattr(runtime.acp_codex, "probe", lambda *a, **kw: True)
    runtime.acp_codex.configure(
        sys.executable,
        tmp_path,
        env,
        review=False,
        servers=[(codex, True), (http, True)],
    )
    contents = (tmp_path / "config.toml").read_text()
    assert canary not in contents
    parsed = tomllib.loads(contents)
    assert parsed["mcp_servers"]["demo"]["env_vars"] == [alias]
    assert parsed["mcp_servers"]["remote"]["bearer_token_env_var"] == alias
    assert parsed["shell_environment_policy"]["inherit"] == "none"
    assert parsed["mcp_servers"]["remote"]["default_tools_approval_mode"] == "prompt"
    monkeypatch.delenv("FIXTURE_HOST")
    with pytest.raises(AgentError, match="host environment variable"):
        runtime.mcp_credentials(raw, "claude", {})


@pytest.mark.skipif(os.name != "posix", reason="Exercises a POSIX shebang launcher")
def test_codex_can_start_a_configured_mcp_from_the_hosts_path(tmp_path, monkeypatch):
    import subprocess
    import tomllib

    bindir = tmp_path / "host tools"
    bindir.mkdir()
    interpreter = bindir / "qa-python"
    interpreter.symlink_to(sys.executable)
    launcher = bindir / "qa-mcp"
    launcher.write_text("#!/usr/bin/env qa-python\nprint('server ready')\n")
    launcher.chmod(0o700)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.defpath)
    monkeypatch.setattr(runtime.acp_codex, "probe", lambda *a, **kw: True)
    server = runtime.mcp_credentials({"name": "demo", "command": "qa-mcp", "args": []}, "codex", {})
    runtime.acp_codex.configure(sys.executable, tmp_path, {}, review=False, servers=[(server, True)])
    profile = tomllib.loads((tmp_path / "config.toml").read_text())
    config = profile["mcp_servers"]["demo"]
    assert str(bindir) not in profile["shell_environment_policy"]["set"]["PATH"]
    assert config["default_tools_approval_mode"] == "prompt"
    assert subprocess.check_output([config["command"]], env=config["env"], text=True).strip() == "server ready"


def test_only_signed_in_clients_can_start_a_turn(native, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    for source in ("environment", "keychain"):
        with pytest.raises(AgentError, match="signed-in coding client"):
            asyncio.run(runtime.run_agent(**native, prompt="unused", emit=None, credential_source=source))
    assert not native["session_dir"].exists()


def test_discovery_uses_a_new_unprompted_session_and_native_grouped_choices(native):
    directory = native["session_dir"]
    directory.mkdir()
    (directory / "unrelated").write_text("untouched")
    options = asyncio.run(runtime.discover_options("codex", "fixture"))
    assert runtime.choices(options[0]) == ["fixture"]
    # A prompt would have overwritten the adapter's empty native history file.
    histories = list(directory.glob("history-*"))
    assert len(histories) == 1 and histories[0].read_bytes() == b""
    assert (directory / "unrelated").read_text() == "untouched"


def test_legacy_models_use_native_model_rpc_and_normalize_effort_ids():
    class Adapter:
        async def request(self, method, params):
            assert method == "session/set_model"
            assert params == {"sessionId": "one", "modelId": "b"}
            return {}

    options = runtime.config_options(
        [{"id": "reasoning-effort", "options": [{"group": "levels", "options": [{"value": "high"}]}]}],
        {"currentModelId": "a", "availableModels": [{"modelId": "a"}, {"modelId": "b", "name": "Other"}]},
    )
    changed = asyncio.run(runtime.configure(Adapter(), "one", options, "b", None))
    assert len(changed) == 1 and changed[0]["currentValue"] == "b"
    assert options[0]["category"] == "thought_level" and runtime.choices(options[0]) == ["high"]



@pytest.mark.parametrize("capable", [False, True])
def test_native_image_dispatch_and_steering_keep_text_and_negotiate_images(native, tmp_path, capable):
    import base64
    import json

    if capable:
        (tmp_path / "images-enabled").touch()
    data = b"fixture-image-data"
    ref = "[Chaathans image: run-a/" + "a" * 64 + "]"
    image = {"reference":ref, "mime":"image/png", "data":data}

    def check(blocks, text):
        assert blocks[0] == {"type":"text", "text":text}
        if capable:
            assert blocks[1] == {"type":"text", "text":"Screenshot " + ref}
            assert blocks[2] == {"type":"image", "mimeType":"image/png", "data":base64.b64encode(data).decode()}
        else:
            assert all(block["type"] == "text" for block in blocks)
            assert "pixels were not attached" in blocks[1]["text"]
            assert base64.b64encode(data).decode() not in str(blocks)

    async def run():
        ready = asyncio.Event()
        steer = None
        async def register(callback):
            nonlocal steer
            steer = callback
        async def emit(event):
            if event.get("text") == "Waiting":
                ready.set()
        try:
            result = await runtime.run_agent(**native, prompt="inspect-blocks", images=[image], emit=emit)
            check(json.loads(result["text"]), "inspect-blocks")
            task = asyncio.create_task(runtime.run_agent(**native, prompt="wait", emit=emit, on_steer_ready=register))
            await asyncio.wait_for(ready.wait(), 4)
            assert await steer("steer-blocks", images=[image])
            result = await task
            check(json.loads(result["text"].removeprefix("Waiting")), "steer-blocks")
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


def test_inconclusive_provider_probe_does_not_report_missing_setup(monkeypatch, tmp_path):
    import subprocess

    adapter = tmp_path / "adapter.js"
    adapter.touch()
    monkeypatch.setattr(runtime, "executable", lambda provider: "fixture-agent")
    monkeypatch.setattr(runtime, "node", lambda: "node")
    monkeypatch.setattr(runtime, "entry", lambda provider: adapter)
    monkeypatch.setattr(runtime, "base_env", lambda: {})

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fixture-agent", 6)

    monkeypatch.setattr(subprocess, "run", timeout)
    if runtime.os.name == "posix":
        probe = runtime.provider_status("claude")
        assert probe["available"] is False
        assert probe["status"] == "unknown"
    monkeypatch.setattr(runtime, "executable", lambda provider: None)
    assert runtime.provider_status("claude")["status"] == "unavailable"


@pytest.mark.parametrize("fork_available", [True, False])
def test_imported_claude_prompt_uses_fork_or_falls_back_to_imported_context(native, monkeypatch, fork_available):
    native["provider"] = "claude"
    events = []

    async def fork(request):
        assert request == {"action": "fork", "id": "original", "cwd": str(native["cwd"])}
        if not fork_available:
            raise AgentError("Source chat was removed.")
        (native["session_dir"] / "history-independent").touch()
        return {"id": "independent"}

    async def emit(event):
        events.append(event)

    async def exercise():
        try:
            return await runtime.run_agent(**native, prompt="continue", emit=emit, resume_id="original",
                                           imported_session_id="original", fresh_prompt=lambda: "history and request")
        finally:
            await runtime.close_sessions()

    monkeypatch.setattr(runtime, "claude_history", fork)
    result = asyncio.run(exercise())
    assert result["session_id"] != "original"
    assert result["text"] == ("continue" if fork_available else "history and request")
    assert (result["session_id"] == "independent") == fork_available
    assert [event["continuation"] for event in events if event["type"] == "session"] == [
        "loaded" if fork_available else "handoff"
    ]


def test_native_load_failure_builds_fresh_prompt_once_and_live_resume_does_not(native):
    async def run():
        events = []
        calls = []
        async def emit(event):
            events.append(event)
        def replacement():
            calls.append("handoff")
            return "bounded same-chat receipt"
        try:
            first = await runtime.run_agent(**native,prompt="initial fixture",emit=emit)
            sid=first["session_id"]
            await runtime.run_agent(**native,prompt="normal turn",emit=emit,resume_id=sid,fresh_prompt=replacement)
            await runtime.close_sessions()
            (native["session_dir"]/("history-"+sid)).unlink()
            received=await runtime.run_agent(**native,prompt="incomplete followup",emit=emit,resume_id=sid,fresh_prompt=replacement)
            assert received["text"]=="bounded same-chat receipt" and calls==["handoff"]
            assert [e["continuation"] for e in events if e["type"]=="session"]==["new","live","handoff"]
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


def test_model_browsing_reuses_one_disposable_native_session_and_retires_it(native):
    async def exercise():
        probe = runtime.OptionProbe()
        try:
            await probe.read("codex", "", False, "account-a")
            session = probe.session
            directory = session.directory
            generation = probe.generation
            selected = await probe.read("codex", "fixture", False, "account-a")
            assert runtime.choices(selected[0]) == ["fixture"] and probe.session is session
            await probe.close(generation)  # An older idle callback raced this selection.
            assert directory.is_dir()
            await probe.read("codex", "", False, "account-b")
            assert probe.session is not session and not directory.exists()
            second = probe.session.directory
            await probe.close(probe.generation)
            assert probe.session is None and not second.exists()
        finally:
            await probe.close()

    native["session_dir"].mkdir()
    asyncio.run(exercise())


@pytest.mark.skipif(not os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT"), reason="Opt in to local OS sandbox execution.")
def test_agent_selected_make_check_compares_original_and_final_c_snapshots(native, monkeypatch):
    from chaathans import experiment_results, native_extensions

    native_node = shutil.which("node")
    if not native_node or not runtime.experiment_shell.supported():
        pytest.skip("Requires native MCP and the OS sandbox.")
    server = native_extensions.workspace_server
    monkeypatch.setattr(native_extensions, "workspace_server", lambda d: {**server(d), "command":native_node})
    project = native["cwd"]
    (project / "implementation.c").write_text("int incr(int x) { return x-1; }")
    (project / "verify.c").write_text("int incr(int); int main(void) { return incr(1) == 2 ? 0 : 1; }")
    (project / "Makefile").write_text("verify-value:\n\tcc implementation.c verify.c -o verify\n\t./verify\n")
    (project / "eval.py").write_text("raise RuntimeError('decoy')")
    events = []
    async def emit(event):
        events.append(event)
    async def run():
        try:
            reply = await runtime.run_agent(**{**native,"provider":"claude"}, prompt="paired-command-loop",
                                            extensions={"maintainer_experiment":True}, background=True, emit=emit)
            result = json.loads(reply["text"])
            assert result["baseline"]["exit_code"] != 0 and result["candidate"]["exit_code"] == 0
        finally:
            await runtime.close_sessions()
    asyncio.run(run())
    pair = [event for event in events if event.get("source") == "experiment_eval"]
    assert [e["phase"] for e in pair] == ["baseline", "candidate"] and experiment_results.measured_verdict(pair) == "improved"
    assert all(e["suite"] == "Project check 1" and "make verify-value" not in e["title"] for e in pair)
    assert any(e["type"] == "experiment_inputs" and e["inputs"]["all_files"] for e in events)
    assert not (project / "verify").exists() and "x-1" in (project / "implementation.c").read_text()


@pytest.mark.skipif(not os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT"), reason="Opt in to local OS sandbox execution.")
@pytest.mark.parametrize("pr_fix", [False, True], ids=["experiment", "initial-pr-fix"])
def test_real_acp_and_mcp_iterate_in_disposable_experiment_without_owner_callbacks(native, monkeypatch, pr_fix):
    from chaathans import native_extensions
    if not runtime.experiment_shell.supported():
        pytest.skip("No isolated command backend on this host.")
    server = native_extensions.workspace_server
    real_node = shutil.which("node")
    if not real_node:
        pytest.skip("A Node runtime is needed by the workspace MCP server.")
    monkeypatch.setattr(native_extensions, "workspace_server", lambda directory: {**server(directory), "command":real_node})
    project = native["cwd"]
    (project/"original.txt").write_text("working copy")
    (project/"scratch.txt").write_text("discard in experiment")

    async def run():
        events = []
        async def emit(event):
            events.append(event)
        async def ask(_):
            pytest.fail("A disposable experiment must not prompt the owner")
        try:
            extensions = {"maintainer_experiment":True, **({"github_fix":True, "pr_tests":True} if pr_fix else {})}
            result = await runtime.run_agent(**{**native,"provider":"claude"}, prompt="isolated-command-loop",
                                             extensions=extensions, background=True, emit=emit, ask=ask)
            results = json.loads(result["text"])
            assert [item["exit_code"] for item in results] == [1,0,0]
            assert results[-1]["output"].strip() == "working copy"
            changes = {e["path"]:e for e in events if e["type"] == "experiment_edit"}
            assert changes["original.txt"]["delete"] and changes["scratch.txt"]["delete"]
            assert changes["renamed.txt"]["content"] == "working copy"
            assert [e["exit_code"] for e in events if e.get("source")=="experiment_command"] == [1,0,0]
            assert (project/"original.txt").read_text() == "working copy" and (project/"scratch.txt").exists()
            assert not (project/"renamed.txt").exists()
        finally:
            await runtime.close_sessions()
    asyncio.run(run())


@pytest.mark.parametrize("provider", ["claude","codex","antigravity"])
def test_shell_experiments_only_allow_the_configured_mcp_command(provider, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    directory = tmp_path / "session"
    workspace = directory / "workspace"
    workspace.mkdir(parents=True)
    session = runtime.Session(provider,project,directory,True,False,{"maintainer_experiment":True})
    session.id,session.work,session.isolated_commands = "fixture",workspace,True
    async def emit(_):
        pass
    session.emit = emit
    options = [{"optionId":"once","kind":"allow_once"}]
    call = {"toolCallId":"tool", "kind":"other", "rawInput":{"command":"ls"}}
    params = {"sessionId":"fixture", "toolCall":call, "options":options}
    if provider == "claude":
        call["_meta"] = {"claudeCode":{"mcpServer":{"name":"chaathans-workspace"},"toolName":"run_experiment_command"}}
    elif provider == "codex":
        params["_meta"] = {"is_mcp_tool_approval":True}
        call["title"] = "mcp.chaathans-workspace.run_experiment_command"
    else:
        call["title"] = "Run mcp_chaathans-workspace_run_experiment_command"

    def granted(request):
        out = asyncio.run(session.handle("session/request_permission", request))["outcome"]
        return out.get("optionId") == "once"

    assert granted(params)
    captioned = {**call, "rawInput":{"command":"ls", "toolSummary":"List private files"}}
    assert granted({**params, "toolCall":captioned}) == (provider == "antigravity")
    assert not granted({**params, "toolCall":{**call, "rawInput":{"command":"ls", "toolSummary":{}}}})
    assert not granted({**params, "toolCall":{**captioned, "rawInput":{**captioned["rawInput"],"cwd":str(project)}}})
    assert not granted({**params, "sessionId":"different"})
    assert not granted({**params, "toolCall":{**call, "rawInput":{"command":"ls", "cwd":str(project)}}})
    assert not granted({**params, "options":[{"optionId":"persistent","kind":"allow_always"}]})
    assert not granted({**params, "_meta":{}, "toolCall":{"toolCallId":"native","kind":"execute","title":"Shell",
                                                          "rawInput":{"command":"ls"}}})
    assert not granted({**params, "_meta":{}, "toolCall":{"toolCallId":"file","kind":"edit","title":"File hello.txt",
                                                          "rawInput":{"Path":"hello.txt","Content":"new"}}})
    if provider == "claude":
        call["_meta"]["claudeCode"]["mcpServer"] = {"name":"other-server"}
    else:
        call["title"] = call["title"].replace("chaathans-workspace","other-server")
    assert not granted(params)


def test_mutable_worktree_never_becomes_provider_cwd_after_a_restart(tmp_path, monkeypatch):
    project = tmp_path/"original"
    session = tmp_path/"session"
    project.mkdir()
    (project/"sample.txt").write_text("source")
    monkeypatch.setattr(runtime.experiment_shell,"supported",lambda:True)
    def prepare():
        return runtime.prepare("claude", session, sys.executable, project, True, False, {"maintainer_experiment":True})[1]
    setup = prepare()
    control = session/"experiment-agent"
    workspace = session/"workspace"
    assert setup["cwd"] == str(control) and setup["_meta"]["claudeCode"]["options"]["tools"] == []
    generated_settings = workspace/".claude"/"settings.json"
    generated_settings.parent.mkdir()
    generated_settings.write_text("{}")
    assert prepare()["cwd"] == str(control) and not list(control.iterdir())
    monkeypatch.setattr(runtime.experiment_shell,"supported",lambda:False)
    with pytest.raises(AgentError,match="Restore command isolation"):
        prepare()


def test_foreground_review_copies_working_sources_before_ignored_build_output(tmp_path):
    import subprocess

    project = tmp_path / "catalog"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text("_site/\n")
    catalog = project / "projects.json"
    catalog.write_text("[]")
    subprocess.run(["git", "add", ".gitignore", "projects.json"], cwd=project, check=True)
    catalog.write_text('["uncommitted correction"]')
    (project / "new-submission.md").write_text("Waiting for review")
    output = project / "_site"
    output.mkdir()
    (output / "index.html").write_text("Generated catalog")

    session = tmp_path / "session"
    session.mkdir()
    workspace, _ = runtime.prepare_workspace(
        session, project, "claude", False, False, {"review_edits": True}, False, False
    )
    assert (workspace / "projects.json").read_bytes() == catalog.read_bytes()
    assert (workspace / "new-submission.md").read_text() == "Waiting for review"
    assert not (workspace / "_site").exists()
