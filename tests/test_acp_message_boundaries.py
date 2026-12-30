import asyncio
import json
from types import SimpleNamespace

import pytest
from test_core_api import Runtime, client, eventually, post

from chaathans import artifacts
from chaathans.acp_transport import AgentError
from chaathans.agent_runtime import Session


@pytest.mark.parametrize(("chunks", "expected"), [
    ([("first", "Checking."), ("second", "I"), ("second", " found it.")], ["Checking.", "I found it."]),
    ([("first", "Checking.\n"), ("second", "\nFound it.")], ["Checking.\n", "\nFound it."]),
    ([("one", "A"), ("two", "Reply"), ("one", "B")], ["AB", "Reply"]),
    ([("same", "Don't split "), ("same", "a sentence.")], ["Don't split a sentence."]),
    ([(None, "Hello"), (None, " there.")], ["Hello there."]),
    ([("a", "Checking that "), (None, "I"), ("reasoning", None)], ["Checking that I"]),
    ([("a", "Checking that "), (None, "I"), ("tool", None)], ["Checking that I"]),
    ([(None, "No ID. "), ("one", "Same reply."), (None, " More.")], ["No ID. Same reply. More."]),
    ([(None, "Checking."), ("tool", None), (None, "Found it.")], ["Checking.", "Found it."]),
    ([(None, "Checking."), ("tool", None), ("answer", "Found it.")], ["Checking.", "Found it."]),
    ([("one", "Checking."), ("tool", None), (None, "Found "), ("two", "it."), ("one", " Done.")],
     ["Checking. Done.", "Found it."]),
    ([("same", "Checking."), ("tool", None), ("same", "Found "), ("tool-update", None), ("same", "it.")],
     ["Checking.", "Found it."]),
    ([(None, "Checking."), ("reasoning", None), (None, "Found it.")], ["Checking.", "Found it."]),
])
@pytest.mark.parametrize("provider", ["codex", "copilot"])
def test_native_message_boundaries_in_chat_summary_and_review(tmp_path, chunks, expected, provider):
    class ChunkRuntime(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            session = Session(provider, tmp_path, tmp_path, False, False, {})
            session.id = "fixture"
            session.emit = emit
            for message_id, text in chunks:
                if text is None:
                    if message_id == "reasoning":
                        activity = {"sessionUpdate":"agent_thought_chunk", "content":{"type":"text", "text":"Thinking"}}
                    else:
                        activity = {"sessionUpdate":"tool_call" if message_id == "tool" else "tool_call_update",
                                    "toolCallId": "tool", "title": "Read file", "kind": "read"}
                    await session.notify("session/update", {"sessionId": session.id, "update": activity})
                    continue
                update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
                if message_id is not None:
                    update["messageId"] = message_id
                await session.notify("session/update", {"sessionId": session.id, "update": update})
            await session.flush_retry_prefix()
            return {"text": "".join(session.text), "session_id": session.id, "stop_reason": "end_turn"}

    with client(tmp_path, ChunkRuntime()) as http:
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "Verify this change"})["run"]
        done = eventually(lambda: (row if (row := http.get("/api/runs/" + run["id"]).json())["status"] == "completed" else None))
        messages = http.get("/api/chats/" + chat["id"]).json()["messages"]
        replies = [m for m in messages if m["role"] == "assistant"]
        assert [m["content"] for m in replies] == expected
        assert done["final_message_id"] == replies[-1]["id"]
        starts = [m["first_event_seq"] for m in replies]
        deltas = {e["seq"]: e["text"] for e in done["events"] if e["type"] == "delta"}
        assert starts == sorted(set(starts))
        assert all(message["content"].startswith(deltas[start]) for message, start in zip(replies, starts))
        if any(text is None for _, text in chunks):
            activity = next(e["seq"] for e in done["events"] if e["type"] in ("tool", "reasoning"))
            if len(expected) == 1:
                assert max(deltas) < activity
            else:
                assert starts[0] < activity < starts[-1]
        assert done["summary"] == expected[-1]
        assert json.loads(artifacts.read(tmp_path, done["review_digest"]))["answer"] == expected[-1]
        assert [row["id"] for row in http.get("/api/responses/recent").json()] == [messages[-1]["id"]]


@pytest.mark.parametrize("new_call", [False, True])
def test_copilot_late_tool_result_does_not_start_a_new_reply_but_reused_call_can(tmp_path, new_call):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "fixture"
    events = []

    async def emit(event):
        events.append(event)

    async def send(update, **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {"sessionUpdate": update, **fields}})

    async def request(*args, **kwargs):
        session.conn.prompt_number += 1
        if session.conn.prompt_number == 1:
            await send("tool_call", toolCallId="t", kind="execute", status="in_progress", rawInput={"command": "old"})
        else:
            await send("agent_message_chunk", content={"type": "text", "text": "Checking that "})
            # This could still be the beginning of an Info notice.
            await send("agent_message_chunk", content={"type": "text", "text": "I"})
            await send("tool_call_update", toolCallId="t", status="completed", rawInput={"command": "old"})
            if new_call:
                await send("tool_call", toolCallId="t", kind="execute", status="in_progress", rawInput={"command": "new"})
            await send("agent_message_chunk", content={"type": "text", "text": " found it."})
        return {"stopReason": "end_turn"}

    async def run():
        session.emit = emit
        session.conn = SimpleNamespace(request=request, prompt_open=True, prompt_number=0)
        await session.request_prompt([])
        session.reset_response_text()
        await session.request_prompt([])

    asyncio.run(run())
    tools = [event for event in events if event["type"] == "tool"]
    assert tools[0]["id"] == tools[1]["id"] and tools[1]["status"] == "completed"
    assert [e.get("text") for e in events[:events.index(tools[1])] if e["type"] == "delta"] == ["Checking that ", "I"]
    if new_call:
        assert tools[2]["id"] != tools[0]["id"]
    assert "".join(session.text) == (" found it." if new_call else "Checking that I found it.")


def test_codex_setup_warning_is_an_inspector_notice_before_the_review(tmp_path):
    session = Session("codex", tmp_path, tmp_path, True, True, {})
    session.id = "fixture"
    events = []

    async def record(event):
        events.append(event)

    async def stream():
        session.emit = record
        for text in ["Warning: Code Mode is unavailable because code-mode host is disabled.\n\n",
                     "I verified both figures."]:
            await session.notify("session/update", {"sessionId":session.id, "update":{
                "sessionUpdate":"agent_message_chunk", "content":{"type":"text", "text":text},
            }})

    asyncio.run(stream())
    assert [event["type"] for event in events] == ["notice","delta"]
    assert "".join(session.text) == "I verified both figures."


@pytest.mark.parametrize("split", [False, True])
def test_copilot_skill_warning_is_a_notice_but_an_answer_quoting_it_is_preserved(tmp_path, split):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "fixture"
    warning = ("Warning: 7 of 36 skills exceeded the 15,000-character skill prompt budget and were "
               "partially or completely redacted. Set SKILL_CHAR_BUDGET to adjust (too many skills "
               "can degrade model performance).")
    events = []

    async def record(event):
        events.append(event)

    async def stream():
        session.emit = record
        chunks = ([(None, "Quoted: "), (None, warning), (None, " End.")] if split else
                  [(None, warning), (None, warning + " That's the warning."),
                   ("answer", warning), ("answer", " That's the warning.")])
        for message, text in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "messageId": message,
                "content": {"type": "text", "text": text},
            }})

    asyncio.run(stream())
    if split:
        assert [e["type"] for e in events] == ["delta"] * 3
        assert "".join(session.text) == "Quoted: " + warning + " End."
        return
    assert [e["type"] for e in events] == ["notice", "delta", "delta", "delta"]
    assert events[0]["text"] == warning
    assert "".join(session.text) == (warning + " That's the warning.") * 2


@pytest.mark.parametrize("final", ["All checks passed.", "", "Checking."])
def test_terminal_only_final_answer_preserves_the_intermediate_reply(tmp_path, final):
    class TerminalResult(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            await emit({"type": "delta", "text": "Checking."})
            await emit({"type": "tool", "id": "check", "title": "Verify"})
            return {"text": final, "session_id": "s", "stop_reason": "end_turn"}

    with client(tmp_path, TerminalResult()) as http:
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content":"Check"})["run"]
        done = eventually(lambda: (r if (r := http.get("/api/runs/" + run["id"]).json())["status"] == "completed" else None))
        replies = [m for m in http.get(f"/api/chats/{chat['id']}").json()["messages"] if m["role"] == "assistant"]
        if final == "All checks passed.":
            assert [m["content"] for m in replies] == ["Checking.", final]
            assert not done.get("ended_with_activity")
        else:
            assert [m["content"] for m in replies] == ["Checking."]
            assert done["ended_with_activity"] is True
        assert replies[-1]["id"] == done["final_message_id"]


@pytest.mark.parametrize("named", [True, False])
def test_activity_page_recovers_only_exact_legacy_message_parts(tmp_path, named):
    with client(tmp_path, Runtime()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")
        run = store.add("run", chat_id=chat["id"], status="completed", finished_at="2026-01-01T12:00:00Z")
        def reply(text):
            return store.add("message", role="assistant", chat_id=chat["id"], run_id=run["id"], content=text)["id"]
        def delta(identifier, text):
            return store.event(run["id"], {"type": "delta", "text": text, **({"message_id": identifier} if named else {})})
        first = delta("a", "Go 🧪")
        store.event(run["id"], {"type": "tool", "id":"1", "status":"pending"})
        second = delta("b", "\n\nDone.")
        store.event(run["id"], {"type": "tool", "id":"1", "status":"completed"})
        delta("a" if named else "b", "!")
        if named:
            a, b = reply("Go 🧪!"), reply("\n\nDone.")
            expected = {a: [{"seq":first, "offset":0}], b: [{"seq":second, "offset":0}]}
        else:
            a = reply("Go 🧪\n\nDone.!")
            expected = {a: [{"seq":first, "offset":0}, {"seq":second, "offset":5}]}
        url = "/api/runs/" + run["id"] + "/events"
        assert http.get(url, params={"view":"activity"}).json()["message_parts"] == expected
        assert "message_parts" not in http.get(url, params={"view":"tools"}).json()
        assert "message_parts" not in http.get(url, params={"view":"activity", "after":first}).json()
        store.update("message", a, content="Owner-corrected stored answer")
        assert "message_parts" not in http.get(url, params={"view":"activity"}).json()


@pytest.mark.parametrize("case", [
    "cancelled", "tool", "thought", "late_before", "late_after", "blank_before", "blank_after",
    "current_before", "current_after", "current_after_tool", "current_after_thought", "recovery",
    "prior_thought", "late_then_answer", "new_id", "indent_id", "indent_id_untagged", "indent_id_error",
    "late_mid_header", "plan_mid_header", "thought_mid_header", "tool_mid_header",
    "partial_tagged", "partial_untagged", "truncated_with_delta",
])
def test_copilot_pending_failure_respects_message_boundaries(tmp_path, case):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(event_type, **kwargs):
        await session.notify("session/update", {"sessionId": session.id, "update": {"sessionUpdate": event_type, **kwargs}})

    async def chunk(text, message=None):
        await update("agent_message_chunk", messageId=message, content={"type": "text", "text": text})

    async def request(*args, **kwargs):
        await chunk("First", "a")
        await chunk("Second", "b")
        await chunk("Info: Request failed due to a transient API error. Retrying...")
        if case.startswith("partial_"):
            await chunk("Partial", "c" if case == "partial_tagged" else None)
        if case == "current_before":
            await chunk("!", "b")
        if case == "blank_before":
            await chunk("  ", "empty")
        if case == "late_before":
            await chunk("!", "a")
        if case == "prior_thought":
            await update("agent_thought_chunk", content={"type": "text", "text": "Thinking"})
        header = "Error: Failed to get response from the AI model; retried 5 times "
        if case == "truncated_with_delta":
            await chunk(header)
            await chunk("Partial", "c")
            return {"stopReason": "end_turn"}
        if case.endswith("_mid_header"):
            await chunk(header)
            if case == "thought_mid_header":
                await update("agent_thought_chunk", content={"type": "text", "text": "Thinking"})
            elif case == "tool_mid_header":
                await update("tool_call", toolCallId="tool", title="Read file", kind="read")
            elif case == "late_mid_header":
                await chunk("!", "a")
            else:
                await update("plan", entries=[])
            header = ""
        await chunk(header + "Last error: 502 private")
        if case.startswith("indent_id"):
            await chunk("    ", "c")
            if case == "indent_id_error":
                await chunk(header + "Last error: 502 private")
            else:
                await chunk("Clean answer" if case == "indent_id" else " more private detail",
                            "c" if case == "indent_id" else None)
        if case == "prior_thought":
            await chunk(" more private detail")
        if case == "new_id":
            await chunk("Clean answer", "c")
        if case == "current_after":
            await chunk("!", "b")
        if case == "blank_after":
            await chunk("\n", "empty")
        if case == "late_after":
            await chunk("!", "a")
        if case in {"tool", "current_after_tool"}:
            await update("tool_call", toolCallId="tool", title="Read file", kind="read")
        if case in {"thought", "current_after_thought", "late_then_answer"}:
            await update("agent_thought_chunk", content={"type": "text", "text": "Thinking"})
        if case in {"current_after_tool", "current_after_thought", "late_then_answer"}:
            await chunk("!", "b")
            assert events[-1].get("new_message") is False
        if case in {"tool", "thought", "recovery", "late_then_answer"}:
            await chunk("Clean answer")
        return {"stopReason": "cancelled" if case == "cancelled" else "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case == "truncated_with_delta":
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.message_texts["c"]) == "Partial"
    elif case.startswith(("blank", "current")) or case in {
        "late_before", "late_after", "recovery", "prior_thought", "late_mid_header", "plan_mid_header",
        "partial_tagged", "partial_untagged", "indent_id_error", "indent_id_untagged",
        "thought_mid_header", "tool_mid_header",
    }:
        with pytest.raises(AgentError, match="HTTP 502"):
            asyncio.run(session.request_prompt([]))
        assert not any("Clean answer" in event.get("text", "") for event in events)
        if case.startswith("late"):
            assert "".join(session.message_texts["a"]) == "First!"
    elif case == "cancelled":
        assert asyncio.run(session.request_prompt([]))["stopReason"] == "cancelled"
    else:
        asyncio.run(session.request_prompt([]))
        if case.startswith("indent_id"):
            assert "".join(session.message_texts["c"]) == "    Clean answer"
        else:
            assert "".join(session.text) == "Clean answer"
    assert not any("private" in event.get("text", "") for event in events)


def test_copilot_retry_notice_and_diagnostic_can_split_at_any_character(tmp_path):
    notice = "Info: Request failed due to a transient API error. Retrying..."
    failure = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"

    interrupted = "Info: Response was interrupted due to a server error."
    reconnecting = "Info: Reconnecting · attempt 12"
    suffixed = interrupted + " Retrying..."

    async def attempt(chunks, recover=False, first=None):
        session = Session("copilot", tmp_path, tmp_path, True, False, {})
        session.id = "qa"
        events = []

        async def emit(event):
            events.append(event)

        async def request(*args, **kwargs):
            for text in chunks:
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                }})
            if recover:
                for kind, text in (("agent_thought_chunk", "Thinking"), ("agent_message_chunk", "Clean answer")):
                    await session.notify("session/update", {"sessionId": session.id, "update": {
                        "sessionUpdate": kind, "content": {"type": "text", "text": text},
                    }})
            return {"stopReason": "end_turn"}

        session.emit = emit
        session.conn = SimpleNamespace(request=request, prompt_open=True)
        if recover:
            await session.request_prompt([])
            assert "".join(session.text) == "Clean answer"
        else:
            with pytest.raises(AgentError, match="HTTP 502"):
                await session.request_prompt([])
            if first:
                assert events.pop(1 if chunks[0] == notice else 0)["text"] == first
            expected = [notice] * "".join(chunks).count(notice)
            for line in (suffixed, interrupted, reconnecting):
                if line in "".join(chunks):
                    expected.append(line)
                    break
            assert events == [{"type": "notice", "text": line} for line in expected]
            assert "".join(session.text) == (first or "")

    async def run():
        await attempt((notice, "    ", failure.split("Last error:")[0]), recover=True)
        http_error = failure.replace("502", "HTTP 502 -")
        await attempt((notice, *http_error))
        await attempt((notice, *http_error), recover=True)
        await attempt((notice + "\n" + failure,))
        await attempt((notice, interrupted + "\n" + failure))
        for line in (reconnecting, suffixed, interrupted):
            await attempt((line, failure))
            for ending in ("\n", "\r\n"):
                frame = line + ending + failure
                await attempt((frame,))
                for split in range(1, len(frame)):
                    await attempt((frame[:split], frame[split:]))
                await attempt(tuple(frame))
        await attempt((notice + "\n" + interrupted, failure))
        for newline in ("\n", "\r\n"):
            bundled = newline.join((notice, notice, failure))
            await attempt((bundled,))
            await attempt((newline.join((notice, "", notice, "")), failure))
            for split in range(1, len(bundled)):
                await attempt((bundled[:split], bundled[split:]))
        for i in range(1, len(notice)):
            await attempt((notice[:i], notice[i:], failure))
        for diagnostic in (failure, failure.replace("times Last", "times (total retry wait time: 14.65 seconds) Last")):
            for i in range(1, len(diagnostic)):
                await attempt((notice, diagnostic[:i], diagnostic[i:]))
            await attempt((*notice, *diagnostic))
        for first in ("I", "E"):
            await attempt((first, notice, failure), first=first)
            await attempt((first, *notice, failure), first=first)
        for fragment in ("I", "E", "Error: ", "Info: "):
            for suffix in ((failure,), tuple(failure)):
                await attempt((notice, fragment, *suffix), first=fragment)

    asyncio.run(run())


