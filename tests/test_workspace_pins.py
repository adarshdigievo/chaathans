from chaathans import store as storage
from test_core_api import client, post


def test_project_and_chat_pin_destinations_are_independent_and_survive_restart(tmp_path, monkeypatch):
    data = tmp_path / "state"
    folder = tmp_path / "Tools"
    folder.mkdir()
    with client(data) as http:
        monkeypatch.setattr(storage, "now", lambda: "2026-01-01T00:00:00+00:00")
        project = post(http, "/projects", {"path":str(folder)})
        chat = post(http, "/chats", {"title":"Release notes", "project_id":project["id"]})
        monkeypatch.setattr(storage, "now", lambda: "2026-01-02T00:00:00+00:00")
        for collection, item in (("projects",project),("chats",chat)):
            url = "/api/" + collection + "/" + item["id"]
            for change in ({"top_pinned":True},{"sidebar_pinned":True},{"top_pinned":False}):
                response = http.patch(url, json=change)
                assert response.status_code == 200
                assert response.json()["updated_at"] == item["updated_at"]
            assert http.patch(url,json={"sidebar_pinned":"yes"}).status_code == 422
            for invalid in (None,1):
                assert http.patch(url,json={"top_pinned":invalid}).status_code == 422
            rename = {"name":"Tools v2"} if collection == "projects" else {"title":"Notes v2"}
            changed = http.patch(url,json=rename).json()
            assert changed["sidebar_pinned"] and not changed["top_pinned"]
            assert changed["updated_at"] != item["updated_at"]
    with client(data) as http:
        state = http.get("/api/state").json()
        for name,item in (("projects",project),("chats",chat)):
            row = next(row for row in state[name] if row["id"] == item["id"])
            assert row["sidebar_pinned"] and not row["top_pinned"]
