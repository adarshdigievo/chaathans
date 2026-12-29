import asyncio

from chaathans.acp_observation import OUTPUT_LIMIT, observe_tool
from chaathans.agent_runtime import Session


def test_parallel_and_late_native_metadata_without_command_execution(tmp_path):
    terms = {}
    def record(call, **fields):
        return observe_tool({"toolCallId": call, **fields}, "s", terms)
    a, _ = record("one", kind="execute", title="Run tests", rawInput={"command": "pytest", "cwd": "/work"})
    assert a["terminal"] == {"display": True, "command": "pytest", "cwd": "/work"}
    b, _ = record("two", title="Read source", kind="read", locations=[{"path": "x.py", "line": 4}])
    assert b["locations"] == ["x.py"] and "terminal" not in b
    a, _ = record("one", _meta={"terminal_output_delta": {"terminal_id": "stdout-1", "data": "A"}})
    assert a["terminal"]["output_delta"] == "A"
    a, _ = record("one", _meta={"terminal_info": {"terminal_id": "stdout-1", "cwd": "/work"}})
    b, _ = record("two", _meta={"terminal_output_delta": {"terminal_id": "stdout-2", "data": "independent"}})
    assert "display" not in b["terminal"]
    a, proof = record("one", status="completed", _meta={
        "terminal_output": {"terminal_id": "stdout-1", "data": "B"},
        "terminal_exit": {"terminal_id": "stdout-1", "exit_code": 7, "signal": None}})
    assert a["terminal"]["output_delta"] == "B" and a["terminal"]["exit_code"] == 7
    assert proof["title"] == "pytest" and proof["content"] == "Exit code 7.\nAB"
    assert proof["exit_code"] == 7
    _, updated = record("one", _meta={"terminal_output_delta": {"terminal_id": "stdout-1", "data": "C"}})
    assert (updated["session_id"], updated["tool_call_id"], updated["content"]) == ("s", "one", "Exit code 7.\nABC")
    _, duplicate = record("one", _meta={"terminal_exit": {"terminal_id": "stdout-1", "exit_code": 7}})
    assert duplicate is None
    session = Session("codex", tmp_path, tmp_path, False, False, {})
    try:
        asyncio.run(session.handle("terminal/create", {"command": "unused"}))
    except KeyError as exc:
        assert exc.args == ("terminal/create",)
    else:
        assert False, "An observation must not enable client-hosted command execution"


def test_structured_output_opaque_inputs_and_bounded_native_transcript():
    state = {}
    def record(**fields):
        return observe_tool({"toolCallId": "x", **fields}, "s", state)
    a, _ = record(kind="execute", rawInput={"command": ["tool", "two words"]}, rawOutput={"stdout": "one", "stderr": "two", "exitCode": 0})
    assert a["terminal"]["output"] == "one\ntwo" and a["terminal"]["exit_code"] == 0
    b, proof = record(_meta={"terminal_output_delta": {"terminal_id": "x", "data": "z"*40000},
                              "terminal_exit": {"terminal_id": "x", "exit_code": None, "signal": "TERM"}})
    assert b["terminal"]["signal"] == "TERM" and "exit_code" not in b["terminal"]
    assert b["terminal"]["truncated"] and len(b["terminal"]["output_delta"]) == OUTPUT_LIMIT
    assert proof["content"].startswith("Terminal exited.\n") and len(state["x"]["raw"]) == OUTPUT_LIMIT
    event, _ = record(rawOutput=[{"type": "content", "content": {"type": "text", "text": "plain text"}}])
    assert event["terminal"]["output"] == "plain text"
    record(_meta={"terminal_output_delta": {"terminal_id": "x", "data": " sk-proj-"}})
    event, _ = record(_meta={"terminal_output_delta": {"terminal_id": "x", "data": "a"*30}})
    assert "[redacted]" in event["terminal"]["output"]
    assert "a"*30 not in str(event)