@pytest.mark.parametrize("ending", ["second", "failure", "continued_failure"])
def test_copilot_retry_keeps_an_untagged_space_without_losing_the_retry(tmp_path, ending):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        last = ("Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
                if ending != "second" else ending)
        continuation = " the file." if ending == "continued_failure" else " "
        for text in ("First", "Info: Request failed due to a transient API error. Retrying...", continuation, last):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if ending != "second":
        with pytest.raises(AgentError, match="HTTP 502"):
            asyncio.run(session.request_prompt([]))
        assert not any("private" in event.get("text", "") for event in events)
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "First second"
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "First second"


@pytest.mark.parametrize("case", [
    "indent", "no_space", "split_no_space", "retry_boundary", "continuation_space", "quoted_prefix", "quoted_line",
    "same_message", "manual", "same_message_failure", "tagged_error", "split_tagged_error",
    "late_indentation", "tagged_indentation", "untagged_error", "reused_after_thought", "reused_after_tool",
])
def test_copilot_retry_preserves_answer_text_and_boundaries(tmp_path, case):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def chunk(text, message=None):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "messageId": message,
            "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        if case in {"reused_after_thought", "reused_after_tool"}:
            await chunk("First", "a")
            boundary = ({"sessionUpdate": "tool_call", "toolCallId": "tool", "title": "Read", "kind": "read"}
                        if case == "reused_after_tool" else
                        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thinking"}})
            await session.notify("session/update", {"sessionId": session.id, "update": boundary})
            await chunk("Info: Request failed due to a transient API error. ")
            await chunk("    ", "a")
            await chunk("Second", "a")
            await chunk("Retrying...")
        elif case in {"tagged_error", "split_tagged_error", "untagged_error"}:
            await chunk("Working on it", None if case == "untagged_error" else "a")
            if case != "split_tagged_error":
                await chunk("Error: Execution failed: private")
            else:
                await chunk("Error: Execution ")
                await chunk("failed: private")
        elif case in {"late_indentation", "tagged_indentation"}:
            await chunk("First", "a")
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thinking"},
            }})
            await chunk("Info: Request failed due to a transient API error. Retrying...")
            if case == "late_indentation":
                await chunk("    ")
                await chunk("E")
                await chunk("!", "a")
                await chunk("xample")
            else:
                await chunk("    ", "c")
                await chunk("Error: Failed to get response from the AI model; retried 5 times Last error: 502 private")
                await chunk("Example", "c")
        elif case in {"quoted_prefix", "quoted_line"}:
            # The answer frame distinguishes a quote from a terminal error.
            await chunk("Here is the log:\n", "quote")
            if case == "quoted_line":
                await chunk("Error: Execution failed: command not found", "quote")
            else:
                await chunk("Error: Execution failed:", "quote")
                await chunk(" command not found", "quote")
        elif case in {"same_message", "manual", "same_message_failure"}:
            await chunk("First ", "a")
            await chunk("Info: Request failed due to a transient API error. Retrying...")
            if case == "manual":
                await chunk("Error: Failed to get response from the AI model; retried manually and it worked.")
            else:
                await chunk("E")
                await chunk("very" if case == "same_message" else "!", "a")
                await chunk("thing passed." if case == "same_message" else
                            "rror: Failed to get response from the AI model; retried 5 times Last error: 502 private")
        elif case == "split_no_space":
            await chunk("Error: Execution failed")
            await chunk(":example is an example.")
        elif case in {"indent", "no_space"}:
            await chunk("    Error: Execution failed: example" if case == "indent" else "Error: Execution failed:example")
            await chunk(" is an example.")
        else:
            await chunk("First", "a")
            if case == "retry_boundary":
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thinking"},
                }})
            await chunk("Info: Request failed due to a transient API error. Retrying...")
            if case == "continuation_space":
                await chunk(" ", "a")
            await chunk("second", "a")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case in {"tagged_error", "split_tagged_error", "untagged_error"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Working on it"
        assert not any("private" in event.get("text", "") for event in events)
        return
    if case == "same_message_failure":
        with pytest.raises(AgentError, match="HTTP 502"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "First !"
        assert not any("private" in event.get("text", "") for event in events)
        return
    asyncio.run(session.request_prompt([]))
    if case == "retry_boundary":
        assert events[-1]["new_message"] is True
        assert "".join(session.text) == "second"
    elif case == "continuation_space":
        assert "".join(session.text) == "First second"
    elif case in {"quoted_prefix", "quoted_line"}:
        assert "".join(session.text) == "Here is the log:\nError: Execution failed: command not found"
    elif case == "same_message":
        assert "".join(session.text) == "First Everything passed."
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "First Everything passed."
    elif case == "manual":
        assert "".join(session.text).endswith("retried manually and it worked.")
    elif case in {"tagged_indentation", "late_indentation"}:
        assert "".join(session.text) == "    Example"
    elif case in {"reused_after_thought", "reused_after_tool"}:
        assert "".join(session.text) == "    Second"
        assert any(event.get("new_message") is True for event in events if event["type"] == "delta")
    else:
        assert "".join(session.text).endswith("example is an example.")


@pytest.mark.parametrize("parts", [
    ("Error: Failed to get response from the AI model; retried 5 times ", "Last error: 502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times Last error:\n502 private",),
    ("Error: Failed to get response from the AI model; retried 5 times Last error:\t", "502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times Last error:\r", "\n502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times\n", "Last error: 502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times\r\n", "La", "st error: 502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times\r\n",
     "(total retry wait time: 2 seconds)\n", "Last error: 502 private"),
    ("Er", "ror: Failed to get response from the AI model; ", "retried 5 times Last error: 502 private"),
    ("Error: Execution failed: Failed to get response from the AI model; retried 5 times ",
     "(total retry wait time: 2 seconds) Last error: 502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times ", None, "Last error: 502 private"),
    ("Error: Failed to get response from the AI model; retried 5 times Last error: 5", "0", None, "2 private"),
    ("Error: Failed to get response from the AI model; retried 5 times Last error: 502", " ", "private"),
    ("Error: Failed to get response from the AI model; retried 5 times Last error: 502 pri", "vate"),
    ("    ", "indented answer"),
    ("Error: Failed to get response from the AI model; retried 5 times ", "and it worked."),
    ("Error: Failed to get response from the AI model; retried 5 times ", "I", " got a response."),
    ("Error: Failed to get response from the AI model; retried 5 times ", "I", " ", "got a response."),
    ("Error: Failed to get response from the AI model; retried 5 times ", "E", "verything worked."),
    ("\n", "Info: Response was interrupted due to a server error.",
     "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"),
    ("Info: Reconnecting · attempt 2 was unnecessary.",),
    ("Info: Response was interrupted due to a server error. That was the message.",),
    ("Error: ", "this is ordinary prose"),
    ("E",),
])
def test_copilot_retry_distinguishes_fragmented_failure_from_an_answer(tmp_path, parts):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in ("Info: Request failed due to a transient API error. Retrying...", *parts):
            if text is None:
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "usage_update", "used": 12, "size": 1000,
                }})
                continue
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if "private" in "".join(part for part in parts if part):
        with pytest.raises(AgentError, match="HTTP 502.*5 retries"):
            asyncio.run(session.request_prompt([]))
        expected = ["notice"]
        if None in parts:
            expected.append("usage")
        if any(part and part.startswith("Info: ") for part in parts):
            expected.append("notice")
        assert [event["type"] for event in events] == expected
        assert not session.text
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(parts)
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "".join(parts)


@pytest.mark.parametrize("mode", [
    "exhausted", "wrapped", "wrapped_alone", "recovered", "quoted", "untagged", "split",
    "retry_quote", "blank", "fallback", "tagged", "wrapped_blank", "wrapped_tagged_blank",
    "wrapped_detail", "wrapped_status", "wrapped_prefix", "fallback_blank", "truncated",
    "newline", "bundled_newline", "interrupted_line", "interrupted_split",
])
def test_copilot_exhaustion_is_not_a_completed_report(tmp_path, mode):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    retry = "Info: Request failed due to a transient API error. Retrying..."
    error = ("Error: Failed to get response from the AI model; retried 5 times "
             "(total retry wait time: 14.65 seconds) Last error: 502 Bad Gateway")
    if mode.startswith("wrapped"):
        error = error.replace("Error: ", "Error: Execution failed: ")
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        chunks = (retry, error if mode != "recovered" else "Reviewed successfully.")
        if mode == "wrapped_alone":
            chunks = (error,)
        if mode == "wrapped_detail":
            chunks = (error, " private")
        if mode == "wrapped_status":
            chunks = (error.split("502")[0] + "50", "2 Bad Gateway", " private")
        if mode == "wrapped_prefix":
            chunks = (error[:10], error[10:], " private")
        if mode in {"wrapped_blank", "wrapped_tagged_blank"}:
            chunks = (error, "\n")
        if mode == "retry_quote":
            chunks = (retry, error, " ", "is the quoted warning.")
        if mode == "blank":
            chunks = (retry, " \n", error, "\n")
        if mode == "fallback":
            chunks = ("Error: Execution failed: private-provider-detail", " private")
        if mode == "fallback_blank":
            chunks = (retry, "\n", "Error: Execution failed: private-provider-detail")
        if mode == "interrupted_split":
            chunks = ("Info: Resp", "onse was interrupted due to a server error.\nError: Execution failed: private-provider-detail")
        if mode == "interrupted_line":
            chunks = ("Info: Response was interrupted due to a server error.\nError: Execution failed: private-provider-detail",)
        if mode in {"newline", "bundled_newline"}:
            chunks = (retry, "\nError: Execution failed: private-provider-detail")
            if mode == "bundled_newline":
                chunks = ("\n".join(chunks),)
        if mode == "truncated":
            chunks = (retry, error.split("502")[0])
        if mode == "tagged":
            chunks = (retry, error, "Reviewed successfully.")
        if mode in {"untagged", "split"}:
            chunks = (error, " is the quoted warning.")
            if mode == "untagged":
                chunks = ("".join(chunks),)
        for index, text in enumerate(chunks):
            # Only an explicit answer frame distinguishes a quote from a raw
            # provider diagnostic immediately following a real retry notice.
            tagged = (mode == "quoted" or (mode == "retry_quote" and index > 0)
                      or (mode in {"tagged", "wrapped_tagged_blank"} and text == chunks[-1]))
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "messageId": "answer" if tagged else None,
                "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if mode in {"fallback", "fallback_blank", "truncated", "newline", "bundled_newline", "interrupted_line", "interrupted_split"}:
        with pytest.raises(AgentError, match="Copilot") as failure:
            asyncio.run(session.request_prompt([]))
        assert "private-provider-detail" not in str(failure.value)
        assert not any("private-provider-detail" in event.get("text", "") for event in events)
        assert [e["type"] for e in events] == ([] if mode == "fallback" else ["notice"])
        assert not session.text
    elif mode in {"exhausted", "blank"} or mode.startswith("wrapped"):
        with pytest.raises(AgentError, match="HTTP 502.*5 retries"):
            asyncio.run(session.request_prompt([]))
        expected = [] if mode.startswith("wrapped_") else ["notice"]
        assert [e["type"] for e in events] == expected and not session.text
    else:
        asyncio.run(session.request_prompt([]))
        expected = {"recovered": "Reviewed successfully.", "tagged": "Reviewed successfully.", "quoted": retry + error}
        assert "".join(e["text"] for e in events if e["type"] == "delta") == "".join(session.text)
        assert "".join(session.text) == expected.get(mode, error + " is the quoted warning.")


