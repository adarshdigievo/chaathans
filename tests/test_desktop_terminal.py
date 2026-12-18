import asyncio
import json
import time
from pathlib import Path

import pytest

from chaathans.agent_runtime import agents_dir, node, session_servers
from chaathans.desktop_terminal import DesktopTerminal
from chaathans.peers import handle_calls
from chaathans.store import Problem
from chaathans.terminal_actions import checked_action
from test_core_api import Runtime, client, eventually, post, project

DESKTOP = {"x-chaathans-desktop": "terminal-test-proof"}


class TerminalRuntime(Runtime):
    def __init__(self, arguments):
        super().__init__()
        self.arguments = arguments

    def providers(self):
        return [{"id": "codex", "available": True}]

    async def run_agent(self, *, emit, session_dir, extensions, **kwargs):
        directory = Path(session_dir)
        server = session_servers(directory, extensions, False, False, False)[0][0]
        async with handle_calls(directory, emit, enabled=True):
            p = await asyncio.create_subprocess_exec(
                server["command"], *server["args"], stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
            )

            async def rpc(n, method, params):
                p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method, "params": params}).encode() + b"\n")
                await p.stdin.drain()
                return json.loads(await asyncio.wait_for(p.stdout.readline(), 15))["result"]

            try:
                await rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                            "clientInfo": {"name": "terminal-test", "version": "1"}})
                tools = await rpc(2, "tools/list", {})
                available = any(t["name"] == "workspace_terminal" for t in tools["tools"])
                if available:
                    call_id = 2

                    async def call(arguments):
                        nonlocal call_id
                        call_id += 1
                        answer = await rpc(call_id, "tools/call", {"name": "workspace_terminal", "arguments": arguments})
                        return json.loads(answer["content"][0]["text"])

                    result = await self.arguments(call) if callable(self.arguments) else await call(self.arguments)
                    self.calls.append(result)
                else:
                    self.calls.append({"available": False})
            finally:
                p.stdin.close()
                await p.wait()
        return {"text": "Finished", "session_id": "terminal-test", "stop_reason": "end_turn"}


def test_queued_sidebar_command_rechecks_pr_checkout_before_launch(tmp_path, monkeypatch):
    from test_git_actions import run as git

    runtime = TerminalRuntime({"action": "pwd"})
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])
    with client(tmp_path / "data", runtime) as http:
        proj = project(http, tmp_path)
        directory = Path(proj["path"])
        git(directory, "init", "-b", "feature")
        git(directory, "remote", "add", "origin", "https://github.com/team/library.git")
        git(directory, "-c", "user.name=Test", "-c", "user.email=test@example.org",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "Fixture")
        target = {"repository": "team/library", "branch": "feature", "revision": git(directory, "rev-parse", "HEAD")}
        # This fixture pins the PR to the original project folder.
        http.patch("/api/projects/" + proj["id"], json={"chat_worktrees": False}).raise_for_status()
        chat = post(http, "/chats", {"project_id": proj["id"]})
        run = http.post(f"/api/chats/{chat['id']}/messages", json={"content": "Show this working folder"},
                        headers=DESKTOP).json()["run"]
        job = eventually(lambda: http.post("/api/desktop/terminal/next", json={}, headers=DESKTOP).json()["request"])
        http.app.state.host.store.update("run", run["id"], pr_followup={
            "repository": target["repository"], "target": target, "path": str(directory.resolve()),
        })
        endpoint = f"/api/desktop/terminal/{job['id']}/active"
        assert http.post(endpoint, json={"launching": True}, headers=DESKTOP).json()["active"]
        git(directory, "switch", "-c", "other-task")
        assert http.post(endpoint, json={"launching": True}, headers=DESKTOP).json() == {"active": False}
        assert "checkout" in eventually(lambda: runtime.calls)[0]["error"]


