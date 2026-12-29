"""Regression cases for the permission evidence retained by the ACP transport."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from chaathans.acp_observation import action_markers, retry_output_target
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
        conn._prompt_response = asyncio.get_running_loop().create_future()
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


@pytest.mark.parametrize("when", ["active", "waiting", "writing", "idle"])
def test_permission_result_is_bound_to_the_original_prompt(when):
    async def run():
        stream = asyncio.StreamReader()
        started, finish, sent = asyncio.Event(), asyncio.Event(), asyncio.Event()
        replies = []

        def write(data):
            replies.append(json.loads(data))
            sent.set()

        async def handle(_method, _params):
            started.set()
            await finish.wait()
            return {"outcome": {"outcome": "selected", "optionId": "ok"}}

        stdin = SimpleNamespace(write=write, drain=AsyncMock())
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), AsyncMock(), handle)
        loop = asyncio.get_running_loop()
        if when != "idle":
            conn._prompt_response = loop.create_future()
        stream.feed_data(b'{"jsonrpc":"2.0","method":"session/request_permission","id":10,"params":{}}\n')
        if when != "idle":
            await asyncio.wait_for(started.wait(), 2)
        if when == "writing":
            await conn.lock.acquire()
            finish.set()
            await asyncio.sleep(0)
        if when in {"waiting", "writing"}:
            conn._prompt_response.set_result({})
            conn._prompt_response = loop.create_future()
        if when == "writing":
            conn.lock.release()
        finish.set()
        await asyncio.wait_for(sent.wait(), 2)
        stream.feed_eof()
        await conn.reader
        assert replies[0]["result"]["outcome"]["outcome"] == ("selected" if when == "active" else "cancelled")
        assert started.is_set() == (when != "idle")

    asyncio.run(run())


def test_finished_prompt_withdraws_permission_without_waiting_for_owner():
    async def run():
        stream = asyncio.StreamReader()
        started, sent = asyncio.Event(), asyncio.Event()
        lock = asyncio.Lock()
        replies = []

        async def handle(_method, _params):
            async with lock:
                started.set()
                await asyncio.Event().wait()

        def write(data):
            replies.append(json.loads(data))
            sent.set()

        stdin = SimpleNamespace(write=write, drain=AsyncMock())
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), AsyncMock(), handle)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        stream.feed_data(b'{"jsonrpc":"2.0","method":"session/request_permission","id":10,"params":{}}\n')
        await asyncio.wait_for(started.wait(), 2)
        conn._prompt_response.set_result({})
        await asyncio.wait_for(sent.wait(), 2)
        assert not lock.locked()
        stream.feed_eof()
        await conn.reader
        assert [r["result"]["outcome"]["outcome"] for r in replies] == ["cancelled"]

    asyncio.run(run())


@pytest.mark.parametrize("change", [
    "redacted", "wider", "changed", "same", "status", "repeated_prior", "reverted", "buffered",
    "location", "server", "name", "matching_server", "slow_notice", "busy_reader", "mode_restored", "queued_frame", "split_frame", "incomplete", "completed", "failed", "later_request", "busy_tail", "late_frame", "busy_batch",
])
def test_approval_evidence_is_rechecked_when_the_writer_is_ready(tmp_path, change):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.work = session.project
        session.expected_permission = session.reported_permission = "default"
        session.emit = AsyncMock()
        session.tool_calls["t"] = {"rawInput": {}}
        session.ask = AsyncMock(return_value={"option": "ok"})
        stream = asyncio.StreamReader()
        replies = []
        ready, sent = asyncio.Event(), asyncio.Event()
        paused, resume = asyncio.Event(), asyncio.Event()

        async def notify(method, params):
            if (params["update"]["sessionUpdate"] == "plan"
                    or (change == "late_frame" and params["update"].get("status") == "pending")):
                if paused.is_set() and change == "busy_tail":
                    await asyncio.wait_for(sent.wait(), 2)
                paused.set()
                await resume.wait()
            await session.notify(method, params)

        async def handle(method, params):
            result = await session.handle_request(method, params)
            ready.set()
            return result

        def write(data):
            replies.append(json.loads(data))
            sent.set()

        stdin = SimpleNamespace(write=write, drain=AsyncMock())
        conn = session.conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), notify, handle)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        params = {"sessionId": "s", "toolCall": {"toolCallId": "t", "title": "Inspect", "rawInput": {"path": "shown"}},
                  "options": [{"optionId": "ok", "kind": "allow_once"}]}
        if change in {"server", "matching_server", "name"}:
            params["toolCall"]["_meta"] = {"claudeCode": {"toolName": "read", "mcpServer": {"name": "one"}}}
            session.background = True
            session.extensions["mcp_servers"] = [{"name": "one", "enabled_tools": ["read"]}]
        async with conn.lock:
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/request_permission",
                                         "id": 10, "params": params}).encode() + b"\n")
            if change == "slow_notice":
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "s", "update": {"sessionUpdate": "plan", "entries": []},
                }}).encode() + b"\n")
            if change in {"buffered", "slow_notice"}:
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "s", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "t",
                                                   "rawInput": {"path": "other"}},
                }}).encode() + b"\n")
            await asyncio.wait_for(ready.wait(), 3)
            if change in {"busy_reader", "busy_tail", "late_frame", "busy_batch"}:
                # Let the decision reach the already held lock before the
                # next notification temporarily occupies the reader.
                await asyncio.sleep(0)
                activity = ({"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "pending"}
                            if change == "late_frame" else {"sessionUpdate": "plan", "entries": []})
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "s", "update": activity,
                }}).encode() + b"\n")
                await asyncio.wait_for(paused.wait(), 3)
                if change == "busy_batch":
                    stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                        "sessionId": "s", "update": activity,
                    }}).encode() + b"\n")
            if change == "mode_restored":
                # The real writer remains queued behind the held lock.
                # Simulate the provider resetting its mode during cancellation.
                async def cancel(message):
                    assert message["method"] == "session/cancel"
                    await session.notify("session/update", {"sessionId": "s", "update": {
                        "sessionUpdate": "current_mode_update", "currentModeId": "default",
                    }})

                session.conn = SimpleNamespace(prompt_open=True, send=cancel)
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "current_mode_update", "currentModeId": "acceptEdits",
                }})
                assert not session.permissions_widened
                session.conn = conn
            elif change == "wider":
                session.reported_permission = "acceptEdits"
            else:
                update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress"}
                if change == "redacted":
                    update = RedactedTool(update)
                if change in {"completed", "failed"}:
                    update["status"] = change
                if change == "location":
                    update["locations"] = [{"path": "different"}]
                if change in {"server", "name", "matching_server"}:
                    update["_meta"] = {"claudeCode": {"toolName": "write" if change == "name" else "read",
                                                      "mcpServer": {"name": "two" if change == "server" else "one"}}}
                if change == "reverted":
                    await session.notify("session/update", {"sessionId": "s", "update": {
                        **update, "rawInput": {"path": "shown"},
                    }})
                if change in {"reverted", "repeated_prior"}:
                    update["rawInput"] = {}
                if change in {"same", "changed"}:
                    update["rawInput"] = {"path": "shown" if change == "same" else "other"}
                await session.notify("session/update", {"sessionId": "s", "update": update})
        if change in {"split_frame", "incomplete"}:
            stream.feed_data(b'{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"s","update":')
            if change == "split_frame":
                await asyncio.sleep(0.005)
                stream.feed_data(b'{"sessionUpdate":"tool_call_update","toolCallId":"t","rawInput":{"path":"other"}}}}\n')
        if change == "later_request":
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/request_permission", "id": 11,
                                         "params": {**params, "_meta": []}}).encode() + b"\n")
        if change == "queued_frame":
            # The lock has woken the writer, but the reader has not resumed.
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": "s", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "t",
                                               "rawInput": {"path": "other"}},
            }}).encode() + b"\n")
        if change == "busy_batch":
            await asyncio.wait_for(sent.wait(), 2)
            resume.set()
        if change in {"slow_notice", "busy_reader", "busy_tail", "late_frame"}:
            await asyncio.wait_for(paused.wait(), 3)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            if change == "busy_tail":
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "s", "update": {"sessionUpdate": "plan", "entries": []},
                }}).encode() + b"\n")
            if change == "late_frame":
                # Let the first notification finish, then queue another
                # permission update before the writer reacquires its lock.
                async with conn.lock:
                    resume.set()
                    await asyncio.sleep(0)
                    await asyncio.sleep(0)
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                    "sessionId": "s", "update": {"sessionUpdate": "tool_call_update", "toolCallId": "t",
                                                   "rawInput": {"path": "other"}},
                }}).encode() + b"\n")
                assert not sent.is_set()
            resume.set()
        await asyncio.wait_for(sent.wait(), 3)
        stream.feed_eof()
        await conn.reader
        outcome = next(r for r in replies if r["id"] == 10)["result"]["outcome"]["outcome"]
        if change in {"changed", "same", "queued_frame"}:
            cancellations = [args.args[0] for args in session.emit.await_args_list
                             if args.args[0].get("type") == "notice" and "before delivery" in args.args[0]["text"]]
            assert len(cancellations) == int(outcome == "cancelled")
        assert outcome == ("selected" if change in {"same", "status", "matching_server", "busy_reader", "busy_tail", "busy_batch"} else "cancelled")

    asyncio.run(run())


@pytest.mark.parametrize("change", ["redacted", "permission", "unrelated", "changed_input", "status"])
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

        session.tool_calls["t"] = {"rawInput": {"url": "https://example.invalid/"}}

        async def update():
            if change in {"changed_input", "status"}:
                extra = {"rawInput": {"url": "https://example.invalid/other"}} if change == "changed_input" else {}
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress", **extra,
                }})
            elif change == "permission":
                message = {"method": "session/update", "params": {"sessionId": "s", "update": {
                    "sessionUpdate": "config_option_update", "configOptions": [{"id": "allow_all", "currentValue": "on"}],
                }}}
                await session.notify("session/update", redact_payload(message, "params", None, "all"))
            else:
                tool_id = "t" if change == "redacted" else "other"
                await session.notify("session/update", {"sessionId": "s", "update": RedactedTool(
                    sessionUpdate="tool_call_update", toolCallId=tool_id, title="Fetch [redacted]")})

        def check(_raw):
            asyncio.run_coroutine_threadsafe(update(), loop).result(timeout=5)
            return True

        monkeypatch.setattr(copilot_adapter, "public_fetch", check)
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t", "kind": "fetch"},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        result = await session.handle_request("session/request_permission", request)
        assert result["outcome"]["outcome"] == ("selected" if change in {"unrelated", "status"} else "cancelled")

    asyncio.run(run())


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("replacement", [[], [{"type": "text", "text": "Withdrawn"}]])
def test_withdrawn_tool_preview_cancels_pending_and_subsequent_approvals(tmp_path, replacement, inline):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = session.project
        session.id = "s"
        session.emit = AsyncMock()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "edit", "title": "Edit notes",
            "content": [{"type": "diff", "path": "notes", "newText": "example"}],
        }})

        async def approve(_form):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "content": replacement,
            }})
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t", "kind": "edit"},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        if inline:
            # This payload does not supply a diff. The owner sees the cached preview.
            request["toolCall"]["content"] = replacement
        for _ in range(2):
            reply = await session.handle_request("session/request_permission", request)
            assert reply["outcome"]["outcome"] == "cancelled"
        session.ask.assert_awaited_once()
        assert not session.tool_calls["t"].get("diffs")

    asyncio.run(run())


@pytest.mark.parametrize("changed_id", ["t", "other", "input", "matching_input"])
def test_redaction_during_owner_approval_rechecks_the_same_call(tmp_path, changed_id):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.work = session.project
        session.emit = AsyncMock()

        session.tool_calls["t"] = {"rawInput": {"path": "before"}}

        async def approve(_form):
            if changed_id in {"input", "matching_input"}:
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call_update", "toolCallId": "t", "rawInput": {"path": "after"},
                }})
                return {"option": "ok"}
            await session.notify("session/update", {"sessionId": "s", "update": RedactedTool(
                sessionUpdate="tool_call_update", toolCallId=changed_id, title="Read [redacted]")})
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        request = {"sessionId": "s", "toolCall": {"toolCallId": "t", "title": "Inspect"},
                   "options": [{"optionId": "ok", "kind": "allow_once"}]}
        if changed_id == "matching_input":
            request["toolCall"]["rawInput"] = {"path": "after"}
        result = await session.handle_request("session/request_permission", request)
        session.ask.assert_awaited_once()
        assert result["outcome"]["outcome"] == ("selected" if changed_id in {"other", "matching_input"} else "cancelled")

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


@pytest.mark.parametrize("change", [
    "server", "input", "tool", "status", "conflicting_request", "conflicting_update", "qualified",
    "prior_other", "prior_qualified", "later_qualified",
])
def test_scheduled_search_rechecks_evidence_without_owner_tools(tmp_path, change):
    from chaathans import serpapi_plugin

    async def run():
        session = Session("claude", tmp_path, tmp_path, True, False, {
            "scheduled_research": True, "scheduled_serpapi": {"name": serpapi_plugin.NAME},
        })
        session.id = "s"
        session.work = tmp_path
        session.emit = AsyncMock()
        identity = {"toolName": "search", "mcpServer": {"name": serpapi_plugin.NAME}}
        call = {"toolCallId": "t", "rawInput": {"query": "fixture"}, "_meta": {"claudeCode": identity}}
        if change in {"prior_other", "prior_qualified"}:
            name = "other" if change == "prior_other" else f"mcp__{serpapi_plugin.NAME}__search"
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "other", "title": "Search",
                "_meta": {"claudeCode": {**identity, "toolName": name}},
            }})
        if change == "conflicting_request":
            call["name"] = "search"
            identity["toolName"] = "other"
        elif change == "qualified":
            call["name"] = f"mcp__{serpapi_plugin.NAME}__search"
        grant = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}],
        })
        if change in {"conflicting_request", "prior_other"}:
            assert grant["outcome"]["outcome"] == "cancelled"
            return
        assert grant.still_allowed()
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress"}
        if change == "conflicting_update":
            update.update(name="other", _meta={"claudeCode": identity})
        if change == "later_qualified":
            update["_meta"] = {"claudeCode": {**identity, "toolName": f"mcp__{serpapi_plugin.NAME}__search"}}
        if change == "input":
            update["rawInput"] = {"query": "changed"}
        elif change in {"server", "tool"}:
            field = {"toolName": "other"} if change == "tool" else {"mcpServer": {"name": "other"}}
            update["_meta"] = {"claudeCode": field}
        await session.notify("session/update", {"sessionId": "s", "update": update})
        assert grant.still_allowed() == (change in {"status", "qualified", "prior_qualified", "later_qualified"})

    asyncio.run(run())


def test_redacted_null_still_withdraws_permission_evidence():
    message = {"method": "session/update", "params": {"sessionId": "s", "update": {
        "sessionUpdate": "tool_call_update", "toolCallId": "t", "rawInput": None,
    }}}
    assert isinstance(redact_payload(message, "params", None, "raw")["update"], RedactedTool)


@pytest.mark.parametrize("meta", ["other", {"claudeCode": 2}, {"claudeCode": {"mcpServer": "server"}}])
def test_malformed_metadata_does_not_stop_tool_updates(tmp_path, meta):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        session.id = "s"
        session.emit = AsyncMock()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "t", "_meta": meta, "status": "in_progress",
        }})
        session.emit.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("repeat_shown", [False, True])
def test_mixed_preview_is_bound_to_the_inline_diff(tmp_path, repeat_shown):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = session.project
        session.id = "s"
        session.emit = AsyncMock()
        cached = [{"type": "diff", "path": "notes", "newText": "cached"}]
        inline = [{"type": "text", "text": "Description"}, {**cached[0], "newText": "shown"}]
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "edit", "content": cached,
        }})

        async def approve(form):
            assert "shown" in str(form) and "cached" not in str(form)
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "content": inline if repeat_shown else cached,
            }})
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        reply = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": {"toolCallId": "t", "kind": "edit", "content": inline},
            "options": [{"optionId": "ok", "kind": "allow_once"}],
        })
        session.ask.assert_awaited_once()
        assert reply["outcome"]["outcome"] == ("selected" if repeat_shown else "cancelled")

    asyncio.run(run())


@pytest.mark.parametrize("case", [
    "nullable", "nullable_claude", "nullable_server", "label_fallback", "cached_mcp", "late_mcp",
    "cached_mcp_codex", "restored_preview", "pending_dialog", "cached_mcp_codex_reset",
    "cached_mcp_invalid", "cached_mcp_change",
])
def test_permission_preserves_identity_and_withdraws_pending_dialog(tmp_path, case):
    from chaathans.acp_transport import PERMISSION_WITHDRAWN

    async def run():
        provider = "codex" if case in {"cached_mcp_codex", "cached_mcp_codex_reset", "late_mcp", "restored_preview", "pending_dialog"} else "claude"
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = session.project
        session.emit = AsyncMock()
        session.id = "s"
        call = {"toolCallId": "t", "title": "Inspect", "rawInput": {"path": "shown"}}
        request = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        asked = asyncio.Event()

        async def notify(**update):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", **update,
            }})

        async def approve(form):
            asked.set()
            if case == "pending_dialog":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as exc:
                    assert exc.args == (PERMISSION_WITHDRAWN,)
                    raise
            if case == "label_fallback":
                assert "allow_once" not in str(form)
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        if case.startswith("nullable"):
            call["_meta"] = {"nullable": None, "nullable_claude": {"claudeCode": None},
                             "nullable_server": {"claudeCode": {"mcpServer": None}}}[case]
            await notify(_meta=call["_meta"], status="in_progress")
        if case in {"cached_mcp", "cached_mcp_invalid", "cached_mcp_change"}:
            await notify(_meta={"claudeCode": {"mcpServer": {"name": "external"}, "toolName": "inspect"}})
            if case == "cached_mcp_invalid":
                await notify(_meta={"claudeCode": {"mcpServer": {"name": ""}}})
            if case == "cached_mcp_change":
                await notify(_meta={"claudeCode": {"mcpServer": {"name": "other"}}})
                call["_meta"] = {"claudeCode": {"mcpServer": {"name": "other"}, "toolName": "inspect"}}
                session.extensions["mcp_servers"] = [{"name": "other", "enabled_tools": ["inspect"]}]
        if provider == "codex":
            preview = [{"type": "diff", "path": "notes", "newText": "shown"}]
            call.update(kind="edit")
            await notify(sessionUpdate="tool_call", kind="edit", title="Inspect", content=preview)
        if case in {"cached_mcp_codex", "cached_mcp_codex_reset"}:
            await notify(_meta={"is_mcp_tool_call": True})
            if case == "cached_mcp_codex_reset":
                await notify(_meta={"is_mcp_tool_call": False})
        task = asyncio.create_task(session.handle_request("session/request_permission", request))
        if case == "pending_dialog":
            await asyncio.wait_for(asked.wait(), 2)
            await notify(content=[])
        reply = await asyncio.wait_for(task, 2)
        if case.startswith("cached_mcp") or case == "pending_dialog":
            assert reply["outcome"]["outcome"] == "cancelled"
            if case.startswith("cached_mcp"):
                session.ask.assert_not_awaited()
            return
        assert reply["outcome"]["outcome"] == "selected"
        if case == "restored_preview":
            await notify(content=[])
            await notify(content=preview)
            assert not reply.still_allowed()
        if case == "late_mcp":
            await notify(_meta={"is_mcp_tool_call": True})
            assert not reply.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("where", ["params", "request", "update"])
@pytest.mark.parametrize("value", ["true", 1, None])
def test_invalid_mcp_flags_cannot_authorize_native_attachment(tmp_path, where, value):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {})
        session.id = "s"
        session.emit = AsyncMock()
        session.work = tmp_path
        attachment = tmp_path / "notes"
        attachment.write_text("fixture")
        session.attachment_paths = {attachment}
        call = {"toolCallId": "t", "kind": "read", "rawInput": {"path": "notes"}}
        params = {"toolCall": call, "sessionId": "s", "options": [{"kind": "allow_once", "optionId": "ok"}]}
        if where == "params":
            params["_meta"] = {"is_mcp_tool_approval": value}
        elif where == "request":
            call["_meta"] = {"is_mcp_tool_call": value}
        else:
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "t", "_meta": {"is_mcp_tool_call": value},
            }})
        reply = await session.handle_request("session/request_permission", params)
        assert reply["outcome"]["outcome"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize("tail", ["status", "another_request", "changed"])
def test_unlocked_permission_writer_checks_a_batch_before_replying(tail):
    from chaathans.acp_transport import PermissionGrant

    async def run():
        stream = asyncio.StreamReader()
        replies = []
        sent = asyncio.Event()
        valid = True

        async def handle(method, params):
            return PermissionGrant("once", lambda: valid)

        async def notify(method, params):
            nonlocal valid
            if "rawInput" in params["update"]:
                valid = False

        def write(data):
            replies.append(json.loads(data))
            if len(replies) == (2 if tail == "another_request" else 1):
                sent.set()

        stdin = SimpleNamespace(write=write, drain=AsyncMock())
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), notify, handle)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        request = {"jsonrpc": "2.0", "id": 1, "method": "session/request_permission",
                   "params": {"toolCall": {"toolCallId": "t"}}}
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress"}
        if tail == "changed":
            update["rawInput"] = {"path": "other"}
        following = {"jsonrpc": "2.0", "method": "session/update", "params": {"update": update}}
        if tail == "another_request":
            following = {**request, "id": 2, "params": {"toolCall": {"toolCallId": "u"}}}
        stream.feed_data(b"".join(json.dumps(frame).encode() + b"\n" for frame in (request, following)))
        await asyncio.wait_for(sent.wait(), 2)
        stream.feed_eof()
        await conn.reader
        assert {r["id"]: r["result"]["outcome"]["outcome"] for r in replies} == (
            {1: "cancelled"} if tail == "changed" else {1: "selected", 2: "selected"}
            if tail == "another_request" else {1: "selected"}
        )

    asyncio.run(run())


def test_positional_notification_does_not_disconnect_pending_request():
    async def run():
        stream = asyncio.StreamReader()
        sent = asyncio.Event()
        stdin = SimpleNamespace(write=lambda data: sent.set(), drain=AsyncMock())
        notify = AsyncMock()
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), notify, None)
        response = asyncio.create_task(conn.request("initialize", {}, timeout=2))
        await asyncio.wait_for(sent.wait(), 2)
        stream.feed_data(b'{"jsonrpc":"2.0","method":"extension/notice","params":[1]}\n'
                         b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n')
        try:
            assert await response == {"ok": True}
            notify.assert_awaited_once_with("extension/notice", [1])
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("marker", [False, True, None])
def test_unattended_codex_remote_permission_rejects_native_identity(tmp_path, marker):
    async def run():
        session = Session("codex", tmp_path, tmp_path, True, False, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        if marker is not None:
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "_meta": {"is_mcp_tool_call": marker},
            }})
        reply = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": {"toolCallId": "t", "title": "mcp.fixture.read"},
            "_meta": {"is_mcp_tool_approval": True}, "options": [{"kind": "allow_once", "optionId": "ok"}],
        })
        assert reply["outcome"]["outcome"] == ("cancelled" if marker is False else "selected")

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("review", [False, True])
def test_unattended_mcp_requires_a_trackable_call_id(tmp_path, provider, review):
    async def run():
        session = Session(provider, tmp_path, tmp_path, not review, review, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        for identifier in (None, "", "  ", 7, "call"):
            call = {"title": "mcp.fixture.read"}
            params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
            if identifier is not None:
                call["toolCallId"] = identifier
            if provider == "claude":
                call["_meta"] = {"claudeCode": {"toolName": "read", "mcpServer": {"name": "fixture"}}}
            else:
                params["_meta"] = {"is_mcp_tool_approval": True}
            reply = await session.handle_request("session/request_permission", params)
            assert reply["outcome"]["outcome"] == ("selected" if identifier == "call" else "cancelled")

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["claude", "codex", "registry-example"])
@pytest.mark.parametrize("identity", [
    {}, {"toolCallId": None}, {"toolCallId": ""}, {"toolCallId": "  "}, {"toolCallId": 7}, {"toolCallId": []},
])
def test_foreground_edit_requires_a_trackable_call_id(tmp_path, provider, identity):
    async def run():
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"kind": "edit", "title": "Edit notes", "rawInput": {"file_path": "notes"},
                "content": [{"type": "diff", "path": "notes", "newText": "shown"}], **identity}
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        reply = await session.handle("session/request_permission", params)
        assert reply["outcome"]["outcome"] == "cancelled"
        session.ask.assert_not_awaited()
        assert not session.permission_evidence
        retry = await session.handle("session/request_permission", {
            **params, "toolCall": {**call, "toolCallId": "edit-1"},
        })
        assert retry["outcome"]["outcome"] == "selected"
        session.ask.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("call", [None, [], {"toolCallId": []}])
def test_malformed_background_permission_is_denied_with_safe_evidence(tmp_path, call):
    session = Session("claude", tmp_path, tmp_path, True, False, {})
    session.id = "s"
    session.emit = AsyncMock()
    reply = asyncio.run(session.handle("session/request_permission", {
        "sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}],
    }))
    assert reply["outcome"]["outcome"] == "cancelled"
    assert session.emit.await_args.args[0]["title"] == "Tool request"


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("change", ["request", "update", "restored", "matching", "late", "repeat"])
def test_codex_mcp_title_is_bound_to_the_call(tmp_path, background, change):
    async def run():
        session = Session("codex", tmp_path, tmp_path, background, False, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})

        async def notify(title, event="tool_call_update"):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", "title": title,
                "rawInput": {"path": "notes"}, "_meta": {"is_mcp_tool_call": True},
            }})

        read, write = "mcp.fixture.read", "mcp.fixture.write"
        params = {"sessionId": "s", "toolCall": {"toolCallId": "t", "title": read},
                  "_meta": {"is_mcp_tool_approval": True}, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        if change == "repeat":
            params["toolCall"]["rawInput"] = {"path": "notes"}
            first = {**params, "toolCall": {**params["toolCall"], "title": write}}
            earlier = await session.handle_request("session/request_permission", first)
            session.ask.reset_mock()
        else:
            await notify(write if change in {"request", "update"} else read, "tool_call")
            if change == "restored":
                await notify(write)
            if change in {"update", "restored"}:
                await notify(read)
        reply = await session.handle_request("session/request_permission", params)
        if change == "repeat" and not background:
            assert not earlier.still_allowed()
        if change in {"matching", "late"}:
            assert reply["outcome"]["outcome"] == "selected"
            await notify(write if change == "late" else read)
            assert reply.still_allowed() == (change == "matching")
        else:
            assert reply["outcome"]["outcome"] == "cancelled"
            session.ask.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("change", ["denied_first", "server", "tool", "native", "qualified"])
def test_claude_repeated_requests_preserve_mcp_identity(tmp_path, background, change):
    async def run():
        session = Session("claude", tmp_path, tmp_path, background, False, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})

        async def request(tool, server="fixture"):
            identity = {"toolName": tool}
            if server:
                identity["mcpServer"] = {"name": server}
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "options": [{"kind": "allow_once", "optionId": "ok"}],
                "toolCall": {"toolCallId": "t", "title": "Inspect", "rawInput": {"path": "notes"},
                             "_meta": {"claudeCode": identity}},
            })

        first = await request("write" if change == "denied_first" else "read")
        session.ask.reset_mock()
        tool = {"tool": "write", "qualified": "mcp__fixture__read"}.get(change, "read")
        second = await request(tool, {"server": "other", "native": None}.get(change, "fixture"))
        if change == "qualified":
            assert first.still_allowed() and second.still_allowed()
        else:
            assert second["outcome"]["outcome"] == "cancelled"
            session.ask.assert_not_awaited()
            if first["outcome"]["outcome"] == "selected":
                assert not first.still_allowed()

    asyncio.run(run())


def test_native_executable_named_mcp_is_not_a_qualified_mcp_title(tmp_path):
    session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
    session.work = tmp_path
    session.id = "s"
    session.emit = AsyncMock()
    session.ask = AsyncMock(return_value={"option": "ok"})
    reply = asyncio.run(session.handle_request("session/request_permission", {
        "sessionId": "s", "options": [{"kind": "allow_once", "optionId": "ok"}],
        "toolCall": {"toolCallId": "t", "title": "mcp.exe list", "kind": "execute",
                     "rawInput": {"command": "mcp.exe list"}},
    }))
    session.ask.assert_awaited_once()
    assert reply["outcome"]["outcome"] == "selected"


def test_queued_prompt_cannot_receive_an_old_approval():
    async def run():
        stream = asyncio.StreamReader()
        replies = []
        handle = AsyncMock(return_value={"outcome": {"outcome": "selected", "optionId": "ok"}})
        stdin = SimpleNamespace(write=lambda data: replies.append(json.loads(data)), drain=AsyncMock())
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), AsyncMock(), handle)
        async with conn.lock:
            prompt = asyncio.create_task(conn.request("session/prompt", {"sessionId": "s"}))
            await asyncio.sleep(0)
            stream.feed_data(b'{"jsonrpc":"2.0","method":"session/request_permission","id":42,"params":{}}\n')
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert conn.prompt_open
        stream.feed_data(json.dumps({"jsonrpc": "2.0", "id": conn.sequence, "result": {}}).encode() + b"\n")
        await asyncio.wait_for(prompt, 2)
        stream.feed_eof()
        await conn.reader
        handle.assert_not_called()
        assert next(r for r in replies if r["id"] == 42)["result"]["outcome"]["outcome"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize("change", ["rawInput", "locations", "content", "same", "meta", "marker", "options", "duplicate", "kind", "removed", "reorder", "completed", "failed",
                                    "completed_key", "completed_value", "failed_key", "failed_value"])
@pytest.mark.parametrize("pending", [False, True])
def test_second_permission_rechecks_the_pending_action(tmp_path, change, pending):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def ask(form):
            entered.set()
            await release.wait()
            return {"option": "ok"}

        session.ask = ask
        call = {"toolCallId": "t", "kind": "edit", "rawInput": {"path": "notes"},
                "locations": [{"path": "notes"}],
                "content": [{"type": "diff", "path": "notes", "newText": "first"}]}
        changed = {"rawInput": {"path": "next"}, "locations": [{"path": "next"}],
                   "content": [{"type": "diff", "path": "notes", "newText": "second"}]}

        choices = [{"kind": "allow_once", "optionId": "ok"}, {"kind": "reject_once", "optionId": "deny"}]

        async def request(tool, **fields):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": tool, "options": choices, **fields,
            })

        if not pending:
            release.set()
        first = asyncio.create_task(request(call))
        await asyncio.wait_for(entered.wait(), 2)
        malformed = {"meta": {"_meta": []}, "marker": {"_meta": {"is_mcp_tool_approval": 1}},
                     "options": {"options": [None]}, "duplicate": {"options": [{"optionId": "x"}] * 2}}
        replacement = {**call, change: changed[change]} if change in changed else call
        menus = {"kind": [{**choices[0], "kind": "allow_always"}, choices[1]],
                 "removed": choices[:1], "reorder": choices[::-1]}
        status, _, collision = change.partition("_")
        if status in {"completed", "failed"}:
            params = {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "status": status,
            }}
            if collision:
                params = redact_payload({"method": "session/update", "params": params},
                                        "params", None, "status" if collision == "key" else status)
            await session.notify("session/update", params)
        fields = {"options": menus[change]} if change in menus else malformed.get(change, {})
        second = asyncio.create_task(request(replacement, **fields))
        await asyncio.sleep(0)
        release.set()
        old, new = await asyncio.wait_for(asyncio.gather(first, second), 2)
        if status in {"completed", "failed"} or change in {"locations", "kind"} or change in malformed:
            # This edit cannot accept a persistent grant or an invalid preview.
            assert new["outcome"]["outcome"] == "cancelled"
        else:
            assert new.still_allowed()
        if pending and change not in {"same", "reorder"}:
            assert old["outcome"]["outcome"] == "cancelled"
        else:
            assert old.still_allowed() == (change in {"same", "reorder"})

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["codex", "claude", "registry-example"])
@pytest.mark.parametrize("stage", ["pending", "queued", "retry"])
def test_repeated_tool_call_withdraws_approval_for_that_id(tmp_path, provider, stage):
    async def run():
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        entered, release = asyncio.Event(), asyncio.Event()

        async def approve(form):
            entered.set()
            await release.wait()
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        call = {"toolCallId": "t", "kind": "execute", "title": "Inspect", "name": "Bash",
                "rawInput": {"command": "echo shown"}}

        async def notify(event, **fields):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", **fields,
            }})

        async def request(tool):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": tool, "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        await notify("tool_call", **call)
        if stage != "retry":
            first = asyncio.create_task(request({"toolCallId": "t"}))
            await asyncio.wait_for(entered.wait(), 2)
            await notify("tool_call_update", status="in_progress")
            if stage == "queued":
                release.set()
                grant = await first
                assert grant.still_allowed()
        await notify("tool_call", title="Inspect")
        release.set()
        if stage == "pending":
            assert (await first)["outcome"]["outcome"] == "cancelled"
        elif stage == "queued":
            assert not grant.still_allowed()
        await notify("tool_call_update", **call)
        assert (await request(call))["outcome"]["outcome"] == "cancelled"
        assert session.ask.await_count == (0 if stage == "retry" else 1)
        assert (await request({**call, "toolCallId": "new"})).still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("frame", ["update", "request"])
def test_scrubbed_id_cannot_withdraw_a_different_calls_grant(tmp_path, frame):
    async def run():
        session = Session("claude", tmp_path, tmp_path, True, False, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        stream = asyncio.StreamReader()
        stdin = SimpleNamespace(write=lambda data: None, drain=AsyncMock())
        conn = Connection(SimpleNamespace(stdout=stream, stdin=stdin), session.notify, session.handle,
                          credential="synthetic")
        conn._prompt_response = asyncio.get_running_loop().create_future()
        call = {"toolCallId": "[redacted]-one", "_meta": {"claudeCode": {
            "toolName": "read", "mcpServer": {"name": "fixture"}}}}
        params = {"sessionId": "s", "options": [{"kind": "allow_once", "optionId": "ok"}], "toolCall": call}
        grant = await session.handle_request("session/request_permission", params)
        assert grant.still_allowed()
        if frame == "update":
            message = {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "synthetic-one", "status": "completed",
            }}}
        else:
            message = {"method": "session/request_permission", "id": 20, "params": {
                **params, "toolCall": {**call, "toolCallId": "synthetic-one"}}}
        stream.feed_data(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        stream.feed_eof()
        await conn.reader
        assert grant.still_allowed()
        assert "synthetic-one" not in str(session.emit.await_args_list)

    asyncio.run(run())


def test_claude_missing_name_revokes_the_existing_grant(tmp_path):
    async def run():
        session = Session("claude", tmp_path, tmp_path, True, False, {
            "mcp_servers": [{"name": "fixture", "enabled_tools": ["read"]}],
        })
        session.id = "s"
        session.emit = AsyncMock()
        identity = {"toolName": "read", "mcpServer": {"name": "fixture"}}
        call = {"toolCallId": "t", "_meta": {"claudeCode": identity}}
        await session.notify("session/update", {"sessionId": "s", "update": {
            **call, "sessionUpdate": "tool_call", "kind": "other", "title": "Inspect",
        }})
        params = {"sessionId": "s", "options": [{"kind": "allow_once", "optionId": "ok"}], "toolCall": call}
        grant = await session.handle_request("session/request_permission", params)
        assert grant.still_allowed()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "t", "name": None, "_meta": None,
        }})
        assert grant.still_allowed()
        identity.pop("toolName")
        denied = await session.handle_request("session/request_permission", params)
        assert denied["outcome"]["outcome"] == "cancelled"
        assert not grant.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("split", [False, True])
def test_delayed_reader_cannot_attach_buffered_approval_to_next_prompt(split):
    async def run():
        stream = asyncio.StreamReader()
        paused, resume, replied = asyncio.Event(), asyncio.Event(), asyncio.Event()
        messages = []

        received = []

        async def notify(method, params):
            received.append(params["update"]["sessionUpdate"])
            paused.set()
            await resume.wait()

        async def handle(*_):
            return {"outcome": {"outcome": "selected", "optionId": "ok"}}

        def write(data):
            message = json.loads(data)
            messages.append(message)
            if message.get("id") == 43:
                replied.set()

        conn = Connection(SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock())),
                          notify, handle)
        stream.feed_data(b'{"jsonrpc":"2.0","method":"session/update","params":{"update":{"sessionUpdate":"plan"}}}\n')
        await asyncio.wait_for(paused.wait(), 2)
        permission = b'{"jsonrpc":"2.0","method":"session/request_permission","id":42,"params":{}}\n'
        for kind in ("tool_call", "tool_call_update", "current_mode_update"):
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": "s", "update": {"sessionUpdate": kind, "toolCallId": "edit",
                    "content": [{"type": "diff", "path": "notes", "newText": "old"}]},
            }}).encode() + b"\n")
        stream.feed_data(permission[:20] if split else permission)
        prompt = asyncio.create_task(conn.request("session/prompt", {"sessionId": "s"}))
        await asyncio.sleep(0)
        assert conn.prompt_open
        if split:
            stream.feed_data(permission[20:])
        stream.feed_data(permission.replace(b"42", b"43"))
        resume.set()
        await asyncio.wait_for(replied.wait(), 2)
        stream.feed_data(json.dumps({"jsonrpc":"2.0","id":conn.sequence,"result":{}}).encode() + b"\n")
        await asyncio.wait_for(prompt, 2)
        stream.feed_eof()
        await conn.reader
        outcomes = {m["id"]: m["result"]["outcome"]["outcome"] for m in messages if "result" in m}
        assert outcomes == {42: "cancelled", 43: "selected"}
        assert received == ["plan", "current_mode_update"]

    asyncio.run(run())


@pytest.mark.parametrize("request_fields", [{}, {"locations": None}], ids=["omitted", "null"])
def test_private_codex_patch_can_reuse_its_own_locations(tmp_path, request_fields):
    async def run():
        session = Session("codex", tmp_path / "project", tmp_path, True, False, {"maintainer_experiment": True})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        locations = [{"path": "one.py"}, {"path": "two.py"}]
        patch = [{**loc, "type": "diff", "newText": "new"} for loc in locations]

        async def notify(event="tool_call_update", **fields):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "edit", **fields,
            }})

        async def request(**fields):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {"toolCallId": "edit", **request_fields, **fields},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        await notify("tool_call", kind="edit", content=patch, locations=locations)
        await notify(status="in_progress", content=None, locations=None)
        grant = await request()
        assert grant["outcome"]["outcome"] == "selected" and grant.still_allowed()
        await notify(locations=locations[:1])
        assert not grant.still_allowed()
        assert (await request())["outcome"]["outcome"] == "cancelled"
        await notify(content=patch, locations=locations)
        refreshed = await request()
        assert refreshed.still_allowed() and not grant.still_allowed()
        changed = [{**patch[0], "newText": "changed"}, patch[1]]
        assert (await request(content=changed))["outcome"]["outcome"] == "cancelled"
        assert not refreshed.still_allowed()
        assert (await request())["outcome"]["outcome"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize("change", [
    "duplicate_diff", "duplicate_location", "reused_id", "other_patch", "empty_locations",
    "malformed_locations", "withdrawn", "outside_workspace", "different_kind", "hidden_input",
])
def test_private_codex_patch_rejects_ambiguous_cached_locations(tmp_path, change):
    async def run():
        session = Session("codex", tmp_path / "project", tmp_path, True, False, {"maintainer_experiment": True})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        path = "../outside" if change == "outside_workspace" else "notes"
        patch = [{"type": "diff", "path": path, "newText": "new"}]
        locations = [{"path": path}]
        if change == "duplicate_diff":
            patch.append({**patch[0], "path": "./notes"})
        if change == "duplicate_location":
            locations.append({"path": "./notes"})
        update = {"sessionUpdate": "tool_call", "toolCallId": "edit", "kind": "edit",
                  "content": patch, "locations": locations}
        if change == "different_kind":
            update["kind"] = "execute"
        if change == "hidden_input":
            update["rawInput"] = {"command": "echo test"}
        await session.notify("session/update", {"sessionId": "s", "update": update})
        if change == "reused_id":
            await session.notify("session/update", {"sessionId": "s", "update": update})
        if change in ("other_patch", "withdrawn"):
            content = [] if change == "withdrawn" else [{**patch[0], "newText": "changed"}]
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "edit", "content": content,
            }})
        call = {"toolCallId": "edit", "kind": "edit", "rawInput": None}
        if change in ("empty_locations", "malformed_locations"):
            call["locations"] = [] if change == "empty_locations" else [{}]
        reply = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}],
        })
        assert reply["outcome"]["outcome"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize("replacement", [[], None, [{"type": "text", "text": "pending"}]])
def test_private_patch_replacement_revokes_queued_grant(tmp_path, replacement):
    async def run():
        project = tmp_path / "project"
        project.mkdir()
        session = Session("codex", project, tmp_path, True, False, {"maintainer_experiment": True})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        patch = [{"type": "diff", "path": "notes", "newText": "test"}]
        call = {"toolCallId": "edit", "kind": "edit", "locations": [{"path": "notes"}]}
        await session.notify("session/update", {"sessionId": "s", "update": {
            **call, "sessionUpdate": "tool_call", "content": patch,
        }})
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        grant = await session.handle_request("session/request_permission", params)
        assert grant.still_allowed()
        other = await session.handle_request("session/request_permission", {
            **params, "toolCall": {**call, "content": replacement},
        })
        assert other["outcome"]["outcome"] == "cancelled"
        assert not grant.still_allowed()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "edit", "content": None,
        }})
        retry = await session.handle_request("session/request_permission", params)
        assert retry["outcome"]["outcome"] == "cancelled"
        await session.notify("session/update", {"sessionId": "s", "update": {
            **call, "sessionUpdate": "tool_call_update", "content": patch,
        }})
        fresh = await session.handle_request("session/request_permission", params)
        assert fresh.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["claude", "copilot"])
@pytest.mark.parametrize("replacement", [[], [{"type": "diff", "path": "notes", "newText": "other"}]])
def test_non_codex_patch_can_be_revoked_but_not_reused(tmp_path, provider, replacement):
    async def run():
        project = tmp_path / "project"
        project.mkdir()
        session = Session(provider, project, tmp_path, True, False, {"maintainer_experiment": True})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        patch = [{"type": "diff", "path": "notes", "newText": "test"}]
        call = {"toolCallId": "edit", "kind": "edit", "locations": [{"path": "notes"}]}
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}

        async def request(content):
            return await session.handle_request("session/request_permission", {
                **params, "toolCall": {**call, "content": content},
            })

        await session.notify("session/update", {"sessionId": "s", "update": {
            **call, "sessionUpdate": "tool_call", "content": [],
        }})
        grant = await request(patch)
        assert grant.still_allowed()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "edit", "content": None,
        }})
        assert grant.still_allowed()
        for content in (patch, replacement):
            await session.notify("session/update", {"sessionId": "s", "update": {
                **call, "sessionUpdate": "tool_call_update", "content": content,
            }})
            assert grant.still_allowed() == (content == patch)
        retry = await session.handle_request("session/request_permission", params)
        assert retry["outcome"]["outcome"] == "cancelled"
        assert (await request(patch))["outcome"]["outcome"] == "cancelled"
        latest = replacement or [{**patch[0], "newText": "fresh"}]
        if not replacement:
            await session.notify("session/update", {"sessionId": "s", "update": {
                **call, "sessionUpdate": "tool_call_update", "content": latest,
            }})
        assert (await request(latest)).still_allowed()
        assert not grant.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["ask", "auto", "codex_open", "background", "review"])
@pytest.mark.parametrize("change", ["mode", "config", "extra_fields", "unrelated", "same", "before"])
def test_prompt_observes_mode_changes_in_the_confirmation_batch(tmp_path, monkeypatch, stage, change):
    from chaathans import acp_codex, agent_runtime
    from chaathans.acp_transport import AgentError

    async def run():
        claude = stage in {"ask", "auto"}
        owner = stage not in {"background", "review"}
        session = Session("claude" if claude else "codex", tmp_path, tmp_path, stage == "background", stage == "review",
                          {"native_owner_tools": owner, "permission_mode": "ask" if stage == "ask" else "auto"})
        stream = asyncio.StreamReader()
        sent = []
        initial = "default" if claude else acp_codex.MODE
        confirmed = "auto" if stage == "auto" else initial
        wider = "bypassPermissions" if claude else acp_codex.FULL_MODE
        mode = confirmed if change == "same" else wider
        update = {"sessionUpdate": "current_mode_update", "currentModeId": mode}
        if change in {"config", "extra_fields"}:
            update = {"sessionUpdate": "config_option_update", "configOptions": [{"id": "mode", "currentValue": mode}]}
        if change == "extra_fields":
            update["currentModeId"] = confirmed
        blocked = change in {"mode", "config", "extra_fields"}
        notification = {"method": "session/update", "params": {
            "sessionId": "[redacted]-one" if change == "unrelated" else "fixture-one", "update": update,
        }}

        def write(data):
            message = json.loads(data)
            method = message["method"]
            sent.append(method)
            if method == "initialize":
                result = {"protocolVersion": 1}
            elif method == "session/new":
                result = {"sessionId": "fixture-one", "modes": {"currentModeId": initial}}
            elif method == "session/set_config_option":
                result = {"configOptions": [{"id": "mode", "currentValue": message["params"]["value"],
                                             "options": [{"value": "auto"}, {"value": "default"}]}]}
            else:
                assert method == "session/prompt"
                result = {"stopReason": "end_turn"}
            frames = [{"id": message["id"], "result": result}]
            if (method == "session/new" and (stage == "codex_open" or not owner and change == "before")
                    or method == "session/set_config_option" and message["params"]["value"] == confirmed):
                frames.insert(0 if change == "before" else 1, notification)
            stream.feed_data(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
        monkeypatch.setattr(agent_runtime, "provider_status", lambda _: {"available": True})
        monkeypatch.setattr(agent_runtime, "executable", lambda _: "fixture")
        monkeypatch.setattr(agent_runtime, "entry", lambda _: "fixture")
        monkeypatch.setattr(agent_runtime, "node", lambda: "fixture")
        setup = {"cwd": str(tmp_path), "_meta": {"claudeCode": {"options": {"permissionMode": initial}}}}
        env = {} if change == "extra_fields" else {"CHAATHANS_MCP_CRED_1": "fixture"}
        monkeypatch.setattr(agent_runtime, "prepare", lambda *args: (env, setup))
        emit = AsyncMock()

        async def prompt():
            await session.open(None, emit)
            if stage == "auto":
                await session.apply_claude_auto(emit)
            if not owner:
                assert not session.public_permission()
                session.emit = emit
                session.extensions["mcp_servers"] = [{"name": "local", "enabled_tools": ["read"]}]
                if change != "before":
                    stream.feed_data(json.dumps({"jsonrpc": "2.0", **notification}).encode() + b"\n")
                    await asyncio.sleep(0)
                reply = await session.handle_request("session/request_permission", {
                    "sessionId": session.id, "toolCall": {"toolCallId": "read", "title": "mcp.local.read"},
                    "_meta": {"is_mcp_tool_approval": True}, "options": [{"kind": "allow_once", "optionId": "ok"}],
                })
                assert reply["outcome"]["outcome"] == ("cancelled" if blocked else "selected")
            await session.request_prompt([])

        try:
            if blocked:
                with pytest.raises(AgentError, match="permission"):
                    await asyncio.wait_for(prompt(), 2)
                assert "session/prompt" not in sent
            else:
                await asyncio.wait_for(prompt(), 2)
                assert sent[-1] == "session/prompt"
        finally:
            stream.feed_eof()
            await session.conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("change", ["changed", "removed", "choice_removed", "duplicate", "same", "before", "other"])
def test_registry_prompt_checks_the_selected_control_after_confirmation(tmp_path, monkeypatch, change):
    from chaathans.acp_transport import AgentError

    async def run():
        selection = {"config_id": "opaque/id", "value": "manual"}
        session = Session("registry-example", tmp_path, tmp_path, False, False, {"registry_mode": selection})
        stream = asyncio.StreamReader()
        sent = []
        control = {"id": "opaque/id", "type": "select", "category": "permissions", "currentValue": "manual",
                   "options": [{"value": "manual"}, {"value": "auto"}]}
        previous = {**control, "currentValue": "auto"}
        other = {**control, "id": "other"}

        def write(data):
            message = json.loads(data)
            method = message["method"]
            sent.append(method)
            if method == "initialize":
                result = {"protocolVersion": 1}
            elif method == "session/new":
                result = {"sessionId": "s", "configOptions": [previous, other]}
            elif method == "session/set_config_option":
                assert message["params"]["configId"] == selection["config_id"]
                result = {"configOptions": [control, other]}
            else:
                assert method == "session/prompt"
                result = {"stopReason": "end_turn"}
            frames = [{"id": message["id"], "result": result}]
            if method == "session/set_config_option":
                latest = {"removed": [other], "choice_removed": [{**control, "options": [{"value": "auto"}]}],
                          "duplicate": [control, previous], "same": [control, other],
                          "other": [control, {**other, "currentValue": "auto"}]}.get(change, [previous, other])
                frames.insert(0 if change == "before" else 1, {"method": "session/update", "params": {
                    "sessionId": "s", "update": {"sessionUpdate": "config_option_update", "configOptions": latest},
                }})
            stream.feed_data(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
        await session.open(None, AsyncMock(), custom_launch=(["fixture"], {}, {"cwd": str(tmp_path)}, tmp_path))

        async def prompt():
            await session.apply_registry_mode(selection)
            await session.request_prompt([])

        try:
            if change in {"same", "before", "other"}:
                await asyncio.wait_for(prompt(), 2)
                assert sent[-1] == "session/prompt"
            else:
                with pytest.raises(AgentError, match="permission|mode"):
                    await asyncio.wait_for(prompt(), 2)
                assert "session/prompt" not in sent
        finally:
            stream.feed_eof()
            await session.conn.reader

    asyncio.run(run())


def test_mode_widened_while_prompt_waits_for_write_lock(tmp_path):
    from chaathans.acp_transport import AgentError

    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        session.id = "s"
        session.expected_permission = session.reported_permission = "default"
        stream = asyncio.StreamReader()
        sent = []

        def write(data):
            sent.append(json.loads(data))
            stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{"stopReason":"end_turn"}}\n')

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle,
                                         check_prompt=session.check_prompt_permissions)
        try:
            async with conn.lock:
                prompt = asyncio.create_task(session.request_prompt([]))
                await asyncio.sleep(0)
                assert conn.pending and not conn.prompt_open
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "current_mode_update", "currentModeId": "bypassPermissions",
                }})
            with pytest.raises(AgentError, match="widened"):
                await asyncio.wait_for(prompt, timeout=2)
            assert not sent and not conn.pending and not conn.prompt_open
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("review", [False, True], ids=["scheduled_report", "review_format"])
def test_followup_prompt_requires_fresh_permission_evidence(tmp_path, review):
    async def run():
        session = Session("copilot", tmp_path / "project", tmp_path, not review, review, {})
        session.work = tmp_path / "workspace"
        session.work.mkdir()
        session.id = "s"
        session.hello = {}
        session.steering = False
        replies = []

        async def read(tool_id, **fields):
            reply = await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {"toolCallId": tool_id, "kind": "read", **fields},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })
            return reply["outcome"]["outcome"]

        async def request(method, params, *, timeout):
            assert method == "session/prompt"
            if not replies:
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call", "toolCallId": "cached", "kind": "read", "rawInput": {"path": "."},
                }})
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call_update", "toolCallId": "finished", "status": "completed",
                }})
                for _ in range(2):
                    await session.notify("session/update", {"sessionId": "s", "update": {
                        "sessionUpdate": "tool_call", "toolCallId": "reused", "kind": "read",
                    }})
            else:
                # The retry is already open when a progress update from the
                # previous prompt arrives. It must not restore cached inputs.
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call_update", "toolCallId": "cached", "kind": "read",
                    "rawInput": {"path": "."}, "status": "in_progress",
                }})
            replies.append((await read("cached"), await read("finished", rawInput={"path": "."}),
                            await read("reused", rawInput={"path": "."})))
            return {"stopReason": "end_turn"}

        session.conn = SimpleNamespace(request=request, prompt_open=True)
        await session.turn("Report", None, None, AsyncMock(), None, None, False, scheduled_report=not review)
        assert replies == [("selected", "cancelled", "cancelled"), ("cancelled", "selected", "selected")]

    asyncio.run(run())


@pytest.mark.parametrize("case", ["inline", "later_call", "omitted", "repeated"])
@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_unmatched_tool_update_can_withdraw_but_not_supply_an_approval(tmp_path, provider, case):
    async def run():
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "title": "Write file", "kind": "edit"}

        def evidence(text):
            if provider == "claude":
                return {"rawInput": {"file_path": "notes", "content": text}}
            return {"content": [{"type": "diff", "path": "notes", "newText": text}]}

        async def notify(event="tool_call_update", **fields):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", **fields,
            }})

        async def request(**fields):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {**call, **fields},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        await notify(**evidence("stale"))
        assert (await request())["outcome"]["outcome"] == "cancelled"
        session.ask.assert_not_awaited()
        if case == "later_call":
            await notify("tool_call", **call)
            assert (await request())["outcome"]["outcome"] == "cancelled"
            await notify(**evidence("current"))
            grant = await request()
        else:
            grant = await request(**evidence("current"))
        assert grant.still_allowed()
        shown = session.ask.await_args.args[0]["tool"]["input"]
        assert "current" in shown and "stale" not in shown
        if case in {"omitted", "repeated"}:
            # Confirmation in a progress update cannot make standalone
            # inputs reusable or hide their omission in a later request.
            await notify(**evidence("current"))
            assert grant.still_allowed()
            if case == "omitted":
                assert (await request())["outcome"]["outcome"] == "cancelled"
                assert not grant.still_allowed()
                return
            repeated = await request(**evidence("current"))
            assert repeated.still_allowed() and grant.still_allowed()
        await notify(**evidence("different"))
        assert not grant.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("field", ["title", "kind", "name", "content", "status", "locations", "_meta", "rawInput"])
def test_nullable_progress_preserves_an_open_edit_dialog_and_cached_patch(tmp_path, field):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.work = tmp_path
        session.emit = AsyncMock()
        patch = [{"type": "diff", "path": "notes", "newText": "shown"}]
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "edit", "name": "apply_patch",
            "title": "Edit notes", "status": "in_progress", "content": patch, "locations": [{"path": "notes"}],
            "rawInput": {"path": "notes"},
        }})

        async def approve(form):
            assert json.loads(form["tool"]["input"])["changes"] == patch
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress", field: None,
            }})
            return {"option": "ok"}

        session.ask = AsyncMock(side_effect=approve)
        params = {"sessionId": "s", "toolCall": {"toolCallId": "t"},
                  "options": [{"kind": "allow_once", "optionId": "ok"}]}
        grant = await session.handle_request("session/request_permission", params)
        session.ask.assert_awaited_once()
        if field == "rawInput":
            assert grant["outcome"]["outcome"] == "cancelled"
            return
        assert grant["outcome"]["outcome"] == "selected"
        assert session.tool_activity["t"]["outcome"] == "in_progress"
        assert (await session.handle_request("session/request_permission", params)).still_allowed()
        assert grant.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("source", ["request", "update"])
@pytest.mark.parametrize("cached", [False, True])
def test_nullable_locations_preserve_the_active_edit_preview(tmp_path, source, cached):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        locations = [{"path": "notes"}] if cached else []
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "edit",
            "content": [{"type": "diff", "path": "notes", "newText": "shown"}],
            **({"locations": locations} if cached else {}),
        }})
        call = {"toolCallId": "t"}
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        initial = await session.handle_request("session/request_permission", params)
        assert initial.still_allowed()
        if source == "request":
            params = {**params, "toolCall": {**call, "locations": None}}
        else:
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "t", "locations": None,
            }})
        retry = await session.handle_request("session/request_permission", params)
        assert retry["outcome"]["outcome"] == "selected"
        assert initial.still_allowed() and retry.still_allowed()
        assert json.loads(session.ask.await_args.args[0]["tool"]["input"])["locations"] == locations

    asyncio.run(run())


@pytest.mark.parametrize("provider, background", [("codex", False), ("claude", True), ("codex", True)])
@pytest.mark.parametrize("source", ["notification", "request", "conflict", "changed_kind", "malformed", "invalid_initial"])
def test_omitted_locations_cannot_hide_an_incomplete_edit(tmp_path, provider, background, source):
    async def run():
        session = Session(provider, tmp_path / "project", tmp_path, background, False,
                          {"maintainer_experiment": True} if background else {"native_owner_tools": True})
        session.work = tmp_path / "workspace" if background else session.project
        session.work.mkdir()
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        locations = [{"path": "one.py"}, {"path": "missing.py"}]
        update = {"sessionUpdate": "tool_call", "toolCallId": "edit", "kind": "edit"}
        if provider == "claude":
            update.update(name="Write", rawInput={"file_path": "one.py", "content": "new"})
        else:
            update["content"] = [{"type": "diff", "path": "one.py", "newText": "new"}]
        if source == "notification":
            update["locations"] = locations
        elif source == "invalid_initial":
            update["locations"] = None
        elif source in {"conflict", "changed_kind"}:
            update["locations"] = locations[:1]
        await session.notify("session/update", {"sessionId": "s", "update": update})

        async def request(**fields):
            reply = await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {"toolCallId": "edit", **fields},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })
            return reply["outcome"]["outcome"]

        if source == "request":
            assert await request(locations=locations) == "cancelled"
        if source == "malformed":
            assert await request(locations=[{}]) == "cancelled"
        if source in {"conflict", "changed_kind"}:
            kind = "read" if source == "changed_kind" else "edit"
            assert await request(kind=kind, locations=locations[1:]) == "cancelled"
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": "tool_call_update", "toolCallId": "edit", "status": "in_progress",
            }})
            assert await request(kind="edit", locations=locations[:1]) == "cancelled"
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "edit", "locations": None,
        }})
        assert await request() == "cancelled"
        assert await request(locations=None) == "cancelled"
        assert await request(locations=[]) == "cancelled"
        assert await request(locations=locations[:1]) == "cancelled"
        session.ask.assert_not_awaited()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "edit", "kind": "edit", "locations": locations[:1],
        }})
        # A location-only update cannot supply the missing paths for an
        # older automatic patch. Other edits can use the cached paths.
        expected = "cancelled" if background and provider == "codex" else "selected"
        assert await request() == expected
        assert await request(locations=None) == expected
        assert await request(locations=locations[:1]) == "selected"

    asyncio.run(run())


@pytest.mark.parametrize("provider, cached, inline", [
    ("claude", {"rawInput": {"file_path": "notes", "content": "old"}},
     {"rawInput": {"file_path": "other", "content": "new"}}),
    ("codex", {"content": [{"type": "diff", "path": "notes", "newText": "old"}]},
     {"content": [{"type": "diff", "path": "notes", "newText": "new"}]}),
])
def test_permission_replacement_withdraws_cached_inputs_until_refreshed(tmp_path, provider, cached, inline):
    async def run():
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "kind": "edit", "title": "Write File"}
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        update = {**call, "sessionUpdate": "tool_call", **cached}
        await session.notify("session/update", {"sessionId": "s", "update": update})
        initial = await session.handle_request("session/request_permission", params)
        assert initial.still_allowed()
        replacement = {**call, **inline}
        fresh = await session.handle_request("session/request_permission", {**params, "toolCall": replacement})
        assert fresh.still_allowed() and not initial.still_allowed()
        preview = session.ask.await_args.args[0]["tool"]["input"]
        assert '"new"' in preview and '"old"' not in preview
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress", "content": None,
        }})
        assert fresh.still_allowed()
        omitted = await session.handle_request("session/request_permission", params)
        assert omitted["outcome"]["outcome"] == "cancelled"
        assert not fresh.still_allowed()
        assert session.ask.await_count == 2
        repeated = await session.handle_request("session/request_permission", {**params, "toolCall": replacement})
        assert repeated.still_allowed()
        await session.notify("session/update", {"sessionId": "s", "update": {
            **replacement, "sessionUpdate": "tool_call_update",
        }})
        assert (await session.handle_request("session/request_permission", params)).still_allowed()
        assert session.ask.await_args.args[0]["tool"]["input"] == preview

    asyncio.run(run())


@pytest.mark.parametrize("provider", ["claude", "copilot"])
def test_text_output_does_not_revoke_non_patch_permission(tmp_path, provider):
    async def run():
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.work = tmp_path
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "title": "Read file", "kind": "read", "rawInput": {"path": "notes"}}
        grant = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}],
        })
        assert grant.still_allowed()
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "in_progress",
            "content": [{"type": "content", "content": {"type": "text", "text": "Working"}}],
        }})
        assert grant.still_allowed()

    asyncio.run(run())


@pytest.mark.parametrize("status", ["completed", "failed"])
@pytest.mark.parametrize("output", ["rawOutput", "terminal_output", "terminal_output_delta", "split"])
def test_buffered_tool_completion_finishes_activity_without_seeding_the_retry(tmp_path, status, output):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        stream = asyncio.StreamReader()
        retry = asyncio.Event()
        events = []
        code = 0 if status == "completed" else 7
        text = "result fixture-private sk-proj-" + "x" * 24
        initial = {}
        if output == "split":
            initial = {"_meta": {"terminal_output_delta": {"terminal_id": "term", "data": "result fixture-"}}}
            text = text.removeprefix("result fixture-")
        if output == "rawOutput":
            result = {"rawOutput": {"stdout": text, "exitCode": code}}
        else:
            field = "terminal_output_delta" if output == "split" else output
            result = {"_meta": {"terminal_info": {"terminal_id": "term", "cwd": "/work"},
                                field: {"terminal_id": "term", "data": text},
                                "terminal_exit": {"terminal_id": "term", "exit_code": code}}}

        async def emit(event):
            if event["type"] == "plan":
                await retry.wait()
            events.append(event)

        def update(event_type, **fields):
            return {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": event_type, **fields,
            }}}

        def write(data):
            identifier = json.loads(data)["id"]
            reply = {"id": identifier, "result": {"stopReason": "end_turn"}}
            if identifier == 1:
                frames = [update("tool_call", toolCallId="t", kind="execute", status="in_progress", **initial),
                          reply, update("plan", entries=[]),
                          update("tool_call_update", toolCallId="t", status=status, rawInput={"command": "old"},
                                 content=[{"type": "diff", "path": "old", "newText": "old"}], **result),
                          update("tool_call_update", toolCallId="unseen", status=status)]
            else:
                retry.set()
                frames = [reply]
            stream.feed_data(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))

        session.emit = emit
        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle, credential="fixture-private")
        try:
            await asyncio.wait_for(session.request_prompt([]), 2)
            await asyncio.wait_for(session.request_prompt([]), 2)
            assert [(e["id"], e["status"]) for e in events if e["type"] == "tool"] == [
                ("t", "in_progress"), ("t", status),
            ]
            assert session.tool_activity["t"]["outcome"] == status
            final = [e for e in events if e["type"] == "tool"][-1]
            assert final["result"] == "result [redacted] [redacted]"
            assert final["terminal"]["exit_code"] == code
            if output == "split":
                assert "fixture-" not in str(events)
                assert final["terminal"]["output"] == final["result"]
                assert "output_delta" not in final["terminal"]
            if output != "rawOutput":
                assert final["terminal"]["exited"] and final["terminal"]["cwd"] == "/work"
            proof, = [e for e in events if e["type"] == "evidence"]
            assert proof["content"] == f"Exit code {code}.\nresult [redacted] [redacted]"
            assert not any(value in str(events) for value in ("old", "fixture-private", "sk-proj-"))
            assert not session.tool_calls and not session.permission_evidence
        finally:
            retry.set()
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("parts, expected", [
    (["first fix", "ture-pr", "ivate", "!"], ["first ", "first ", "first [redacted]", "first [redacted]!"]),
    (["marker opaque", "!", "!"], ["marker [redacted]", "marker [redacted]!", "marker [redacted]!!"]),
    (["ok fixture-", "private!", " tail"], ["ok ", "ok [redacted]!", "ok [redacted]! tail"]),
    (["ok fixture-", "plain"], ["ok ", "ok fixture-plain"]),
    (["ending fix"], ["ending "]),
    (["null fix"], ["null "]),
    (["data fix", "ture-private!"], ["[redacted] ", "[redacted] [redacted]!"]),
    (["a partial", "-key", "-and-more!"], ["a ", "a [redacted]", "a [redacted]!"]),
])
def test_terminal_events_never_publish_credential_prefixes(tmp_path, parts, expected):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        session.id = "s"
        session.emit = AsyncMock()
        stream = asyncio.StreamReader()
        secrets = ("fixture-private", "private", "opaque", "redacted", "partial-key", "partial-key-and-more")
        if parts[0] == "data fix":
            secrets += ("_meta", "data", "terminal_output")
        conn = session.conn = Connection(SimpleNamespace(stdout=stream), session.notify, None, credential=secrets)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        for i, part in enumerate([*parts, None]):
            update = {"sessionUpdate": "tool_call_update" if i else "tool_call",
                      "toolCallId": "t", "kind": "execute"}
            if part is not None:
                field = "terminal_output_delta" if i % 2 else "terminal_output"
                update["_meta"] = {field: {"terminal_id": "term", "data": part}}
            elif parts == ["null fix"]:
                update.update(status="failed", _meta=None, rawOutput=None)
            else:
                update.update(status="completed", _meta={"terminal_exit": {"exit_code": 0}})
            if i == 1:
                foreign = {"sessionUpdate": "tool_call_update", "toolCallId": "t",
                           "_meta": {"terminal_output_delta": {"terminal_id": "term", "data": "noise"}}}
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                             "params": {"sessionId": "other", "update": foreign}}).encode() + b"\n")
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                         "params": {"sessionId": "s", "update": update}}).encode() + b"\n")
        stream.feed_eof()
        await conn.reader
        events = [call.args[0] for call in session.emit.await_args_list]
        tools = [event for event in events if event["type"] == "tool"]
        assert len(tools) == len(parts) + 1
        final = expected[-1]
        shown = ""
        for event, visible in zip(tools, [*expected, final]):
            terminal = event["terminal"]
            shown = terminal.get("output", shown + terminal.get("output_delta", ""))
            assert shown == visible
            assert event.get("result", shown) == visible
        if parts[0] not in ("null fix", "data fix"):
            assert events[-1]["content"] == "Exit code 0.\n" + final

    asyncio.run(run())


@pytest.mark.parametrize("source, marker", [
    ("terminal_output", {"kind": "execute"}),
    ("terminal_output_delta", {"kind": "execute"}),
    ("rawOutput", {"kind": "execute"}),
    ("snapshot", {"kind": "execute"}),
    ("stdout", {"kind": "other", "content": [{"type": "terminal", "terminalId": "term"}]}),
    ("stdout", {"content": [None, {"type": "terminal"}, {"type": "terminal", "terminalId": "term"}]}),
    ("stdout", {"_meta": {"terminal_output": {"terminal_id": "term"}}}),
    ("stdout", {"_meta": {"terminal_output_delta": {"terminal_id": "term"}}}),
    ("stdout", {"_meta": {"terminal_info": "bad", "terminal_output_delta": [],
                          "terminal_output": {"terminal_id": "term", "data": None}}}),
])
@pytest.mark.parametrize("tail, expected", [("private!", "[redacted]!"), ("plain", "fixture-plain")])
def test_late_terminal_output_after_completion(tmp_path, source, marker, tail, expected):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        session.id = "s"
        session.emit = AsyncMock()
        stream = asyncio.StreamReader()
        conn = session.conn = Connection(SimpleNamespace(stdout=stream), session.notify, None,
                                          credential=("fixture-private", "redacted"))
        conn._prompt_response = asyncio.get_running_loop().create_future()

        def send(**fields):
            update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", **fields}
            stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                         "params": {"sessionId": "s", "update": update}}).encode() + b"\n")

        send(sessionUpdate="tool_call", **marker)
        if source in {"rawOutput", "snapshot", "stdout"}:
            if source == "stdout":
                send(rawOutput={"stdout": "sample fixture-"})
            else:
                send(rawOutput={"stdout": "sample fixture-", "exitCode": 0} if source == "rawOutput" else "sample fixture-")
            send(status="completed", _meta={"terminal_exit": {"terminal_id": "term", "exit_code": 0}})
        else:
            send(status="completed", _meta={source: {"terminal_id": "term", "data": "sample fixture-"},
                                              "terminal_exit": {"exit_code": 0}})
        send(_meta={"terminal_output_delta": {"terminal_id": "term", "data": tail}})
        stream.feed_eof()
        await conn.reader
        events = [call.args[0] for call in session.emit.await_args_list]
        tools = [event for event in events if event["type"] == "tool"]
        if source == "stdout":
            assert tools[0]["terminal"]["id"] == "term"
            assert tools[1]["terminal"]["output"] == "sample "
        assert "fixture-" not in str(tools[:-1])
        assert tools[-1]["result"] == "sample " + expected
        assert [event["content"] for event in events if event["type"] == "evidence"] == [
            "Exit code 0.\nsample ", "Exit code 0.\nsample " + expected,
        ]
        assert "fixture-private" not in str(events)

    asyncio.run(run())


@pytest.mark.parametrize("field", ["terminal_output", "terminal_output_delta"])
@pytest.mark.parametrize("identity", ["unchanged", "terminal_id", "metadata", "input"])
def test_redacting_terminal_text_preserves_only_unchanged_approvals(tmp_path, field, identity):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.emit = "s", tmp_path, AsyncMock()
        stream = asyncio.StreamReader()
        call = {"toolCallId": "t", "kind": "execute", "name": "Bash", "rawInput": {"command": "echo safe"}}
        params = {"sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}]}
        secret = "fixture-private"
        output = {"terminal_id": secret if identity == "terminal_id" else "term", "data": "result " + secret}
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "_meta": {field: output}}
        if identity == "metadata":
            update["_meta"]["claudeCode"] = {"toolName": secret}
        if identity == "input":
            update["rawInput"] = {"command": secret}
        seen = asyncio.Event()

        async def emit(event):
            assert secret not in str(event)
            if event.get("result") == "result [redacted]":
                seen.set()

        async def ask(form):
            if not seen.is_set():
                stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                             "params": {"sessionId": "s", "update": update}}).encode() + b"\n")
                await seen.wait()
            return {"option": "ok"}

        session.emit, session.ask = emit, ask
        conn = session.conn = Connection(SimpleNamespace(stdout=stream), session.notify, session.handle, credential=secret)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        try:
            await session.notify("session/update", {"sessionId": "s", "update": {"sessionUpdate": "tool_call", **call}})
            for _ in range(2):
                reply = await asyncio.wait_for(session.handle_request("session/request_permission", params), 2)
                assert reply["outcome"]["outcome"] == ("selected" if identity == "unchanged" else "cancelled")
            assert seen.is_set()
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("previous", ["active", "trailing", "between_turns"])
@pytest.mark.parametrize("provider", ["claude", "codex", "copilot"])
def test_reused_id_cannot_inherit_a_delayed_update(tmp_path, provider, previous):
    async def run():
        scheduled = provider == "copilot"
        session = Session(provider, tmp_path / "project" if scheduled else tmp_path, tmp_path,
                          scheduled, False, {"native_owner_tools": True})
        session.work = tmp_path / "workspace" if scheduled else tmp_path
        session.work.mkdir(exist_ok=True)
        session.id = "s"
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "kind": {"claude": "execute", "codex": "edit", "copilot": "read"}[provider]}
        if provider == "claude":
            call["name"] = "Bash"

        def inputs(value):
            if provider == "codex":
                return {"content": [{"type": "diff", "path": "notes", "newText": value}]}
            if scheduled:
                (session.work / value).touch()
                return {"rawInput": {"path": value}}
            return {"rawInput": {"command": value}}

        async def notify(kind, value):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": kind, **call, **inputs(value),
            }})

        async def approve(**fields):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {**call, **fields},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        async def request(method, params, *, timeout):
            session.conn.prompt_number += 1
            if session.conn.prompt_number == 1:
                session.conn.prompt_open = previous == "active"
                emit = session.emit
                if previous == "between_turns":
                    session.emit = None
                await notify("tool_call", "previous")
                session.emit = emit
                session.conn.prompt_open = True
            else:
                await notify("tool_call", "current")
                await notify("tool_call_update", "previous")
                assert (await approve())["outcome"]["outcome"] == "cancelled"
                session.ask.assert_not_awaited()
                # Even an isolated worker that normally accepts ID-only
                # requests must receive the entire operation on reuse.
                session.worker = True
                if provider == "codex":
                    for content in (None, [], [{"type": "text"}], [{"type": "diff", "path": "notes"}]):
                        assert (await approve(content=content))["outcome"]["outcome"] == "cancelled"
                else:
                    for raw in (None, {}, [], " ", {"unrelated": "value"}):
                        assert (await approve(rawInput=raw))["outcome"]["outcome"] == "cancelled"
                session.worker = None
                grant = await approve(**inputs("current"))
                assert grant.still_allowed()
                if not scheduled:
                    shown = session.ask.await_args.args[0]["tool"]["input"]
                    assert "current" in shown and "previous" not in shown
                await notify("tool_call_update", "changed")
                assert not grant.still_allowed()
            return {"stopReason": "end_turn"}

        session.conn = SimpleNamespace(request=request, prompt_open=True, prompt_number=0)
        await session.request_prompt([])
        await session.request_prompt([])

    asyncio.run(run())


@pytest.mark.parametrize("worker", [True, False], ids=["worker", "owner"])
@pytest.mark.parametrize("fresh", [False, True], ids=["request_only", "with_notification"])
@pytest.mark.parametrize("with_patch", [True, False], ids=["diff", "raw_only"])
@pytest.mark.parametrize("name, valid, invalid", [
    ("Write", {"file_path": "notes", "content": "actual"}, [
        {"file_path": "notes"}, {"file_path": "notes", "content": False},
    ]),
    ("Write", {"file_path": "notes", "file_text": "actual"}, [{"file_path": "notes", "file_text": 1}]),
    ("Edit", {"file_path": "notes", "old_string": "old", "new_string": ""}, [
        {"file_path": "notes", "old_string": "old"}, {"file_path": "notes", "new_string": ""},
    ]),
    ("NotebookEdit", {"notebook_path": "notes", "new_source": "actual"}, [
        {"notebook_path": "notes"}, {"notebook_path": "notes", "new_source": None},
    ]),
    ("MultiEdit", {"file_path": "notes", "edits": [{"old_string": "old", "new_string": "actual"}]}, [
        {"file_path": "notes", "edits": []}, {"file_path": "notes", "edits": [{"old_string": "old"}]},
    ]),
    (None, {"file_path": "notes", "content": ""}, [{"file_path": "notes"}]),
])
def test_claude_reused_id_requires_the_edit_shown_to_the_owner(
    tmp_path, worker, fresh, with_patch, name, valid, invalid,
):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.emit = "s", tmp_path, AsyncMock()
        session.worker = object() if worker else None
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "kind": "edit"}
        if name:
            call["name"] = name
        if with_patch:
            text = valid.get("content", valid.get("new_string", "actual"))
            call["content"] = [{"type": "diff", "path": "notes", "newText": text}]

        async def approve(raw):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {**call, "rawInput": raw},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        async def request(method, params, *, timeout):
            session.conn.prompt_number += 1
            first = session.conn.prompt_number == 1
            if first or fresh:
                raw = {"file_path": "notes", "content": "old"} if first else valid
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call", "toolCallId": "t", "kind": "edit",
                    "name": "Write" if first else name, "rawInput": raw,
                }})
            if not first:
                for raw in invalid:
                    assert (await approve(raw))["outcome"]["outcome"] == "cancelled"
                session.ask.assert_not_awaited()
                grant = await approve(valid)
                assert grant.still_allowed()
                if not worker:
                    assert json.loads(session.ask.await_args.args[0]["tool"]["input"]) == valid
                assert (await approve(invalid[0]))["outcome"]["outcome"] == "cancelled"
                assert not grant.still_allowed()
            return {"stopReason": "end_turn"}

        session.conn = SimpleNamespace(request=request, prompt_open=True, prompt_number=0)
        await session.request_prompt([])
        await session.request_prompt([])

    asyncio.run(run())


def test_claude_reused_edit_diff_cannot_replace_a_disclosed_option(tmp_path):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.emit = "s", tmp_path, AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        session.previous_tool_ids.add("t")
        call = {"toolCallId": "t", "kind": "edit", "_meta": {"claudeCode": {"toolName": "Edit"}}}
        raw = {"file_path": "notes", "old_string": "a", "new_string": "b"}
        await session.notify("session/update", {"sessionId": "s", "update": {
            "sessionUpdate": "tool_call", **call, "rawInput": {**raw, "replace_all": True},
        }})
        result = await session.handle_request("session/request_permission", {
            "sessionId": "s", "toolCall": {**call, "rawInput": raw,
                "content": [{"type": "diff", "path": "notes", "newText": "b"}]},
            "options": [{"kind": "allow_once", "optionId": "ok"}],
        })
        assert result["outcome"]["outcome"] == "cancelled"
        session.ask.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("worker", [True, False], ids=["worker", "owner"])
@pytest.mark.parametrize("fresh", [False, True], ids=["request_only", "with_notification"])
@pytest.mark.parametrize("kind, valid, invalid", [
    ("read", {"path": "notes"}, [{"path": " "}, {"path": False}]),
    ("execute", {"command": "echo local"}, [{"command": " "}, {"command": False}]),
    ("edit", {"fileName": "notes", "diff": "+blue"}, [
        {"fileName": "notes"}, {"diff": "+blue"}, {"fileName": "notes", "diff": False},
    ]),
    ("fetch", {"url": "https://example.invalid/"}, [{"url": ""}, {"url": False}]),
])
def test_copilot_reused_id_needs_the_native_action_input(tmp_path, worker, fresh, kind, valid, invalid):
    async def run():
        session = Session("copilot", tmp_path, tmp_path, False, worker, {"native_owner_tools": not worker})
        session.id, session.work = "s", tmp_path
        session.worker = object() if worker else None
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        call = {"toolCallId": "t", "kind": kind, "title": "Inspect"}

        async def approve(raw):
            return await session.handle_request("session/request_permission", {
                "sessionId": "s", "toolCall": {**call, "rawInput": raw},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })

        async def request(method, params, *, timeout):
            session.conn.prompt_number += 1
            if session.conn.prompt_number == 1 or fresh:
                await session.notify("session/update", {"sessionId": "s", "update": {
                    "sessionUpdate": "tool_call", **call, "rawInput": valid,
                }})
            if session.conn.prompt_number == 2:
                for raw in ({"unrelated": "value"}, "text", ["value"], *invalid):
                    assert (await approve(raw))["outcome"]["outcome"] == "cancelled"
                session.ask.assert_not_awaited()
                grant = await approve(valid)
                assert grant.still_allowed()
                if not worker:
                    assert json.loads(session.ask.await_args.args[0]["tool"]["input"]) == valid
                assert (await approve(invalid[0]))["outcome"]["outcome"] == "cancelled"
                assert not grant.still_allowed()
                assert session.ask.await_count == (0 if worker else 1)
            return {"stopReason": "end_turn"}

        session.conn = SimpleNamespace(request=request, prompt_open=True, prompt_number=0)
        await session.request_prompt([])
        await session.request_prompt([])

    asyncio.run(run())


@pytest.mark.parametrize("delivery", ["normal", "buffered", "statusless"])
@pytest.mark.parametrize("call_id", ["t", "fixture-private"])
def test_reused_tool_id_keeps_activity_and_command_results_separate(tmp_path, delivery, call_id):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.work = tmp_path
        session.ask = AsyncMock(return_value={"option": "ok"})
        stream = asyncio.StreamReader()
        retry = asyncio.Event()
        events = []
        outcomes = []

        async def emit(event):
            if event["type"] == "plan":
                await retry.wait()
            events.append(event)

        def tool(event_type, identifier=call_id, **fields):
            return {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": event_type, "toolCallId": identifier, **fields,
            }}}

        def write(data):
            identifier = json.loads(data)["id"]
            reply = {"id": identifier, "result": {"stopReason": "end_turn"}}
            if identifier == 1:
                start = tool("tool_call", kind="execute", status="in_progress", rawInput={"command": "first"})
                finish = tool("tool_call_update", status="completed", rawOutput={"exitCode": 0, "stdout": "first output"})
                pause = {"method": "session/update", "params": {"sessionId": "s", "update": {
                    "sessionUpdate": "plan", "entries": [],
                }}}
                if delivery == "statusless":
                    frames = [start, reply, pause,
                              tool("tool_call", "buffered-only", rawInput={"command": "stale"}),
                              tool("tool_call_update", rawOutput={"stdout": "first fixture-"},
                                   rawInput={"command": "stale"}, content=[{"type": "diff", "path": "stale"}]),
                              tool("tool_call_update", _meta={"terminal_output_delta": {"data": "private!"}}),
                              tool("tool_call_update", _meta={"terminal_exit": {"exit_code": 0}})]
                else:
                    frames = [start, reply, pause, finish] if delivery == "buffered" else [start, finish, reply]
            elif identifier == 2:
                retry.set()
                action = {"kind": "execute", "name": "Bash", "rawInput": {"command": "second"}}
                frames = [tool("tool_call", status="in_progress", **action),
                          {"method": "session/request_permission", "id": 91, "params": {
                              "sessionId": "s", "toolCall": {"toolCallId": call_id, **action},
                              "options": [{"kind": "allow_once", "optionId": "ok"}],
                          }}]
            else:
                assert identifier == 91
                outcomes.append(json.loads(data)["result"]["outcome"]["outcome"])
                # A provider can also use our generated ID or a literal
                # redaction marker for an unrelated operation.
                display = [e for e in events if e["type"] == "tool"][-1]["id"]
                frames = [tool("tool_call", display, kind="read", status="completed"),
                          tool("tool_call", "[redacted]", kind="read", status="completed"),
                          tool("tool_call_update", status="failed", rawInput={"command": "second"},
                               rawOutput={"exitCode": 7, "stdout": "second output"}),
                          {**reply, "id": 2}]
            stream.feed_data(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))

        session.emit = emit
        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle, credential="fixture-private")
        try:
            await asyncio.wait_for(session.request_prompt([]), 2)
            await asyncio.wait_for(session.request_prompt([]), 2)
            first, *finished, second, collision, literal, failed = [e for e in events if e["type"] == "tool"]
            checks = [e for e in events if e["type"] == "evidence"]
            expected = "first [redacted]!" if delivery == "statusless" else "first output"
            if delivery == "statusless":
                assert [event.get("result") for event in finished] == ["first ", expected, None]
                assert "stale" not in str(events) and "fixture-" not in str(events)
                assert session.reused_tool_id("buffered-only")
                assert "buffered-only" not in session.tool_calls
            assert [(e["title"], e["content"]) for e in checks] == [
                ("first", "Exit code 0.\n" + expected), ("second", "Exit code 7.\nsecond output"),
            ]
            assert finished and {e["id"] for e in finished} == {first["id"]}
            assert checks[0]["tool_call_id"] == first["id"] != second["id"]
            assert checks[1]["tool_call_id"] == second["id"] == failed["id"]
            assert len({first["id"], second["id"], collision["id"], literal["id"]}) == 4
            assert second["status"] == "in_progress" and second["terminal"]["command"] == "second"
            if call_id == "t":
                assert outcomes == ["selected"]
                preview = session.ask.await_args.args[0]["tool"]
                assert preview["id"] == "t" and json.loads(preview["input"]) == {"command": "second"}
            else:
                assert outcomes == ["cancelled"]
                session.ask.assert_not_awaited()
            assert "fixture-private" not in str(events)
        finally:
            retry.set()
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("output", ["snapshot", "split", "private_id"])
@pytest.mark.parametrize("delivery", ["before", "terminal", "command", "ambiguous", "conflict",
                                     "info", "reference", "post_exit"])
def test_retry_output_belongs_to_the_command_that_started_it(tmp_path, delivery, output):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work = "s", tmp_path
        session.emit = AsyncMock()
        session.ask = AsyncMock(return_value={"option": "ok"})
        stream = asyncio.StreamReader()
        outcomes = []
        call_id = "fixture-private" if output == "private_id" else "t"
        progress = []
        session.record_progress = lambda: progress.append(session.conn.prompt_number)

        def tool(event_type, **fields):
            return {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": event_type, "toolCallId": call_id, **fields,
            }}}

        def start(name):
            meta = {"terminal_info": {"terminal_id": name}}
            if output != "snapshot":
                meta["terminal_output"] = {"data": name + " fixture-"}
            return tool("tool_call", kind="execute", name="Bash", status="in_progress",
                        rawInput={"command": name}, _meta=meta)

        def finish(code, terminal=None, command=None):
            fields = {"rawInput": {"command": command}} if command else {}
            meta = {}
            if output != "snapshot":
                meta.update(terminal_output_delta={"data": "private!"}, terminal_exit={"exit_code": code})
            else:
                fields["rawOutput"] = {"stdout": "first" if code else "second", "exitCode": code}
            if terminal:
                meta["terminal_info"] = {"terminal_id": terminal}
            return tool("tool_call_update", status="failed" if code else "completed", _meta=meta, **fields)

        def write(data):
            msg = json.loads(data)
            if msg["id"] == 1:
                frames = [start("first"), {"id": 1, "result": {}}]
            elif msg["id"] == 2:
                late = finish(7, "first" if delivery in ("terminal", "conflict") else None,
                              "first" if delivery == "command" else "second" if delivery == "conflict" else None)
                frames = [late, start("second")] if delivery == "before" else [start("second"), late]
                if delivery == "info":
                    info = {"terminal_info": {"terminal_id": "first"}}
                    frames = [start("second"), tool("tool_call_update", _meta=info), finish(7, "first")]
                elif delivery == "reference":
                    reference = [{"type": "terminal", "terminalId": "first"}]
                    frames = [start("second"), tool("tool_call_update", content=reference), finish(7, "first")]
                elif delivery == "post_exit":
                    frames = [finish(7, "first"), start("second"),
                              tool("tool_call_update", _meta={"terminal_output_delta": {"data": "late"}})]
                frames.append({"method": "session/request_permission", "id": 91, "params": {
                    "sessionId": "s", "toolCall": {"toolCallId": call_id, "kind": "execute",
                                                   "name": "Bash", "rawInput": {"command": "second"}},
                    "options": [{"kind": "allow_once", "optionId": "ok"}],
                }})
            else:
                assert msg["id"] == 91
                outcomes.append(msg["result"]["outcome"]["outcome"])
                frames = [finish(0, "second"), {"id": 2, "result": {}}]
            stream.feed_data(b"".join(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n" for frame in frames))

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        credential = "fixture-private" if output != "snapshot" else None
        conn = session.conn = Connection(proc, session.notify, session.handle, credential=credential)
        try:
            await asyncio.wait_for(session.request_prompt([]), 2)
            await asyncio.wait_for(session.request_prompt([]), 2)
            assert outcomes == ["cancelled" if output == "private_id" else "selected"]
            events = [call.args[0] for call in session.emit.await_args_list]
            starts = {e["terminal"]["command"]: e["id"] for e in events if e.get("status") == "in_progress"}
            checks = [(e["tool_call_id"], e["content"]) for e in events if e["type"] == "evidence"]
            suffix = " [redacted]!" if output != "snapshot" else ""
            expected = [(starts["second"], "Exit code 0.\nsecond" + suffix)]
            if delivery not in ("ambiguous", "conflict"):
                expected.insert(0, (starts["first"], "Exit code 7.\nfirst" + suffix))
            assert checks == expected
            # Only the retry start, optional owner answer and retry completion.
            assert progress.count(2) == 2 + session.ask.await_count
            assert [e.get("status") for e in events if e.get("id") == starts["second"]] == ["in_progress", "completed"]
            assert "fixture-" not in str(events) and "private!" not in str(events)
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("command", ["run [redacted]", ["run", "[redacted]"], None, "", " ", 42, {}, [], [None]])
def test_malformed_or_redacted_command_cannot_identify_a_retry(command):
    previous = action_markers({"rawInput": {"command": "first"}})
    completion = {"status": "failed", "rawInput": {"command": command}}
    assert retry_output_target(completion, previous, action_markers(completion)) is None


def test_retry_output_requires_a_positive_match():
    previous = action_markers({"rawInput": {"command": "first"}})
    completion = {"status": "failed", "rawInput": {"command": ["second", "arg"]}}
    assert retry_output_target(completion, previous, {}) is None
    assert retry_output_target(completion, previous, action_markers(completion)) == "current"


def test_bare_tool_announcement_counts_as_progress_once(tmp_path):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        session.id, session.emit = "s", AsyncMock()
        ticks = []
        session.record_progress = lambda: ticks.append(1)
        for event in ("tool_call", "tool_call_update"):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", "kind": "read",
            }})
        assert ticks == [1]

    asyncio.run(run())


def test_retry_mcp_completion_uses_the_new_activity(tmp_path):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {})
        session.id, session.emit = "s", AsyncMock()

        async def notify(event, **fields):
            await session.notify("session/update", {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", "kind": "execute", **fields,
            }})

        async def request(method, params, *, timeout):
            session.conn.prompt_number += 1
            if session.conn.prompt_number == 1:
                await notify("tool_call", status="in_progress", rawInput={"command": "first"})
            else:
                marker = {"is_mcp_tool_call": True}
                await notify("tool_call", status="in_progress", _meta=marker,
                             rawInput={"server": "local", "tool": "find"})
                await notify("tool_call_update", status="completed", _meta=marker, rawOutput="found")
            return {}

        session.conn = SimpleNamespace(prompt_open=True, prompt_number=0, request=request)
        await session.request_prompt([])
        await session.request_prompt([])
        last = session.emit.await_args.args[0]
        assert last["id"] != "t" and last["mcp"] and last["status"] == "completed"
        assert last["result"] == "found" and session.tool_activity["t"]["outcome"] == "in_progress"

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["pending", "queued"])
@pytest.mark.parametrize("replacement, valid", [
    ({}, True), ({"content": None}, True), ({"content": []}, False),
    ({"content": [{"type": "content", "content": {"type": "text", "text": "No patch"}}]}, False),
    ({"content": [{"type": "diff", "path": "notes"}]}, False),
    ({"content": [{"type": "diff", "path": "notes", "newText": "new"}]}, True),
    ({"status": "failed", "content": [{"type": "diff", "path": "notes", "newText": "new"}]}, False),
    ({"status": "completed", "content": [{"type": "diff", "path": "notes", "newText": "new"}]}, False),
    ({"locations": [{"path": "unlisted"}]}, False),
])
def test_ambiguous_retry_output_respects_patch_withdrawal(tmp_path, phase, replacement, valid):
    async def run():
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.emit = "s", tmp_path, AsyncMock()
        call = {"toolCallId": "t", "kind": "edit", "content": [{"type": "diff", "path": "notes", "newText": "new"}]}
        entered, release = asyncio.Event(), asyncio.Event()

        async def ask(form):
            entered.set()
            await release.wait()
            return {"option": "ok"}

        async def notify(event, **fields):
            message = {"method": "session/update", "params": {"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", **fields,
            }}}
            # A credential can scrub the key itself, leaving no field to compare.
            params = redact_payload(message, "params", None, "locations")
            assert isinstance(params["update"], RedactedTool) == ("locations" in fields)
            await session.notify("session/update", params)

        async def request(method, params, *, timeout):
            session.conn.prompt_number += 1
            await notify("tool_call", **call)
            if session.conn.prompt_number == 2:
                pending = asyncio.create_task(session.handle_request("session/request_permission", {
                    "sessionId": "s", "toolCall": call, "options": [{"kind": "allow_once", "optionId": "ok"}],
                }))
                await asyncio.wait_for(entered.wait(), 2)
                if phase == "queued":
                    release.set()
                    grant = await pending
                    assert grant.still_allowed()
                before = session.emit.await_count
                await notify("tool_call_update", rawOutput="unknown action", **replacement)
                assert session.emit.await_count == before
                release.set()
                if phase == "queued":
                    assert grant.still_allowed() == valid
                else:
                    assert (await pending)["outcome"]["outcome"] == ("selected" if valid else "cancelled")
            return {}

        session.ask = ask
        session.conn = SimpleNamespace(prompt_open=True, prompt_number=0, request=request)
        await session.request_prompt([])
        await session.request_prompt([])

    asyncio.run(run())


@pytest.mark.parametrize("source", ["current", "previous", "ambiguous", "changed", "identical"])
def test_retry_output_cannot_hide_a_changed_pending_command(tmp_path, source):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work = "s", tmp_path
        session.ask = AsyncMock(return_value={"option": "ok"})
        stream = asyncio.StreamReader()
        call = {"toolCallId": "t", "kind": "execute", "name": "Bash"}
        grants = []

        async def emit(event):
            if session.conn.prompt_number == 2 and event.get("terminal", {}).get("command") == "new" and not grants:
                grant = await session.handle_request("session/request_permission", {
                    "sessionId": "s", "toolCall": {**call, "rawInput": {"command": "new"}},
                    "options": [{"kind": "allow_once", "optionId": "ok"}],
                })
                assert grant.still_allowed()
                grants.append(grant)

        def send(**frame):
            stream.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")

        def write(data):
            number = json.loads(data)["id"]
            command = "old" if number == 1 and source != "identical" else "new"
            send(method="session/update", params={"sessionId": "s", "update": {
                "sessionUpdate": "tool_call", **call, "rawInput": {"command": command},
                "_meta": {"terminal_info": {"terminal_id": command}},
            }})
            if number == 2:
                update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed",
                          "rawOutput": {"stdout": "done", "exitCode": 0}}
                if source == "identical":
                    update["rawInput"] = {"command": "new"}
                elif source != "ambiguous":
                    update["_meta"] = {"terminal_info": {"terminal_id": "old" if source == "previous" else "new"}}
                if source == "changed":
                    update["rawInput"] = {"command": "different"}
                send(method="session/update", params={"sessionId": "s", "update": update})
            send(id=number, result={})

        session.emit = emit
        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle, credential="fixture-private")
        try:
            await asyncio.wait_for(session.request_prompt([]), 2)
            await asyncio.wait_for(session.request_prompt([]), 2)
            grant, = grants
            assert grant.still_allowed() == (source in ("ambiguous", "previous"))
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["pending", "queued"])
@pytest.mark.parametrize("announced", [True, False], ids=["announced", "request_only"])
@pytest.mark.parametrize("variant, late", [
    ("read_after_execute", False), ("execute", False),
    ("read", False), ("read", True), ("same_command", False), ("same_command", True),
    ("edit", False), ("edit", True), ("edit_update", True),
])
def test_reused_id_failure_withdraws_only_the_matching_action(tmp_path, phase, announced, variant, late):
    async def run():
        provider = "codex" if variant in ("edit", "edit_update") else "claude"
        session = Session(provider, tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.emit = "s", tmp_path, AsyncMock()
        stream = asyncio.StreamReader()
        replies = []
        processed = asyncio.Event()

        def call(first):
            if provider == "codex":
                patch = {"type": "diff", "path": "notes", "newText": "1" if first else "2"}
                return {"kind": "edit", "content": [patch]}
            if variant == "read" or (variant == "read_after_execute" and not first):
                return {"kind": "read", "name": "Read", "rawInput": {"file_path": "earlier" if first else "notes"}}
            raw = {"command": "first" if first else "second"}
            if variant == "same_command":
                raw = {"command": "same", "cwd": "old" if first else "new"}
            return {"kind": "execute", "name": "Bash", "rawInput": raw}

        previous, action = call(True), call(False)
        failed = previous if late else action

        def send(**frame):
            stream.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")

        def update(event, **fields):
            send(method="session/update", params={"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", **fields,
            }})

        async def ask(form):
            if phase == "pending":
                update("tool_call_update", status="failed", **failed)
                await processed.wait()
            return {"option": "ok"}

        async def notify(method, params):
            await session.notify(method, params)
            if params["update"].get("status") == "failed":
                processed.set()

        def write(data):
            message = json.loads(data)
            if message["id"] == 1:
                if variant == "edit_update":
                    update("tool_call", status="in_progress", kind="edit")
                    update("tool_call_update", content=previous["content"])
                else:
                    update("tool_call", status="in_progress", **previous)
                if previous["kind"] == "execute":
                    update("tool_call_update", status="completed", rawOutput={"exitCode": 0, "stdout": "ok"})
                send(id=1, result={})
            elif message["id"] == 2:
                if announced:
                    update("tool_call", status="in_progress", **action)
                send(method="session/request_permission", id=91, params={
                    "sessionId": "s", "toolCall": {"toolCallId": "t", **action},
                    "options": [{"kind": "allow_once", "optionId": "ok"}],
                })
                if phase == "queued":
                    update("tool_call_update", status="failed", **failed)
            else:
                replies.append(message["result"]["outcome"]["outcome"])
                send(id=2, result={})

        session.ask = AsyncMock(side_effect=ask)
        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, notify, session.handle)
        try:
            await asyncio.wait_for(session.request_prompt([]), 2)
            await asyncio.wait_for(session.request_prompt([]), 2)
            assert replies == ["selected" if late else "cancelled"]
            session.ask.assert_awaited_once()
            events = [call.args[0] for call in session.emit.await_args_list]
            failure, = [event for event in events if event.get("status") == "failed"]
            if late:
                assert failure["id"] == "t"
            else:
                assert failure["id"] != "t" and failure["kind"] == action["kind"]
                old_status = "completed" if previous["kind"] == "execute" else "in_progress"
                assert session.tool_activity["t"]["outcome"] == old_status
            assert session.tool_activity[failure["id"]]["outcome"] == "failed"
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("source", ["prior_command", "prior_terminal", "current", "ambiguous", "redacted", "unresolved"])
def test_reused_id_across_chat_turns_keeps_only_current_activity(tmp_path, source):
    async def run():
        (tmp_path / "workspace-proposals").mkdir()
        session = Session("codex", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id, session.work, session.hello, session.steering = "s", tmp_path, {}, False
        stream = asyncio.StreamReader()
        replies = []

        def send(**frame):
            stream.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")

        def update(event, **fields):
            send(method="session/update", params={"sessionId": "s", "update": {
                "sessionUpdate": event, "toolCallId": "t", **fields,
            }})

        def write(data):
            message = json.loads(data)
            number = message["id"]
            if number == 91:
                replies.append(message["result"]["outcome"]["outcome"])
                if source not in ("current", "unresolved"):
                    update("tool_call_update", status="completed", rawInput={"command": "second"},
                           rawOutput={"stdout": "second output", "exitCode": 0})
                send(id=2, result={"stopReason": "end_turn"})
                return
            command = "first" if number == 1 else "second"
            call = {"kind": "execute", "rawInput": {"command": command}}
            update("tool_call", status="in_progress", _meta={"terminal_info": {"terminal_id": command}}, **call)
            if number == 1:
                send(id=1, result={"stopReason": "end_turn"})
                return
            send(method="session/request_permission", id=91, params={
                "sessionId": "s", "toolCall": {"toolCallId": "t", **call},
                "options": [{"kind": "allow_once", "optionId": "ok"}],
            })
            marker = {
                "prior_command": {"rawInput": {"command": "first"}},
                "prior_terminal": {"_meta": {"terminal_exit": {"terminal_id": "first", "exit_code": 7}}},
                "current": {"rawInput": {"command": "second"}},
                "ambiguous": {},
                "unresolved": {},
                "redacted": {"locations": [{"path": "unlisted"}]},
            }[source]
            update("tool_call_update", status="failed", rawOutput={"stdout": "failed output", "exitCode": 7}, **marker)

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, session.notify, session.handle, credential="locations")
        try:
            ask = AsyncMock(return_value={"option": "ok"})
            for command in ("first", "second"):
                emit = AsyncMock()
                await asyncio.wait_for(session.turn(command, None, None, emit, ask, None, False), 3)
            assert replies == ["cancelled" if source in ("current", "redacted") else "selected"]
            events = [call.args[0] for call in emit.await_args_list]
            tools = [event for event in events if event["type"] == "tool"]
            assert [event["id"] for event in tools] == ["t", "t"]
            if source == "unresolved":
                assert tools[-1] == {"type": "tool", "id": "t", "session_id": "s", "status": "unresolved"}
                assert not any(e["type"] == "evidence" for e in events)
            else:
                assert tools[-1]["status"] == ("failed" if source == "current" else "completed")
                assert tools[-1]["result"] == ("failed output" if source == "current" else "second output")
            assert "first" not in str(tools)
        finally:
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())


def test_trailing_tool_update_is_displayed_without_permission_evidence(tmp_path):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_owner_tools": True})
        session.id = "s"
        session.emit = AsyncMock()
        stream = asyncio.StreamReader()
        conn = session.conn = Connection(SimpleNamespace(stdout=stream), session.notify, session.handle)
        conn._prompt_response = asyncio.get_running_loop().create_future()
        conn.pending[1] = ("session/prompt", conn._prompt_response)
        update = {"sessionUpdate": "tool_call_update", "toolCallId": "t", "status": "completed",
                  "rawInput": {"path": "notes"}}
        stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{"stopReason":"end_turn"}}\n')
        stream.feed_data(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                     "params": {"sessionId": "s", "update": update}}).encode() + b"\n")
        stream.feed_eof()
        await conn.reader
        assert session.tool_activity["t"]["outcome"] == "completed"
        assert session.emit.await_args.args[0]["type"] == "tool"
        assert not session.tool_calls and not session.permission_evidence

    asyncio.run(run())


@pytest.mark.parametrize("case", ["mode", "config", "partial", "unrelated"])
@pytest.mark.parametrize("redacted", [False, True])
def test_prompt_cannot_overtake_buffered_permission_change(tmp_path, case, redacted):
    from chaathans.acp_transport import AgentError

    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {})
        wire_id = "synthetic-one" if redacted else "s"
        session.id = "[redacted]-one" if redacted else wire_id
        other_id = session.id if redacted else "other"
        session.expected_permission = session.reported_permission = "default"
        paused, resume = asyncio.Event(), asyncio.Event()
        stream = asyncio.StreamReader()
        sent = []

        async def notify(method, params):
            if params["update"]["sessionUpdate"] == "plan":
                paused.set()
                await resume.wait()
            else:
                await session.notify(method, params)

        def write(data):
            sent.append(json.loads(data)["method"])
            resume.set()
            stream.feed_data(b'{"jsonrpc":"2.0","id":1,"result":{"stopReason":"end_turn"}}\n')

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        conn = session.conn = Connection(proc, notify, session.handle, credential="synthetic",
                                         check_prompt=session.check_prompt_permissions)
        stream.feed_data(b'{"jsonrpc":"2.0","method":"session/update","params":{"update":{"sessionUpdate":"plan"}}}\n')
        await asyncio.wait_for(paused.wait(), 2)
        conn._wire_session, conn._local_session = wire_id, session.id
        change = {"sessionUpdate": "current_mode_update", "currentModeId": "bypassPermissions"}
        if case == "config":
            change = {"sessionUpdate": "config_option_update",
                      "configOptions": [{"id": "mode", "currentValue": "bypassPermissions"}]}
        frame = json.dumps({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": other_id if case == "unrelated" else wire_id, "update": change,
        }}).encode() + b"\n"
        stream.feed_data(frame[:24] if case == "partial" else frame)
        try:
            if case == "unrelated":
                await asyncio.wait_for(session.request_prompt([]), 2)
                assert sent == ["session/prompt"]
            else:
                with pytest.raises(AgentError, match="permission"):
                    await asyncio.wait_for(session.request_prompt([]), 2)
                assert not sent and not conn.pending and not conn.prompt_open
        finally:
            if case == "partial":
                stream.feed_data(frame[24:])
            resume.set()
            stream.feed_eof()
            await conn.reader

    asyncio.run(run())