@pytest.mark.parametrize("boundary", ["thought", "tool", "message", "published"])
@pytest.mark.parametrize("split", ["header", "wrapper", "code", "two_digits", "status_family", "answer",
                                  "wrapped_answer", "wrapped_detail", "split_i_answer", "split_e_answer", "xml_answer"])
def test_copilot_interrupted_diagnostic(tmp_path, boundary, split, monkeypatch):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(kind, text, **extra):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **extra,
        }})

    async def request(*args, **kwargs):
        header = "Error: Failed to get response from the AI model; retried 5 times "
        wrapped = header.replace("Error: ", "Error: Execution failed: ")
        first, last = {
            "header": (header, "Last error: 502 private"),
            "wrapper": ("Error: Execution ", "failed: private"),
            "code": (header + "Last error: 5", "02 private"),
            "two_digits": (header + "Last error: 50", "2 private"),
            "status_family": (header + "Last error: 5", "xx private"),
            "xml_answer": (header + "Last error: 4", "XML is valid."),
            "answer": (header + "Last error: 5", "Clean answer"),
            "wrapped_answer": (wrapped, "Clean answer"),
            "wrapped_detail": ("Error: Execution failed: Failed to get response from the AI model", "; private outage"),
            "split_i_answer": (header + "Last error: 5", "I fixed it."),
            "split_e_answer": (header + "Last error: 50", "Everything passed."),
        }[split]
        if split == "wrapped_detail" and boundary in ("tool", "thought"):
            # These boundaries can start a new answer after an explicit error.
            last = "Clean answer"
        if split != "wrapped_detail":
            await update("agent_message_chunk", "Info: Request failed due to a transient API error. Retrying...")
        await update("agent_message_chunk", first)
        if boundary == "tool":
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "tool_call", "toolCallId": "t", "title": "Read", "kind": "read",
            }})
        elif boundary == "thought":
            await update("agent_thought_chunk", "Thinking")
        else:
            await update("agent_message_chunk", "Partial ", messageId="c")
            if boundary == "published":
                await session.retry_timer
        if split.startswith("split_"):
            await update("agent_message_chunk", last[0])
            last = last[1:]
        await update("agent_message_chunk", last)
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    wrapped = split in {"wrapped_answer", "wrapped_detail"}
    if (boundary in ("thought", "tool") if wrapped else split.endswith("answer")):
        asyncio.run(session.request_prompt([]))
        answer = {"split_i_answer": "I fixed it.", "split_e_answer": "Everything passed.", "xml_answer": "XML is valid."}
        prefix = "Partial " if boundary in ("message", "published") else ""
        assert "".join(session.text) == prefix + answer.get(split, "Clean answer")
    else:
        with pytest.raises(AgentError, match="Copilot" if wrapped or split in {"wrapper", "status_family"} else "HTTP 502"):
            asyncio.run(session.request_prompt([]))
    assert not any("private" in e.get("text", "") for e in events)


@pytest.mark.parametrize("notice", [
    "Info: Response was interrupted due to a server error.",
    "Info: Reconnecting · attempt 12",
])
def test_held_notice_preserves_streaming_and_tool_boundary(tmp_path, notice):
    async def run():
        session = Session("copilot", tmp_path, tmp_path, True, False, {})
        session.id = "qa"
        events = []

        async def emit(event):
            events.append(event)

        async def chunk(text, message=None):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                "messageId": message,
            }})

        session.emit = emit
        await chunk("Partial ", "a")
        await chunk(notice)
        await chunk("first", "a")
        assert [e["type"] for e in events] == ["delta", "notice", "delta"]
        assert "".join(session.text) == "Partial first"
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "tool_call", "toolCallId": "tool", "kind": "read", "title": "Read file",
        }})
        await chunk("second", "a")
        assert events[-1]["new_message"] is True
        assert "".join(session.text) == "second"

    asyncio.run(run())


@pytest.mark.parametrize("boundary", ["agent_thought_chunk", "tool_call"])
@pytest.mark.parametrize("case", ["prose", "indent", "end", "same_id", "new_answer", "after_progress",
                                  "new_answer_before_timer", "new_answer_after_timer"])
def test_copilot_keeps_activity_in_arrival_order(tmp_path, boundary, case, monkeypatch):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0.01)
    timing = case
    if case.startswith("new_answer"):
        case = "new_answer"
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(kind, text, **extra):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **extra,
        }})

    async def request(*args, **kwargs):
        await update("agent_message_chunk", "Checking that ", messageId="a")
        if case == "after_progress":
            await update("agent_thought_chunk", "Earlier")
        if case == "new_answer":
            await update("agent_message_chunk", "Info: Request failed due to a transient API error. Retrying...")
            await update("agent_message_chunk", "Error: Failed to get response from the AI model; retried 5 times ")
        else:
            await update("agent_message_chunk", " I" if case == "indent" else "I")
            if case == "same_id":
                await update("agent_message_chunk", " can", messageId="a")
        await update(boundary, "Thinking", toolCallId="t", title="Read")
        if timing == "new_answer_after_timer":
            await asyncio.sleep(0.1)
        if case != "end":
            await update("agent_message_chunk", "Answer", messageId="b" if case == "new_answer" else None)
        if timing == "new_answer_before_timer":
            await asyncio.sleep(0.1)
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    expected = {"indent": " I", "same_id": "I can", "new_answer": "", "after_progress": ""}
    assert "".join(session.message_texts["a"]) == "Checking that " + expected.get(case, "I")
    assert "".join(session.text) == ("Checking that I" if case == "end" else "Answer")
    assert [e["text"] for e in events if e.get("new_message")] == (
        [] if case == "end" else ["I", "Answer"] if case == "after_progress" else ["Answer"]
    )


@pytest.mark.parametrize("notice", [
    "Info: Response was interrupted due to a server error.",
    "Info: Reconnecting · attempt 12",
])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("tail", ["Clean answer", "Error: Execution failed: private"])
def test_copilot_held_notice_ends_at_a_line_break(tmp_path, notice, newline, tail):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in (notice, newline + tail):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if tail.startswith("Error"):
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert events == [{"type": "notice", "text": notice}]
    else:
        asyncio.run(session.request_prompt([]))
        assert events[0] == {"type": "notice", "text": notice}
        assert "".join(session.text).lstrip("\r\n") == tail


@pytest.mark.parametrize("notice", [
    "Info: Response was interrupted due to a server error.",
    "Info: Reconnecting · attempt 12",
    "Info: Request failed due to a transient API error. Retrying...",
])
def test_copilot_tagged_reply_inside_notice_keeps_diagnostic_private(tmp_path, notice):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        failure = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
        for text, identifier in [(notice[:9], None), ("Partial", "a"), (notice[9:], None), (failure, None)]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                "messageId": identifier,
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="HTTP 502"):
        asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == "Partial"
    assert [e["text"] for e in events if e["type"] == "notice"] == [notice]
    assert not any("private" in e.get("text", "") for e in events)


@pytest.mark.parametrize("failure", ["disconnect", "timeout", "cancel"])
@pytest.mark.parametrize("prefix", ["I", "Error: Execution failed: Failed to get response from the AI model; retried 5 times "])
def test_interrupted_copilot_prompt_preserves_activity(tmp_path, failure, prefix):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(event_type, **extra):
        await session.notify("session/update", {"sessionId": session.id, "update": {"sessionUpdate": event_type, **extra}})

    async def request(*args, **kwargs):
        await send("agent_message_chunk", content={"type": "text", "text": prefix})
        await send("tool_call", toolCallId="t", kind="read", title="Read", status="in_progress")
        await send("tool_call_update", toolCallId="t", status="completed")
        await send("agent_message_chunk", messageId="answer", content={"type": "text", "text": "Partial"})
        if failure == "timeout":
            raise TimeoutError
        if failure == "cancel":
            raise asyncio.CancelledError("Cancelled")
        raise AgentError("Disconnected")

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    expected = {"disconnect": "Disconnected", "timeout": "stopped reporting", "cancel": "Cancelled"}
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else AgentError, match=expected[failure]):
        asyncio.run(session.request_prompt([]))
    assert [e["text"] if e["type"] == "delta" else e["type"] for e in events] == ["tool", "tool", "Partial"]
    assert "Execution failed" not in str(events)


@pytest.mark.parametrize("failed_emit", ["preview", "reasoning"])
@pytest.mark.parametrize("cancel", [False, True])
def test_failed_retry_timer_does_not_replace_cancellation(tmp_path, monkeypatch, failed_emit, cancel):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        if event.get("_retry_preview") or event["type"] == failed_emit:
            raise RuntimeError("Failed to publish activity")
        events.append(event)

    async def request(*args, **kwargs):
        for kind, text, mid in [("agent_message_chunk", "I", None), ("agent_thought_chunk", "Thinking", None),
                                ("agent_message_chunk", "Partial", "answer")]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": kind, "messageId": mid, "content": {"type": "text", "text": text},
            }})
        await asyncio.wait([session.retry_timer])
        if cancel:
            raise asyncio.CancelledError("Original cancellation")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if cancel:
        with pytest.raises(asyncio.CancelledError, match="Original cancellation"):
            asyncio.run(session.request_prompt([]))
        assert [e["text"] for e in events if e["type"] == "delta"] == ["Partial"]
        assert "".join(session.text) == "Partial"
    else:
        with pytest.raises(RuntimeError, match="Failed to publish activity"):
            asyncio.run(session.request_prompt([]))


@pytest.mark.parametrize("order", ["prose", "skill_first", "skill_last", "skill_prose", "tools", "login", "unknown",
                                  "repeated", "multiple"])
@pytest.mark.parametrize("delivery", ["next", "together", "split"])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_bundled_copilot_retry_keeps_later_failure_private(tmp_path, order, delivery, ending):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    notice = "Info: Response was interrupted due to a server error."
    warning = ("Warning: 7 of 36 skills exceeded the 15,000-character skill prompt budget and were "
               "partially or completely redacted. Set SKILL_CHAR_BUDGET to adjust (too many skills "
               "can degrade model performance).")
    lines = {"prose": [notice, "Partial answer"], "skill_first": [warning, notice],
             "skill_last": [notice, warning], "skill_prose": [warning, "Partial answer", notice],
             "repeated": [notice, "Partial answer", notice],
             "multiple": [notice, "Partial answer", notice, "More", notice],
             "tools": ["Info: Disabled tools: x", "Partial answer", notice],
             "login": ["Warning: Run /login again to use Connectors.", "Partial answer", notice],
             "unknown": ["Info: Unknown tool name in the tool allowlist: x", "Partial answer", notice]}[order]
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        failure = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
        body = ending.join(lines)
        chunks = [body, failure]
        if delivery == "together":
            chunks = [body + ending + failure]
        elif delivery == "split":
            cut = body.index(notice) + 10
            chunks = [body[:cut], body[cut:], failure]
        for text in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="HTTP 502"):
        asyncio.run(session.request_prompt([]))
    expected = "Partial answer" if "Partial answer" in lines else ""
    if order == "multiple":
        expected += ending + "More"
    assert "".join(session.text) == expected
    assert [e["text"] for e in events] == [ending + s if s == "More" else s for s in lines]
    assert [e["type"] for e in events] == [
        "delta" if line in {"Partial answer", "More"} else "notice" for line in lines
    ]


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("case", ["retry", "budget", "login", "example", "setup"])
def test_bundled_copilot_notices_keep_answer(tmp_path, ending, case):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    retry = "Info: Request failed due to a transient API error. Retrying..."
    warning = ("Warning: 7 of 36 skills exceeded the 15,000-character skill prompt budget and were "
               "partially or completely redacted. Set SKILL_CHAR_BUDGET to adjust (too many skills "
               "can degrade model performance).")
    setup = "Warning: Run /login again to use Connectors." if case == "login" else "Info: Disabled tools: x"
    lines = [setup, warning, "Clean"]
    answer, notices = "Clean", [setup, warning]
    if case == "retry":
        lines = [retry, "Partial", retry, "Clean"]
        answer, notices = "Partial" + ending + "Clean", [retry, retry]
    elif case == "setup":
        lines, notices = [setup, "Clean"], [setup]
    elif case == "example":
        lines = [retry, "Example", "~~~", retry, "~~~", "Clean"]
        answer, notices = ending.join(lines[1:]), [retry]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": ending.join(lines)},
        }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == answer
    assert [e["text"] for e in events if e["type"] == "notice"] == notices
    assert "".join(e["text"] for e in events if e["type"] == "delta") == answer


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("indent", ["", "  ", "\t", " \t "])
def test_copilot_split_notice_after_prose_preserves_text_and_redacts_errors(tmp_path, ending, indent):
    notice = "Info: Request failed due to a transient API error. Retrying..."
    error = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"

    async def attempt(first, last, expected, *more):
        session = Session("copilot", tmp_path, tmp_path, True, False, {})
        session.id = "qa"
        events = []

        async def emit(event):
            events.append(event)

        async def request(*args, **kwargs):
            for text in ("Partial answer" + ending + indent + first, last, *more):
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                }})
            return {"stopReason": "end_turn"}

        session.emit = emit
        session.conn = SimpleNamespace(request=request, prompt_open=True)
        if expected is None:
            with pytest.raises(AgentError, match="HTTP 502"):
                await session.request_prompt([])
            assert [event["text"] for event in events] == ["Partial answer", notice]
        else:
            await session.request_prompt([])
            assert "".join(session.text) == "Partial answer" + ending + expected
        assert "private" not in str(events)

    async def exercise():
        for split in range(1, len(notice) + 1):
            await attempt(notice[:split], notice[split:] + ending + error, None)
        for split in range(1, len(notice) + 1):
            await attempt(notice[:split], notice[split:] + ending + "After", "After")
        await attempt(notice + ending + "After", "!", "After!")
        await attempt("Inf", notice[3:], "After", ending + "After")
        await attempt("Inf", notice[3:], "After", ending, "After")
        await attempt(notice, "After", "After")
        await attempt(notice, error, None)
        await attempt(notice + ending + indent + error, "", None)
        await attempt("I", " agree.", indent + "I agree.")
        await attempt("Info: ", "Example", indent + "Info: Example")

    asyncio.run(exercise())


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("case", ["thought", "terminal", "wrapped", "split", "plain", "early", "example", "leading", "leading_wrapped", "notice_last", "notice_between",
                                  "info", "warning", "error_heading", "error_line", "manual", "manual_line", "adjacent", "adjacent_line",
                                  "numeric", "numeric_line", "numeric_split", "numeric_suffix",
                                  "first_retry", "first_retry_line", "first_retry_split", "first_retry_full"])
