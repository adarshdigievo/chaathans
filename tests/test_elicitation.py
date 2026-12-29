import asyncio
import sys
from pathlib import Path

import pytest

from chaathans.agent_runtime import Session
from chaathans.acp_transport import Connection, process_group
from chaathans.elicitation import parse_answer
from test_core_api import Runtime, client, eventually, post


class QuestionRuntime(Runtime):
    """Feed adapter-shaped requests through the normal chat and answer endpoints."""

    def __init__(self, method, params, provider="registry-fixture"):
        self.provider = provider
        super().__init__()
        self.method = method
        self.params = params
        self.wire = []

    async def run_agent(self, *, prompt, ask, emit, cwd, **kwargs):
        self.prompts.append(prompt)
        await emit({"type": "session", "session_id": "native"})
        if len(self.prompts) == 1:
            path = Path(cwd)
            session = Session(self.provider, path, path, False, False, {"native_owner_tools": True})
            session.work, session.id, session.ask, session.emit = path, "native", ask, emit
            result = await session.handle(self.method, {"sessionId": session.id, **self.params})
            self.wire.append(result)
        return {"session_id": "native", "text": "Done", "stop_reason": "end_turn"}


def ask(http):
    chat = post(http, "/chats")["id"]
    run = post(http, f"/chats/{chat}/messages", {"content": "Ask the question", "model": "writer", "effort": "high"})["run"]
    url = "/api/runs/" + run["id"]
    question = eventually(lambda: http.get(url).json().get("question"))
    return chat, url, question


@pytest.mark.parametrize("action", ["accept", "decline", "cancel"])
def test_only_declared_form_choices_and_free_text_return_to_the_agent(tmp_path, action):
    schema = {"type": "object", "required": ["method"], "properties": {
        "method": {"type": "string", "oneOf": [{"const": "Existing"}, {"const": "Another"}]},
        "notes": {"type": "string", "_meta": {"example.test/custom": {"unrecognized": [True, 4]}}},
    }}
    runtime = QuestionRuntime("elicitation/create", {"mode": "form", "message": "Which approach?", "requestedSchema": schema})
    with client(tmp_path, runtime) as http:
        chat, url, question = ask(http)
        assert question["kind"] == "elicitation" and question["requestedSchema"] == schema
        values = {"method": "Another", "notes": "Try my alternative."}
        envelope = {"question_id": question["id"]}
        assert http.post(url + "/answer", json={**envelope, "values": {"method": "unlisted"}}).status_code == 422
        assert http.post(url + "/answer", json={**envelope, "action": "cancel", "values": values}).status_code == 422
        assert http.post(url + "/answer", json={**envelope, "values": {**values, "extra": "undeclared"}}).status_code == 422
        payload = {"values": values} if action == "accept" else {"action": action}
        assert http.post(url + "/answer", json={**envelope, **payload}).is_success
        eventually(lambda: http.get(url).json()["status"] == "completed")
        expected = {"action": action, **({"content": values} if action == "accept" else {})}
        assert runtime.wire == [expected]
        assert http.post(url + "/answer", json={**envelope, **payload}).status_code == 409
        detail = http.get("/api/chats/" + chat).json()
        assert len(detail["runs"]) == 1
        answer, = [m for m in detail["messages"] if m.get("mode") == "answer"]
        assert answer["question"] == "Which approach?" and answer["first_event_seq"] > 0
        expected_text = {"accept": "method: Another\n\nnotes: Try my alternative.",
                         "decline": "Declined the question.", "cancel": "Dismissed the question."}[action]
        assert answer["content"] == expected_text
        # Before sequence anchors these same answers existed, including decline/cancel.
        http.app.state.host.store.db.execute("UPDATE objects SET data=json_remove(data,'$.first_event_seq') WHERE kind='message' AND id=?",
                                             (answer["id"],))
        older = http.get("/api/chats/" + chat).json()
        assert next(m for m in older["messages"] if m["id"] == answer["id"])["content"] == expected_text


def test_codex_async_delivery_note_stays_separate_from_the_questions_and_answer(tmp_path):
    note = "Codex keeps working while you answer. An answer sent after it finishes is not delivered."
    schema = {"type": "object", "properties": {
        "question_0": {"type": "string", "title": "Which suite?", "oneOf": [{"const": "Unit"}]},
        "question_0_note": {"type": "string", "title": "Additional answer or note", "_meta": {"codex": {"role": "user_note"}}},
        "question_1": {"type": "string", "title": "Which platform?"},
    }}
    runtime = QuestionRuntime("elicitation/create", {
        "mode": "form", "message": note, "requestedSchema": schema, "_meta": {"codex": {"delivery": "async"}},
    }, provider="codex")
    with client(tmp_path, runtime) as http:
        chat, url, question = ask(http)
        assert question["message"] == "Which suite?\nWhich platform?"
        assert question["delivery_note"] == note
        assert question["requestedSchema"] == schema
        values = {"question_0": "Unit", "question_1": "Windows"}
        assert http.post(url + "/answer", json={"question_id": question["id"], "values": values}).is_success
        eventually(lambda: http.get(url).json()["status"] == "completed")
        assert runtime.wire == [{"action": "accept", "content": values}]
        answer, = [m for m in http.get("/api/chats/" + chat).json()["messages"] if m.get("mode") == "answer"]
        assert answer["question"] == question["message"]


