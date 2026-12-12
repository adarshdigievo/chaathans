import asyncio
import json
from pathlib import Path

import pytest

from chaathans.agent_runtime import agents_dir, node, session_servers
from chaathans.desktop_browser import DesktopBrowser
from chaathans.peers import handle_calls
from chaathans.store import Problem
from test_core_api import Runtime, client, eventually, post, project


PUBLIC = "https://example.org/"
LOCAL = "http://127.0.0.1:3000/admin"
DESKTOP = {"x-chaathans-desktop": "proof-for-this-launch"}


class BrowserRuntime(Runtime):
    def providers(self):
        return [{"id": "codex", "available": True}]

    async def run_agent(self, *, prompt, emit, session_dir, extensions, **kwargs):
        directory = Path(session_dir)
        server = session_servers(Path(directory), extensions, False, False, False)[0][0]
        arguments = {"action": "sign_in", "url": LOCAL} if "local sign in" in prompt else {"action": "open", "url": PUBLIC}
        if "inspect the report" in prompt:
            arguments = {"action": "inspect", "url": PUBLIC, "wait_for": "Export ready"}
        if "inspect the checkout" in prompt:
            arguments = {"action": "inspect", "url": LOCAL, "wait_for": "Checkout"}
        if "fill the build label" in prompt:
            arguments = {"action": "fill", "url": LOCAL, "role": "textbox", "name": "Build label", "text": "Release candidate"}
        if "open the dev server" in prompt:
            arguments = {"action": "open", "url": LOCAL, "wait_for_server": True}
        # Exercise the published MCP schema, subprocess, per-turn host channel and desktop queue.
        js = """
const path = require("node:path");
const [server,args] = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const load = require("node:module").createRequire(path.join(server.args[1], "package.json"));
const {Client} = load("@modelcontextprotocol/sdk/client/index.js");
const {StdioClientTransport} = load("@modelcontextprotocol/sdk/client/stdio.js");
(async () => {
  const client = new Client({name:"browser-test",version:"1"});
  await client.connect(new StdioClientTransport({command:server.command,args:server.args}));
  try {
    const available = (await client.listTools()).tools.some(tool=>tool.name==="workspace_browser");
    try {
      const reply = await client.callTool({name:"workspace_browser", arguments:args});
      console.log(JSON.stringify({available, error:!!reply.isError, text:reply.content[0].text}));
    } catch (error) {
      console.log(JSON.stringify({available, error:true, text:error.message}));
    }
  } finally { await client.close(); }
})().catch(err=>{console.error(err);process.exitCode=1;});
"""
        async with handle_calls(directory, emit, enabled=True):
            process = await asyncio.create_subprocess_exec(
                node(), "-e", js, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(process.communicate(json.dumps([server, arguments]).encode()), 15)
            assert process.returncode == 0, err.decode()
            report = json.loads(out)
        self.calls.append(report)
        return {"text": report["text"], "session_id": "browser-test-session", "stop_reason": "end_turn"}


@pytest.mark.parametrize("action, instruction", [
    ("open", "open the website"), ("sign_in", "local sign in"), ("inspect", "inspect the report"),
    ("fill", "fill the build label"), ("open", "open the dev server"), ("inspect", "inspect the checkout"),
])
def test_desktop_owner_native_mcp_waits_for_verified_browser_result(tmp_path, monkeypatch, action, instruction):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP test.")
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])
    runtime = BrowserRuntime()
    with client(tmp_path / "data", runtime) as http:
        local = action in ("sign_in", "fill") or instruction in ("open the dev server", "inspect the checkout")
        checkout = project(http, tmp_path) if local else {}
        chat = post(http, "/chats", {"project_id": checkout.get("id")})
        messages = f"/api/chats/{chat['id']}/messages"
        turn = http.post(messages, json={"content": instruction}, headers=DESKTOP)
        turn.raise_for_status()
        run_id = turn.json()["run"]["id"]
        claim_url = "/api/desktop/browser/next"
        assert http.post(claim_url, json={}).status_code == 403
        eventually(lambda: http.get("/api/desktop/activity").json()["browser_pending"])
        claim = eventually(lambda: http.post(claim_url, json={}, headers=DESKTOP).json()["request"])
        assert claim["run_id"] == run_id and claim["chat_id"] == chat["id"]
        assert claim["project_path"] == checkout.get("path")
        assert claim["action"] == action and claim["url"] == (LOCAL if local else PUBLIC)
        if action == "inspect":
            assert claim["wait_for"] == ("Checkout" if local else "Export ready")
        if instruction == "open the dev server":
            assert claim["wait_for_server"] is True
        if action == "fill":
            assert (claim["role"], claim["name"], claim["text"]) == ("textbox", "Build label", "Release candidate")
        assert http.post(claim_url, json={}, headers=DESKTOP).json()["request"] is None
        assert not http.get("/api/desktop/activity").json()["browser_pending"]
        assert http.get("/api/runs/" + run_id).json()["status"] == "running" and not runtime.calls
        endpoint = "/api/desktop/browser/" + claim["id"] + "/result"
        active_url = f"/api/desktop/browser/{claim['id']}/active"
        assert http.post(active_url, json={}).status_code == 403
        assert http.post(active_url, json={}, headers=DESKTOP).json() == {"active": True}
        destination = PUBLIC + "reports/ready" if action == "inspect" and not local else claim["url"]
        heading = claim.get("wait_for", "Welcome")
        ack = {"ok": True, "url": destination + "?session=redacted", "title": "Preview",
               "authenticated": action == "sign_in", "performed": action == "fill",
               "headings": [heading], "controls": ["Sign out"], "other": "private"}
        frame = {"source": "src/Checkout.ts", "line": 3, "column": 24, "mapped": True, "function": "calculateTotal"}
        traces = [{"frames": [frame]}]
        if action == "inspect":
            ack.update(uncaught_errors=1, error_traces=[{"description": "private error", "frames": [
                {**frame, "code": "private source"}, {**frame, "source": "/Users/private/file.ts"},
                {**frame, "source": "bundle.js?session=redacted"}, {**frame, "line": False}]}])
        assert http.post(endpoint, json=ack).status_code == 403
        assert http.post(endpoint, json=ack, headers=DESKTOP).is_success
        assert http.post(endpoint, json=ack, headers=DESKTOP).status_code == 404
        eventually(lambda: http.get("/api/runs/" + run_id).json()["status"] == "completed")
        assert http.post(active_url, json={}, headers=DESKTOP).json() == {"active": False}
        report, = runtime.calls
        assert report["available"] and not report["error"]
        page = json.loads(report["text"])
        assert page == {"ok": True, "url": destination, "title": "Preview", "headings": [heading],
                        "controls": ["Sign out"], **({"authenticated": True} if action == "sign_in" else {}),
                        **({"performed": True} if action == "fill" else {}),
                        **({"uncaught_errors": 1, "error_traces": traces} if action == "inspect" and local else {})}
        events = http.get(f"/api/runs/{run_id}/events", params={"view": "activity"}).json()["events"]
        receipt, = (e for e in events if e.get("kind") == "page")
        assert receipt["url"] == page["url"]
        if action == "inspect":
            assert receipt["error_traces"] == (traces if local else [])
        assert "session=redacted" not in str(receipt) and "Sign out" not in str(receipt) and "Release candidate" not in str(receipt)
        turn = http.post(messages, json={"content": "open the website in an ordinary web client"})
        turn.raise_for_status()
        eventually(lambda: len(runtime.calls) == 2)
        assert not runtime.calls[-1]["available"] and runtime.calls[-1]["error"]
        assert "active desktop chat" in runtime.calls[-1]["text"]


