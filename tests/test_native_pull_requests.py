import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from chaathans.native_pull_requests import imported_pull_request
from test_core_api import client
from test_native_history import HistoryRuntime


@pytest.fixture
def copilot_index(tmp_path, monkeypatch):
    root = tmp_path / "copilot home"
    root.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(root))
    with closing(sqlite3.connect(root / "data.db", isolation_level=None)) as db:
        db.executescript("""
            CREATE TABLE workspaces(id PRIMARY KEY, session_id UNIQUE, created_pr_repo_full_name,
                created_pr_number, created_pr_html_url, source_pr_repo_full_name, source_pr_number, source_pr_html_url);
            CREATE TABLE workspace_session_aliases(session_id PRIMARY KEY, workspace_id);
            CREATE TABLE workspace_repo_contexts(workspace_id, repo_full_name, created_pr_number, source_pr_number,
                created_pr_html_url, source_pr_html_url);
        """)
        yield db


def test_explicit_copilot_links_follow_session_including_aliases_and_survive_import(tmp_path, copilot_index, monkeypatch):
    db = copilot_index
    session, alias = str(uuid4()), str(uuid4())
    db.execute("INSERT INTO workspaces VALUES ('workspace', ?, 'Juniper/sdk', 50, 'https://github.com/Juniper/sdk/pull/50', 'other/sdk', 5, NULL)", (session,))
    db.execute("INSERT INTO workspace_session_aliases VALUES (?, 'workspace')", (alias,))
    for native_id in [session, alias]:
        assert imported_pull_request({"provider":"copilot", "session_id":native_id}) == ("juniper/sdk", 50)
    assert imported_pull_request({"provider":"codex", "session_id":session}) is None
    assert imported_pull_request({"provider":"copilot", "session_id":str(uuid4())}) is None

    class Runtime(HistoryRuntime):
        def providers(self):
            return [{"id":"copilot", "available":True, "allowance_account":"owner"}]

        async def list_native_sessions(self, provider, cursor):
            return {"sessions":[{"id":session, "cwd":str(self.directory), "title":"SDK"}]}

    with client(tmp_path / "data", Runtime(tmp_path)) as http:
        result = http.post("/api/providers/copilot/sessions/import", json={"session_id":session, "project_id":None})
        assert result.is_success
        imported = http.get("/api/chats/" + result.json()["chat_id"]).json()["native_import"]
    db.execute("UPDATE workspaces SET created_pr_number = 61, created_pr_html_url = 'https://github.com/Juniper/sdk/pull/61'")
    assert imported_pull_request(imported) == ("juniper/sdk", 61)
    assert imported_pull_request(imported, require_current=True) == ("juniper/sdk", 61)
    db.execute("UPDATE workspaces SET created_pr_number = NULL, source_pr_number = NULL")
    assert imported_pull_request(imported) is None
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "uninstalled"))
    assert imported_pull_request(imported) == ("juniper/sdk", 50)
    assert imported_pull_request(imported, require_current=True) is False
    assert not (tmp_path / "uninstalled").exists()


def test_scope_to_one_pull_request_and_github_host(copilot_index):
    db = copilot_index
    session = str(uuid4())
    source = {"provider":"copilot", "session_id":session}
    db.execute("INSERT INTO workspaces(id, session_id, source_pr_repo_full_name, source_pr_number) VALUES ('w', ?, 'owner/source', 18)", (session,))
    assert imported_pull_request(source) == ("owner/source", 18)
    db.execute("UPDATE workspaces SET source_pr_html_url='https://git.example.com/owner/source/pull/18'")
    assert imported_pull_request(source) is None
    db.execute("UPDATE workspaces SET source_pr_number=NULL")
    db.execute("INSERT INTO workspace_repo_contexts VALUES ('w', 'owner/repo', NULL, 23, NULL, NULL)")
    assert imported_pull_request(source) == ("owner/repo", 23)
    db.execute("INSERT INTO workspace_repo_contexts VALUES ('w', 'owner/docs', 14, NULL, NULL, NULL)")
    assert imported_pull_request(source) is None
    db.execute("DROP TABLE workspaces")
    assert imported_pull_request(source) is None