@pytest.mark.parametrize("option_id", ["opaque:421", "opaque:565"])
def test_permission_returns_the_selected_id_without_creating_a_second_turn(tmp_path, option_id):
    runtime = QuestionRuntime("session/request_permission", {
        "toolCall": {"toolCallId": "tool", "kind": "execute", "title": "a check", "rawInput": {"command": "pwd"}},
        "options": [
            {"optionId": "opaque:421", "name": "Permit", "kind": "allow_once"},
            {"optionId": "opaque:565", "name": "Withhold", "kind": "reject_once"},
        ],
    })
    with client(tmp_path, runtime) as http:
        chat, url, question = ask(http)
        choice = {"question_id": question["id"], "values": {"option": option_id}}
        for fields in ({"values": {"option": "invented"}}, {"action": "decline"}, {"follow_up": "directions"},
                       {"values": {"option": option_id, "note": "off-schema"}}):
            assert http.post(url + "/answer", json={**choice, **fields}).status_code == 422
        assert http.post(url + "/answer", json=choice).is_success
        assert http.post(url + "/answer", json=choice).status_code == 409
        eventually(lambda: http.get(url).json()["status"] == "completed")
        assert runtime.wire == [{"outcome": {"outcome": "selected", "optionId": option_id}}]
        assert len(http.get("/api/chats/" + chat).json()["runs"]) == 1