def test_raw_exit_needs_a_finished_command_and_creates_evidence_only_once():
    state = {}
    call = {"toolCallId": "e"}
    observe_tool({**call, "kind":"execute", "rawInput":{"command":"unit-check"}}, "s", state)
    _, pending = observe_tool({**call, "rawOutput":{"exitCode":2,"stderr":"failure"}}, "s", state)
    assert pending is None
    _, proof = observe_tool({**call, "status":"failed"}, "s", state)
    assert proof["exit_code"] == 2 and proof["title"] == "unit-check" and "failure" in proof["content"]
    _, duplicate = observe_tool({**call, "_meta":{"terminal_exit":{"exit_code":2}}}, "s", state)
    assert duplicate is None
    _, file_update = observe_tool({"toolCallId":"f","kind":"edit","status":"completed","rawOutput":{"exitCode":0}}, "s", state)
    assert file_update is None


def test_codex_mcp_search_is_a_tool_with_results_even_when_reported_as_execute():
    state = {}
    call = {"toolCallId": "m", "kind": "execute"}
    initial, proof = observe_tool({
        **call, "title": "mcp.chaathans-serpapi.search", "_meta": {"is_mcp_tool_call": True},
        "rawInput": {"server": "chaathans-serpapi", "tool": "search", "arguments": {"q": "python"}},
    }, "s", state)
    assert initial["kind"] == "execute" and initial["mcp"] and "terminal" not in initial and proof is None
    result, proof = observe_tool({
        **call, "status": "completed", "rawOutput": {"result": {"content": [
            {"type": "image", "data": "binary-data"}, {"type": "text", "text": "Source: https://python.org"}
        ]}, "error": None},
    }, "s", state)
    assert result["result"] == "Source: https://python.org"
    assert "terminal" not in result and proof is None


def test_standalone_terminal_scrubs_overlapping_credentials_and_flushes_each_call():
    state = {}

    def record(identifier, text=None, **kwargs):
        meta = {"terminal_output": {"terminal_id": identifier, "data": text}} if text is not None else None
        event, _ = observe_tool({"toolCallId": identifier, "_meta": meta, **kwargs}, "s", state,
                                credentials=("left-mid", "mid-right", "redacted"))
        return event.get("result")

    assert record("one", "A left-") == "A "
    assert record("two", "B left-") == "B "
    assert record("one", "mid") == "A [redacted]"
    assert record("two", status="completed") is None
    assert record("two", "ok") == "B left-ok"
    assert record("one", "-right!") == "A [redacted]!"
    assert record("one", " ok") == "A [redacted]! ok"
    assert record("three", "C left-") == "C "
    assert record("three", status="failed", rawOutput={"exitCode": 1}) is None
    assert record("three", "safe") == "C left-safe"
    assert record("four", "D left-") == "D "
    assert record("four", status="completed", rawOutput={"stdout": "snapshot"}) == "snapshot"


def test_late_terminal_data_can_complete_a_credential_even_after_exit():
    secret = "fixture-private"
    for snapshot in (False, True):
        for split in range(1, len(secret)):
            terms = {}
            def send(**fields):
                return observe_tool({"toolCallId": "x", **fields}, "s", terms, credentials=(secret, "redacted"))

            meta = {"terminal_exit": {"terminal_id": "x", "exit_code": 0}}
            first = "ok " + secret[:split]
            if snapshot:
                source = {"rawOutput": {"stdout": first, "exitCode": 0}}
            else:
                meta["terminal_output"] = {"terminal_id": "x", "data": first}
                source = {}
            initial, proof = send(kind="execute", status="completed", _meta=meta, **source)
            assert initial["result"] == "ok "
            assert proof["content"] == "Exit code 0.\nok "
            late, proof = send(_meta={"terminal_output_delta": {"terminal_id": "x", "data": secret[split:] + "!"}})
            assert late["result"] == "ok [redacted]!"
            assert proof["content"] == "Exit code 0.\nok [redacted]!"
            assert secret not in str((initial, late, proof))
