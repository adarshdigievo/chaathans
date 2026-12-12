import pytest

from chaathans.agent_runtime import session_servers
from chaathans.native_extensions import record_proposal
from test_core_api import Runtime, client, eventually, post, project


class AutomationWriter(Runtime):
    async def run_agent(self, *, emit, **kwargs):
        self.capability = kwargs["extensions"].get("project_automation")
        event = {"type": "workspace_proposal", "proposal": {
            "tool": "propose_project_automation", "arguments": {"local_experiments": "on"}}}
        self.reply = await emit(event)
        assert self.reply == await emit(event)
        return await super().run_agent(emit=emit, **kwargs)


def test_interactive_chat_requests_local_experiments_without_changing_github_scope(tmp_path):
    writer = AutomationWriter()
    with client(tmp_path / "host", writer) as http:
        owner_project = project(http, tmp_path)
        identifier = owner_project["id"]
        chat = post(http, "/chats", {"project_id": identifier})
        assert http.patch("/api/preferences", json={"initiative": "no"}).is_success
        run = post(http, f"/chats/{chat['id']}/messages",
                   {"content": "Try improvements here and keep my own-PR scope."})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        store = http.app.state.host.store
        assert writer.capability
        approval, = store.items("approval", run_id=run["id"])
        assert approval["id"] == writer.reply["approval_id"]
        assert "Workspace initiative is Off" in approval["description"]
        assert store.get("project", identifier)["local_experiments"] == "inherit"
        assert post(http, "/approvals/" + approval["id"] + "/approve")["status"] == "approved"
        assert post(http, "/approvals/" + approval["id"] + "/approve")["status"] == "approved"
        updated = store.get("project", identifier)
        assert updated["local_experiments"] == "on" and updated["role"] == "Contributor"
        assert not updated["experiments_enabled"]
        assert http.patch("/api/preferences", json={"initiative": "medium"}).is_success
        assert store.get("project", identifier)["experiments_enabled"]


def test_only_the_requested_project_fields_can_change(tmp_path):
    with client(tmp_path / "host") as http:
        store = http.app.state.host.store
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        run = {"id": "owner-turn", "project_id": p["id"], "chat_id": chat["id"], "origin": "user", "message_id": "message"}
        def propose(args, **context):
            return record_proposal(store, {**run, **context},
                                   {"tool": "propose_project_automation", "arguments": args})

        for args in ({}, {"project_id": "other", "local_experiments": "on"}, {"local_experiments": "always"}):
            assert "error" in propose(args)
        for context in ({"project_id": None}, {"helper_of": "writer"}, {"origin": "watch"}, {"goal_id": "goal"}):
            assert "error" in propose({"local_experiments": "on"}, **context)
        assert http.patch("/api/preferences", json={"initiative": "high"}).is_success
        role = propose({"role": "Maintainer"})["approval_id"]
        preview = store.get("approval", role)["description"]
        assert "incoming issues" in preview and "eligible for local experiments" in preview
        assert post(http, "/approvals/" + role + "/reject")["status"] == "rejected"
        assert store.get("project", p["id"])["role"] == "Contributor"
        role = propose({"role": "Maintainer"}, id="new-turn")["approval_id"]
        pending = propose({"local_experiments": "on"})["approval_id"]
        assert http.patch("/api/projects/" + p["id"], json={"local_experiments": "off"}).is_success
        assert http.post("/api/approvals/" + pending + "/approve", json={}).status_code == 409
        assert post(http, "/approvals/" + role + "/approve")["status"] == "approved"
        updated = store.get("project", p["id"])
        assert updated["role"] == "Maintainer" and updated["local_experiments"] == "off"
        pending = propose({"local_experiments": "on"}, id="last-turn")["approval_id"]
        store.update("chat", chat["id"], project_id=None)
        assert http.post("/api/approvals/" + pending + "/approve", json={}).status_code == 409
        assert store.get("project", p["id"])["local_experiments"] == "off"


@pytest.mark.parametrize("access", [(True, False, False), (False, True, False), (False, False, True)])
def test_reused_mcp_session_removes_project_settings_from_unattended_catalog(tmp_path, access):
    session_servers(tmp_path, {"project_automation": True}, False, False, False)
    marker = tmp_path / "workspace-proposals/project-automation-capable"
    assert marker.is_file()
    session_servers(tmp_path, {"project_automation": True}, *access)
    assert not marker.exists()
