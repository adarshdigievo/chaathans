import json
from uuid import uuid4

from test_core_api import client, post
from test_native_history import HistoryRuntime


def test_codex_projectless_follows_session_marker_for_chats_with_the_same_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    codex_home = tmp_path / "codex"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(codex_home))
    folder = tmp_path / "Documents" / "Codex" / "2026-11-22" / "local-folder"
    folder.mkdir(parents=True)
    one_off, ordinary, chosen, assigned, assigned_at_replay = (str(uuid4()) for _ in range(5))
    marked_ids = [one_off, chosen, assigned, assigned_at_replay]
    (codex_home / ".codex-global-state.json").write_text(json.dumps({
        "projectless-thread-ids": marked_ids,
        "electron-owner-value:thread-projectless-output-directories:" + "a" * 64: {
            identifier: str(folder / "outputs") for identifier in marked_ids
        },
    }))

    class CodexHistory(HistoryRuntime):
        def providers(self):
            return [{"id":provider, "available":True, "allowance_account":self.account} for provider in ("codex", "test")]

        async def list_native_sessions(self, provider, cursor):
            sessions = [{"id":identifier, "cwd":str(folder)} for identifier in (ordinary, *marked_ids)]
            sessions[3]["native_project_id"] = "native-project"
            return {"sessions":sessions}

        async def load_native_session(self, provider, session_id, cwd):
            data = await super().load_native_session(provider, session_id, cwd)
            if session_id == assigned_at_replay:
                data["native_project_id"] = "native-project"
            return data

    runtime = CodexHistory(folder)
    endpoint = "/providers/codex/sessions"
    with client(tmp_path / "data", runtime) as http:
        target = post(http, "/projects", {"path":str(folder)})["id"]
        page = http.get("/api" + endpoint).json()
        regular, marked, _, assigned_entry, replay_entry = page["sessions"]
        assert regular["suggested_project_id"] == target and "project_path" not in regular
        assert marked["project_path"] is None and marked["suggested_project_id"] is None
        assert regular["cwd"] == marked["cwd"] == str(folder)
        assert assigned_entry["suggested_project_id"] == target and "project_path" not in assigned_entry
        assert replay_entry["project_path"] is None
        for session_id in (one_off, ordinary, chosen, assigned, assigned_at_replay):
            destination = None if session_id == one_off else target
            request = {"session_id":session_id, "account":page["account"]}
            if session_id == chosen:
                request["project_id"] = target
            saved = post(http, endpoint + "/import", request)
            chat = http.get("/api/chats/" + saved["chat_id"]).json()
            assert chat["project_id"] == destination
            assert chat["native_import"]["cwd"] == str(folder)
            assert chat["native_import"]["session_id"] == session_id
            if session_id in (assigned, assigned_at_replay):
                assert chat["native_import"]["native_project_id"] == "native-project"
            assert saved["can_resume"] == (destination is not None)
        other_provider = "/providers/test/sessions"
        other_session = http.get("/api" + other_provider).json()["sessions"][1]
        assert other_session["id"] == one_off and other_session["suggested_project_id"] == target
        other = post(http, other_provider + "/import", {"session_id":one_off})
        assert http.get("/api/chats/" + other["chat_id"]).json()["project_id"] == target
