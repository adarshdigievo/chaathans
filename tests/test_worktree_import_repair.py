import subprocess
from uuid import uuid4

from chaathans.store import Store
from test_core_api import client


def checkout(base, name):
    folder = base / name
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    return folder


def project(store, folder, role=None):
    return store.add("project", name=folder.name, path=str(folder), mode="open", is_git=True,
                     **({"role": role} if role else {}))


def imported_chat(store, project_id, cwd, provider="copilot", **source):
    return store.add("chat", title="Previous conversation", project_id=project_id, provider=provider, archived=False,
                     native_import={"provider":provider, "session_id":uuid4().hex, "account":"owner",
                                    "cwd":str(cwd), "supports_resume":True, "can_resume":True, **source})


def test_startup_groups_legacy_imports_without_touching_transcript_or_chat_metadata(tmp_path):
    original = checkout(tmp_path, "juniper-python")
    data = tmp_path / "data"
    store = Store(data)
    parent = project(store, original, role="Contributor")
    moved, aliases = [], []
    for branch, provider in [("miniature-spoon", "copilot"), ("second-branch", "claude")]:
        cwd = tmp_path / "copilot-worktrees" / original.name / branch
        alias = project(store, cwd)
        chat = imported_chat(store, alias["id"], cwd, provider)
        if provider == "claude":
            chat = store.update("chat", chat["id"], permission_mode="full", permission_provider=provider)
        message = store.add("message", role="user", content="original transcript", chat_id=chat["id"])
        moved.append((chat, message))
        aliases.append(alias["id"])
    store.close()

    # Reopen twice to exercise both the actual launch hook and its repeated behavior.
    for _ in range(2):
        with client(data) as http:
            store = http.app.state.host.store
            assert [row["id"] for row in store.items("project")] == [parent["id"]]
            assert store.get("project", parent["id"])["role"] == "Contributor"
            for old, message in moved:
                chat = store.get("chat", old["id"])
                assert chat["project_id"] == parent["id"]
                assert chat["updated_at"] == old["updated_at"]
                assert chat["permission_mode"] == "auto" and chat["permission_provider"] is None
                assert chat["native_import"]["cwd"] == old["native_import"]["cwd"]
                assert not chat["native_import"]["can_resume"]
                assert store.items("message", chat_id=old["id"]) == [message]
            assert all(http.get("/api/projects/"+alias).status_code == 410 for alias in aliases)


def test_regroup_keeps_explicit_destinations_and_outstanding_work(tmp_path):
    original = checkout(tmp_path, "repo")
    cwd = tmp_path / "copilot-worktrees" / original.name / "branch"
    data = tmp_path / "data"
    store = Store(data)
    alias = project(store, cwd)
    automatic = imported_chat(store, alias["id"], cwd, destination="automatic")
    explicit = imported_chat(store, alias["id"], cwd, destination="project")
    scoped = imported_chat(store, alias["id"], cwd, scope_project_id=alias["id"])
    waiting = imported_chat(store, alias["id"], cwd, destination="original")
    store.add("approval", chat_id=waiting["id"], status="pending")
    standalone = imported_chat(store, None, cwd, destination="standalone")
    store.close()
    with client(data) as http:
        store = http.app.state.host.store
        main = store.get("project", store.get("chat", automatic["id"])["project_id"])
        assert main["path"] == str(original) and main["id"] != alias["id"]
        assert store.get("project", alias["id"])["path"] == str(cwd)
        for old in [explicit, scoped, waiting, standalone]:
            assert store.get("chat", old["id"]) == old


def test_regroup_preserves_removed_owner_and_configured_worktree(tmp_path):
    data = tmp_path / "data"
    store = Store(data)
    pending = []
    for name in ("removed", "configured"):
        original = checkout(tmp_path, name)
        parent = project(store, original)
        cwd = tmp_path / "copilot-worktrees" / original.name / "branch"
        alias = project(store, cwd, role="Contributor")
        chat = imported_chat(store, alias["id"], cwd)
        if name == "removed":
            store.db.execute("UPDATE objects SET data=json_set(data,'$.workspace_removed_at','previous') WHERE id=?",
                             (parent["id"],))
        pending.append((name, parent, alias, chat))
    store.close()
    with client(data) as http:
        store = http.app.state.host.store
        for name, parent, alias, chat in pending:
            assert store.get("project", alias["id"])["role"] == "Contributor"
            assert store.get("chat", chat["id"])["project_id"] == (alias if name == "removed" else parent)["id"]
        assert http.get("/api/projects/"+pending[0][1]["id"]).status_code == 410
