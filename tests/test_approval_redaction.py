"""Regression cases for the permission evidence retained by the ACP transport."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from chaathans.acp_transport import Connection, RedactedTool, redact_payload
from chaathans.agent_runtime import Session


@pytest.mark.parametrize("method", ["resume", "load"])
def test_redaction_routes_updates_to_the_exact_restored_session(tmp_path, method):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        stream = asyncio.StreamReader()
        session.conn = Connection(SimpleNamespace(stdout=stream), session.notify, None, credential="fixture")
        session.conn.send = AsyncMock()
        session.emit = AsyncMock()
        stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{}}\n')
        caps = {"resume_session": method == "resume", "load_session": method == "load"}
        await session.restore_session("fixture-one", {}, caps, session.emit)
        session.expected_permission = "default"
        session.conn._prompt_response = asyncio.get_running_loop().create_future()
        for sid, mode in [("[redacted]-one", "bypassPermissions"), ("fixture-one", "acceptEdits")]:
            update = {"sessionUpdate": "current_mode_update", "currentModeId": mode}
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                         "params": {"sessionId": sid, "update": update}}).encode() + b"\n")
        stream.feed_eof()
        await session.conn.reader
        assert session.reported_permission == "acceptEdits"
        assert session.conn.send.await_count == 2
        assert session.id == "[redacted]-one" and session.conn.session_id_redacted
        session.conn.send.assert_awaited_with({"method": "session/cancel", "params": {"sessionId": session.id}})

    asyncio.run(run())


@pytest.mark.parametrize("method", ["new", "resume", "load"])
def test_exact_session_routing_does_not_redact_permission_identity_or_expose_provider_ids(method):
    async def run():
        stream = asyncio.StreamReader()
        sent, handled = [], []
        stdin = SimpleNamespace(write=lambda data: sent.append(json.loads(data)), drain=AsyncMock())
        ready = asyncio.Event()

        async def handle(_, params):
            handled.append(params)
            if len(handled) == 3:
                ready.set()
            return {"outcome": {"outcome": "cancelled"}}

        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), AsyncMock(), handle, credential="fixture")
        raw = "fixture-one"
        public = "[redacted]-one"
        stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{"sessionId":"fixture-one"}}\n')
        result = await conn.request("session/" + method, {} if method == "new" else {"sessionId": raw})
        assert result["sessionId"] == public
        local_id = public
        assert conn.session_id_redacted
        await conn.send({"method": "session/cancel", "params": {"sessionId": local_id}})
        assert sent[-1]["params"]["sessionId"] == raw
        for i, (sid, title) in enumerate([(raw, "read"), (public, "read"), (raw, "fixture")]):
            params = {"sessionId": sid, "toolCall": {"title": title},
                      "options": [{"optionId": "ok", "kind": "allow_once"}]}
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "id": i + 10,
                                         "method": "session/request_permission", "params": params}).encode() + b"\n")
        await asyncio.wait_for(ready.wait(), 2)
        stream.feed_eof()
        await conn.reader
        assert handled[0]["sessionId"] == local_id and not isinstance(handled[0], RedactedTool)
        assert handled[1].get("sessionId") != local_id
        assert isinstance(handled[2], RedactedTool)
        assert handled[2]["toolCall"]["title"] == "[redacted]"

    asyncio.run(run())


@pytest.mark.parametrize("change", ["redacted", "permission", "unrelated"])
def test_scheduled_fetch_rechecks_approval_after_public_url_check(tmp_path, monkeypatch, change):
    from chaathans import copilot_adapter

    async def run():
        session = Session("copilot", tmp_path / "project", tmp_path, True, False, {"scheduled_research": True})
        session.project.mkdir()
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        session.expected_permission = session.reported_permission = "off"
        loop = asyncio.get_running_loop()

        async def update():
            if change == "permission":
                session.reported_permission = "allow_all"
            else:
                tool_id = "t" if change == "redacted" else "other"
                await session.notify("session/update", {"sessionId": "s", "update": RedactedTool(
                    sessionUpdate="tool_call_update", toolCallId=tool_id, title="Fetch [redacted]")})

        def check(_raw):
            asyncio.run_coroutine_threadsafe(update(), loop).result(timeout=5)
            return True

        monkeypatch.setattr(copilot_adapter, "public_fetch", check)
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t", "kind": "fetch",
                                                   "rawInput": {"url": "https://example.invalid/"}},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        result = await session.handle_request("session/request_permission", request)
        assert result["outcome"]["outcome"] == ("selected" if change == "unrelated" else "cancelled")

    asyncio.run(run())


@pytest.mark.parametrize("changed_id", ["t", "other"])
def test_redaction_during_owner_approval_rechecks_the_same_call(tmp_path, changed_id):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.work = session.project
        session.emit = AsyncMock()

        async def approve(_form):
            await session.notify("session/update", {"sessionId": "s", "update": RedactedTool(
                sessionUpdate="tool_call_update", toolCallId=changed_id, title="Read [redacted]")})
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t", "title": "Inspect", "rawInput": {}},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        result = await session.handle_request("session/request_permission", request)
        session.ask.assert_awaited_once()
        assert result["outcome"]["outcome"] == ("cancelled" if changed_id == "t" else "selected")

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["tool_call", "tool_call_update"])
def test_redaction_denies_cached_diff_at_session_boundary(tmp_path, kind):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock()
        session.worker = True
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t"},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        assert (await session.handle_request("session/request_permission", request))["outcome"]["outcome"] == "selected"
        message = {"method": "session/update", "params": {"sessionId": "s", "update": {
            "sessionUpdate": kind, "toolCallId": "t", "kind": "edit", "title": "Edit notes",
            "content": [{"type": "diff", "path": "notes", "newText": "fixture value"}],
        }}}
        await session.notify("session/update", redact_payload(message, "params", None, "fixture"))
        assert session.tool_calls["t"]["redacted"]
        assert "fixture value" not in str(session.emit.await_args_list)
        denied = await session.handle_request("session/request_permission", request)
        assert denied == {"outcome": {"outcome": "cancelled"}}
        session.ask.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["tool_call", "tool_call_update"])
def test_modified_cached_diff_is_never_approval_evidence(kind):
    message = {"method": "session/update", "params": {"sessionId": "s", "update": {
        "sessionUpdate": kind, "toolCallId": "t",
        "content": [{"type": "diff", "path": "notes", "newText": "fixture value"}],
    }}}
    clean = redact_payload(message, "params", None, "fixture")
    assert clean["update"]["content"][0]["newText"] == "[redacted] value"
    assert isinstance(clean["update"], RedactedTool)
    message["params"] = clean
    assert isinstance(redact_payload(message, "params", None, "unused")["update"], RedactedTool)


@pytest.mark.parametrize("secret,changed", [("Allow", False), ("choice", True), ("command", True)])
def test_permission_label_is_independent_of_decision_fields(secret, changed):
    message = {"method": "session/request_permission", "params": {
        "sessionId": "s", "toolCall": {"toolCallId": "t", "rawInput": {"command": "demo"}},
        "options": [{"kind": "allow_once", "optionId": "choice", "name": "Allow once"}],
    }}
    clean = redact_payload(message, "params", None, secret)
    assert isinstance(clean, RedactedTool) is changed
    if not changed:
        assert clean["options"] == [{"kind": "allow_once", "optionId": "choice", "name": "[redacted] once"}]
