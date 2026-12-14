import asyncio

import pytest

from chaathans.agent_runtime import session_servers
from test_core_api import Runtime, client, eventually, post


class VisualWriter(Runtime):
    def __init__(self):
        super().__init__()
        self.results = []
        self.paused = False
        self.fail = False

    def providers(self):
        return [{"id": "codex", "available": True}]

    async def run_agent(self, *, emit, extensions, **kwargs):
        self.calls.append(extensions)
        await emit({"type": "delta", "text": "Checking the values."})
        for args in (
            {"title": "Invalid", "html": "<p>" + "é" * 6000},
            {"title": "Invalid", "html": "<script>const secret='example_only_123'</script>"},
            {"title": "Invalid", "html": "<svg/>", "pages": True},
            {"title": "Compare slopes", "html": '<input type="range" id="slope">'},
            {"title": "Duplicate", "html": "<b>Another visual</b>"},
        ):
            self.results.append(await emit({"type": "show_visual", "arguments": args}))
        while self.paused:
            await asyncio.sleep(0.01)
        if self.fail:
            raise RuntimeError("Interrupted after generating a visual")
        await emit({"type": "delta", "new_message": True, "text": "Higher slopes rise faster."})
        return {"text": "Higher slopes rise faster.", "stop_reason": "end_turn"}


def send(http, chat):
    return post(http, f"/chats/{chat}/messages", {"content": "How does slope work?"})["run"]["id"]


def finished(http, run, status="completed"):
    eventually(lambda: http.get("/api/runs/" + run).json()["status"] == status)


def test_only_an_opted_in_completed_answer_can_render_one_isolated_visual(tmp_path):
    agent = VisualWriter()
    frame = {"sec-fetch-dest": "iframe"}
    with client(tmp_path, agent) as http:
        chat = post(http, "/chats")["id"]
        assert http.patch("/api/preferences", json={"dynamic_chat_ui": "yes"}).status_code == 422
        finished(http, send(http, chat))
        assert not agent.calls[-1].get("dynamic_chat_ui")
        original = http.app.state.host.store.items("run", chat_id=chat)[0]["session_key"]
        assert all("error" in result for result in agent.results)
        http.patch("/api/preferences", json={"dynamic_chat_ui": True}).raise_for_status()
        run = send(http, chat)
        finished(http, run)
        assert agent.calls[-1]["dynamic_chat_ui"]
        assert http.app.state.host.store.get("run", run)["session_key"] == original
        assert ["error" in result for result in agent.results[-5:]] == [True, True, True, False, True]
        response = http.get("/api/chats/" + chat)
        assert "<input" not in response.text
        messages = response.json()["messages"]
        assert [m.get("visual_title") for m in messages if m.get("visual_title")] == ["Compare slopes"]
        assert messages[-1]["content"] == "Higher slopes rise faster."
        visual = "/api/messages/" + messages[-1]["id"] + "/visual"
        assert http.get(visual).status_code == 404
        assert http.get("/api/messages/" + messages[-2]["id"] + "/visual", headers=frame).status_code == 404
        assert http.get("/api/messages/" + messages[0]["id"] + "/visual", headers=frame).status_code == 404
    with client(tmp_path, agent) as http:
        result = http.get(visual, headers=frame)
        assert result.is_success and '<input type="range"' in result.text
        assert "chaathans-capabilities" not in result.text
        assert "sandbox allow-scripts;" in result.headers["Content-Security-Policy"]
        assert "connect-src 'none'" in result.headers["Content-Security-Policy"]
        http.patch("/api/preferences", json={"dynamic_chat_ui": False}).raise_for_status()
        assert http.get(visual, headers=frame).status_code == 404
        finished(http, send(http, chat))
        assert not agent.calls[-1].get("dynamic_chat_ui")
        http.patch("/api/preferences", json={"dynamic_chat_ui": True}).raise_for_status()
        assert http.get(visual, headers=frame).is_success
        http.patch("/api/chats/" + chat, json={"archived": True}).raise_for_status()
        http.delete("/api/chats/" + chat, params={"confirm": chat}).raise_for_status()
        assert not http.app.state.host.store.items("chat_visual")
        assert http.get(visual, headers=frame).status_code == 404


@pytest.mark.parametrize("fail", [False, True])
def test_disabled_mid_turn_or_failed_reply_never_saves_the_staged_visual(tmp_path, fail):
    agent = VisualWriter()
    agent.paused = True
    agent.fail = fail
    with client(tmp_path, agent) as http:
        http.patch("/api/preferences", json={"dynamic_chat_ui": True}).raise_for_status()
        chat = post(http, "/chats")["id"]
        run = send(http, chat)
        try:
            eventually(lambda: len(agent.results) == 5)
            assert agent.results[3]["ok"]
            assert not http.app.state.host.store.items("chat_visual")
            if not fail:
                http.patch("/api/preferences", json={"dynamic_chat_ui": False}).raise_for_status()
        finally:
            agent.paused = False
        finished(http, run, "failed" if fail else "completed")
        assert not http.app.state.host.store.items("chat_visual")
        assert "visual_title" not in http.get("/api/chats/" + chat).text


@pytest.mark.parametrize("scope", [(True, False, False), (False, True, False), (False, False, True)])
def test_reused_session_drops_visual_capability_outside_foreground_chats(tmp_path, scope):
    session_servers(tmp_path, {"dynamic_chat_ui": True}, False, False, False)
    marker = tmp_path / "workspace-proposals/visual-capable"
    assert marker.is_file()
    session_servers(tmp_path, {"dynamic_chat_ui": True}, *scope)
    assert not marker.exists()
