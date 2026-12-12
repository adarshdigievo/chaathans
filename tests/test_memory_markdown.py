import pytest

from test_core_api import client, eventually, post


def exported(http):
    result = http.get("/api/memories/export")
    result.raise_for_status()
    body = result.json()
    assert body["filename"].endswith(".md")
    return body["markdown"]


def preview(http, document, mappings=None):
    request = {"markdown": document, "scope_map": mappings or {}}
    result = post(http, "/memories/import", request)
    return result, {**request, "apply": True, "preview_token": result["preview_token"]}


def test_edit_export_and_keep_local_history(tmp_path):
    data = tmp_path / "host"
    fancy = "## Check \u03b1\n\n- preserve lists\n- and `code`\n\n> Nested quote\n<!-- rule {} -->"
    with client(data) as http:
        original = post(http, "/memories", {"content": fancy, "condition":"When <!-- --> matters",
                        "kind":"preference", "skills":["copy-editor"], "keywords":["publish"]})
        retired = post(http, "/memories", {"content":"Private retired example"})
        http.patch("/api/memories/"+retired["id"],json={"active":False}).raise_for_status()
        independent = post(http,"/memories",{"content":"My first draft"})
        chat = post(http, "/chats")
        run = post(http, "/chats/"+chat["id"]+"/messages", {"content":"Publish the notes."})["run"]["id"]
        eventually(lambda: http.get("/api/runs/"+run).json()["status"] == "completed")

        document = exported(http)
        assert "Private retired example" not in document
        assert 'When \\u003c!-- --\\u003e matters' in document
        assert "> ## Check \u03b1\n>\n> - preserve lists" in document
        unchanged, _ = preview(http, document.replace("\n","\r\n"))
        assert unchanged["unchanged"] == 2 and unchanged["updated"] == 0
        http.patch("/api/memories/"+independent["id"],json={"content":"My new draft"}).raise_for_status()
        changed = document.replace("preserve lists","preserve nested lists").replace(', "skills": ["copy-editor"]', '')
        planned, apply = preview(http, changed)
        assert planned["updated"] == planned["unchanged"] == 1 and planned["ready"]
        assert http.get("/api/memories/"+original["id"]).json()["revision"] == 1
        post(http,"/memories/import",apply)
        retried = post(http,"/memories/import",apply)
        assert retried["unchanged"] == 2 and retried["updated"] == 0

    with client(data) as http:
        entry = http.get("/api/memories/"+original["id"]).json()
        assert entry["revision"] == 2 and entry["source"] == original["source"]
        assert entry["content"] == fancy.replace("preserve lists","preserve nested lists")
        assert entry["keywords"] == ["publish"] and entry["condition"] == "When <!-- --> matters"
        assert entry["skills"] == []
        assert http.get("/api/memories/"+independent["id"]).json()["content"] == "My new draft"
        previous = http.get("/api/runs/"+run+"/memories").json()
        assert next(item for item in previous if item["id"]==original["id"])["content"] == fancy


def test_portable_global_project_and_folderless_chat_need_real_destinations(tmp_path):
    folder = tmp_path / "sdk"
    folder.mkdir()
    with client(tmp_path/"from") as http:
        project = post(http,"/projects",{"path":str(folder)})
        chat = post(http,"/chats",{"title":"same name"})
        global_rule = post(http,"/memories",{"content":"Write reports concisely."})
        scoped = post(http,"/memories",{"chat_id":chat["id"], "content":"Use this experiment's abbreviations."})
        repo_rule = post(http,"/memories",{"project_id":project["id"], "workflows":["pull_request"],
                                         "prepare_pr_fixes":True, "content":"Repair contributor PRs locally."})
        document = exported(http)

    with client(tmp_path/"to") as http:
        target_project = post(http,"/projects",{"path":str(folder)})
        target_chat = post(http,"/chats",{"title":"same name"})
        unrelated = post(http,"/chats",{"title":"same name", "project_id":target_project["id"]})
        unresolved, apply = preview(http,document)
        assert unresolved["policy_count"] == 1 and unresolved["ready"] is False
        assert http.post("/api/memories/import", json=apply).status_code == 422
        assert not http.get("/api/memories").json()
        keys = {scope["kind"]:scope["key"] for scope in unresolved["scopes"]}
        mappings = {keys["project"]:target_project["id"],keys["chat"]:target_chat["id"]}
        assert http.post("/api/memories/import",json={"markdown":document,
            "scope_map":{keys["project"]:target_chat["id"]}}).status_code == 422
        planned, apply = preview(http, document, mappings)
        assert planned["ready"] and planned["created"] == 3
        assert post(http, "/memories/import", apply)["created"] == 3
        assert post(http, "/memories/import", apply)["unchanged"] == 3
        copied = {m["id"]:m for m in http.get("/api/memories").json()}
        assert copied[scoped["id"]]["chat_id"] == target_chat["id"] and copied[scoped["id"]]["project_id"] is None
        assert copied[repo_rule["id"]]["project_id"] == target_project["id"]
        assert copied[repo_rule["id"]]["prepare_pr_fixes"] and copied[repo_rule["id"]]["source"] == "Imported from Markdown"
        assert "source_chat_id" not in copied[scoped["id"]]
        for owner, expected in [(target_chat, {global_rule["id"],scoped["id"]}), (unrelated, {global_rule["id"]})]:
            run = post(http, "/chats/"+owner["id"]+"/messages", {"content":"Write the experiment report."})["run"]["id"]
            eventually(lambda: http.get("/api/runs/"+run).json()["status"] == "completed")
            assert {x["id"] for x in http.get("/api/runs/"+run+"/memories").json()} == expected


