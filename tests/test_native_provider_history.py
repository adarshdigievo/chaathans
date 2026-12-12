import asyncio

import pytest

from chaathans.acp_transport import AgentError
from chaathans.native_sessions import codex_history


class NativeCodex:
    def __init__(self, paginated=True):
        self.methods = []
        self.paginated = paginated

    async def send(self, notification):
        self.methods.append(notification["method"])

    async def request(self, method, params):
        self.methods.append(method)
        thread = {"id": "one", "cwd": "/work", "projectId": "canonical-project"}
        user = {"id": "first", "type": "userMessage", "content": [{"type": "text", "text": "Question"}]}
        answer = {"id": "last", "type": "agentMessage", "text": "Answer"}
        if method == "initialize":
            return {}
        if method == "thread/list":
            return {"data": [{**thread, "updatedAt": 18000, "name": "A chat"}], "nextCursor": "opaque"}
        if method == "thread/read":
            if not self.paginated and params.get("includeTurns"):
                return {"thread": {**thread, "turns": [{"items": [user, answer]}]}}
            return {"thread": {**thread, "historyMode": "paginated" if self.paginated else "legacy"}}
        if method == "thread/items/list":
            if params["cursor"]:
                return {"data": [{"item": answer}]}
            return {"data": [{"item": user}, {"item": {"type": "commandExecution", "aggregatedOutput": "private output"}}],
                    "nextCursor": "next"}
        raise AssertionError(method)


@pytest.mark.parametrize("paginated", [True, False])
def test_codex_import_loads_text_without_resuming_or_prompting(paginated):
    conn = NativeCodex(paginated=paginated)
    data = asyncio.run(codex_history(conn, None, "one", "/work"))
    assert data["messages"] == [{"role": "user", "text": "Question"}, {"role": "assistant", "text": "Answer"}]
    assert data["native_project_id"] == "canonical-project"
    assert not data["can_resume"]
    assert asyncio.run(codex_history(NativeCodex(paginated=paginated), None, "one", None))["cwd"] == "/work"


def test_codex_import_indexes_only_metadata_and_checks_original_folder():
    conn = NativeCodex()
    page = asyncio.run(codex_history(conn, None, None, None))
    assert page["next_cursor"] == "opaque" and page["sessions"][0]["title"] == "A chat"
    assert page["sessions"][0]["native_project_id"] == "canonical-project"
    assert conn.methods == ["initialize", "initialized", "thread/list"]
    with pytest.raises(AgentError, match="folder changed"):
        asyncio.run(codex_history(conn, None, "one", "/other"))
    assert conn.methods[-1] == "thread/read"