def test_copilot_replays_activity_before_bundled_prose_and_checks_later_lines(tmp_path, case, ending):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    notice = "Info: Request failed due to a transient API error. Retrying..."
    if case.startswith("first_retry"):
        notice = "Info: Reconnecting · attempt 1"
    heading = "Error: Failed to get response from the AI model; retried 5 times"
    answer = {"info": "Info: Test report", "warning": "Warning: Expected delay",
              "first_retry": heading, "first_retry_line": "Report" + ending + heading,
              "first_retry_split": heading, "first_retry_full": heading + " Last error: 502 example",
              "numeric": "Error: Failed to get response from the AI model; retried 5 times and it worked.",
              "numeric_line": "Report" + ending + "Error: Failed to get response from the AI model; retried 5 times and it worked.",
              "numeric_split": "Error: Failed to get response from the AI model; retried 5 times and it worked.",
              "numeric_suffix": "Error: Failed to get response from the AI model; retried 50 times yesterday.",
              "manual": "Error: Failed to get response from the AI model; retried manually.",
              "manual_line": "Report" + ending + "Error: Failed to get response from the AI model; retried manually.",
              "adjacent": "Error: Execution failed:example", "adjacent_line": "Report" + ending + "Error: Execution failed:example",
              "error_heading": "Error: File missing", "error_line": "Report" + ending + "Error: File missing"}.get(
                  case, "Partial answer in progress")

    async def emit(event):
        events.append(event)

    async def send(kind, text):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        if case == "thought":
            await send("agent_message_chunk", notice[:7])
            await send("agent_thought_chunk", "Thinking")
            await send("agent_message_chunk", notice[7:] + ending + answer)
        else:
            error = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
            if case in {"wrapped", "leading_wrapped"}:
                error = "Error: Execution failed: private"
            if case == "plain":
                error = "Error: Failed to get response from the AI model; retried manually."
            frame = ending.join([notice, answer, error])
            if case.startswith("leading"):
                await send("agent_message_chunk", notice)
                await send("agent_message_chunk", error + ending + "E")
                await send("agent_message_chunk", "xample")
            elif case in {"notice_last", "error_line", "error_heading", "manual_line", "adjacent_line", "numeric_line", "first_retry_line"}:
                await send("agent_message_chunk", ending.join([answer, notice]))
                await send("agent_message_chunk", error)
            elif case == "first_retry_split":
                await send("agent_message_chunk", answer + ending + notice[:12])
                await send("agent_message_chunk", notice[12:] + ending + error)
            elif case == "numeric_split":
                await send("agent_message_chunk", answer.partition("and it")[0])
                await send("agent_message_chunk", ending.join(["and it worked.", notice, error]))
            elif case in ("notice_between", "info", "warning", "manual", "adjacent", "numeric", "numeric_suffix", "first_retry", "first_retry_full"):
                await send("agent_message_chunk", ending.join([answer, notice, error]))
            elif case in {"early", "example"}:
                await send("agent_message_chunk", ending.join([notice, answer, "E"]))
                await send("agent_message_chunk", error[1:] if case == "early" else "xample text")
            elif case == "split":
                await send("agent_message_chunk", frame[:-11])
                await send("agent_message_chunk", frame[-11:])
            else:
                await send("agent_message_chunk", frame)
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case in ("plain", "thought", "example"):
        asyncio.run(session.request_prompt([]))
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    if case.startswith("leading"):
        assert not session.text
    elif case == "example":
        assert "".join(session.text) == answer + ending + "Example text"
    elif case == "plain":
        assert "".join(session.text).endswith("retried manually.")
    else:
        assert "".join(session.text) == answer
    if case == "thought":
        assert [e["type"] for e in events] == ["notice", "reasoning", "delta"]
    assert "private" not in str(events)


@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize("opener", ["same", "earlier"])
@pytest.mark.parametrize("tail", ["trace", "wrapped", "generic", "separate", "after", "open", "open_generic"])
def test_embedded_retry_log_keeps_notice_until_next_frame_closes_fence(tmp_path, prior, opener, tail):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    notice = "Info: Request failed due to a transient API error. Retrying..."
    example = "Error: Execution failed: example"
    if tail in {"generic", "open_generic"}:
        example = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 example"
    start = "Example:\n~~~text\n"
    log = notice if opener == "same" else "trace\n" + notice
    log += "\ntrace" if tail in {"trace", "separate"} else "\n" + example
    parts = [start + log] if opener == "same" else [start, log]
    close = "\n~~~\nExplanation."
    if tail == "separate":
        parts.append("Error: Execution failed: private")
    if not tail.startswith("open"):
        parts.append(close)
    if tail == "after":
        parts.append("Error: Execution failed: private")

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for part in ([notice] if prior else []) + parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if tail in {"separate", "after", "open", "open_generic"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
    if tail.startswith("open"):
        assert example not in str(events)
    else:
        assert "".join(session.text) == start + log + ("" if tail == "separate" else close)
    assert sum(e["type"] == "notice" for e in events) == int(prior)


@pytest.mark.parametrize("indent", ["  ", "\t", " \t "])
@pytest.mark.parametrize("separator", ["\n", "\r\n"])
@pytest.mark.parametrize("split", [None, 1, 24])
@pytest.mark.parametrize("retry", [False, True])
def test_indented_retry_diagnostic_after_prose(tmp_path, indent, separator, split, retry):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    error = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 " + "private" * 40
    start = "Partial" + separator + indent
    parts = [start + error[:split]]
    if split:
        parts.append(error[split:])
    if retry:
        parts.insert(0, "Info: Request failed due to a transient API error. Retrying...")

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for part in parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if retry:
        with pytest.raises(AgentError, match="HTTP 502"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Partial"
        assert "private" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == start + error


def test_ordinary_error_lines_do_not_copy_every_remaining_suffix():
    from chaathans.copilot_adapter import embedded_retry_failure

    class Frame(str):
        copied = 0

        def __getitem__(self, key):
            value = super().__getitem__(key)
            if isinstance(key, slice):
                self.copied += len(value)
            return value

    frame = Frame("Sample log\n" + "Error: file not found\n" * 1000)
    assert embedded_retry_failure(frame, retrying=True) is None
    assert frame.copied < 3 * len(frame)


@pytest.mark.parametrize("indent", ["    ", "\t"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_embedded_indented_log_is_not_a_provider_failure(tmp_path, indent, newline):
    from chaathans.copilot_adapter import RETRY_NOTICE

    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    line = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 example"
    answer = newline.join(["Example:", "", indent + RETRY_NOTICE, indent + line, "", "Explanation."])

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": answer},
        }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == answer
    assert all(event["type"] == "delta" for event in events)


@pytest.mark.parametrize("indent", [" ", "  ", "   ", "    ", "\t"])
@pytest.mark.parametrize("case", ["plain", "crlf", "split", "colon", "detail", "no_space", "tagged", "embedded",
                                  "characters", "no_notice", "prose", "prose_split", "prose_no_notice"])
def test_standalone_indented_execution_error_after_retry(tmp_path, indent, case):
    from chaathans.copilot_adapter import EXECUTION_HEADER, RETRY_NOTICE

    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    failure = indent in (" ", "  ", "   ") and case in {
        "plain", "crlf", "split", "colon", "detail", "no_notice", "prose", "prose_split", "prose_no_notice",
    }
    line = indent + EXECUTION_HEADER + ("" if case == "no_space" else " ") + ("private" if failure else "example")
    parts = [line]
    if case == "crlf":
        parts = ["\r\n" + line]
    elif case == "split":
        parts = [indent + "Er", line[len(indent) + 2:]]
    elif case == "colon":
        parts = [indent + EXECUTION_HEADER, "private" if failure else "example"]
    elif case == "detail":
        parts = [line + "\nError: Execution failed: private"] if failure else [line + "\nmore"]
    elif case.startswith("prose"):
        parts = ["Partial\n" + line]
        if case == "prose_split":
            parts = ["Partial\n" + indent + "Er", line[len(indent) + 2:]]
    elif case in {"embedded", "characters"}:
        example = "~~~log\n" + line + "\n~~~"
        parts = list(example) if case == "characters" else [example]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for part in ([] if case.endswith("no_notice") else [RETRY_NOTICE]) + parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
                "messageId": "example" if case == "tagged" and part != RETRY_NOTICE else None,
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if failure:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
        assert "".join(session.text) == ("Partial" if case.startswith("prose") else "")
        assert sum(event["type"] == "notice" for event in events) == int(not case.endswith("no_notice"))
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(parts)


@pytest.mark.parametrize("indent", ["    ", "\t"])
@pytest.mark.parametrize("line", [
    "Error: Execution failed: timeout",
    "Error: Failed to get response from the AI model; retried 5 times Last error: 502 example",
    "Info: Request failed due to a transient API error. Retrying...",
])
@pytest.mark.parametrize("mode", ["characters", "separate", "split"])
@pytest.mark.parametrize("thought", [False, True])
def test_indented_first_line_after_retry(tmp_path, indent, line, mode, thought):
    from chaathans.copilot_adapter import RETRY_NOTICE

    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    parts = list(line) if mode == "characters" else [line] if mode == "separate" else [line[:12], line[12:]]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": RETRY_NOTICE},
        }})
        if thought:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Thinking"},
            }})
        for text in [*indent, *parts]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    activity = ["notice", "reasoning"] if thought else ["notice"]
    if mode == "characters":
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == indent + line
    elif line == RETRY_NOTICE:
        asyncio.run(session.request_prompt([]))
        assert [event["type"] for event in events] == [*activity, "notice"]
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert [event["type"] for event in events] == activity


