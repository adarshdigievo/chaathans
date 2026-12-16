import asyncio
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock, Mock, call

import pytest

from chaathans import agent_runtime, copilot_adapter, provider_signin, schedules
from chaathans.acp_transport import AgentAuthenticationRequired, AgentConnectionFailed, AgentError, AgentStartupOffline, Connection
from test_core_api import Runtime, client, eventually, post


class LoginRuntime(Runtime):
    provider = "codex"
    status = "signed_out"
    failure = None
    probe_error = None
    checked = 0

    def providers(self):
        return [{"id":self.provider, "name":self.provider, "available":self.status == "ready", "status":self.status}]

    async def run_agent(self, **kwargs):
        if self.failure:
            raise self.failure
        return await super().run_agent(**kwargs)

    async def discover_options(self, provider):
        self.checked += 1
        if self.probe_error:
            raise self.probe_error
        return []

    async def inspect_connection(self, provider):
        if self.probe_error:
            raise self.probe_error
        return {"protocol": 1, "models": 0}


def row(http):
    return http.get("/api/providers").json()[0]


def test_connection_probe_reports_signin_and_releases_slot_for_retry(tmp_path):
    runtime = LoginRuntime()
    runtime.status = "ready"
    endpoint = "/api/providers/codex/test-connection"
    with client(tmp_path, runtime) as http:
        assert row(http)["connection_test"]
        runtime.probe_error = AgentAuthenticationRequired("Sign in")
        assert http.post(endpoint).status_code == 409
        assert row(http)["auth_recovery"]["command"] == "codex login"
        runtime.probe_error = TimeoutError()
        assert http.post(endpoint).status_code == 504
        runtime.probe_error = None
        assert http.post(endpoint).json() == {"protocol": 1, "models": 0}
        assert "auth_recovery" not in row(http)


def test_signed_out_transition_is_persistent_deduplicated_and_recovers(tmp_path):
    runtime = LoginRuntime()
    with client(tmp_path, runtime) as http:
        assert "auth_recovery" not in row(http)
        runtime.status = "ready"
        assert "auth_recovery" not in row(http)
        for runtime.status in ("unknown", "unavailable"):
            assert "auth_recovery" not in row(http)
        runtime.status = "signed_out"
        required = row(http)["auth_recovery"]
        assert required["command"] == "codex login"
        assert http.post("/api/providers/codex/check-sign-in", json={}).status_code == 409
    with client(tmp_path, runtime) as http:
        assert row(http)["auth_recovery"] == required
        runtime.status = "unknown"
        assert row(http)["auth_recovery"] == required
        assert http.post("/api/providers/codex/check-sign-in", json={}).status_code == 503
        runtime.status = "ready"
        assert post(http, "/providers/codex/check-sign-in") == {"connected":True}
        assert "auth_recovery" not in row(http)
        assert runtime.checked == 0


@pytest.mark.parametrize(("provider", "command"), [
    ("codex", "codex login"), ("antigravity", "agy acp --login"), ("copilot", "copilot login"),
])
def test_adapter_auth_required_is_bound_to_chat_until_a_fresh_check_succeeds(tmp_path, provider, command):
    runtime = LoginRuntime()
    runtime.provider = provider
    runtime.status = "ready"
    with client(tmp_path,runtime) as http:
        chat = post(http, "/chats", {"title":"Check dependencies", "provider":provider})
        def turn_status(failure):
            runtime.failure = failure
            result = post(http, f"/chats/{chat['id']}/messages", {"content":"Check the build.", "provider":provider})
            run_id = result["run"]["id"]
            return eventually(lambda: next((r["status"] for r in http.get("/api/chats/"+chat["id"]).json()["runs"]
                                             if r["id"] == run_id and r["status"] in ("failed","blocked")), None))
        assert turn_status(AgentError("Temporary provider outage")) == "failed"
        assert "auth_recovery" not in row(http)
        assert turn_status(AgentAuthenticationRequired("Sign in required")) == "blocked"
        required = row(http)["auth_recovery"]
        assert required["chat_id"] == chat["id"] and required["command"] == command
        runtime.status = "signed_out"
        assert row(http)["auth_recovery"] == required
    runtime.status = "ready"
    with client(tmp_path,runtime) as http:
        assert row(http)["auth_recovery"] == required
        for error, code in ((AgentAuthenticationRequired("Still signed out"), 409), (TimeoutError(), 503)):
            runtime.probe_error = error
            assert http.post(f"/api/providers/{provider}/check-sign-in", json={}).status_code == code
            assert row(http)["auth_recovery"] == required
        runtime.probe_error = None
        assert post(http,f"/providers/{provider}/check-sign-in")["connected"]
        assert "auth_recovery" not in row(http) and runtime.checked == 3
        assert http.post("/api/providers/custom-local/check-sign-in", json={}).status_code == 404