@pytest.mark.parametrize("in_project", [False, True])
def test_owner_sidebar_mcp_claim_is_bound_and_only_exit_status_returns(tmp_path, monkeypatch, in_project):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP test.")
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])
    runtime = TerminalRuntime({"action": "save_credential", "key_name": "TEST_KEY"})
    with client(tmp_path / "data", runtime) as http:
        repo = project(http, tmp_path) if in_project else {}
        chat = post(http, "/chats", {"project_id": repo.get("id")})
        send = f"/api/chats/{chat['id']}/messages"
        run_id = http.post(send, json={"content": "store the test credential"}, headers=DESKTOP).json()["run"]["id"]
        claim = "/api/desktop/terminal/next"
        assert http.post(claim, json={}).status_code == 403
        eventually(lambda: http.get("/api/desktop/activity").json()["terminal_pending"])
        req = http.post(claim, json={}, headers=DESKTOP).json()["request"]
        assert req["run_id"] == run_id and req["chat_id"] == chat["id"] and req["project_id"] == repo.get("id")
        assert req["action"] == "save_credential" and req["key_name"] == "TEST_KEY"
        assert req["directory"] == (repo["path"] if in_project else str(tmp_path / "data" / "chat-workspaces" / chat["id"]))
        assert http.post(claim, json={}, headers=DESKTOP).json()["request"] is None
        endpoint = f"/api/desktop/terminal/{req['id']}"
        initial = http.post(endpoint + "/active", json={"started": False}, headers=DESKTOP).json()
        assert initial == {"active": True, "expires_at": req["expires_at"]}
        assert http.post(endpoint + "/active", json={"started": True}).status_code == 403
        running = http.post(endpoint + "/active", json={"started": True}, headers=DESKTOP).json()
        assert running["active"] is True and running["expires_at"] > initial["expires_at"]
        assert http.post(endpoint + "/result", json={"ok": True, "exit_code": 0}).status_code == 403
        body = {"ok": True, "exit_code": 0, "output": "private-pty-marker"}
        assert http.post(endpoint + "/result", json=body, headers=DESKTOP).is_success
        eventually(lambda: runtime.calls)
        assert runtime.calls == [{"ok": True, "exit_code": 0, "service": "Chaathans Project Credentials",
                                  "account": (repo.get("id") or chat["id"]) + ":TEST_KEY"}]
        assert http.post(endpoint + "/result", json=body, headers=DESKTOP).status_code == 404
        eventually(lambda: http.get("/api/runs/" + run_id).json()["status"] == "completed")
        assert http.post(send, json={"content": "use a web client"}).is_success
        eventually(lambda: len(runtime.calls) == 2)
        assert runtime.calls[1] == {"available": False}


@pytest.mark.parametrize("report_failure", [False, True])
def test_auto_custom_invocation_waits_for_the_exact_owner_choice(tmp_path, monkeypatch, report_failure):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP test.")
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])
    argv = ["npm", "test", "--", "test file.js"]
    diagnostics = {"report_failure": True} if report_failure else {}
    runtime = TerminalRuntime({"action": "run_command", "argv": argv, **diagnostics})
    with client(tmp_path / "data", runtime) as http:
        repo = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": repo["id"]})
        for option in ["reject_once", "allow_once"]:
            run_id = http.post(f"/api/chats/{chat['id']}/messages", json={"content": "run tests"},
                               headers=DESKTOP).json()["run"]["id"]
            endpoint = f"/api/runs/{run_id}"
            question = eventually(lambda: http.get(endpoint).json().get("question"))
            assert json.loads(question["tool"]["input"]) == {"directory": repo["path"], "argv": argv, **diagnostics}
            assert ("failure category" in question["message"].splitlines()[0]) is report_failure
            next_request = "/api/desktop/terminal/next"
            assert http.post(next_request, json={}, headers=DESKTOP).json()["request"] is None
            assert http.post(endpoint + "/answer", json={
                "question_id": question["id"], "values": {"option": option}}).is_success
            if option == "allow_once":
                req = eventually(lambda: http.post(next_request, json={}, headers=DESKTOP).json()["request"])
                assert req["argv"] == argv and req["directory"] == repo["path"]
                assert bool(req.get("report_failure")) is report_failure
                assert http.post(f"/api/desktop/terminal/{req['id']}/result", headers=DESKTOP,
                                 json={"ok": True, "exit_code": 1, "failure_code": 5,
                                       "stderr": "arbitrary-canary", "stdout": "Bearer sk-synthetic-canary"}).is_success
            eventually(lambda: http.get(endpoint).json()["status"] == "completed")
        denied, allowed = runtime.calls
        assert "declined" in denied["error"]
        expected = {"ok": False, "exit_code": 1, "error": "The sidebar command exited unsuccessfully."}
        if report_failure:
            expected["failure_kind"] = "assertion_failed"
        assert allowed == expected