@pytest.mark.parametrize("case", ["plain", "generic", "quote", "after", "open", "partial_quote"])
@pytest.mark.parametrize("split", [0, 1, 11, 25])
def test_copilot_embedded_execution_error_without_notice(tmp_path, case, split):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    error = "Error: Execution failed: private"
    if case == "generic":
        error = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 example"
    prefix = "Partial output"
    if case in {"quote", "open", "partial_quote"}:
        prefix += "\r\n~~~log\r\ncode"
    if case == "after":
        prefix += "\r\n~~~log\r\nError: Execution failed: example\r\n~~~"
    parts = [prefix + "\r\n" + (error[:split] if split else error)]
    if case == "partial_quote":
        parts = ["Partial output\r\n~~~log\r\n", parts[0].split("~~~log\r\n")[1]]
    if split:
        parts.append(error[split:])
    if case in {"quote", "partial_quote"}:
        parts.append("\r\n~~~\r\nExplanation")

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for part in parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case in {"plain", "after", "open"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == prefix
        assert "private" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(parts)


@pytest.mark.parametrize("marker", ["~~~", "```", "````"])
@pytest.mark.parametrize("case", ["closed", "unclosed", "mismatched", "after", "nested_error",
                                 "quoted_notice", "standalone", "characters"])
@pytest.mark.parametrize("split", [False, True])
def test_copilot_embedded_error_respects_complete_code_fences(tmp_path, marker, case, split):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    quoted = "Error: Execution failed: example"
    prose = f"Example:\r\n{marker}text\r\n{quoted}"
    quoted_log = case in {"quoted_notice", "standalone", "characters"}
    if quoted_log:
        prose = f"{marker}text\r\nInfo: Request failed due to a transient API error. Retrying...\r\n{quoted}"
    if case in {"closed", "after"} or quoted_log:
        prose += f"\r\n{marker}\r\nExplanation."
    if case == "mismatched":
        prose += "\r\n" + ("```" if marker.startswith("~") else "~~~")
    error = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
    text = prose
    if case == "after":
        text += "\r\n" + error
    if case == "nested_error":
        text = error + "\nError: Execution failed: private"

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        parts = text.splitlines(keepends=True) if split and case != "nested_error" else [text]
        if split and case == "quoted_notice":
            parts = ["".join(parts[:2]), "".join(parts[2:])]
        if split and case == "characters":
            parts = list(text)
        if case not in {"standalone", "characters"}:
            parts.insert(0, "Info: Request failed due to a transient API error. Retrying...")
        for part in parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    # A provider error in its own untagged frame outranks a quotation,
    # even when a closing marker follows. One-frame examples stay intact.
    separate_error = split and case in {"closed", "after", "standalone", "quoted_notice"}
    if (case == "closed" or quoted_log) and not separate_error:
        asyncio.run(session.request_prompt([]))
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    if separate_error:
        assert quoted not in str(events)
        assert quoted not in "".join(session.text)
    elif case in {"closed", "after"} or quoted_log:
        # A separator already streamed with the preceding prose is preserved.
        assert "".join(session.text) == prose + ("\r\n" if split and case == "after" else "")
    assert "private" not in str(events)


@pytest.mark.parametrize("marker,cut", [("~~~", 1), ("````", 2), ("~~~~~", 3)])
@pytest.mark.parametrize("log", ["error", "notice", "split_header"])
@pytest.mark.parametrize("suffix", ["answer", "failure", "retry"])
def test_split_fence_opener_keeps_text_after_quoted_diagnostic(tmp_path, marker, cut, log, suffix):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    notice = "Info: Request failed due to a transient API error. Retrying..."
    example = "Error: Execution failed: example"
    if log == "notice":
        example = notice + "\n" + example
    quoted = f"{marker}\n{example}\n{marker}\n"
    tail = {
        "answer": "Done",
        "failure": "Error: Execution failed: private",
        "retry": notice + "\nError: Failed to get response from the AI model; retried 5 times Last error: 502 private",
    }[suffix]
    chunks = [quoted[:cut], quoted[cut:] + tail]
    if log == "split_header":
        split = quoted.index("failed")
        chunks[1:] = [quoted[cut:split], quoted[split:] + tail]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for chunk in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if suffix == "answer":
        asyncio.run(session.request_prompt([]))
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == quoted + (tail if suffix == "answer" else "")
    assert sum(event["type"] == "notice" for event in events) == int(suffix == "retry")
    assert "private" not in str(events)


@pytest.mark.parametrize("prefix,indent,marker", [
    ("", "", "~~~"),
    ("1. ", "   ", "~~~"),
    ("123. ", "     ", "~~~"),
    ("   12) ", "       ", "````"),
    ("    ", "    ", "```"),
    ("> - ", ">   ", "~~~~"),
])
@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("prior", [False, True])
def test_retry_after_each_split_of_a_fence_opener(tmp_path, prefix, indent, marker, separator, prior):
    notice = "Info: Request failed due to a transient API error. Retrying..."
    failure = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
    opener = prefix + marker + "text"
    quoted = separator.join([opener, indent + "Error: Execution failed: example", indent + marker, ""])

    async def attempt(cut, tail):
        session = Session("copilot", tmp_path, tmp_path, True, False, {})
        session.id = "qa"
        events = []

        async def emit(event):
            events.append(event)

        async def request(*args, **kwargs):
            chunks = [quoted[:cut], quoted[cut:] + tail]
            for chunk in ([notice] if prior else []) + chunks:
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk},
                }})
            return {"stopReason": "end_turn"}

        session.emit = emit
        session.conn = SimpleNamespace(request=request, prompt_open=True)
        if tail == "Done":
            await session.request_prompt([])
            assert "".join(session.text) == quoted + tail
        else:
            with pytest.raises(AgentError, match="HTTP 502"):
                await session.request_prompt([])
            assert "".join(session.text).rstrip() == quoted.rstrip()
            assert "private" not in str(events)

    async def run():
        # Leave part of the opening line with the example. A frame starting
        # with the diagnostic itself is a separate provider failure.
        for cut in range(len(opener)):
            await attempt(cut, notice + separator + failure)
            await attempt(cut, "Done")

    asyncio.run(run())


@pytest.mark.parametrize("prefix", ["", "\n", "\r\n"])
@pytest.mark.parametrize("mode", ["alone", "notice", "leading_newline", "with_closer", "split_header", "split_closer"])
@pytest.mark.parametrize("error", ["Error: Execution failed: private",
                                   "Error: Failed to get response from the AI model; retried 5 times",
                                     "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private\nE",
                                     "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private\nError: Execution failed: more",
                                   "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"])
def test_separate_provider_error_wins_over_a_later_closing_fence(tmp_path, prefix, mode, error):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        chunks = ["~~~python\nprint(1)" + prefix]
        if mode == "notice":
            chunks.append("Info: Request failed due to a transient API error. Retrying...")
        if mode == "with_closer":
            chunks.append(error + "\n~~~")
        elif mode == "split_header":
            chunks.extend([error[:12], error[12:], "\n~~~"])
        elif mode == "split_closer":
            chunks.extend([error, "\r", "\n~", "~~"])
        else:
            chunks.extend([("\n" if mode == "leading_newline" else "") + error, "\n~~~"])
        for part in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == "~~~python\nprint(1)" + prefix
    assert "Failed to get response" not in str(events)
    assert "private" not in str(events)


@pytest.mark.parametrize("tail", [
    None, "", " ", " retr", " retried", " retried ", " retried 5", " retried 5 ", " retried 5 t",
    " retried 5 tim", " retried 5 time", " retried 5 times L", " retried 5 times\n", " retried 5 times\r\n",
    " \n", " retr\r\n",
])
@pytest.mark.parametrize("start", ["", "Partial answer\n"])
def test_copilot_truncated_retry_header_is_not_an_answer(tmp_path, start, tail):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in ("Info: Request failed due to a transient API error. Retrying...",
                     start + "Error: Failed to get response from the AI model", "" if tail is None else ";" + tail):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == start.rstrip()
    assert "Failed to get response" not in str(events)


@pytest.mark.parametrize("fenced", [False, True])
@pytest.mark.parametrize("next_frame", ["notice", "split_notice", "interrupt", "error", "split_error", "later_text", "new_id",
                                      "notice_error", "I_error", "E_error", "I_split_error", "E_split_error",
                                      "I_blank_error", "E_blank_error", "notice_blank_error", "I_attached_error"])
def test_copilot_diagnostic_after_truncated_header_does_not_publish_it(tmp_path, fenced, next_frame):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    notice = "Info: Request failed due to a transient API error. Retrying..."
    opening = "~~~text\n" if fenced else ""

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        frame = notice
        if next_frame == "interrupt":
            frame = "Info: Response was interrupted due to a server error."
        elif next_frame.endswith("error"):
            frame = "Error: Execution failed: private"
        parts = [opening or notice, "Error: Failed to get response from the AI model; retried 5 times"]
        if next_frame.endswith("_error") and next_frame != "split_error":
            parts.append("Info: Reconnecting · attempt " if next_frame.startswith("notice") else next_frame[0])
            if "blank" in next_frame:
                parts.extend(["\r", "\n"])
            if "attached" in next_frame:
                parts[-1] += "\n"
        parts.extend([frame[:1], frame[1:]] if "split" in next_frame else [frame])
        if next_frame in {"later_text", "new_id"}:
            parts.append("Follow-up")
        for text in parts:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                "messageId": "new" if next_frame == "new_id" and text == "Follow-up" else None,
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if next_frame == "new_id":
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Follow-up"
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == opening
    assert "Failed to get response" not in str(events)
    assert "private" not in str(events)


@pytest.mark.parametrize("prefix", ["I", "Info: Reconnecting · attempt ", "E", "Error: Exec"])
@pytest.mark.parametrize("resume_error", [False, True])
def test_copilot_truncated_followup_does_not_prefix_a_new_answer(tmp_path, prefix, resume_error):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(text, kind="agent_message_chunk"):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        await send("Info: Request failed due to a transient API error. Retrying...")
        await send("Error: Failed to get response from the AI model; retried 5 times")
        await send(prefix)
        await send("Thinking", "agent_thought_chunk")
        if resume_error:
            await send("Error: Execution failed: private".removeprefix(prefix))
        else:
            await send("Clean answer")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if resume_error:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Clean answer"
    assert "private" not in str(events)


@pytest.mark.parametrize("activity", ["tool_call", "agent_thought_chunk"])
@pytest.mark.parametrize("status", ["502", "502 ", "502\r\n", " 502", "\r\n502", "  ",
                                    "5x", "5xx", "4XX ", "\r\n4X", "5xx\r\n", "50x", "502:", "502: ", "502\u00a0",
                                    "HTTP 502", "HTTP 5xx:", "502 -"])
@pytest.mark.parametrize("recovery", ["none", "new_id", "later_activity"])
def test_copilot_activity_inside_status_does_not_release_detail(tmp_path, activity, status, recovery):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(event_type, **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": event_type, **fields,
        }})

    async def chunk(text, message=None):
        await send("agent_message_chunk", messageId=message, content={"type": "text", "text": text})

    async def request(*args, **kwargs):
        await chunk("Info: Request failed due to a transient API error. Retrying...")
        await chunk("Error: Failed to get response from the AI model; retried 5 times Last error: " + status)
        if activity == "tool_call":
            await send(activity, toolCallId="tool", title="Read", kind="read")
        else:
            await send(activity, content={"type": "text", "text": "Thinking"})
        if recovery == "new_id":
            await chunk("Clean answer", "new")
        else:
            remainder = "x" if status.strip().lower() in {"4x", "5x"} else ""
            await chunk(remainder + " private" if status.strip() else "502 private")
            await chunk(" detail")
            if recovery == "later_activity":
                await send("agent_thought_chunk", content={"type": "text", "text": "Trying again"})
                await chunk("Clean answer")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if recovery == "none":
        with pytest.raises(AgentError, match="Copilot" if "x" in status.lower() else "HTTP 502") as failure:
            asyncio.run(session.request_prompt([]))
        if "x" in status.lower():
            assert "HTTP" not in str(failure.value)
        assert not session.text
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Clean answer"
    assert "private" not in str(events) and " detail" not in str(events)


@pytest.mark.parametrize("prior", [False, True])
@pytest.mark.parametrize("separator", ["\n", "\r\n", "\r", "\n  "])
@pytest.mark.parametrize("tail", ["\n", "\r\n", "\n \r\n\t"])
@pytest.mark.parametrize("diagnostic", [
    "Error: Execution failed: ",
    "Error: Failed to get response from the AI model; retried 5 times Last error: 502",
])
def test_trailing_line_break_does_not_complete_another_diagnostic(tmp_path, prior, separator, tail, diagnostic):
    frames = ["Error: Execution failed: earlier"] if prior else []
    frames.append("Error: Execution failed: first" + separator + diagnostic + tail)
    check_followup_detail(tmp_path, frames, "private", False)


@pytest.mark.parametrize("parts", [
    ["Error: Execution failed:"],
    ["Error: Execution ", "failed:"],
    ["Error: Execution failed:\nprivate"],
    ["Error: Execution failed:", "\r\n", "private"],
    ["Error: Execution failed:", "private"],
    ["Error: Execution failed:\tprivate"],
    ["Error: Execution failed:\u00a0private"],
    ["Error: Execution failed:\nprivate\nError: Execution failed: more"],
])
@pytest.mark.parametrize("prefix", ["", "Partial\n"])
def test_execution_header_can_end_at_the_colon(tmp_path, parts, prefix):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in [prefix + parts[0], *parts[1:]]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot") as failure:
        asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == prefix.rstrip()
    assert "private" not in str(events) and "private" not in str(failure.value)


@pytest.mark.parametrize("parts", [["Error: Execution failed:"], ["Error: Execution ", "failed:"]])
def test_bare_execution_header_before_activity_still_needs_detail(tmp_path, parts):
    check_followup_detail(tmp_path, parts, "private", False)


@pytest.mark.parametrize("separator", [" ", "\r\n", "\t", "\u00a0"])
@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("prior", [False, True])
def test_copilot_blank_execution_header_still_needs_detail(tmp_path, separator, split, prior):
    wrapper = "Error: Execution failed: "
    parts = [wrapper, separator] if split else [wrapper + separator]
    if prior:
        parts.insert(0, wrapper + "first")
    check_followup_detail(tmp_path, parts, "private", False)


@pytest.mark.parametrize("prefix,tail", [
    (["Error: Execution failed: "], "private"),
    (["Error: Execution failed:\n"], "private"),
    (["Error: Execution failed: one\nError: Execution failed: "], "private"),
    (["Error: Execution "], "failed: private"),
    (["Error: Execution ", "failed: "], "private"),
    (["Error: Failed to get response from the AI model; retried 5 times Last error: 502"], " private"),
    (["Error: Failed to get response from the AI model; retried ", "5 times Last error: 50"], "2 private"),
    (["Error: Failed to get response from the AI model; retried 5 times Last error: 502", ":", " "], "private"),
    (["Error: Failed to get response from the AI model; retried 5 times Last error: HT", "TP 502", " -"], "private"),
])
@pytest.mark.parametrize("recover", [False, True])
def test_copilot_activity_during_a_second_diagnostic(tmp_path, prefix, tail, recover):
    frames = [] if "\n" in prefix[0] else ["Error: Execution failed: first diagnostic"]
    if "Execution" not in prefix[0]:
        frames.append("Info: Request failed due to a transient API error. Retrying...")
    check_followup_detail(tmp_path, frames + prefix, tail, recover)


