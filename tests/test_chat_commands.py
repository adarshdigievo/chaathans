import asyncio

from chaathans.chat_commands import catalog
from test_core_api import Runtime, client, eventually, post, project


class CommandAgent(Runtime):
    def __init__(self):
        super().__init__()
        self.probes = []

    def providers(self):
        return [{"id": "codex", "available": True}]

    async def discover_commands(self, provider, cwd, extensions, *, model=None, effort=None):
        self.probes.append((provider, cwd, extensions, model, effort))
        await asyncio.sleep(0)
        return [{"name": "goal"}, {"name": "$outline", "description": "Outline a document."},
                {"name": "allow-all"}, {"name": "skills"}]


def test_native_picker_and_explicit_dispatch_respect_scope_and_collisions(tmp_path):
    runtime = CommandAgent()
    with client(tmp_path / "state", runtime) as http:
        folder = project(http, tmp_path)
        chat = post(http, "/chats", {"provider": "codex", "project_id": folder["id"]})
        path = "/api/providers/codex/commands?chat_id=" + chat["id"]
        listing = http.get(path).json()["commands"]
        assert [row["invocation"] for row in listing if not row.get("disabled_reason")] == ["/goal", "$outline", "/skills"]
        assert listing[1]["kind"] == "skill"
        assert http.get(path).json()["commands"] == listing
        assert len(runtime.probes) == 1 and runtime.probes[0][1].samefile(folder["path"])
        endpoint = "/api/chats/" + chat["id"] + "/messages"
        rejected = [{"native_command": "/allow-all", "content": "/allow-all"},
                    {"native_command": "$outline", "content": "/goal unrelated"},
                    {"native_command": "/skills", "content": "/skills", "context_chat_ids": [chat["id"]]}]
        for body in rejected:
            assert http.post(endpoint, json=body).status_code in {409, 422}
        native = http.post(endpoint, json={"content": "/goal list", "native_command": "/goal"}).json()["run"]
        eventually(lambda: http.get("/api/runs/" + native["id"]).json()["status"] == "completed")
        assert runtime.calls[-1]["native_command"] == "/goal list"
        local = http.post(endpoint, json={"content": "/goal draft an outline"}).json()
        assert local["goal"]["objective"] == "draft an outline"
        http.patch("/api/projects/" + folder["id"], json={"file_edits": "review"}).raise_for_status()
        assert http.get(path).json()["commands"] == []
        assert http.post(endpoint, json={"native_command": "/skills", "content": "/skills"}).status_code == 409


def test_advertised_skill_names_cannot_override_permission_controls():
    rows = catalog("copilot", [{"name": "allow-all"}, {"name": "allow-all"}, {"name": "two words"},
                              {"name": "chaathans-skills:notes"}, {"name": "$outline"}], [{"name": "allow-all"}])
    assert len(rows) == 3 and rows[0]["disabled_reason"]
    assert [r["invocation"] for r in rows[1:]] == ["/chaathans-skills:notes", "$outline"]


def test_actual_session_commands_remain_available_only_in_their_chat_and_model(tmp_path):
    class ProjectSkills(CommandAgent):
        async def run_agent(self, *, emit, **kwargs):
            await emit({"type": "available_commands", "commands": [{"name": "$checkout-skill"}]})
            return await super().run_agent(emit=emit, **kwargs)

    runtime = ProjectSkills()
    with client(tmp_path / "state", runtime) as http:
        folder = project(http, tmp_path)
        opts = {"project_id": folder["id"], "provider": "codex", "model": "writer-a", "effort": "high"}
        a, b = (post(http, "/chats", opts) for _ in range(2))
        def get(c, **values):
            rows = http.get("/api/providers/codex/commands", params={"chat_id": c["id"], **values}).json()["commands"]
            return [r["invocation"] for r in rows]
        run = post(http, "/chats/" + a["id"] + "/messages", {"content": "First chat"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        assert get(a) == ["$checkout-skill"]
        assert "$checkout-skill" not in get(b)
        assert "$checkout-skill" not in get(a, model="writer-b", effort="low")
        assert runtime.probes[-1][-2:] == ("writer-b", "low")
        assert get(a) == ["$checkout-skill"]
        assert runtime.probes[-1][-2:] == ("writer-b", "low")


def test_reserved_native_names_with_skill_spelling_are_disabled():
    for name in ("Allow-All", "$allow-all", "chaathans-skills:YolO", "tools:remote-control", "share", "delegate"):
        row, = catalog("copilot", [{"name": name}], [{"name": name}])
        assert row["disabled_reason"]
