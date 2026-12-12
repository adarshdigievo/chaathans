import pytest

from chaathans.workspace_commands import plan_command
from test_core_api import client, post


@pytest.mark.parametrize(("command", "expected", "newer"), [
    ("Use dark mode", {"theme": "dark"}, {"theme": "light"}),
    ("Use an ocean theme", {"theme": "custom"}, {"theme": "light"}),
    ("Pin Open in PyCharm to the toolbar", {"ide_pinned": True, "editor": "pycharm"}, {"editor": "zed"}),
])
def test_local_appearance_card_applies_once_and_checks_the_original_preferences(tmp_path, command, expected, newer):
    with client(tmp_path) as http:
        chat = post(http, "/chats")
        url = f"/chats/{chat['id']}/messages"
        def request_card():
            reply = post(http, url, {"content": command})
            assert reply["run"] is None
            return reply["reply"]["proposal"]["approval_id"]

        approval = request_card()
        assert http.patch("/api/preferences", json=newer).is_success
        stale = http.post(f"/api/approvals/{approval}/approve", json={})
        assert stale.status_code == 409
        prefs = http.get("/api/state").json()["preferences"]
        assert newer.items() <= prefs.items()
        if "editor" in newer:
            assert not prefs["ide_pinned"]
        fresh = request_card()
        assert fresh != approval
        assert post(http, f"/approvals/{fresh}/approve")["status"] == "approved"
        assert expected.items() <= http.get("/api/state").json()["preferences"].items()
        assert http.patch("/api/preferences", json=newer).is_success
        assert post(http, f"/approvals/{fresh}/approve")["status"] == "approved"
        assert newer.items() <= http.get("/api/state").json()["preferences"].items()


def test_refresh_an_old_message_creates_one_approval_with_current_settings(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")
        other = post(http, "/chats")
        proposal = plan_command("Use dark mode")
        old = store.add("message", chat_id=chat["id"], role="assistant", proposal=proposal, content=proposal["description"])
        suffix = f"/messages/{old['id']}/workspace-preview"
        assert http.post(f"/api/chats/{other['id']}{suffix}").status_code == 404
        assert http.patch("/api/preferences", json={"theme": "light"}).is_success
        refresh = f"/chats/{chat['id']}{suffix}"
        first = post(http, refresh)
        assert post(http, refresh) == first
        record, = store.items("approval")
        assert record["id"] == first["approval_id"]
        assert record["value"]["based_on"] == {"theme": "light"}
        assert http.get("/api/state").json()["preferences"]["theme"] == "light"
        assert post(http, f"/approvals/{record['id']}/approve")["status"] == "approved"
        assert http.get("/api/state").json()["preferences"]["theme"] == "dark"
        assert post(http, refresh) == first
        assert len(store.items("approval")) == 1
