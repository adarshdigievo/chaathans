import asyncio

import pytest

from test_core_api import Runtime, client, eventually, post, project


class TitleRuntime(Runtime):
    def __init__(self, proposals):
        super().__init__()
        self.proposals = iter(proposals)
        self.pause = False
        self.reported = []

    def providers(self):
        return [{"id": "codex", "available": True}]

    async def run_agent(self, *, emit, cancel, provider, model, session_key, request_chat_title=False, **kwargs):
        self.calls.append((provider, model, request_chat_title, session_key))
        title = next(self.proposals)
        if title is not None:
            self.reported.append(await emit({"type":"set_chat_title", "arguments":{"title":title}}))
        if title == "Abort candidate":
            raise RuntimeError("Simulated adapter interruption")
        while self.pause and not cancel.is_set():
            await asyncio.sleep(.01)
        return {"text": "The response body.", "session_id": "active", "stop_reason": "end_turn"}


def send(http, chat, model="model-a"):
    return post(http, f"/chats/{chat}/messages", {
        "provider":"codex", "model":model, "content":"Please diagnose the intermittent invoice import failures."
    })["run"]["id"]


def finished(http, run, status="completed"):
    eventually(lambda: http.get(f"/api/runs/{run}").json()["status"] == status)


@pytest.mark.parametrize("opener", ["hi", "Hello!"])
def test_automatic_title_note_is_not_a_reply(tmp_path, opener):
    class Greeting(TitleRuntime):
        async def run_agent(self, *, prompt, emit, request_chat_title=False, **kwargs):
            if not prompt.endswith(opener):
                assert self.listed and request_chat_title
                assert not kwargs.get("defer_chat_title")
                return await super().run_agent(emit=emit, request_chat_title=request_chat_title, **kwargs)
            self.listed = kwargs.get("defer_chat_title")
            if request_chat_title:
                await emit({"type": "delta", "message_id": "intro",
                            "text": "I’ll give this chat a short title in the sidebar."})
                await emit({"type": "set_chat_title", "arguments": {"title": "Greeting"}})
            await emit({"type": "delta", "message_id": "answer", "text": "Hi, I’m Codex!"})
            return {"text": "Hi, I’m Codex!", "stop_reason": "end_turn"}

    with client(tmp_path, Greeting(["Invoice import failures"])) as http:
        chat = post(http, "/chats")["id"]
        run = post(http, f"/chats/{chat}/messages", {"provider": "codex", "content": opener})["run"]
        finished(http, run["id"])
        result = http.get("/api/chats/" + chat).json()
        assert [m["content"] for m in result["messages"] if m["role"] == "assistant"] == ["Hi, I’m Codex!"]
        assert result["title"] == opener
        assert not result.get("title_attempts")
        finished(http, send(http, chat, model=None))
        assert http.get("/api/chats/" + chat).json()["title"] == "Invoice import failures"


def test_first_task_after_greeting_selects_its_own_title_model(tmp_path):
    agent = TitleRuntime([None, None, None, "Task title"])
    with client(tmp_path, agent) as http:
        chat = post(http, "/chats")["id"]
        hello = post(http, f"/chats/{chat}/messages", {"provider": "codex", "content": "Hi!"})["run"]
        finished(http, hello["id"])
        for model in ("model-a", "model-b", "model-a"):
            finished(http, send(http, chat, model))
        assert [requested for _, _, requested, _ in agent.calls] == [False, True, False, True]
        assert http.get("/api/chats/" + chat).json()["title"] == "Task title"


@pytest.mark.parametrize("has_project", [False, True])
def test_same_model_supplies_title_on_ordinary_turn_and_preserves_the_session(tmp_path, has_project):
    agent = TitleRuntime(["Invoice import failures", "Unrequested rename"])
    with client(tmp_path / "data", agent) as http:
        settings = {"project_id": project(http, tmp_path)["id"]} if has_project else {}
        chat = post(http, "/chats", settings)["id"]
        original = send(http, chat)
        finished(http, original)
        result = http.get("/api/chats/" + chat).json()
        assert result["title"] == "Invoice import failures" and result["title_source"] == "model"
        assert result["title_updated_by_run_id"] == original
        assert result["messages"][-1]["content"] == "The response body."
        second = send(http, chat)
        finished(http, second)
        assert [row[:3] for row in agent.calls] == [("codex", "model-a", True), ("codex", "model-a", False)]
        assert agent.calls[0][3] == agent.calls[1][3]
        assert http.get("/api/chats/" + chat).json()["title"] == "Invoice import failures"
        assert "error" in agent.reported[-1]


def test_title_retries_only_on_the_original_model_and_stops_after_two_attempts(tmp_path):
    agent = TitleRuntime([None, None, None, "Late unsolicited proposal"])
    with client(tmp_path, agent) as http:
        chat = post(http, "/chats")["id"]
        for model in ("model-a", "model-b", "model-a", "model-a"):
            finished(http, send(http, chat, model))
        assert [requested for _, _, requested, _ in agent.calls] == [True, False, True, False]
        assert http.get("/api/chats/" + chat).json()["title_source"] == "prompt"


def test_failed_and_manually_renamed_chats_keep_their_authorized_title(tmp_path):
    agent = TitleRuntime(["Abort candidate", "Retried title", "Unrequested title"])
    with client(tmp_path, agent) as http:
        chat = post(http, "/chats")["id"]
        failed = send(http, chat)
        finished(http, failed, "failed")
        original = http.get("/api/chats/" + chat).json()
        assert original["title_source"] == "prompt"
        agent.pause = True
        retry = post(http, f"/runs/{failed}/retry")["run"]["id"]
        eventually(lambda: len(agent.reported) == 2)
        # The same spelling is still an explicit human choice.
        http.patch("/api/chats/" + chat, json={"title": original["title"]}).raise_for_status()
        agent.pause = False
        finished(http, retry)
        result = http.get("/api/chats/" + chat).json()
        assert (result["title"], result["title_source"]) == (original["title"], "manual")
        named = post(http, "/chats", {"title": "New chat"})["id"]
        finished(http, send(http, named))
        assert http.get("/api/chats/" + named).json()["title"] == "New chat"
        assert not agent.calls[-1][2]


def test_cancelled_turn_discards_its_pending_title(tmp_path):
    agent = TitleRuntime(["Temporary title"])
    agent.pause = True
    with client(tmp_path, agent) as http:
        chat = post(http, "/chats")["id"]
        run = send(http, chat)
        eventually(lambda: agent.reported)
        post(http, f"/runs/{run}/cancel")
        finished(http, run, "cancelled")
        assert http.get("/api/chats/" + chat).json()["title_source"] == "prompt"


def test_untitled_import_keeps_the_title_from_the_import_source(tmp_path):
    class ImportedRuntime(TitleRuntime):
        async def list_native_sessions(self, provider, cursor):
            return {"supported":True, "sessions":[{"id":"native", "cwd":str(tmp_path), "title":"New chat"}]}

        async def load_native_session(self, provider, session_id, cwd):
            return {"messages":[{"role":"assistant", "text":"Imported reply."}], "can_resume":False}

    agent = ImportedRuntime(["Unrequested title"])
    with client(tmp_path / "data", agent) as http:
        http.get("/api/providers/codex/sessions").raise_for_status()
        chat = post(http, "/providers/codex/sessions/import", {"session_id":"native", "project_id":None})["chat_id"]
        finished(http, send(http, chat))
        assert http.get("/api/chats/" + chat).json()["title"] == "New chat"
        assert not agent.calls[0][2] and "error" in agent.reported[0]