@pytest.mark.parametrize("recover", [False, True])
@pytest.mark.parametrize("start", ["~~~\n", "Error: Execution failed: first\n"])
@pytest.mark.parametrize("parts,tail", [
    (["Error: Execution failed: "], "private"),
    (["Error: Failed to get response from the AI model; retried 5 times Last error: 502 "], "private"),
    (["E"], "rror: Execution failed: private"),
    (["Error: ", "E"], "xecution failed: private"),
    (["Error: ", "E"], "rror: Execution failed: private"),
    (["Error: ", "E", "xecution failed: "], "private"),
    (["Error: ", "E", "rror: Execution failed: "], "private"),
])
def test_copilot_fresh_diagnostic_after_an_empty_wrapper(tmp_path, start, parts, tail, recover):
    check_followup_detail(tmp_path, [start + "Error: Execution failed: ", *parts], tail, recover)


@pytest.mark.parametrize("recover", [False, True])
@pytest.mark.parametrize("status", ["", " Last error: 5", " Last error: 50"])
@pytest.mark.parametrize("split", [0, 1, 9])
@pytest.mark.parametrize("second", [
    "Error: Execution failed:",
    "Error: Failed to get response from the AI model; retried 5 times Last error: 502",
])
def test_new_error_after_truncated_response_still_needs_detail(tmp_path, recover, status, split, second):
    frames = ["Info: Request failed due to a transient API error. Retrying...",
              "Error: Failed to get response from the AI model; retried 5 times" + status]
    frames.extend([second[:split], second[split:]] if split else [second])
    check_followup_detail(tmp_path, frames, "private", recover)


def check_followup_detail(tmp_path, frames, tail, recover):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(text, kind="agent_message_chunk"):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        for part in frames:
            await send(part)
        await send("Checking", "agent_thought_chunk")
        await send(tail)
        if recover:
            await send("Retrying", "agent_thought_chunk")
            await send("Clean answer")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if recover:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Clean answer"
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    assert "private" not in str(events) and "first diagnostic" not in str(events)


@pytest.mark.parametrize("activity", ["tool_call", "agent_thought_chunk"])
@pytest.mark.parametrize("status,tail", [
    ("5xx", " private"), ("502", " private"), ("5x", "x private"), ("5", "02 private"),
    ("502 private", ""), ("5xx private", ""), ("5", ""),
    ("E", "rror: Failed to get response from the AI model; retried 5 times"),
    ("Err", "or: Execution failed: "),
    ("Error: ", "Failed to get response from the AI model; retried 5 times Last error: 5"),
    ("E", "rror: Execution failed: private"),
])
@pytest.mark.parametrize("published", [False, True])
def test_prior_prompt_id_cannot_recover_a_failure_after_activity(tmp_path, monkeypatch, activity, status, tail, published):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(text, frame="agent_message_chunk", **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": frame, "content": {"type": "text", "text": text}, **fields,
        }})

    async def request(*args, **kwargs):
        await send("Info: Request failed due to a transient API error. Retrying...")
        header = "Error: Failed to get response from the AI model; retried 5 times Last error: "
        await send(status if status.startswith("E") else header + status)
        if activity == "tool_call":
            await send("", activity, toolCallId="tool", kind="read", title="Read")
        else:
            await send("Thinking", activity)
        await send("!", messageId="old")
        if published and session.retry_timer:
            await session.retry_timer
        if tail:
            await send(tail)
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    session.prior_message_ids.add("old")
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert not session.text
    assert not any(e["type"] == "delta" for e in events)


@pytest.mark.parametrize("first", ["5", "50"])
def test_whitespace_id_cannot_release_copilot_provider_detail(tmp_path, first):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text, mid in [
            ("Info: Request failed due to a transient API error. Retrying...", None),
            ("Error: Failed to get response from the AI model; retried 5 times Last error: " + first, None),
            ("    ", "c"), (" private provider detail", None),
        ]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert not session.text
    assert "private" not in str(events)


@pytest.mark.parametrize("case", ["text", "fragment", "diagnostic", "bundled", "error"])
def test_copilot_ambiguous_prefix_does_not_hide_live_events(tmp_path, monkeypatch, case):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0.01, raising=False)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(kind, text, **extra):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **extra,
        }})

    async def request(*args, **kwargs):
        await update("agent_message_chunk", "Err" if case == "error" else "I")
        await update("tool_call", "", toolCallId="tool", title="Read", status="in_progress")
        if case == "text":
            await update("agent_message_chunk", "Answer", messageId="answer")
        await asyncio.sleep(0.1)
        if case == "error":
            assert [event["type"] for event in events] == ["tool"]
            await update("agent_message_chunk", "or: Execution failed: private")
            return {"stopReason": "end_turn"}
        if case == "text":
            assert [event["type"] for event in events] == ["tool", "delta"]
            assert events[-1].get("_retry_preview") and events[-1]["text"] == "Answer"
            return {"stopReason": "end_turn"}
        assert [event["type"] for event in events] == ["tool"]
        if case == "bundled":
            await update("agent_message_chunk", "nfo: Request failed due to a transient API error. Retrying...\r\nClean answer")
        elif case == "fragment":
            await update("agent_message_chunk", " am back")
        else:
            await update("agent_message_chunk", "nfo: Request failed due to a transient API error. Retrying...")
            await update("agent_message_chunk", "Error: Failed to get response from the AI model; retried 3 times Last error: 502 private")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case in {"diagnostic", "error"}:
        with pytest.raises(AgentError, match="HTTP 502" if case == "diagnostic" else "Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
    deltas = [event["text"] for event in events if event["type"] == "delta" and not event.get("_retry_preview")]
    assert deltas == {"text": ["I", "Answer"], "fragment": ["I", " am back"], "diagnostic": [],
                      "error": [], "bundled": ["Clean answer"]}[case]
    assert "private" not in str(events)


@pytest.mark.parametrize("outcome", ["prose", "notice", "failure", "prior"])
def test_ambiguous_prefix_streams_only_current_tagged_reply(tmp_path, monkeypatch, outcome):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    if outcome == "prior":
        session.prior_message_ids.add("tag")
    events = []

    async def emit(event):
        events.append(event)

    async def send(text, mid=None):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        await send("I" if outcome in ("prose", "notice") else "Err")
        await send(" can", "tag")
        await session.retry_timer
        if outcome == "prior":
            assert not events
        else:
            assert [(e["type"], e["text"]) for e in events] == [("delta", " can")]
            await send(" help.", "tag")
            await session.retry_timer
            assert events[-1]["text"] == " can help."
        if outcome == "notice":
            await send("nfo: Request failed due to a transient API error. Retrying...")
        elif outcome in ("failure", "prior"):
            await send("or: Execution failed: private")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if outcome in ("failure", "prior"):
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
    assert "private" not in str(events)
    assert "".join(session.text) == {"prose": "I can help.", "prior": ""}.get(outcome, " can help.")


@pytest.mark.parametrize("chunk,count", [("x" * 1024, 100), ("✓" * 1024, 100), ("x", 512)],
                         ids=["ascii", "unicode", "one_byte"])
def test_tagged_preview_is_bounded_but_final_reply_is_complete(tmp_path, monkeypatch, chunk, count):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def send(text, mid=None):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text},
        }})

    async def request(*args, **kwargs):
        await send("I")
        for _ in range(count):
            await send(chunk, "reply")
            await session.retry_timer
        sizes = [len(event["text"].encode()) for event in events if event.get("_retry_preview")]
        assert sum(sizes) <= 16384
        assert 0 < max(sizes) <= 4096
        assert sizes == sorted(set(sizes))
        assert (chunk * count).startswith(events[-1]["text"])
        assert len(session.retry_deltas) <= 1 + len(chunk) * count // 4096
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    committed = "".join(e["text"] for e in events if e["type"] == "delta" and not e.get("_retry_preview"))
    assert committed == "".join(session.text) == "I" + chunk * count


@pytest.mark.parametrize("prefix", ["I", "In", "E", "Error", " Info"])
@pytest.mark.parametrize("tagged", [False, True])
def test_timer_keeps_ambiguous_prose_before_a_reply_boundary(tmp_path, monkeypatch, prefix, tagged):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(text, kind="agent_message_chunk", **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **fields,
        }})

    async def request(*args, **kwargs):
        await update("Checking ")
        await update(prefix)
        await update("Thinking", "agent_thought_chunk")
        if tagged:
            await update("Answer", messageId="new")
        await session.retry_timer
        assert any(e["type"] == "reasoning" for e in events)
        if not tagged:
            await update("Answer")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    deltas = [event for event in events if event["type"] == "delta" and not event.get("_retry_preview")]
    assert [event["text"] for event in deltas] == ["Checking ", prefix, "Answer"]
    assert deltas[1].get("new_message") is False and deltas[2].get("new_message")
    assert "".join(session.text) == "Answer"


@pytest.mark.parametrize("pause", ["none", "partial", "thought", "late"])
@pytest.mark.parametrize("boundary", ["thought", "tool"])
def test_copilot_repeated_partial_id_cannot_recover_a_failure(tmp_path, monkeypatch, pause, boundary):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"

    async def update(kind, text, message_id=None):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, "messageId": message_id,
        }})

    async def request(*args, **kwargs):
        await update("agent_message_chunk", "Info: Request failed due to a transient API error. Retrying...")
        await update("agent_message_chunk", "Error: Failed to get response from the AI model; retried 5 times ")
        await update("agent_message_chunk", "Partial", "c")
        if pause == "partial":
            await session.retry_timer
        if boundary == "thought":
            await update("agent_thought_chunk", "Thinking")
        else:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "tool_call", "toolCallId": "tool", "title": "Read", "kind": "read",
            }})
        if pause == "thought":
            await session.retry_timer
        await update("agent_message_chunk", " more", "c")
        if pause == "late":
            await session.retry_timer
        return {"stopReason": "end_turn"}

    async def emit(event):
        pass

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))


@pytest.mark.parametrize("split", [1, 9, 12, 28, 45, 80, 110, -1])
def test_copilot_split_skill_budget_warning(tmp_path, split):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "fixture"
    warning = ("Warning: 7 of 36 skills exceeded the 15,000-character skill prompt budget and were "
               "partially or completely redacted. Set SKILL_CHAR_BUDGET to adjust (too many skills "
               "can degrade model performance).")
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for part in (warning[:split], warning[split:], "Clean answer"):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    assert [event["type"] for event in events] == ["notice", "delta"]
    assert "".join(session.text) == "Clean answer"


@pytest.mark.parametrize("outcome", ["end", "tagged", "thought", "mismatch", "disconnect", "timeout",
                                     "cancel", "notice", "backtick", "tilde", "inline", "other_block"])
@pytest.mark.parametrize("error", ["Error: Execution failed: private",
                                   "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"])
def test_unclosed_fence_preserves_separate_diagnostic_frames(tmp_path, outcome, error):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def update(text, kind="agent_message_chunk", **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **fields,
        }})

    async def request(*args, **kwargs):
        await update("Info: Request failed due to a transient API error. Retrying...")
        marker = {"backtick": "`", "tilde": "~", "inline": "`", "other_block": "`"}.get(outcome)
        await update(marker or "~~~python\nprint(1)")
        if outcome == "notice":
            await update("Info: Request failed due to a transient API error. Retrying...")
        suffix = {"inline": " `trace`", "tilde": " ~/log", "other_block": "\n~~~\ntrace\n~~~"}.get(outcome, "")
        await update(error + suffix)
        session.conn.prompt_open = outcome not in {"disconnect", "timeout", "cancel"}
        if outcome == "disconnect":
            raise AgentError("Disconnected")
        if outcome == "timeout":
            raise TimeoutError
        if outcome == "cancel":
            raise asyncio.CancelledError("Cancelled")
        if outcome == "tagged":
            await update("Recovered", messageId="new")
        elif outcome == "thought":
            await update("Thinking", "agent_thought_chunk")
            await update("Recovered")
        elif outcome == "mismatch":
            await update("\n```")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    interrupted = {"disconnect": "Disconnected", "timeout": "stopped reporting", "cancel": "Cancelled"}
    if outcome in interrupted:
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else AgentError, match=interrupted[outcome]):
            asyncio.run(session.request_prompt([]))
        assert [e["text"] for e in events if e["type"] == "delta"] == ["~~~python\nprint(1)"]
    elif outcome not in ("thought", "tagged"):
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "Recovered"
    assert "private" not in str(events)


@pytest.mark.parametrize("activity", ["agent_thought_chunk", "tool_call"])
@pytest.mark.parametrize("answer", ["", "Answer"])
def test_timer_replay_in_chat_preserves_the_preceding_reply(tmp_path, monkeypatch, activity, answer):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)

    class DelayedRuntime(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            session = Session("copilot", tmp_path, tmp_path, False, False, {})
            session.id = "fixture"
            session.emit = emit

            async def update(text, event_type="agent_message_chunk", **extra):
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": event_type, "content": {"type": "text", "text": text}, **extra,
                }})

            await update("Checking ")
            await update("I")
            await update("Thinking", activity, toolCallId="t", title="Read", kind="read")
            await session.retry_timer
            if answer:
                await update(answer)
            await session.flush_retry_prefix()
            return {"text": "".join(session.text), "session_id": session.id, "stop_reason": "end_turn"}

    with client(tmp_path, DelayedRuntime()) as http:
        chat = post(http, "/chats")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "Check"})["run"]
        done = eventually(lambda: (r if (r := http.get("/api/runs/" + run["id"]).json())["status"] == "completed" else None))
        replies = [m for m in http.get(f"/api/chats/{chat['id']}").json()["messages"] if m["role"] == "assistant"]
        assert [m["content"] for m in replies] == (["Checking I", answer] if answer else ["Checking I"])
        assert done["final_message_id"] == replies[-1]["id"]


@pytest.mark.parametrize("case", ["newline", "newline_split", "tagged", "prior", "fenced_header", "fenced_early", "fenced_notice",
                                  "short_status", "partial_status", "bare_status", "held", "thought", "tool", "indent_thought", "indent_tool", "indent_named",
                                  "tagged_open", "interleaved_code", "split_first", "split_two", "indent_split", "bundle", "bundle_unwrapped", "bundle_first", "code_tail", "code_unwrapped",
                                  "closed_E", "closed_I", "closed_Error", "inline_separate", "inline_after", "inline_escaped", "inline_newline",
                                  "inline_unwrapped", "blockquote_unwrapped", "inline_unwrapped_split",
                                  "inline_unwrapped_nested", "blockquote_unwrapped_nested"])
