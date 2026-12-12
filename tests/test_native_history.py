import asyncio

from test_core_api import Runtime, client, eventually, post, project


class HistoryRuntime(Runtime):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.pages = []
        self.loaded = []
        self.account = "owner"
        self.signed_in = True

    def providers(self):
        return [{"id":"test", "available":self.signed_in, "allowance_account":self.account}]

    async def list_native_sessions(self, provider, cursor):
        self.pages.append((provider,cursor))
        ident = "two" if cursor else "one"
        return {"supported":True, "sessions":[{"id":ident, "cwd":str(self.directory),
                "title":"Native "+ident, "updated_at":"2026-11-01T12:10:00Z"}], "next_cursor":None if cursor else "next"}

    async def load_native_session(self, provider, session_id, cwd):
        self.loaded.append((provider, session_id, cwd))
        await asyncio.sleep(0.01)
        return {"can_resume":True,"messages":[
            {"role":"user","text":"Native user text","timestamp":"2026-11-01T12:00:00Z"},
            {"role":"assistant","text":"Native response","model":"native-fixture","effort":"deep"},
        ]}


def test_native_import_paginates_deduplicates_opens_original_folder_and_continues(tmp_path):
    original = tmp_path / "original"
    original.mkdir()
    runtime = HistoryRuntime(original)
    prefix = "/api/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        page = http.get(prefix).json()
        assert page["next_cursor"] == "next" and page["sessions"][0]["imported_chat_id"] is None
        assert http.get(prefix, params={"cursor":"next"}).json()["sessions"][0]["id"] == "two"
        assert not runtime.loaded
        response = http.post(prefix+"/import",json={"session_id":"two","use_session_folder":True}).json()
        assert response["can_resume"] and response["imported"]
        chat_id = response["chat_id"]
        identical = http.post(prefix+"/import",json={"session_id":"two","use_session_folder":True}).json()
        assert not identical["imported"] and identical["chat_id"] == chat_id and len(runtime.loaded) == 1
        chat = http.get("/api/chats/"+chat_id).json()
        assert chat["native_import"]["cwd"] == str(original)
        project = http.get("/api/projects/"+chat["project_id"]).json()
        assert (project["path"], project["role"], project["role_source"]) == (str(original), "Contributor", "default")
        assert [(m["role"],m["content"]) for m in chat["messages"]] == [("user","Native user text"),("assistant","Native response")]
        assert chat["messages"][0]["created_at"] == "2026-11-01T12:00:00Z"
        assert chat["messages"][1]["model"] == "native-fixture" and chat["messages"][1]["provider"] == "test"
        assert chat["messages"][1]["effort"] == "deep"
        assert not chat["runs"] and not runtime.prompts
        assert http.get(prefix, params={"cursor":"next"}).json()["sessions"][0]["imported_chat_id"] == chat_id
        sent = post(http, "/chats/"+chat_id+"/messages", {"content":"Continue this task."})
        eventually(lambda: http.get("/api/runs/"+sent["run"]["id"]).json()["status"] == "completed")
        assert runtime.calls[0]["imported_session_id"] == "two" and runtime.calls[0]["cwd"] == str(original)
        assert "Native response" not in runtime.prompts[0]


def test_import_mapping_and_missing_folder_continue_with_historical_context(tmp_path):
    runtime = HistoryRuntime(tmp_path/"gone")
    prefix = "/api/providers/test/sessions/import"
    with client(tmp_path/"data", runtime) as http:
        other = project(http, tmp_path)
        assert http.post(prefix,json={"session_id":"two","project_id":other["id"],"use_session_folder":True}).status_code == 422
        assert http.post(prefix,json={"session_id":"two","use_session_folder":True}).status_code == 422
        assert not http.get("/api/state").json()["chats"]
        saved = http.post(prefix,json={"session_id":"two","project_id":other["id"]}).json()
        assert not saved["can_resume"]
        ident = saved["chat_id"]
        sent = post(http,"/chats/"+ident+"/messages",{"content":"Continue this thread."})
        eventually(lambda: http.get("/api/runs/"+sent["run"]["id"]).json()["status"]=="completed")
        assert runtime.calls[0]["resume_id"] is None and "imported_session_id" not in runtime.calls[0]
        assert "Native response" in runtime.prompts[0] and runtime.calls[0]["cwd"] == other["path"]
        assert http.post(prefix,json={"session_id":"one"}).status_code == 422
        other_result = http.post(prefix,json={"session_id":"one","project_id":None}).json()
        chat = http.get("/api/chats/"+other_result["chat_id"]).json()
        assert chat["project_id"] is None and not chat["native_import"]["can_resume"]


def test_import_rejects_undiscovered_ids_and_account_switch_without_creating_placeholders(tmp_path):
    runtime = HistoryRuntime(tmp_path)
    prefix = "/api/providers/test/sessions"
    with client(tmp_path/"data", runtime) as http:
        assert http.post(prefix+"/import",json={"session_id":"invented"}).status_code == 404
        assert not runtime.loaded
        async def empty(*args):
            return {"messages":[],"detail":"No replay available."}
        runtime.load_native_session = empty
        assert http.post(prefix+"/import",json={"session_id":"one"}).status_code == 409
        async def switched(*args):
            runtime.account = "other"
            return {"messages":[{"role":"user","text":"never persisted"}]}
        runtime.load_native_session = switched
        assert http.post(prefix+"/import",json={"session_id":"one"}).status_code == 409
        assert not http.get("/api/state").json()["chats"]
        runtime.signed_in = False
        assert not http.get(prefix).json()["supported"]
        assert http.post(prefix+"/import",json={"session_id":"one"}).status_code == 409