def test_legacy_rejection_and_same_clock_tick_probe_race(tmp_path, monkeypatch):
    stamp = "2026-01-03T12:00:00.000+00:00"
    monkeypatch.setattr(provider_signin, "now", lambda: stamp)
    runtime = LoginRuntime()
    runtime.status = "ready"
    runtime.probe_error = AgentAuthenticationRequired("Still expired")
    with client(tmp_path, runtime) as http:
        store = http.app.state.host.store
        store.set_setting("provider_signin:codex", {
            "status":"signed_out", "since":stamp, "last_rejection":stamp, "chat_id":"same-chat",
        })
        assert row(http)["auth_recovery"]["chat_id"] == "same-chat"
        assert http.post("/api/providers/codex/check-sign-in", json={}).status_code == 409
        assert runtime.checked == 1
        provider_signin.require_signin(store, "codex", "adapter", "same-chat")
        before = provider_signin.reconnect_state(store, "codex")
        provider_signin.require_signin(store, "codex", "adapter", "same-chat")
        assert not provider_signin.accept_verification(store, "codex", before)
        assert row(http)["auth_recovery"]["since"] == stamp
        runtime.probe_error = None
        assert post(http, "/providers/codex/check-sign-in") == {"connected":True}


def test_initial_signout_recognizes_a_completed_native_turn_from_an_older_workspace(tmp_path):
    runtime = LoginRuntime()
    runtime.status = "unknown"
    with client(tmp_path,runtime) as http:
        previous = http.app.state.host.store
        previous.add("run", provider="codex", status="completed", session_id="previously-authenticated", chat_id="old")
        runtime.status = "signed_out"
        assert row(http)["auth_recovery"]["command"] == "codex login"


def test_native_status_distinguishes_explicit_signout_from_an_unavailable_service(tmp_path, monkeypatch):
    adapter = tmp_path / "adapter.js"
    adapter.touch()
    monkeypatch.setattr(agent_runtime, "executable", lambda provider: "fixture-agent")
    monkeypatch.setattr(agent_runtime, "node", lambda: "node")
    monkeypatch.setattr(agent_runtime, "entry", lambda provider: adapter)
    for agent, result, expected in (
        ("codex", b"Not logged in\n", "signed_out"), ("codex", b"Network unavailable", "unknown"),
        ("claude", b'{"loggedIn":false}', "signed_out"), ("claude", b'{"error":"Service unavailable"}', "unknown"),
    ):
        monkeypatch.setattr(subprocess,"run",lambda *a, **k:subprocess.CompletedProcess([],1,stdout=result,stderr=b""))
        if agent_runtime.os.name == "posix":
            assert agent_runtime.provider_status(agent)["status"] == expected
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(copilot_adapter,"native_binary",lambda cli:cli)
    config = tmp_path / "config.json"
    config.write_text("{unfinished")
    assert copilot_adapter.provider_status("copilot")["status"] == "unknown"
    config.write_text("{}")
    assert copilot_adapter.provider_status("copilot")["status"] == "signed_out"


@pytest.mark.skipif(sys.platform == "win32", reason="The native Codex subscription worker requires POSIX")
def test_slow_codex_login_probe_is_shared_only_for_unchanged_install_and_login(tmp_path, monkeypatch):
    cli, adapter, auth = (tmp_path / name for name in ("codex", "index.js", "auth.json"))
    for path in (cli, adapter, auth):
        path.touch()
    monkeypatch.setattr(agent_runtime, "executable", lambda name: str(cli))
    monkeypatch.setattr(agent_runtime, "entry", lambda provider: adapter)
    monkeypatch.setattr(agent_runtime, "node", lambda: "node")
    monkeypatch.setattr(agent_runtime, "codex_auth_file", lambda: auth)
    monkeypatch.setattr(agent_runtime, "_CODEX_SIGNIN_CACHE", {})
    calls = []
    signed_in = True

    def status(command, *, timeout, **kwargs):
        calls.append(timeout)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, timeout)
        text = b"Logged in using ChatGPT" if signed_in else b"Not logged in"
        return subprocess.CompletedProcess(command, int(not signed_in), stdout=text, stderr=b"")

    monkeypatch.setattr(subprocess, "run", status)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(agent_runtime.provider_status, ["codex"] * 4))
    assert all(row["available"] for row in rows)
    assert calls == [6, 15]
    adapter.write_text("different installation")
    assert agent_runtime.provider_status("codex")["available"]
    assert calls == [6, 15, 6]
    replacement = tmp_path / "replacement"
    replacement.touch()
    replacement.replace(auth)
    signed_in = False
    assert agent_runtime.provider_status("codex")["status"] == "signed_out"
    assert calls == [6, 15, 6, 6]
    signed_in = True
    assert agent_runtime.provider_status("codex")["available"]
    assert len(calls) == 5