def test_untagged_execution_after_newline_or_interleaved_reply(tmp_path, case):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        retry = "Info: Request failed due to a transient API error. Retrying..."
        execution = "Error: Execution failed: private"
        header = "Error: Failed to get response from the AI model; retried 5 times Last error: "
        if case.startswith(("inline_unwrapped", "blockquote_unwrapped")):
            prefix, suffix = ("> ", "\n") if case.startswith("blockquote_") else ("The log said `", "`.")
            line = header + "502 private"
            if case.endswith("_nested"):
                line += "\n" + execution
            parts = [line[:12], line[12:]] if case.endswith("_split") else [line]
            chunks = [(part, None) for part in [prefix, *parts, suffix]]
        elif case.startswith("inline_"):
            prefix = {"inline_separate": "The log said `stderr: ", "inline_after": "The `log` said ",
                      "inline_escaped": r"The log said \`: ", "inline_newline": "The log said `stderr:\n"}[case]
            parts = [execution, "`."] if case == "inline_separate" else list(execution)
            chunks = [(part, None) for part in [*prefix, *parts]]
        elif case == "prior":
            session.prior_message_ids.add("old")
            chunks = [(retry, None), (header + "502 private", None), ("!", "old")]
        elif case.startswith("closed_"):
            chunks = [("~~~python\n", None), (case[7:], None), ("cho\r\n~~~\n" + execution, None)]
        elif case.startswith("code_"):
            error = header + "502 private" if case == "code_unwrapped" else execution
            chunks = [(retry, None), ("~~~python\n", None), ("print(1)\r\n" + error, None)]
        elif case.startswith("bundle"):
            error = header + "502 private" if case == "bundle_unwrapped" else execution
            cut = 1 if case == "bundle_first" else 40
            chunks = [("~~~text\n", None), (retry[:cut], None), (retry[cut:] + "\n" + error, None), ("\n~~~", None)]
        elif case == "held":
            chunks = [("I", None), ("\r\n" + execution, None)]
        elif case in ("indent_thought", "indent_tool", "indent_named"):
            interleaved = ("Partial", "c") if case == "indent_named" else ("activity", None)
            chunks = [("~~~python\n", None), ("  Error: Execution ", None), interleaved,
                      ("failed: private", None), ("\n~~~", None)]
        elif case in ("thought", "tool"):
            chunks = [("\r\nError: Execution ", None), ("activity", None), ("failed: private", None)]
        elif case in ("tagged_open", "interleaved_code", "split_first", "split_two", "indent_split", "bundle", "bundle_unwrapped", "bundle_first"):
            chunks = [("~~~python\n", "a")]
            if case == "interleaved_code":
                chunks.extend([("print(", None), ("1)\n", "a")])
            if case in {"split_first", "split_two"}:
                cut = 1 if case == "split_first" else 2
                chunks.extend((char, None) for char in execution[:cut])
                chunks.append((execution[cut:], None))
            elif case == "indent_split":
                chunks.extend([("\n  Error", None), (execution[5:], None)])
            else:
                chunks.append((header + "502 private", None))
            chunks.append(("\n~~~", "a"))
        elif case.startswith("fenced"):
            parts = ["Error:", " Execution failed: private"] if case == "fenced_header" else [
                "Info: Disabled tools: sample\n" + execution]
            if case == "fenced_early":
                parts = ["Err", "or: Execution failed: private"]
            chunks = [("~~~python\n", None), *((part, None) for part in parts), ("\n~~~", None)]
        elif case.endswith("status"):
            code = {"short_status": "5", "partial_status": "50", "bare_status": "502"}[case]
            chunks = [(retry, None), (header + code, None), ("Partial", "c"), (" private detail", None)]
        else:
            chunks = [("\r\n" + execution, None)]
            if case == "newline_split":
                chunks = [("\r\nError: Execution ", None), ("failed: private", None)]
            if case == "tagged":
                chunks = [("~~~python\nprint(1)", "a"), *chunks, ("\r\n~~~", "a")]
        for text, mid in chunks:
            if text == "activity":
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "tool_call" if case in ("tool", "indent_tool") else "agent_thought_chunk",
                    "content": {"type": "text", "text": "Thinking"}, "toolCallId": "t", "title": "Read", "kind": "read",
                }})
                continue
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert "private" not in str(events)
    assert "private" not in "".join(session.text)


@pytest.mark.parametrize("fenced", [False, True])
@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("separator, prefix", [
    ("\n", "E"), ("\n\n", "E"), ("\r\n", "Error"), ("\r\n\r\n", "Err"), (" \n\t\n", "Error: "),
])
def test_streamed_fenced_code_retains_breaks_before_possible_error(tmp_path, fenced, failure, separator, prefix):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    start = "~~~text\nx = 1" if fenced else "First line."
    answer = "Error: Execution failed: private" if failure else "Error: example"
    if not failure and prefix == "E":
        answer = "Else:" if fenced else "Everything passed."
    closing = "\n~~~" if fenced else ""

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        notice = "Info: Request failed due to a transient API error. Retrying..."
        for chunk in (notice, start, separator + prefix, answer[len(prefix):], closing):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if failure:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
    expected = start if failure else start + separator + answer + closing
    assert "".join(session.text) == expected
    assert "".join(event["text"] for event in events if event["type"] == "delta") == expected


@pytest.mark.parametrize("held", ["I", "E", "Error"])
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("case", ["indented", "split", "unwrapped", "code"])
def test_streamed_fenced_code_after_held_prefix(tmp_path, held, retry, case):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    chunks = ["~~~python\n", held]
    if case == "code":
        chunks.extend(["\n  Error", '("quoted")'])
    elif case == "split":
        chunks.extend(["\r\n\tError: Execution ", "failed: private"])
    elif case == "unwrapped":
        chunks.append("\n  Error: Failed to get response from the AI model; retried 5 times Last error: 502 private")
    else:
        chunks.append("\n  Error: Execution failed: private")
    chunks.append("\n~~~")

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        notice = "Info: Request failed due to a transient API error. Retrying..."
        for text in ([notice] if retry else []) + chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case == "code":
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(chunks)
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
        assert "".join(session.text) == "".join(chunks[:2])


def test_open_fence_streams_code_without_waiting_for_a_closer(tmp_path):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "fixture"
    events = []

    async def emit(event):
        events.append(event["text"])

    async def stream():
        session.emit = emit
        for frame in ["~", "~~python\n", "x = 2\n", "x += 1\n" * 5000]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": frame},
            }})
            assert events[-1] == frame

    asyncio.run(stream())


@pytest.mark.parametrize("quoted", [False, True])
def test_skill_notice_with_first_answer_line(tmp_path, quoted):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "fixture"
    events = []
    warning = ("Warning: 7 of 36 skills exceeded the 15,000-character skill prompt budget and were "
               "partially or completely redacted. Set SKILL_CHAR_BUDGET to adjust (too many skills "
               "can degrade model performance).")
    answer = "  Here is my answer.\r\nMore."

    async def emit(event):
        events.append(event)

    async def stream():
        session.emit = emit
        for frame in (["Quote: "] if quoted else []) + [warning + "\r\n" + answer]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": frame},
            }})

    asyncio.run(stream())
    assert "".join(session.text) == ("Quote: " + warning + "\r\n" + answer if quoted else answer)
    assert [e["text"] for e in events if e["type"] == "notice"] == ([] if quoted else [warning])


@pytest.mark.parametrize("case", ["inline", "indent", "later", "later_lf", "later_crlf", "characters", "characters_plan", "tagged_quote",
                                  "complete_log", "complete_E", "complete_I", "complete_Error",
                                  "complete_short", "characters_short", "short_prose", "short_outside",
                                  "short_tilde", "short_inline", "short_split_path", "inline_characters", "inline_prefix"])
def test_streamed_fenced_code_preserves_text_and_retry_state(tmp_path, case):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    notice = "Info: Request failed due to a transient API error. Retrying..."
    chunks = ["~~~js\n", "throw new", "\r\n    Error" if case == "indent" else " Error", '("x")\n', "~~~\n"]
    if case.startswith("later"):
        separator = {"later": "", "later_lf": "\n", "later_crlf": "\r\n"}[case]
        if separator:
            chunks[-1] = "~~~"
        chunks.append(separator + "Error: Failed to get response from the AI model; retried 5 times Last error: 502 quoted")
    if case.startswith("characters"):
        chunks = list("Hi\n~~~\nError: Execution failed: example\n~~~")
    if case in {"complete_E", "complete_I", "complete_Error"}:
        chunks = ["~~~python\n", case[9:], "cho 1\nError: Execution failed: example\n~~~"]
    if case == "complete_log":
        chunks = ["~~~python\n", "print(1)\nError: Execution failed: example\n~~~"]
    if case == "tagged_quote":
        chunks = ["~~~\n", "Error: Execution failed: example", "\n~~~"]
    header = "Error: Failed to get response from the AI model; retried 5 times"
    if case == "complete_short":
        chunks = ["~~~python\nprint(1)\n" + header, "\n~~~"]
    if case == "characters_short":
        chunks = list("~~~python\n" + header + "\n~~~")
    if case == "short_prose":
        chunks = ["~~~text\n", header, " and it worked.\n~~~"]
    if case == "short_outside":
        chunks = [header, "\n~~~"]
    if case == "inline_characters":
        chunks = list("The log said `Error: Execution failed: timeout`.")
    if case == "inline_prefix":
        chunks = list("The log said `stderr: Error: Execution failed: timeout`.")
    if case == "short_tilde":
        chunks = ["~~~text\n", header, "\n~/logs\n~~~"]
    if case == "short_inline":
        chunks = ["```text\n", header, "\n`details`\n```"]
    if case == "short_split_path":
        chunks = ["~~~text\n", header, "\n~", "/logs\n~~~"]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in ([notice] if case.startswith(("characters", "complete_")) else []) + chunks:
            if text == "x" and case == "characters_plan":
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "plan", "entries": [{"content": "Check", "status": "in_progress"}],
                }})
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "messageId": "a" if case == "tagged_quote" else None,
                "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    assert "".join(session.text) == "".join(chunks)
    assert "".join(event["text"] for event in events if event["type"] == "delta") == "".join(chunks)


@pytest.mark.parametrize("prefix, closing", [
    ("Try `copilot` to see `", "`."),
    ("Try `copilot` to see `stderr: ", "`."),
    ("Try ``a ` literal`` to see ``stderr: ", "``."),
    ("The log said ``a ` literal before ", "``."),
    (r"Escaped \` and `stderr: ", "`."),
    (r"Even backslashes \\`stderr: ", "`."),
    ("After `one` and `two`: ", ""),
    ("> ", "\n"), ("  > > ", "\n"), ("    ", "\n"), ("\t", "\n"),
    ("After ``one ` tick``: ", ""),
    (r"After `one` and an escaped \`: ", ""),
])
@pytest.mark.parametrize("mode", ["characters", "separate", "split"])
def test_copilot_inline_code_respects_delimiter_runs(tmp_path, prefix, closing, mode):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    line = "Error: Execution failed: timeout"
    parts = list(line) if mode == "characters" else [line] if mode == "separate" else [line[:12], line[12:]]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in [*prefix, *parts, *closing]:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if closing and mode == "characters":
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == prefix + line + closing
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "timeout" not in str(events)
        assert "".join(session.text) == prefix


