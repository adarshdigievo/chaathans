from concurrent.futures import ThreadPoolExecutor

import pytest

from chaathans import suggestions
from chaathans.store import Problem
from test_core_api import client, eventually, post, project


def idea(store, **changes):
    fields = dict(kind="research", title="Compare the recorded results", reason="Two checks recorded different outcomes.",
                  prompt="Explain the difference and cite the checks.", dedupe_key="fixture:comparison")
    return suggestions.record(store, **(fields | changes))


@pytest.mark.parametrize("scoped", [False, True])
def test_starts_one_persistent_editable_draft_with_no_execution(tmp_path, scoped):
    directory = tmp_path / "host"
    with client(directory) as http:
        store = http.app.state.host.store
        project_id = project(http,tmp_path)["id"] if scoped else None
        chat = post(http,"/chats",{"project_id":project_id,"title":"Source chat"})
        row = idea(store,project_id=project_id,chat_id=chat["id"])
        assert row["sources"] == [{"kind":"chat","id":chat["id"],"title":"Source chat"}]
        state = http.get("/api/state").json()
        assert state["suggestions"] == [row] and not state["runs"]
        path = "/suggestions/" + row["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            first,other = pool.map(lambda _:post(http,path+"/start"),range(2))
        assert first == other and first["prompt"] == row["prompt"]
        draft = first["chat"]
        assert draft["project_id"] == project_id and draft["suggestion_id"] == row["id"]
        assert draft["initial_draft"] == row["prompt"] and draft["suggestion_sources"] == row["sources"]
        assert len(store.items("chat")) == 2 and not store.items("run") and not store.items("message")
        assert http.post("/api"+path+"/dismiss").status_code == 409
    with client(directory) as http:
        assert not http.get("/api/state").json()["suggestions"]
        assert post(http,path+"/start") == first
        assert post(http,"/chats/"+draft["id"]+"/messages",{"content":"Here is my edited request."})["run"]["suggestion_id"] == row["id"]
        eventually(lambda: http.get("/api/chats/"+draft["id"]).json()["runs"][0]["status"] == "completed")
        assert not http.get("/api/chats/"+draft["id"]).json()["initial_draft"]
        followup = post(http,"/chats/"+draft["id"]+"/messages",{"content":"An independent follow-up."})
        assert "suggestion_id" not in followup["run"]


def test_dismissal_scope_and_transaction_survive_restart(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        with pytest.raises(RuntimeError):
            with store.transaction():
                idea(store)
                raise RuntimeError("aborted discovery transaction")
        assert not store.items("suggestion")
        for kind in ("task","watch","research","extension"):
            row = idea(store,kind=kind,dedupe_key=kind)
            path = "/api/suggestions/"+row["id"]
            assert http.post(path+"/start",headers={"Authorization":"Bearer wrong"}).status_code == 401
            assert http.post(path+"/dismiss").json()["status"] == "dismissed"
            assert http.post(path+"/dismiss").json()["status"] == "dismissed"
            assert http.post(path+"/start").status_code == 409
    with client(tmp_path) as http:
        store = http.app.state.host.store
        assert not suggestions.pending(store)
        assert idea(store,dedupe_key="task")["status"] == "dismissed"
        assert not store.items("chat") and not store.items("watch") and not store.items("extension")


def test_cross_project_chat_requires_explicit_foreground_selection(tmp_path):
    with client(tmp_path/"host") as http:
        store = http.app.state.host.store
        owner = project(http,tmp_path)["id"]
        origin = post(http,"/chats",{"title":"Primary","project_id":owner})["id"]
        foreign = post(http,"/chats",{"title":"Prior investigation"})["id"]
        target = dict(project_id=owner,chat_id=origin)
        outside = {"kind":"chat","id":foreign,"title":"invented"}
        with pytest.raises(Problem):
            idea(store,**target,sources=[outside])
        run = post(http,"/chats/"+origin+"/messages",{"content":"Compare the two","context_chat_ids":[foreign]})["run"]
        eventually(lambda: http.get("/api/runs/"+run["id"]).json()["status"] == "completed")
        citations = [outside, {"kind":"run","id":run["id"]}]
        row = idea(store,**target,sources=citations)
        assert row["sources"][0]["title"] == "Prior investigation"
        http.patch("/api/chats/"+foreign,json={"archived":True})
        assert not suggestions.pending(store)
        assert http.post("/api/suggestions/"+row["id"]+"/start").status_code == 409
        http.patch("/api/chats/"+foreign,json={"archived":False})
        assert suggestions.pending(store) == [row]


def test_optional_suggestions_release_deleted_chat_and_project_scope(tmp_path):
    with client(tmp_path/"host") as http:
        store = http.app.state.host.store
        p = project(http,tmp_path)
        source = post(http,"/chats",{"project_id":p["id"]})["id"]
        row = idea(store,project_id=p["id"],chat_id=source)
        addr = "/api/suggestions/"+row["id"]
        assert http.delete("/api/projects/"+p["id"]).is_success
        assert not suggestions.pending(store) and http.post(addr+"/start").status_code == 410
        post(http,"/projects",{"path":p["path"]})
        draft = http.post(addr+"/start").json()["chat"]["id"]

        def delete(identifier):
            http.patch("/api/chats/"+identifier,json={"archived":True}).raise_for_status()
            return http.delete("/api/chats/"+identifier,params={"confirm":identifier})

        assert delete(source).status_code == 409  # Existing draft still cites this chat.
        assert delete(draft).is_success
        assert http.post(addr+"/start").status_code == 409
        assert delete(source).is_success
        assert not store.items("suggestion")


def test_unlinked_pool_requires_both_active_projects_and_rechecks_before_start(tmp_path):
    with client(tmp_path/"host") as http:
        store = http.app.state.host.store
        primary = project(http,tmp_path,role="Maintainer")["id"]
        folder = tmp_path/"Other"; folder.mkdir()
        other = post(http,"/projects",{"path":str(folder),"role":"Maintainer"})["id"]
        origin = post(http,"/chats",{"project_id":primary,"title":"Delivery"})["id"]
        compared = post(http,"/chats",{"project_id":other,"title":"Queue comparison"})["id"]
        store.add("message",chat_id=compared,role="user",content="Never embed the newest foreign message")
        sources = [{"kind":"chat","id":compared}]
        def offer():
            return idea(store,project_id=primary,chat_id=origin,sources=sources)
        preferences = http.app.state.host.preferences_update
        preferences({"suggestion_project_ids":[other]})
        with pytest.raises(Problem): offer()
        preferences({"suggestion_project_ids":[primary,other]})
        row = offer()
        start = "/api/suggestions/"+row["id"]+"/start"
        preferences({"suggestion_project_ids":[]})
        assert not suggestions.pending(store)
        assert http.post(start).status_code == 422
        preferences({"suggestion_project_ids":[primary,other]})
        http.patch("/api/preferences",json={"initiative":"no"}).raise_for_status()
        assert not suggestions.pending(store)
        assert http.post(start).status_code == 422
        http.patch("/api/preferences",json={"initiative":"high"}).raise_for_status()
        draft = http.post(start).json()["chat"]
        assert "Never embed" not in str(draft)
        preferences({"suggestion_project_ids":[]})
        assert http.post(start).status_code == 422
        assert http.get("/api/chats/"+draft["id"]).json()["initial_draft"] == draft["initial_draft"]


def test_accepted_prompt_carries_bounded_source_evidence_and_no_foreign_transcript(tmp_path):
    with client(tmp_path/"host") as http:
        store = http.app.state.host.store
        p = project(http,tmp_path)
        chat = post(http,"/chats",{"project_id":p["id"]})
        run = store.add("run", chat_id=chat["id"],project_id=p["id"],origin="user",status="completed",
                        title="Check deliveries",summary="Three exact revisions passed. " + "x"*600 + "last withheld")
        row = idea(store,project_id=p["id"],chat_id=chat["id"],sources=[{"kind":"run","id":run["id"]}])
        reply = post(http,"/suggestions/"+row["id"]+"/start")
        assert reply["prompt"] == reply["chat"]["initial_draft"]
        assert "Three exact revisions passed." in reply["prompt"] and "last withheld" not in reply["prompt"]
        assert run["id"] in reply["prompt"] and not store.items("message",chat_id=reply["chat"]["id"])