def test_imported_ids_are_account_specific_and_a_switched_account_uses_local_context(tmp_path):
    folder = tmp_path / "original"
    folder.mkdir()
    runtime=HistoryRuntime(folder)
    with client(tmp_path/"data", runtime) as http:
        prefix="/api/providers/test/sessions"
        one=http.post(prefix+"/import",json={"session_id":"one","use_session_folder":True}).json()
        runtime.account="second-owner"
        assert http.get(prefix).json()["sessions"][0]["imported_chat_id"] is None
        two=http.post(prefix+"/import",json={"session_id":"one","use_session_folder":True}).json()
        assert one["chat_id"] != two["chat_id"]
        sent=post(http,"/chats/"+one["chat_id"]+"/messages",{"content":"Continue with local context"})
        eventually(lambda: http.get("/api/runs/"+sent["run"]["id"]).json()["status"]=="completed")
        assert "imported_session_id" not in runtime.calls[0] and "Native response" in runtime.prompts[0]
        runtime.account="owner"
        assert http.get(prefix).json()["sessions"][0]["imported_chat_id"] == one["chat_id"]


def test_import_cache_is_account_scoped_and_concurrent_import_replays_once(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    folder = tmp_path / "repo"
    folder.mkdir()
    runtime = HistoryRuntime(folder)
    endpoint = "/api/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        page = http.get(endpoint).json()
        assert http.get(endpoint).json() == page and len(runtime.pages) == 1
        request = {"session_id": "one", "account": page["account"], "use_session_folder": True}
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: http.post(endpoint + "/import", json=request), range(4)))
        assert all(r.status_code == 200 for r in responses)
        assert sum(r.json()["imported"] for r in responses) == len(runtime.loaded) == 1
        assert http.get(endpoint).json()["sessions"][0]["imported_chat_id"] == responses[0].json()["chat_id"]
        assert len(runtime.pages) == 1
        assert http.get(endpoint + "?refresh=true").status_code == 200 and len(runtime.pages) == 2
        runtime.account = "new owner"
        assert http.post(endpoint + "/import", json=request).status_code == 409
        assert http.get(endpoint).json()["sessions"][0]["imported_chat_id"] is None
        assert len(runtime.pages) == 3


def test_account_switch_during_native_listing_never_caches_the_other_accounts_page(tmp_path):
    runtime = HistoryRuntime(tmp_path)
    original = runtime.list_native_sessions
    async def switched(provider, cursor):
        runtime.account = "changed while reading"
        return await original(provider, cursor)
    runtime.list_native_sessions = switched
    endpoint = "/api/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        assert http.get(endpoint).status_code == 409
        runtime.account = "owner"
        runtime.list_native_sessions = original
        assert http.get(endpoint).status_code == 200 and len(runtime.pages) == 2


def test_automatic_import_uses_nearest_open_project_and_preserves_a_separate_checkout(tmp_path):
    outer = tmp_path / "workspace"
    inner = outer / "project"
    source = inner / "src"
    source.mkdir(parents=True)
    runtime = HistoryRuntime(source)
    endpoint = "/api/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        post(http, "/projects", {"path": str(outer)})
        project_id = post(http, "/projects", {"path": str(inner)})["id"]
        page = http.get(endpoint).json()
        assert page["sessions"][0]["suggested_project_id"] == project_id
        first = post(http, "/providers/test/sessions/import", {"session_id":"one"})
        detail = http.get("/api/chats/"+first["chat_id"]).json()
        assert detail["project_id"] == project_id and detail["native_import"]["cwd"] == str(source)
        assert not first["can_resume"]
        assert len(http.get("/api/state").json()["projects"]) == 2
        (source / ".git").write_text("gitdir: external-worktree")
        assert http.get(endpoint,params={"cursor":"next"}).json()["sessions"][0]["suggested_project_id"] is None
        second = post(http, "/providers/test/sessions/import", {"session_id":"two"})
        chat = http.get("/api/chats/"+second["chat_id"]).json()
        assert http.get("/api/projects/"+chat["project_id"]).json()["path"] == str(source)
        assert second["can_resume"]


def test_missing_listing_folder_is_recovered_from_replay_and_standalone_is_explicit(tmp_path):
    source = tmp_path / "native"
    source.mkdir()
    runtime = HistoryRuntime(source)
    listing, load = runtime.list_native_sessions, runtime.load_native_session
    async def list_without_folder(*args):
        page = await listing(*args)
        page["sessions"][0]["cwd"] = None
        return page
    async def replay_with_folder(*args):
        return {**await load(*args), "cwd":str(source)}
    runtime.list_native_sessions = list_without_folder
    runtime.load_native_session = replay_with_folder
    with client(tmp_path / "data", runtime) as http:
        endpoint = "/providers/test/sessions/import"
        attached = post(http, endpoint, {"session_id":"one"})
        detail = http.get("/api/chats/"+attached["chat_id"]).json()
        assert attached["can_resume"] and detail["native_import"]["cwd"] == str(source)
        assert http.get("/api/projects/"+detail["project_id"]).json()["path"] == str(source)
        standalone = post(http, endpoint, {"session_id":"two", "project_id":None})
        detail = http.get("/api/chats/"+standalone["chat_id"]).json()
        assert detail["project_id"] is None and detail["native_import"]["destination"] == "standalone"