def test_mcp_dev_server_can_yield_run_stop_and_read_back_the_same_exit(tmp_path, monkeypatch):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP test.")
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", DESKTOP["x-chaathans-desktop"])

    async def exercise(call):
        first = await call({"action": "run_command", "argv": ["sample-server"], "wait_ms": 0, "report_failure": True})
        control = {"request_id": first["request_id"], "wait_ms": 100}
        status = first
        while status.get("status") == "waiting":
            status = await call({"action": "wait", **control})
        stop = await call({"action": "stop", **control})
        final = await call({"action": "wait", **control})
        while final.get("status") == "stopping":
            final = await call({"action": "wait", **control})
        return first["status"], status["status"], stop["status"], final, await call({"action": "stop", **control})

    runtime = TerminalRuntime(exercise)
    with client(tmp_path / "data", runtime) as http:
        chat = post(http, "/chats", {})
        run = http.post(f"/api/chats/{chat['id']}/messages", json={"content": "test a sample dev server"},
                        headers=DESKTOP).json()["run"]
        run_endpoint = "/api/runs/" + run["id"]
        question = eventually(lambda: http.get(run_endpoint).json().get("question"))
        http.post(run_endpoint + "/answer", json={"question_id": question["id"], "values": {"option": "allow_once"}}).raise_for_status()
        claim = eventually(lambda: http.post("/api/desktop/terminal/next", json={}, headers=DESKTOP).json()["request"])
        endpoint = "/api/desktop/terminal/" + claim["id"]
        eventually(lambda: http.post(endpoint + "/active", json={"started": True}, headers=DESKTOP).json().get("stop_requested"))
        http.post(endpoint + "/result", json={"ok": True, "exit_code": 129, "stopped": True, "failure_code": 5},
                  headers=DESKTOP).raise_for_status()
        first, running, stop, final, replay = eventually(lambda: runtime.calls)[0]
        assert (first, running) == ("waiting", "running") and stop in ("stopping", "stopped")
        assert final == replay == {"ok": True, "status": "stopped", "exit_code": 129}


def test_sidebar_command_policy_and_cancel():
    async def scenario():
        broker = DesktopTerminal(.1)
        run = {"id": "run", "project_id": "p", "chat_id": "c", "permission_mode": "auto"}
        decision = asyncio.Event()
        questions = []

        async def ask(q):
            questions.append(q)
            await decision.wait()
            return {"option": "allow_once"}

        async def request(args):
            return await broker.request(run, "/project", args, ask)

        task = asyncio.create_task(request({"action": "run_command", "argv": ["git", "status"]}))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        claim = broker.claim()
        assert claim["action"] == "git_status" and not questions and "argv" not in claim
        assert (await request({"action": "pwd"})).get("error")
        broker.finish(claim["id"], {"ok": True, "exit_code": 3, "stdout": "private output"})
        assert await task == {"ok": False, "exit_code": 3, "error": "The sidebar command exited unsuccessfully."}
        argv = ["some-program", "one argument", "literal *"]
        task = asyncio.create_task(request({"action": "run_command", "argv": argv}))
        await asyncio.sleep(0)
        assert not broker.claim()
        await asyncio.sleep(0)
        assert json.loads(questions[0]["tool"]["input"]) == {"argv": argv, "directory": "/project"}
        assert "error" in await request({"action": "run_command", "argv": argv})
        decision.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        claim = broker.claim()
        assert claim["argv"] == argv and claim["action"] == "run_command"
        broker.cancel_run(run["id"])
        assert "error" in await task and broker.active_run(claim["id"]) is None
        with pytest.raises(Problem):
            broker.finish(claim["id"], {"ok": True, "exit_code": 0})
        run["permission_mode"] = "ask"

        async def reject(q):
            return {"option": "reject_once"}

        assert "declined" in (await broker.request(run, "/project", {"action": "pwd"}, reject))["error"]
        assert not broker.claim()

    asyncio.run(scenario())