@pytest.mark.parametrize("frames", [
    ["See `a", "x\nError: Execution failed: sample`. That is the log."],
    ["See ``a", "x\nError: Execution failed: sample``. That is the log."],
    ["See `", "`x\nError: Execution failed: sample``. That is the log."],
    ["See `tool", "` and the log `line\nError: Execution failed: sample`. That is expected."],
    ["See `a", "x\nError: Execution failed: sample` and `line\nError: Execution failed: second`."],
    ["See `a", "x\nErr", "or: Execution failed: sample`. That is the log."],
])
@pytest.mark.parametrize("next_frame", ["end", "tagged", "thought", "execution", "split", "retry", "same_frame"])
def test_closed_streamed_example_keeps_prose_separate_from_later_diagnostics(tmp_path, frames, next_frame):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    failure = "Error: Execution failed: private"

    async def emit(event):
        events.append(event)

    async def send(text, kind="agent_message_chunk", **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": kind, "content": {"type": "text", "text": text}, **fields,
        }})

    async def request(*args, **kwargs):
        if next_frame == "retry":
            await send("Info: Reconnecting · attempt 1")
        for frame in frames[:-1]:
            await send(frame)
        await send(frames[-1] + ("\n" + failure if next_frame == "same_frame" else ""))
        if next_frame == "tagged":
            await send("New reply", messageId="fresh")
        elif next_frame == "thought":
            await send("Checking", "agent_thought_chunk")
        elif next_frame == "execution":
            await send(failure)
        elif next_frame == "split":
            await send(failure[:14])
            await send(failure[14:])
        elif next_frame == "retry":
            await send("Error: Failed to get response from the AI model; retried 5 times Last error: 502 private")
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if next_frame in {"execution", "split", "retry", "same_frame"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
    assert "private" not in str(events) + "".join(session.text)
    answer = "".join(e["text"] for e in events if e["type"] == "delta")
    assert answer == "".join(frames) + ("New reply" if next_frame == "tagged" else "")


@pytest.mark.parametrize("marker", ["`", "``"])
@pytest.mark.parametrize("mode", ["standalone", "split", "same_frame", "late_close", "late_retry", "unclosed", "closed_before", "blank",
                                  "characters", "mismatch", "split_crlf", "second_error",
                                  "padded_inline", "tab_inline", "padded_partial", "tab_partial", "padded_soft_break", "cutoff", "cutoff_soft_break"])
def test_copilot_multiline_code_span(tmp_path, marker, mode):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    prefix = f"See {marker}code\n"
    generic = "Error: Failed to get response from the AI model; retried 5 times Last error: 502 private"
    explicit = "Error: Execution failed: sample"
    chunks = {
        "standalone": [prefix, generic, marker],
        "split": [prefix, generic[:12], generic[12:], marker],
        "same_frame": [prefix + explicit + marker],
        "late_close": [prefix + explicit, marker + "."],
        "late_retry": [prefix + generic, marker + "."],
        "unclosed": [prefix + explicit],
        "closed_before": [prefix + "end" + marker + "\n", generic],
        "blank": [prefix, "\n", generic],
        "characters": list(prefix + explicit + marker + "."),
        "mismatch": list(prefix + explicit + marker + "`"),
        "split_crlf": [prefix[:-1] + "\r", "\n", generic, marker],
        "second_error": [*prefix, *explicit, generic, marker],
        "padded_inline": ["See " + marker, "    " + explicit, marker],
        "tab_inline": ["See " + marker, "\t" + explicit, marker],
        "padded_partial": ["See " + marker, "    " + explicit[:11], explicit[11:], marker],
        "tab_partial": ["See " + marker, "\t" + explicit[:11], explicit[11:], marker],
        "padded_soft_break": [prefix, "    " + explicit, marker],
        "cutoff": ["See " + marker, generic.partition(" Last error:")[0], marker + "."],
        "cutoff_soft_break": [prefix, generic.partition(";")[0], marker],
    }[mode]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        if mode == "late_retry":
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Info: Request failed due to a transient API error. Retrying..."},
            }})
        for text in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if mode not in {"same_frame", "late_close", "late_retry", "closed_before", "blank", "characters"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
        assert "sample" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(chunks)


@pytest.mark.parametrize("opening, indent, marker", [
    ("1. Example:\n\n    ", "    ", "```"),
    ("- ", "  ", "~~~"),
    ("- - ", "    ", "~~~"),
    ("> ", "> ", "~~~"),
    ("> 1. Example:\n>\n>    ", ">    ", "```"),
])
@pytest.mark.parametrize("mode", ["characters", "retry", "separate", "generic", "after"])
def test_streamed_fenced_code_in_markdown_containers(tmp_path, opening, indent, marker, mode):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    start = opening + marker + "\n" + indent
    example = "Error: Execution failed: example"
    end = "\n" + indent + marker + "\nExplanation."
    chunks = list(start)
    if mode == "generic":
        chunks.append("Error: Failed to get response from the AI model; retried 5 times Last error: 502 private")
    else:
        chunks.extend(["Error: Execution failed: private"] if mode == "separate" else list(example))
    chunks.extend(end)
    if mode == "after":
        chunks.extend("\nError: Execution failed: private")
    if mode == "retry":
        chunks.insert(0, "Info: Request failed due to a transient API error. Retrying...")

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if mode in {"separate", "generic", "after"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
    assert "private" not in str(events)
    if mode not in {"separate", "generic"}:
        assert "".join(session.text).rstrip() == start + example + end


@pytest.mark.parametrize("opener,closer", [("~~~python\n", "\n~~~"), ("> ", "\n"), ("See `", "`.")])
@pytest.mark.parametrize("ending", ["", "; retried 5 times"])
@pytest.mark.parametrize("close", [True, False])
@pytest.mark.parametrize("followup", [
    "Error: Execution failed: private",
    "Info: Reconnecting · attempt 1\nError: Execution failed: private",
    "Info: Recon|necting · attempt 1\nError: Execution failed: private",
    "Info: Reconnecting · attempt 1\r\nError: Failed to get response from the AI model; retried 2 times Last error: 502 private",
    " \r\n    Error: Execution failed: private",
])
def test_cut_off_retry_followed_by_another_failure(tmp_path, opener, closer, ending, close, followup):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "fixture"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        error = "Error: Failed to get response from the AI model" + ending + "\n" + followup
        for text in [opener, *error.split("|")] + ([closer] if close else []):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    with pytest.raises(AgentError, match="Copilot"):
        asyncio.run(session.request_prompt([]))
    assert "private" not in str(events)
    assert "private" not in "".join(session.text)


@pytest.mark.parametrize("activity", ["agent_thought_chunk", "tool_call", "agent_message_chunk"])
@pytest.mark.parametrize("tail", ["rror: Execution failed: private",
                                  "rror: Failed to get response from the AI model; retried 5 times Last error: 502 private",
                                  "xecution failed: private", "ACCES"])
def test_overlapping_headers_across_activity(tmp_path, activity, tail):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "fixture"
    events = []

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        async def send(text, update_type="agent_message_chunk", **fields):
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": update_type, "content": {"type": "text", "text": text}, **fields,
            }})

        if tail.startswith("rror: Failed"):
            await send("Info: Request failed due to a transient API error. Retrying...")
        await send("Error: ")
        await send("E")
        if activity == "agent_message_chunk":
            await send("Partial", messageId="a")
        else:
            await send("Checking", activity, toolCallId="t", title="Check", kind="read")
        await send(tail)
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if tail == "ACCES":
        asyncio.run(session.request_prompt([]))
        output = "".join(event["text"] for event in events if event["type"] == "delta")
        assert output == "Error: E" + ("Partial" if activity == "agent_message_chunk" else "") + tail
    else:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
        assert "private" not in "".join(session.text)


@pytest.mark.parametrize("activity", [None, "agent_thought_chunk", "tool_call"])
@pytest.mark.parametrize("case", ["list", "indented", "split_e", "split_i", "later_detail", "fresh_error", "after",
                                  "overlap_wrapped", "overlap_generic", "overlap_original", "overlap_code"])
def test_copilot_preserves_quoted_log_and_explanation(tmp_path, activity, case):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    wrap = "Error: Execution failed: "
    generic = "Error: Failed to get response from the AI model; retried 5 times Last error: 502"
    notice = "Info: Request failed due to a transient API error. Retrying..."
    chunks = ["- ```\n  code\n  ```\n\n```\n" + wrap + "timeout\n```\nExplanation."]
    if case == "indented":
        chunks = ["10. Example:\n\n    ~~~\n    " + generic + " detail\n    ~~~\nExplanation."]
    elif case.startswith("overlap_"):
        tail = {"overlap_wrapped": wrap[1:] + "private", "overlap_generic": generic[1:] + " private",
                "overlap_original": "xecution failed: private", "overlap_code": "ACCES"}[case]
        chunks = ["~~~log\n" + wrap + "example\n", "Error: ", "E", tail, "\n~~~\n" if activity else "\n~~~"]
    elif case.startswith("split"):
        chunks = ["~~~text\n" + wrap, "E" if case == "split_e" else "I", "ACCES\n~~~\nExplanation."]
    elif case in {"fresh_error", "later_detail"}:
        chunks = ["~~~text\n" + wrap + "example ", "E",
                  ("rror: Execution failed: private" if case == "fresh_error" else "ACCES") + "\n~~~\nExplanation."]
    elif case == "after":
        chunks[0] += "\n" + wrap + "private"

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in ([notice] if case == "indented" else []) + chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        if activity:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": activity, "content": {"type": "text", "text": "Checking"},
                "toolCallId": "t", "title": "Check", "kind": "read",
            }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if case in {"after", "fresh_error", "overlap_wrapped", "overlap_generic", "overlap_original"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
        assert "private" not in str(events)
    else:
        asyncio.run(session.request_prompt([]))
        assert "".join(session.text) == "".join(chunks)


@pytest.mark.parametrize("activity", ["tool_call", "agent_thought_chunk", "agent_message_chunk"])
@pytest.mark.parametrize("marker", ["~~~", "```"])
def test_closed_example_before_activity_needs_no_trailing_newline(tmp_path, activity, marker):
    session = Session("copilot", tmp_path, tmp_path, True, False, {})
    session.id = "qa"
    events = []
    chunks = ["Here is the log:\n" + marker + "\nError: Execution failed: timeout", "\n" + marker]

    async def emit(event):
        events.append(event)

    async def request(*args, **kwargs):
        for text in chunks:
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
            }})
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": activity, "content": {"type": "text", "text": "Checking"},
            "toolCallId": "read", "title": "Read", "kind": "read",
            **({"messageId": "new"} if activity == "agent_message_chunk" else {}),
        }})
        return {"stopReason": "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    asyncio.run(session.request_prompt([]))
    assert "".join(e["text"] for e in events if e["type"] == "delta").startswith("".join(chunks))


@pytest.mark.parametrize("opener", [True, False])
@pytest.mark.parametrize("split_header", [False, True])
@pytest.mark.parametrize("outcome", ["quote", "split", "end", "max_tokens", "open", "mismatch", "another", "tagged", "progress", "after",
                                     "usage_update", "plan", "tool_call_update", "late",
                                     "joined", "joined_tail", "joined_partial", "fresh_error",
                                     "detail", "detail_close", "detail_error", "detail_limit",
                                     "trace", "trace_before", "trace_split", "trace_error", "spaced_error", "second_example"])
def test_streamed_fenced_code_holds_only_embedded_errors_until_close(tmp_path, opener, split_header, outcome):
    session = Session("copilot", tmp_path, tmp_path, False, False, {})
    session.id = "qa"
    events = []
    opening = "~~~text" if split_header else "Example:\n~~~text"
    line = "Error: Execution failed: example" if opener else (
        "Error: Failed to get response from the AI model; retried 5 times Last error: 502 example")
    start = [opening + "\n" + line] if opener else [opening + "\n", "print(1)\n" + line]
    close = ["\n~~~\nExplanation."]
    if split_header:
        separator = "\r\n" if outcome == "split" else "\n"
        split = line.index("tion failed:" if opener else "Last error:")
        start = [opening + separator + "print(1)" + separator + line[:split], line[split:]]
    if outcome == "split":
        close = ["\r", "\n~~", "~", "\r\nExplanation."]
    if outcome in {"end", "max_tokens"}:
        close = ["\n~~~"]
    if outcome == "trace":
        close = ["\ntrace\n~~~"]
    if outcome == "trace_before":
        start[-1] += "\ntrace\n"
        close = ["~~~"]
    if outcome == "trace_split":
        close = ["\r\nline one\r", "\nline two\n", "~~~\nExplanation."]
    if outcome == "trace_error":
        close = ["\ntrace\n", "Error: Execution failed: private", "\n~~~"]
    if outcome == "spaced_error":
        start[-1] += "\n"
        close = ["Error:", " ", line.split(" ", 1)[1].replace("example", "private"), "\n~~~"]
    if outcome == "second_example":
        close = list("\n" + line + "\n~~~\nExplanation.")
    if outcome.startswith("joined"):
        start[-1] += "\n~~" if outcome == "joined_partial" else "\n~~~"
        if outcome == "joined_tail":
            start[-1] += "\nMore."
        close = ["~"] if outcome == "joined_partial" else []
    if outcome.startswith("detail"):
        start[-1] = start[-1].removesuffix("mple")
        if outcome == "detail_error":
            start.extend(["E", "rror: Execution failed: private"] if split_header else ["Error: Execution failed: private"])
        elif outcome == "detail_limit":
            start.append("x" * 8192)
        elif outcome == "detail_close":
            start.append("mple\r\n~~~\nMore.")
            close = []
        else:
            start.extend(["mp", "le"])
    if outcome == "fresh_error":
        start = [opening + "\nprint(1)\n" + line.removesuffix("example"), "Error: Execution failed: private"]
        if split_header:
            start[1:] = ["Error: Execu", "tion failed: private"]

    async def emit(event):
        events.append(event)

    async def send(text, **fields):
        await session.notify("session/update", {"sessionId": session.id, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}, **fields,
        }})

    async def request(*args, **kwargs):
        if outcome == "late":
            await send("Earlier", messageId="earlier")
            await send("Thinking", sessionUpdate="agent_thought_chunk")
        await send("Info: Request failed due to a transient API error. Retrying...")
        for chunk in start:
            await send(chunk)
        if close:
            assert "example" not in str(events)
        if outcome in {"usage_update", "plan", "tool_call_update"}:
            update = {
                "usage_update": {"used": 12, "size": 1000},
                "plan": {"entries": []},
                "tool_call_update": {"toolCallId": "t", "status": "completed"},
            }[outcome]
            await session.notify("session/update", {"sessionId": session.id, "update": {
                "sessionUpdate": outcome, **update,
            }})
        if outcome == "progress":
            await send("Thinking", sessionUpdate="agent_thought_chunk")
        if outcome == "tagged":
            await send("Recovered", messageId="fresh")
        if outcome == "late":
            await send(" fragment", messageId="earlier")
        if outcome == "another":
            await send("Error: Execution failed: private")
        if outcome == "mismatch":
            await send("\n```")
        elif outcome == "after":
            await send("\n~~~\nError: Execution failed: private")
        elif outcome != "open":
            for chunk in close:
                await send(chunk)
        return {"stopReason": "max_tokens" if outcome == "max_tokens" else "end_turn"}

    session.emit = emit
    session.conn = SimpleNamespace(request=request, prompt_open=True)
    if outcome in {"open", "mismatch", "another", "after", "fresh_error", "detail_error", "detail_limit",
                   "trace_error", "spaced_error"}:
        with pytest.raises(AgentError, match="Copilot"):
            asyncio.run(session.request_prompt([]))
    else:
        asyncio.run(session.request_prompt([]))
    if outcome in {"quote", "split", "end", "max_tokens", "joined", "joined_tail", "joined_partial", "detail", "detail_close",
                 "usage_update", "plan", "tool_call_update", "trace", "trace_before", "trace_split", "late", "second_example"}:
        assert "".join(session.text) == "".join(start + close)
    elif outcome != "after":
        assert "example" not in str(events)
    assert "private" not in str(events)