def test_browser_rejects_unsupported_credentials_and_targets_and_expires():
    async def scenario():
        broker = DesktopBrowser(timeout=.05)
        run = {"id": "run", "chat_id": "chat", "project_id": "p"}
        async def ask(action, url, project=None, **extra):
            return await broker.request(run, project, {"action": action, "url": url, **extra})
        for action, url, extra in [
            ("open", "file:///etc", {}), ("open", "https://user:pass@example.org", {}),
            ("sign_in", PUBLIC, {}), ("open", LOCAL, {"password": "private"}),
            ("open", "http://127.0.0.1:bad/", {}), ("inspect", "https://example.org\\@127.0.0.1", {}),
            ("inspect", PUBLIC, {"wait_for": ""}), ("inspect", PUBLIC, {"wait_for": 1}),
            ("inspect", PUBLIC, {"wait_for": "a" * 101}), ("open", PUBLIC, {"wait_for": "Title"}),
            ("fill", PUBLIC, {"role": "textbox", "name": "Label", "text": "Value"}),
            ("fill", LOCAL, {"role": "button", "name": "Save", "text": ""}),
            ("fill", LOCAL, {"role": "textbox", "name": "Label", "text": "A" * 2001}),
            ("click", LOCAL, {"role": "button", "name": "Submit", "text": "extra"}),
            ("open", PUBLIC, {"wait_for_server": True}), ("open", LOCAL, {"wait_for_server": 1}),
            ("inspect", LOCAL, {"wait_for_server": True}),
            ("inspect", LOCAL, {"wait_for": "Receipt", "wait_for_heading_prefix": "Receipt"}),
        ]:
            assert "error" in await ask(action, url, {"path": "/project"}, **extra)
        assert "error" in await ask("sign_in", LOCAL)
        task = asyncio.create_task(ask("inspect", PUBLIC, wait_for="Report"))
        await asyncio.sleep(0)
        broker.finish(broker.claim()["id"], {"ok": True, "url": "https://other.example.org/landing",
                                             "headings": ["Private title"]})
        result = await task
        assert "changed origin" in result["error"] and "headings" not in result
        for site in (LOCAL, PUBLIC):
            task = asyncio.create_task(ask("inspect", site))
            await asyncio.sleep(0)
            broker.finish(broker.claim()["id"], {"ok": True, "url": site, "uncaught_errors": 2,
                "targets": [{"role": "textbox", "name": "Label", "value": "private"}, {"role": "password", "name": "Private"}],
                "resource_failures": [
                {"type": "fetch", "status": 503, "count": 2, "url": "private/path", "reason": "private"},
                {"type": "private-type", "status": 500, "count": 1}, {"type": "img", "status": 404, "count": True},
            ]})
            result = await task
            if site == LOCAL:
                assert result["resource_failures"] == [{"type": "fetch", "status": 503, "count": 2}]
                assert result["uncaught_errors"] == 2 and result["targets"] == [{"role": "textbox", "name": "Label"}]
            else:
                assert not {"resource_failures", "uncaught_errors", "targets"} & result.keys()
        first = asyncio.create_task(ask("open", PUBLIC))
        await asyncio.sleep(0)
        item = broker.claim()
        assert "error" in await ask("inspect", PUBLIC)
        assert "error" in await first
        with pytest.raises(Problem):
            broker.finish(item["id"], {"ok": True, "url": PUBLIC})
        for response in [
            {"ok": True, "url": LOCAL, "authenticated": False},
            {"ok": True, "url": PUBLIC, "authenticated": True}, {"ok": False, "error": "Login failed"},
        ]:
            task = asyncio.create_task(ask("sign_in", LOCAL, {"path": "/project"}))
            await asyncio.sleep(0)
            broker.finish(broker.claim()["id"], response)
            assert "error" in await task
        task = asyncio.create_task(ask("sign_in", LOCAL, {"path": "/project"}))
        await asyncio.sleep(0)
        broker.finish(broker.claim()["id"], {"ok": True, "url": LOCAL, "submitted": True})
        submitted = await task
        assert submitted["submitted"] and not submitted["authenticated"] and submitted["next_step"]
        task = asyncio.create_task(ask("open", PUBLIC))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not broker.claim()
    asyncio.run(scenario())