def test_heartbeat_renews_only_an_active_started_terminal_and_reaps_abandoned_jobs():
    async def scenario():
        # Each short lease is an accelerated stand-in for one production heartbeat window.
        broker = DesktopTerminal(timeout=.15, poll_seconds=.001, lease_seconds=.18)
        run = {"chat_id": "chat", "id": "owner"}
        args = {"action": "pwd"}

        async def start():
            report = await broker.request(run, "/checkout", args, None)
            assert report["status"] == "waiting"
            return {"action": "wait", "request_id": report["request_id"]}

        wait = await start()
        initial_id, = broker.pending
        assert broker.heartbeat(initial_id, True) == {"active": False}
        claim = broker.claim()
        deadline, identifier = claim["expires_at"], claim["id"]
        for _ in range(6):
            assert broker.heartbeat(identifier, True)["active"]
            await asyncio.sleep(.05)
        assert time.time() > deadline
        broker.finish(identifier, {"ok": True, "exit_code": 0})
        assert await broker.request(run, "/checkout", wait, None) == {"ok": True, "exit_code": 0}

        for state in ("unclaimed", "unstarted", "lost_desktop"):
            wait = await start()
            identifier, = broker.pending
            if state != "unclaimed":
                claim = broker.claim()
                deadline = claim["expires_at"]
                if state == "lost_desktop":
                    assert broker.heartbeat(identifier, True)["expires_at"] > deadline
                else:
                    assert broker.heartbeat(identifier, False)["expires_at"] == deadline
            await asyncio.sleep(.21)
            assert broker.heartbeat(identifier, True) == {"active": False} and not broker.pending
            assert "error" in await broker.request(run, "/checkout", wait, None)
            with pytest.raises(Problem):
                broker.finish(identifier, {"ok": True, "exit_code": 0})

    asyncio.run(scenario())


def test_long_private_prompt_spans_mcp_calls_without_restarting_the_command():
    async def scenario():
        broker = DesktopTerminal(timeout=5, poll_seconds=.01)
        run = {"id": "owner", "chat_id": "chat"}
        prompt = {"action": "save_credential", "key_name": "TEST_KEY"}
        first = await broker.request(run, "/chat", prompt, None)
        wait = {"action": "wait", "request_id": first["request_id"]}
        assert first["status"] == "waiting" and broker.claim()["key_name"] == "TEST_KEY"
        assert "error" in await broker.request({**run, "id": "different-owner"}, "/chat", wait, None)
        assert "error" in await broker.request(run, "/chat", prompt, None)
        assert await broker.request(run, "/chat", wait, None) == first and not broker.claim()
        identifier, = broker.pending
        broker.finish(identifier, {"ok": True, "exit_code": 0, "output": "untrusted secret"})
        assert await broker.request(run, "/chat", wait, None) == {
            "ok": True, "exit_code": 0, "service": "Chaathans Project Credentials", "account": "chat:TEST_KEY"}
        assert "error" in await broker.request(run, "/chat", wait, None)

    asyncio.run(scenario())


def test_reviewed_server_yields_immediately_and_stops_only_after_its_desktop_reports_exit():
    async def scenario():
        terminal = DesktopTerminal()
        owner = {"chat_id": "owner-chat", "id": "owner-run"}
        decision = asyncio.Event()
        reviews = []

        async def approve(question):
            reviews.append(question)
            await decision.wait()
            return {"option": "allow_once"}

        async def request(tool_args, run=owner):
            return await terminal.request(run, "/project", {**tool_args, "wait_ms": 0}, approve)

        first = await request({"action": "run_command", "argv": ["project-server", "--local"]})
        wait = {"action": "wait", "request_id": first["request_id"]}
        stop = {**wait, "action": "stop"}
        assert first["status"] == "waiting" and terminal.claim() is None
        assert "error" in await request(stop)
        decision.set()
        await asyncio.sleep(0)
        claim = terminal.claim()
        assert claim and len(reviews) == 1
        terminal.heartbeat(claim["id"], False)
        assert (await request(wait))["status"] == "waiting"
        assert "error" in await request(stop)
        terminal.heartbeat(claim["id"], True)
        assert (await request(wait))["status"] == "running"
        for other in ({"chat_id": "other", "id": owner["id"]}, {**owner, "id": "another-run"}):
            assert "error" in await request(stop, other)
        assert "error" in await request({**stop, "request_id": "wrong-id"})
        assert not terminal.heartbeat(claim["id"], True).get("stop_requested")
        for _ in range(2):
            assert (await request(stop))["status"] == "stopping"
        assert terminal.heartbeat(claim["id"], True)["stop_requested"]
        assert (await request(wait))["status"] == "stopping"
        terminal.finish(claim["id"], {"ok": True, "exit_code": 129, "stopped": True, "stdout": "simulated private data"})
        stopped = {"ok": True, "status": "stopped", "exit_code": 129}
        assert await request(wait) == stopped
        assert await request(stop) == await request(wait) == stopped and not terminal.claim()
        assert "error" in await request(wait, {**owner, "id": "another-run"})
        assert "error" in await request(wait, {**owner, "chat_id": "another-chat"})
        terminal.cancel_run(owner["id"])
        assert "error" in await request(wait)

    asyncio.run(scenario())