@pytest.mark.parametrize("field", [
    {"type": "string", "format": "unrecognized-credential"},
    {"type": "string", "writeOnly": True},
    {"type": "array", "items": {"type": "string", "format": "password"}},
    {"oneOf": [{"type": "string", "writeOnly": True}]},
])
def test_private_or_unsupported_fields_are_declined_before_input(tmp_path, field):
    schema = {"type": "object", "properties": {"value": {**field, "default": "canary-private-example"}}}
    runtime = QuestionRuntime("elicitation/create", {"mode": "form", "message": "New format", "requestedSchema": schema})
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats")["id"]
        run = post(http, f"/chats/{chat}/messages", {"content": "Ask the question"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert runtime.wire == [{"action": "decline"}]
        assert "canary-private-example" not in http.get("/api/chats/" + chat).text
        store = http.app.state.host.store
        assert store.db.execute("SELECT count(*) FROM objects WHERE data LIKE '%canary-private-example%'").fetchone() == (0,)


def test_url_mode_is_cancelled_without_storing_url_and_uri_fields_remain_supported(tmp_path):
    runtime = QuestionRuntime("elicitation/create", {"mode": "url", "url": "https://example.test/out-of-band-canary",
                                                      "elicitationId": "out-of-band", "message": "Sign in"})
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats")["id"]
        run = post(http, f"/chats/{chat}/messages", {"content": "Ask the question"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert runtime.wire == [{"action": "cancel"}]
        assert "out-of-band-canary" not in http.get("/api/chats/" + chat).text
    form = {"id": "link", "kind": "elicitation", "requestedSchema": {"type": "object", "properties": {
        "link": {"type": "string", "format": "uri", "_meta": {"plugin/demo": {"writeOnly": True}}}}}}
    link = {"link": "https://example.test/docs"}
    assert parse_answer(form, {"question_id": "link", "values": link}) == ("accept", link)


def test_saved_write_only_form_declaration_hides_defaults_and_disallows_submission(tmp_path):
    private = "private-example-marker"
    with client(tmp_path, Runtime()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")["id"]
        form = {"kind":"elicitation", "id":"pending", "message":"Authorize",
                "requestedSchema":{"type":"object","properties":{"value":{"type":"string","writeOnly":True,"default":private}}}}
        run = store.add("run", chat_id=chat, status="waiting", question=form,
                        answers=[{"requestedSchema":form["requestedSchema"], "answer":{"value":private}}])
        store.add("message", role="user", mode="answer", content=private, requestedSchema=form["requestedSchema"],
                  chat_id=chat, run_id=run["id"])
        url = "/api/runs/" + run["id"]
        assert http.post(url + "/answer", json={"question_id":"pending","values":{"value":private}}).status_code == 422
        for route in [url, "/api/state", "/api/chats/" + chat, "/api/search/messages?q=private-example-marker"]:
            result = http.get(route)
            assert result.is_success and private not in result.text
        assert http.get(url).json()["question"]["form_restriction"] == "Write-only fields cannot be collected in chat."
        assert http.post(url + "/answer", json={"question_id":"pending","action":"decline"}).is_success


def test_envelope_names_belong_to_providers_inside_values():
    fields = {"question_id": {"type": "string"}, "action": {"type": "string"}, "values": {"type": "string"}}
    form = {"id": "pending", "kind": "elicitation", "requestedSchema": {"type": "object", "properties": fields}}
    values = {"question_id": "provider answer", "action": "decline", "values": "my text"}
    for body in (values, {"question_id": "pending", "values": values}):
        assert parse_answer(form, body) == ("accept", values)


def test_empty_form_accepts_only_its_empty_answer(tmp_path):
    runtime = QuestionRuntime("elicitation/create", {"mode": "form", "message": "Continue?", "requestedSchema": {"type": "object"}})
    with client(tmp_path, runtime) as http:
        _, url, question = ask(http)
        envelope = {"question_id": question["id"]}
        assert http.post(url + "/answer", json={**envelope, "values": {"answer": "invented"}}).status_code == 422
        assert http.post(url + "/answer", json={**envelope, "values": {}}).is_success
        eventually(lambda: http.get(url).json()["status"] == "completed")
        assert runtime.wire == [{"action": "accept", "content": {}}]


WITHDRAWING_AGENT = r"""
import json, sys, time
from pathlib import Path
gate = Path(sys.argv[1])
def send(**msg):
    print(json.dumps({"jsonrpc": "2.0", **msg}), flush=True)
def read():
    return json.loads(sys.stdin.readline())
def wait_for(name):
    for _ in range(500):
        if (gate / name).exists(): return
        time.sleep(.02)
    raise RuntimeError(name)
def form(id):
    send(id=id, method="elicitation/create", params={"sessionId": "native", "mode": "form", "message": id,
         "requestedSchema": {"type": "object", "properties": {"text": {"type": "string"}}}})
prompt = read()
form("first")
form("behind-first")
wait_for("withdraw")
for id in ("behind-first", "missing", "first"):
    send(method="$/cancel_request", params={"requestId": id})
cancelled = [read(), read()]
assert {m["id"] for m in cancelled} == {"first", "behind-first"}
assert all(m["result"] == {"action": "cancel"} for m in cancelled)
wait_for("next")
form("new question")
assert read()["result"] == {"action": "accept", "content": {"text": "fresh"}}
form("last question")
wait_for("finish")
send(id=prompt["id"], result={"stopReason": "end_turn"})
assert read()["result"] == {"action":"cancel"}
"""


def test_withdrawn_forms_leave_the_turn_running_and_do_not_consume_a_later_answer(tmp_path):
    class WithdrawalRuntime(Runtime):
        async def run_agent(self, *, ask, emit, cwd, **kwargs):
            session = Session("test", Path(cwd), tmp_path, False, False, {})
            session.id, session.ask, session.emit = "native", ask, emit
            child = await asyncio.create_subprocess_exec(
                sys.executable, "-u", "-c", WITHDRAWING_AGENT, str(tmp_path),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, **process_group(),
            )
            conn = session.conn = Connection(child, session.notify, session.handle)
            try:
                await session.request_prompt([{"type": "text", "text": "begin"}])
                assert await asyncio.wait_for(child.wait(), 3) == 0
            finally:
                await conn.close()
            return {"text": "Finished", "session_id": "native"}

    with client(tmp_path / "host", WithdrawalRuntime()) as http:
        _, url, first = ask(http)
        assert first["message"] == "first"
        (tmp_path / "withdraw").touch()
        eventually(lambda: (r := http.get(url).json())["status"] == "running" and not r.get("question"))
        (tmp_path / "next").touch()
        fresh = eventually(lambda: http.get(url).json().get("question"))
        assert fresh["message"] == "new question" and fresh["id"] != first["id"]
        answer = {"values": {"text": "fresh"}}
        assert http.post(url + "/answer", json={**answer, "question_id": first["id"]}).status_code == 409
        assert http.post(url + "/answer", json={**answer, "question_id": fresh["id"]}).is_success
        eventually(lambda: (http.get(url).json().get("question") or {}).get("message") == "last question")
        (tmp_path / "finish").touch()
        result = eventually(lambda: r if (r := http.get(url).json())["status"] == "completed" else None)
        assert not result["question"] and len(result["answers"]) == 1


def test_withdrawn_permission_clears_saved_question_while_turn_continues(tmp_path):
    from chaathans.acp_transport import PERMISSION_WITHDRAWN

    class Withdrawal(Runtime):
        async def run_agent(self, *, ask, **kwargs):
            decision = asyncio.create_task(ask({"kind": "permission", "message": "Allow?",
                                                "requestedSchema": {"type": "object"}}))
            while not (tmp_path / "withdraw").exists():
                await asyncio.sleep(.01)
            decision.cancel(PERMISSION_WITHDRAWN)
            with pytest.raises(asyncio.CancelledError):
                await decision
            (tmp_path / "cleared").touch()
            while not (tmp_path / "finish").exists():
                await asyncio.sleep(.01)
            return {"text": "Finished", "session_id": "native"}

    with client(tmp_path / "host", Withdrawal()) as http:
        _, url, question = ask(http)
        try:
            (tmp_path / "withdraw").touch()
            eventually(lambda: (tmp_path / "cleared").exists())
            run = http.get(url).json()
            assert run["status"] == "running" and not run.get("question")
            assert http.post(url + "/answer", json={"question_id": question["id"], "action": "cancel"}).status_code == 409
        finally:
            (tmp_path / "finish").touch()
        eventually(lambda: http.get(url).json()["status"] == "completed")