def test_stale_import_and_mismatched_preview_cannot_write_part_of_a_batch(tmp_path):
    with client(tmp_path) as http:
        first = post(http,"/memories",{"content":"First rule"})
        second = post(http,"/memories",{"content":"Second rule"})
        changes = exported(http).replace("> First rule","> Edit first").replace("> Second rule","> Edit second")
        _, apply = preview(http, changes)
        altered = {**apply,"markdown":changes.replace("Edit first","Other change")}
        assert http.post("/api/memories/import",json=altered).status_code == 409
        http.patch("/api/memories/"+second["id"],json={"content":"A simultaneous edit"}).raise_for_status()
        assert http.post("/api/memories/import",json=apply).status_code == 409
        assert http.get("/api/memories/"+first["id"]).json()["content"] == "First rule"
        assert http.get("/api/memories/"+second["id"]).json()["content"] == "A simultaneous edit"
        fresh = exported(http).replace("> First rule","> Edited first")
        _, current = preview(http, fresh)
        http.patch("/api/memories/"+first["id"],json={"active":False}).raise_for_status()
        assert http.post("/api/memories/import",json=current).status_code == 409
        assert http.get("/api/memories/"+first["id"]).json()["active"] is False


def test_plain_markdown_requires_owner_to_choose_scope_and_preserves_body(tmp_path):
    with client(tmp_path) as http:
        chat = post(http, "/chats")
        document = "# Release rubric\n\n1. Include the delta.\n2. Explain the sample size."
        p, unresolved = preview(http, document)
        assert not p["ready"] and p["scopes"] == [{"kind":"unassigned","key":"document","label":"Markdown document","target_id":None}]
        assert http.post("/api/memories/import",json=unresolved).status_code == 422
        p, apply = preview(http, document, {"document":"chat:"+chat["id"]})
        assert p["ready"] and p["scopes"][0]["kind"] == "unassigned"
        assert http.post("/api/memories/import", json={**apply,"scope_map":{"document":"global"}}).status_code == 409
        assert post(http,"/memories/import",apply)["created"] == 1
        assert post(http,"/memories/import",apply)["unchanged"] == 1
        note, = http.get("/api/memories").json()
        assert note["content"] == document and note["kind"] == "note" and note["chat_id"] == chat["id"]
        assert not note["prepare_pr_fixes"]
        p, apply = preview(http, document, {"document":"global"})
        assert post(http,"/memories/import",apply)["created"] == 1


@pytest.mark.parametrize("change", [
    lambda text:text.replace("memories v1","memories v99"),
    lambda text:text.replace("> Mark changes locally.", "Unquoted and ambiguous."),
    lambda text:text.replace("> Mark changes locally.", "> Mark changes locally.\n## A misplaced heading"),
    lambda text:text.replace('"kind": "rule"', '"kind": "rule", "kind": "note"'),
    lambda text:text.replace('"kind": "rule"', '"kind": "rule", "source_message_id": "forged"'),
    lambda text:text.replace('"kind": "rule"', '"kind": "rule", "prepare_pr_fixes": "yes"'),
    lambda text:text.replace('"kind": "rule"', '"kind": "rule", "prepare_pr_fixes": true'),
])
def test_malformed_or_forged_bundle_has_no_effect(tmp_path,change):
    with client(tmp_path) as http:
        rule = post(http,"/memories",{"content":"Mark changes locally."})
        response = http.post("/api/memories/import",json={"markdown": change(exported(http))})
        assert response.status_code == 422
        assert http.get("/api/memories/"+rule["id"]).json() == rule