def test_terminal_poll_bounds_and_private_commands_cannot_be_stopped_by_a_tool():
    async def scenario():
        terminal = DesktopTerminal()
        owner = {"chat_id": "owner-chat", "id": "owner-run"}
        for invalid in (True, None, "5", -1, 20001):
            assert "error" in await terminal.request(owner, "/project", {"action": "pwd", "wait_ms": invalid}, None)
        assert terminal.claim() is None
        first = await terminal.request(owner, "/project", {
            "action": "save_credential", "key_name": "MOCK", "wait_ms": 0}, None)
        identifier = terminal.claim()["id"]
        terminal.heartbeat(identifier, True)
        stop = {"action": "stop", "request_id": first["request_id"], "wait_ms": 0}
        assert "error" in await terminal.request(owner, "/project", stop, None)
        assert not terminal.heartbeat(identifier, True).get("stop_requested")
        terminal.finish(identifier, {"ok": True, "exit_code": 0, "stopped": True})
        result = await terminal.request(owner, "/project", {**stop, "action": "wait"}, None)
        assert result["ok"] and "status" not in result

    asyncio.run(scenario())


@pytest.mark.parametrize("arguments", [
    {"action": "save_credential", "key_name": "../key"}, {"action": "save_credential", "key_name": "KEY", "value": "ignored"},
    {"action": "pwd", "argv": ["other"]}, {"action": "run_command", "argv": ["echo", "newline\nhere"]},
    {"action": "run_command", "argv": [""]}, {"action": "run_command", "argv": ["a" * 2049]},
    {"action": "pwd", "cwd": "/"}, {"action": "run_command", "argv": ["echo", "bad\u202etext"]},
    {"action": "run_command", "argv": ["tool"], "report_failure": 1},
    {"action": "run_command", "argv": ["pwd"], "report_failure": True},
    {"action": "pwd", "report_failure": True}, {"action": "save_credential", "key_name": "KEY", "report_failure": True},
])
def test_invalid_sidebar_actions_are_rejected(arguments):
    with pytest.raises(ValueError):
        checked_action(arguments)


def test_diagnostic_receipt_ignores_unknown_or_inapplicable_desktop_results():
    async def scenario():
        broker = DesktopTerminal()
        run = {"id": "owner", "chat_id": "chat"}
        async def allow(_):
            return {"option": "allow_once"}
        for action, code, failure in [
            ("run_command", 0, 1), ("run_command", 1, -1), ("run_command", 1, 99),
            ("run_command", 1, True), ("run_command", 1, ["private-canary"]),
            ("run_command", 1, "Bearer synthetic-credential"), ("pwd", 1, 1), ("save_credential", 1, 1),
        ]:
            args = {"argv": ["custom"], "report_failure": True} if action == "run_command" else (
                {"key_name": "TEST"} if action == "save_credential" else {})
            waiting = await broker.request(run, "/project", {"action": action, **args, "wait_ms": 0}, allow)
            claim = broker.claim()
            broker.finish(claim["id"], {"ok": True, "exit_code": code, "failure_code": failure, "stderr": "private"})
            result = await broker.request(run, "/project", {"action": "wait", "request_id": waiting["request_id"]}, allow)
            assert result == ({"ok": True, "exit_code": 0} if code == 0 else
                              {"ok": False, "exit_code": code, "error": "The sidebar command exited unsuccessfully."})
        for opted_in, code in [(True, 6), (False, 6), (True, "6"), (True, 2)]:
            command = {"action": "run_command", "argv": ["missing-program"], "report_failure": opted_in, "wait_ms": 0}
            waiting = await broker.request(run, "/project", command, allow)
            claim = broker.claim()
            broker.finish(claim["id"], {"ok": False, "failure_code": code, "error": "private canary"})
            report = await broker.request(run, "/project", {"action":"wait", "request_id":waiting["request_id"]}, allow)
            if opted_in and code == 6:
                assert report == {"error": "The executable was not found in this project or on PATH.",
                                  "failure_kind": "executable_not_found"}
            else:
                assert set(report) == {"error"} and "private canary" not in report["error"]

    asyncio.run(scenario())