def test_unconfirmed_selected_provider_shows_reason_in_its_turn(tmp_path):
    runtime = LoginRuntime()
    runtime.status = "unknown"
    detail = "Codex did not respond to the sign-in check. Try again shortly."
    runtime.providers = lambda: [dict(id="codex", name="Codex", status="unknown", available=False, detail=detail)]
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"provider":"codex"})
        run = post(http, f"/chats/{chat['id']}/messages", {"content":"Check the build.", "provider":"codex"})["run"]
        result = eventually(lambda: next((r for r in http.get("/api/chats/"+chat["id"]).json()["runs"]
                                          if r["id"] == run["id"] and r["status"] == "blocked"), None))
        assert result["summary"] == detail
        assert not runtime.calls and "auth_recovery" not in row(http)


def test_acp_auth_required_is_structured_and_scrubs_provider_error_text():
    async def check():
        adapter = """import json, sys
for line in sys.stdin:
    q = json.loads(line)
    error = dict(q['params'], message='provider diagnostic')
    response = {'error':error} if q['method'] != 'session/prompt' else {'result':{'stopReason':'error', 'error':error}}
    print(json.dumps({'jsonrpc':'2.0', 'id':q['id'], **response}), flush=True)
"""
        proc = await asyncio.create_subprocess_exec(sys.executable, "-u", "-c", adapter,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        conn = Connection(proc, None, None)
        try:
            for method, params, kind in (
                ("session/new", {"code":-32603}, AgentError),
                ("session/new", {"code":-32000, "data":{"reason":"claude_subscription_not_supported"}}, AgentError),
                ("session/new", {"code":-32000}, AgentAuthenticationRequired),
                ("session/prompt", {"code":-32000}, AgentAuthenticationRequired),
                ("session/load", {"code":-32603, "data":{"category":"connection"}}, AgentConnectionFailed),
                ("session/prompt", {"code":-32603, "data":{"category":"connection"}}, AgentConnectionFailed),
            ):
                try:
                    await conn.request(method, params)
                except AgentError as exc:
                    assert type(exc) is kind
                    if kind in (AgentAuthenticationRequired, AgentConnectionFailed):
                        assert "provider diagnostic" not in str(exc)
                else:
                    raise AssertionError("Expected native ACP error")
        finally:
            proc.stdin.close()
            await proc.wait()
            await conn.close()
    asyncio.run(check())


@pytest.mark.parametrize("reachable", [True, False])
def test_copilot_auth_check_distinguishes_offline_restore_from_expired_login(tmp_path, monkeypatch, reachable):
    probe = AsyncMock(return_value=(None, Mock()), side_effect=None if reachable else OSError("no route"))
    monkeypatch.setattr(asyncio, "open_connection", probe)
    session = agent_runtime.Session("copilot", tmp_path, tmp_path, True, False, {})
    session.conn = AsyncMock()
    session.conn.request.side_effect = AgentAuthenticationRequired("Sign in")
    emit = AsyncMock()
    with pytest.raises(AgentAuthenticationRequired if reachable else AgentStartupOffline):
        asyncio.run(session.restore_session("existing", {}, {"resume_session":False, "load_session":True}, emit))
    emit.assert_not_awaited()  # Do not replace a recoverable conversation with a fresh session.
    if reachable:
        probe.assert_awaited_once_with("api.github.com", 443)
        probe.return_value[1].close.assert_called_once()
    else:
        assert probe.await_args_list == [call("api.github.com", 443), call("github.com", 443)]
    with pytest.raises(AgentAuthenticationRequired if reachable else AgentConnectionFailed) as error:
        asyncio.run(session.request_prompt([{"type":"text", "text":"Run once"}]))
    assert not isinstance(error.value, AgentStartupOffline)
    assert session.conn.request.await_count == 2


def test_copilot_probe_does_not_require_tls_or_access_to_the_api_subdomain(monkeypatch):
    writer = Mock()
    probe = AsyncMock(side_effect=[TimeoutError(), (None, writer)])
    monkeypatch.setattr(asyncio, "open_connection", probe)
    assert asyncio.run(copilot_adapter.github_reachable())
    assert probe.await_args_list == [call("api.github.com", 443), call("github.com", 443)]
    writer.close.assert_called_once()


@pytest.mark.parametrize("provider,worker,error,expected", [
    ("copilot", False, AgentConnectionFailed, AgentStartupOffline),
    ("copilot", True, AgentAuthenticationRequired, AgentAuthenticationRequired),
    ("codex", False, AgentAuthenticationRequired, AgentAuthenticationRequired),
])
def test_only_ambiguous_local_copilot_failures_probe_github(tmp_path, monkeypatch, provider, worker, error, expected):
    probe = AsyncMock()
    monkeypatch.setattr(copilot_adapter, "github_reachable", probe)
    session = agent_runtime.Session(provider, tmp_path, tmp_path, True, False, {})
    session.worker = Mock() if worker else None
    session.conn = AsyncMock()
    session.conn.request.side_effect = error("Unavailable")
    with pytest.raises(expected):
        asyncio.run(session.restore_session("existing", {}, {"resume_session": False, "load_session": True}, AsyncMock()))
    probe.assert_not_awaited()


class ScheduledCopilot(LoginRuntime):
    provider = "copilot"
    status = "ready"
    failure = AgentStartupOffline("Copilot is offline.")
    attempts = 0

    async def run_agent(self, **kwargs):
        self.attempts += 1
        if not kwargs.get("background"):
            return await Runtime.run_agent(self, **kwargs)
        return await super().run_agent(**kwargs)


@pytest.mark.parametrize("method", ["initialize", "session/new", "session/resume", "session/load"])
def test_copilot_can_defer_startup_methods_before_a_prompt(tmp_path, method):
    session = agent_runtime.Session("copilot", tmp_path, tmp_path, True, False, {})
    session.conn = AsyncMock()
    session.conn.request.side_effect = AgentConnectionFailed("Disconnected")
    with pytest.raises(AgentStartupOffline):
        asyncio.run(session.session_request(method, {}))
    session.conn.request.assert_awaited_once_with(method, {}, timeout=60)


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_restore_connection_failure_never_opens_fresh_history(tmp_path, provider):
    session = agent_runtime.Session(provider, tmp_path, tmp_path, False, False, {})
    session.conn = AsyncMock()
    session.conn.request.side_effect = AgentConnectionFailed("Disconnected")
    emit = AsyncMock()
    with pytest.raises(AgentConnectionFailed):
        asyncio.run(session.restore_session("existing", {}, {"resume_session": False, "load_session": True}, emit))
    emit.assert_not_awaited()


def due_schedule(http):
    chat = post(http, "/chats", {"provider":"copilot", "model":"writer"})
    watch = post(http, "/watches", {"kind":"schedule", "chat_id":chat["id"],
                                    "cron":"0 9 * * *", "prompt":"Report project changes."})
    store = http.app.state.host.store
    store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")
    return eventually(lambda: next((r for r in store.items("run", chat_id=chat["id"])
                                    if r.get("source_run_id") and (r.get("network_retry_at") or r.get("finished_at"))), None))


def test_offline_schedule_recovers_once_after_host_restart(tmp_path):
    runtime = ScheduledCopilot()
    with client(tmp_path, runtime) as http:
        run = due_schedule(http)
        assert run["status"] == "queued" and not run["started_at"]
        assert "auth_recovery" not in row(http)
        assert runtime.attempts == 1 and not runtime.calls
        store = http.app.state.host.store
        store.update("watch", run["watch_id"], next_check_at="2000-01-01T00:00:00.000+00:00")
        eventually(lambda: store.get("watch", run["watch_id"])["last_status"] == "already queued")
    runtime.failure = None
    with client(tmp_path, runtime) as http:
        store = http.app.state.host.store
        assert store.get("run", run["id"])["network_retry_at"] == run["network_retry_at"]
        store.update("run", run["id"], network_retry_at="2000-01-01T00:00:00.000+00:00")
        eventually(lambda: store.get("run", run["id"])["status"] == "completed")
        assert len(runtime.calls) == 1 and runtime.attempts == 2
        assert runtime.calls[0]["model"] == "writer"
        assert len([r for r in store.items("run", chat_id=run["chat_id"]) if r.get("source_run_id")]) == 1
        assert not store.get("run", run["id"])["network_retry_at"]
        assert "auth_recovery" not in row(http)


@pytest.mark.parametrize("action", ["pause", "edit", "run_now", "exhaust"])
def test_deferred_copilot_schedule_obeys_owner_changes_and_retry_limit(tmp_path, monkeypatch, action):
    monkeypatch.setattr(schedules, "NETWORK_RETRY_MINUTES", (1,))
    runtime = ScheduledCopilot()
    with client(tmp_path, runtime) as http:
        run = due_schedule(http)
        store = http.app.state.host.store
        url = "/watches/" + run["watch_id"]
        if action in ("edit", "pause"):
            changes = {"enabled":False} if action == "pause" else {"prompt":"Different instruction"}
            http.patch("/api" + url, json=changes).raise_for_status()
            expected = "cancelled"
        elif action == "run_now":
            runtime.failure = None
            assert post(http, url + "/check")["agent_run"]["id"] == run["id"]
            stale = http.post("/api/runs/" + run["id"] + "/cancel", json={"network_retry_at": run["network_retry_at"]})
            assert stale.status_code == 409
            expected = "completed"
        else:
            store.update("run", run["id"], network_retry_at="2000-01-01T00:00:00.000+00:00")
            expected = "failed"
        eventually(lambda: store.get("run", run["id"])["status"] == expected)
        assert runtime.attempts == (1 if expected == "cancelled" else 2)
        assert "auth_recovery" not in row(http)


def test_no_schedule_replay_after_prompt_or_real_auth_rejection(tmp_path):
    runtime = ScheduledCopilot()
    with client(tmp_path, runtime) as http:
        runtime.failure = AgentConnectionFailed("Disconnected during the prompt.")
        assert due_schedule(http)["status"] == "failed"
        assert "auth_recovery" not in row(http)
        runtime.failure = AgentAuthenticationRequired("Sign in")
        denied = due_schedule(http)
        assert denied["status"] == "blocked"
        assert row(http)["auth_recovery"]["chat_id"] == denied["chat_id"]
        assert runtime.attempts == 2


def test_model_refresh_disconnect_is_startup_only_and_sends_no_prompt(tmp_path, monkeypatch):
    calls = []

    async def open_session(self, resume_id, emit, **kwargs):
        self.conn = AsyncMock()
        calls.append(self.conn)
        if len(calls) == 2:
            self.conn.request.side_effect = AgentConnectionFailed("Offline during refresh")
            await self.session_request("initialize", {})
        self.hello = {"protocolVersion": 1, "agentCapabilities": {}}
        self.steering = False
        self.options = []
        self.id = "test"
        return "new"

    monkeypatch.setattr(agent_runtime.Session, "open", open_session)
    turn = AsyncMock()
    monkeypatch.setattr(agent_runtime.Session, "turn", turn)
    with pytest.raises(AgentStartupOffline):
        asyncio.run(agent_runtime.run_agent(provider="copilot", cwd=tmp_path, prompt="Run once", model="missing",
                                           emit=AsyncMock(), background=True, session_key="scheduled"))
    assert len(calls) == 2
    turn.assert_not_awaited()


def test_manual_retry_does_not_restart_unattended_backoff(tmp_path):
    runtime = ScheduledCopilot()
    with client(tmp_path, runtime) as http:
        run = due_schedule(http)
        url = "/runs/" + run["id"]
        post(http, url + "/cancel")
        retried = post(http, url + "/retry")["run"]
        assert not retried.get("manual_trigger") and not retried.get("network_retry_at")
        eventually(lambda: http.get("/api" + url).json()["status"] == "failed")
        assert runtime.attempts == 2


def test_cancel_retry_only_stops_the_retry_shown_to_the_owner(tmp_path):
    with client(tmp_path, ScheduledCopilot()) as http:
        run = due_schedule(http)
        url = "/api/runs/" + run["id"] + "/cancel"
        store = http.app.state.host.store
        old = {"network_retry_at": run["network_retry_at"]}
        newer = "2099-01-01T00:00:00.000+00:00"
        store.update("run", run["id"], network_retry_at=newer)
        assert http.post(url, json=old).status_code == 409
        assert store.get("run", run["id"])["network_retry_at"] == newer
        assert not store.get("run", run["id"]).get("stop_requested")
        stopped = http.post(url, json={"network_retry_at": newer})
        assert stopped.status_code == 200 and stopped.json()["status"] == "cancelled"


def test_stopped_network_retry_stays_stopped_until_owner_retries(tmp_path):
    runtime = ScheduledCopilot()
    with client(tmp_path, runtime) as http:
        run = due_schedule(http)
        url = "/runs/" + run["id"]
        stopped = post(http, url + "/cancel")
        assert stopped["status"] == "cancelled" and not stopped.get("network_retry_at")
        assert stopped["summary"] == "You cancelled this network retry."
        runtime.failure = None
        post(http, url + "/retry")
        eventually(lambda: http.get("/api" + url).json()["status"] == "completed")
        assert runtime.attempts == 2 and len(runtime.calls) == 1
