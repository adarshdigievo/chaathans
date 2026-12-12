import subprocess

from test_core_api import Runtime, client, eventually, post


def test_project_visibility_preserves_imported_chat_order_and_later_local_activity(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    profile = tmp_path / "state"
    with client(profile) as http:
        project_id = post(http, "/projects", {"path":str(folder)})["id"]
        store = http.app.state.host.store
        original = "2025-09-12T11:30:00Z"
        later = "2026-01-05T09:45:00Z"
        expected = {}
        for index, activity in enumerate((original, later)):
            row = store.add("chat", project_id=project_id, title=f"Imported {index}", archived=False,
                            updated_at=activity, native_import={"last_activity_at":original})
            expected[row["id"]] = activity
        historical = store.add("chat", project_id=project_id, title="Archived by older version", archived=False,
                               native_import={"last_activity_at":original})
        imported_only = store.add("chat", project_id=project_id, title="Historical native activity", archived=False,
                                  native_import={"last_activity_at":original})
        local_reply = "2025-09-12T11:30:00.000004Z"
        store.add("message", chat_id=historical["id"], role="user", content="A local follow-up", created_at=local_reply)
        assert http.delete("/api/projects/" + project_id).is_success
        for cid, activity in expected.items():
            assert store.get("chat", cid)["updated_at"] == activity
        for chat, activity in ((historical, local_reply), (imported_only, original)):
            cid = chat["id"]
            store.update("chat", cid, touch=False, updated_at=store.get("chat", cid)["archived_at"])
            expected[cid] = activity
    with client(profile) as http:
        assert post(http, "/projects", {"path":str(folder)})["id"] == project_id
        for cid, activity in expected.items():
            chat = http.get("/api/chats/" + cid).json()
            assert not chat["archived"] and chat["updated_at"] == activity


def test_remove_real_git_project_then_reopen_with_history_settings_and_paused_watches(tmp_path):
    repo = tmp_path / "Juniper SDK"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    marker = repo / "schema.json"
    marker.write_text('{"type":"object"}\n')
    head = (repo / ".git" / "HEAD").read_bytes()
    data = tmp_path / "state"
    with client(data, Runtime()) as http:
        project = post(http, "/projects", {"path":str(repo),"role":"Release analyst"})
        identifier = project["id"]
        watch = post(http, "/watches", {"project_id":identifier,"path":marker.name})
        chat = post(http, "/chats", {"project_id":identifier,"title":"Review retry behavior"})
        earlier = post(http, "/chats", {"project_id":identifier,"title":"Archived separately"})
        assert http.patch("/api/chats/"+earlier["id"], json={"archived":True}).is_success
        run = post(http, "/chats/"+chat["id"]+"/messages", {"content":"Read the current schema."})["run"]
        eventually(lambda: http.get("/api/runs/"+run["id"]).json()["status"] == "completed")
        result = http.delete("/api/projects/"+identifier)
        assert result.is_success, result.text
        state = http.get("/api/state").json()
        assert state["projects"] == [] and state["watches"] == []
        assert state["removed_projects"] == [{"id":identifier,"name":repo.name}]
        detail = http.get("/api/chats/"+chat["id"]).json()
        assert detail["archived"] and detail["project_id"] == identifier and detail["runs"][0]["id"] == run["id"]
        assert http.get("/api/runs/"+run["id"]).json()["status"] == "completed"
        assert http.get("/api/projects/"+identifier+"/files").status_code == 410
        assert http.post("/api/watches/"+watch["id"]+"/check",json={}).status_code == 410
        assert http.post("/api/chats",json={"project_id":identifier}).status_code == 410
        assert http.post("/api/projects",json={"path":str(repo),"mode":"init"}).status_code == 409
    with client(data, Runtime()) as http:
        assert not http.get("/api/state").json()["projects"]
        restored = post(http, "/projects", {"path":str(repo)})
        assert restored["id"] == identifier and restored["role"] == "Release analyst"
        state = http.get("/api/state").json()
        assert not state["removed_projects"] and state["watches"][0]["id"] == watch["id"] and not state["watches"][0]["enabled"]
        assert not http.get("/api/chats/"+chat["id"]).json()["archived"]
        assert http.get("/api/chats/"+earlier["id"]).json()["archived"]
        assert http.post("/api/projects",json={"path":str(repo)}).status_code == 409
    assert marker.read_text() == '{"type":"object"}\n'
    assert (repo/".git"/"HEAD").read_bytes() == head


def test_removing_occupied_project_is_atomic_and_can_retry_after_resolving(tmp_path):
    repo = tmp_path / "Project"
    repo.mkdir()
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        identifier = post(http,"/projects",{"path":str(repo)})["id"]
        endpoint = "/api/projects/"+identifier
        chat = post(http,"/chats",{"project_id":identifier})
        turn = post(http,"/chats/"+chat["id"]+"/messages",{"content":"wait here"})["run"]
        eventually(lambda: len(runtime.prompts))
        assert http.delete(endpoint).status_code == 409
        runtime.release = True
        eventually(lambda: http.get("/api/runs/"+turn["id"]).json()["status"]=="completed")
        store = http.app.state.host.store
        pending = store.add("approval",project_id=identifier,chat_id=chat["id"],status="pending",title="Review this local action")
        conflict = http.delete(endpoint)
        assert conflict.status_code == 409 and "Needs you" in conflict.json()["detail"]
        assert not http.get("/api/chats/"+chat["id"]).json()["archived"]
        store.update("approval",pending["id"],status="rejected")
        assert http.delete(endpoint).is_success
        assert store.get("approval",pending["id"])["status"] == "rejected"


def test_open_many_folders_reuses_active_and_removed_projects_and_reports_missing_paths(tmp_path):
    active, removed, fresh = [tmp_path / name for name in ("active", "removed", "fresh")]
    for path in (active, removed, fresh):
        path.mkdir()
    service = tmp_path / "data"
    with client(service) as http:
        active_id = post(http, "/projects", {"path": str(active)})["id"]
        removed_id = post(http, "/projects", {"path": str(removed), "role": "Contributor"})["id"]
        chat = post(http, "/chats", {"project_id": removed_id})
        assert http.delete("/api/projects/" + removed_id).is_success
        paths = [str(p) for p in (active, removed, fresh, active, service, tmp_path / "missing")]
        result = post(http, "/projects/open-folders", {"paths": paths})
        assert len(result["projects"]) == 3
        assert [p["id"] for p in result["projects"][:2]] == [active_id, removed_id]
        assert result["projects"][1]["role"] == "Contributor"
        assert [err["path"] for err in result["errors"]] == paths[-2:]
        assert not http.get("/api/chats/" + chat["id"]).json()["archived"]
        assert post(http, "/projects/open-folders", {"paths": paths}) == result
