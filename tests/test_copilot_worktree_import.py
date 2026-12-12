import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from chaathans.native_history import copilot_worktree_project
from test_core_api import client, post
from test_native_history import HistoryRuntime


def register_worktree(owner, worktree):
    """Create the two reciprocal pointers written by 'git worktree add'."""
    admin = owner / ".git" / "worktrees" / worktree.name
    admin.mkdir(parents=True)
    worktree.mkdir(parents=True)
    marker = worktree / ".git"
    marker.write_text("gitdir: " + os.path.relpath(admin, worktree) + "\n")
    (admin / "commondir").write_text("../..\n")
    (admin / "gitdir").write_text(os.path.relpath(marker, admin) + "\n")
    return admin


def test_registered_owner_wins_over_same_named_repository_and_nested_repos_keep_their_chats(tmp_path):
    guessed = tmp_path / "projects" / "sdk"
    (guessed / ".git").mkdir(parents=True)
    owner = tmp_path / "other projects" / "renamed sdk"
    tree = guessed.parent / "copilot-worktrees" / "sdk" / "test-branch"
    admin = register_worktree(owner, tree)
    nested = tree / "src" / "dependency"
    (nested / ".git").mkdir(parents=True)
    assert copilot_worktree_project(tree / "src") == owner
    assert copilot_worktree_project(nested / "lib") is None
    assert copilot_worktree_project(owner) is None
    assert copilot_worktree_project(guessed.parent / "copilot-worktrees" / "sdk") is None
    # A copied marker must not make an unrelated directory part of this repository.
    (admin / "gitdir").write_text(str(tmp_path / "unrelated" / ".git"))
    assert copilot_worktree_project(tree) is None


def test_missing_worktree_is_matched_only_when_the_sibling_checkout_exists(tmp_path):
    repo = tmp_path / "juniper-python"
    tree = tmp_path / "copilot-worktrees" / repo.name / "miniature-spoon"
    assert copilot_worktree_project(tree) is None
    repo.mkdir()
    assert copilot_worktree_project(tree) is None
    (repo / ".git").mkdir()
    assert copilot_worktree_project(tree / "src") == repo
    tree.mkdir(parents=True)
    assert copilot_worktree_project(tree) is None
    (tree / ".git").mkdir()
    assert copilot_worktree_project(tree) is None
    assert copilot_worktree_project(Path("copilot-worktrees/repo/task")) is None


def test_worktree_import_previews_and_reuses_canonical_project_preserving_replay_cwd(tmp_path):
    repo = tmp_path / "juniper-python"
    tree = tmp_path / "copilot-worktrees" / repo.name / "miniature-spoon"
    register_worktree(repo, tree)
    runtime = HistoryRuntime(tree)
    prefix = "/api/providers/test/sessions"
    with client(tmp_path / "data", runtime) as http:
        preview = http.get(prefix).json()["sessions"][0]
        assert preview["cwd"] == str(tree) and preview["project_path"] == str(repo)
        assert preview["suggested_project_id"] is None
        chat_id = post(http, "/providers/test/sessions/import", {"session_id":"one"})["chat_id"]
        first = http.get("/api/chats/" + chat_id).json()
        assert first["native_import"]["cwd"] == str(tree)
        assert not first["native_import"]["can_resume"]
        assert runtime.loaded == [("test", "one", str(tree))]
        projects = http.get("/api/state").json()["projects"]
        assert [(p["id"], p["path"]) for p in projects] == [(first["project_id"], str(repo))]
        # Native history can outlive the checkout. Even a fresh list uses its owner.
        runtime.directory = tmp_path / "copilot-worktrees" / repo.name / "removed-branch"
        page = http.get(prefix, params={"cursor":"next"}).json()["sessions"][0]
        assert page["suggested_project_id"] == first["project_id"] and page["project_path"] == str(repo)
        next_id = post(http, "/providers/test/sessions/import", {"session_id":"two", "use_session_folder":True})["chat_id"]
        same_project = http.get("/api/chats/" + next_id).json()
        assert same_project["project_id"] == first["project_id"]
        assert same_project["native_import"]["cwd"] == str(runtime.directory)


def test_parallel_worktree_imports_share_the_new_canonical_project(tmp_path, monkeypatch):
    from chaathans import api

    repo = tmp_path / "sdk"
    trees = [tmp_path / "copilot-worktrees" / repo.name / name for name in ("one", "two")]
    for tree in trees:
        register_worktree(repo, tree)
    runtime = HistoryRuntime(trees[0])
    # Force both requests past the "already open" lookup before either inserts.
    lookup = api.git_project
    barrier = asyncio.Barrier(2)

    async def overlap(*args):
        await asyncio.wait_for(barrier.wait(), timeout=5)
        return await lookup(*args)

    monkeypatch.setattr(api, "git_project", overlap)
    with client(tmp_path / "data", runtime) as http:
        endpoint = "/api/providers/test/sessions"
        http.get(endpoint).raise_for_status()
        runtime.directory = trees[1]
        http.get(endpoint, params={"cursor":"next"}).raise_for_status()
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(http.post, endpoint + "/import", json={"session_id":tree.name}) for tree in trees]
            responses = [request.result() for request in requests]
        assert all(response.is_success and response.json()["imported"] for response in responses)
        projects = http.get("/api/state").json()["projects"]
        assert [project["path"] for project in projects] == [str(repo)]
        chats = [http.get("/api/chats/" + response.json()["chat_id"]).json() for response in responses]
        assert {chat["project_id"] for chat in chats} == {projects[0]["id"]}
        assert {chat["native_import"]["cwd"] for chat in chats} == {str(tree) for tree in trees}
