"""Exercise chat routing via the HTTP API with real linked Git worktrees."""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from chaathans import drafts
from chaathans.native_extensions import record_proposal
from chaathans.paths import digest
from chaathans.store import Store
from test_core_api import Runtime, client, eventually, post
from test_git_actions import repo, run as git
from test_github_followup_worktrees import completed


def turn(http, chat, text="Read the checkout"):
    return completed(http, post(http, f"/chats/{chat['id']}/messages", {
        "content": text, "provider": "test",
    })["run"])


def workspace_version(store):
    return store.db.execute("PRAGMA user_version").fetchone()[0]


@pytest.mark.parametrize("worktrees", [False, True])
def test_health_and_desktop_backup_report_workspace_version(repo, tmp_path, monkeypatch, worktrees):
    import sqlite3

    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "local-proof")
    headers = {"X-Chaathans-Desktop": "local-proof"}
    data = tmp_path / "store"
    expected = 2 if worktrees else 1
    with client(data) as http:
        assert http.get("/api/health").json()["storage_version"] == 1
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"chat_worktrees": worktrees}).raise_for_status()
        post(http, "/chats", {"project_id": project["id"]})
        assert workspace_version(http.app.state.host.store) == expected
        http.post("/api/desktop/update-drain", json={"enabled": True}, headers=headers).raise_for_status()
        snapshot = http.post("/api/desktop/update-backup", json={}, headers=headers).json()
        with closing(sqlite3.connect(snapshot["path"])) as backup:
            assert backup.execute("PRAGMA user_version").fetchone()[0] == expected
        health = http.get("/api/health").json()
        assert health["api_version"] == 1
        assert (health["storage_version"], snapshot["storage_version"]) == (expected, expected)
    with client(data) as http:
        assert http.get("/api/health").json()["storage_version"] == expected


@pytest.mark.parametrize("kind,field", [
    ("chat", "worktree"), ("run", "worktree"), ("approval", "worktree"),
    ("preview", "worktree"), ("preview", "pr_followup"),
])
def test_saved_checkout_requires_compatible_host_even_for_earlier_workspaces(tmp_path, kind, field):
    binding = {"branch": "chaathans/chat-123456789abcdef0", "path": str(tmp_path / "work"), "project_id": "p"}
    with closing(Store(tmp_path)) as store:
        assert workspace_version(store) == 1
        item = store.add(kind, **{field: binding})
        assert workspace_version(store) == 2
        assert store.backup().name.startswith("workspace-v2-")
        # Earlier worktree builds wrote these objects without guarding downgrades.
        store.db.execute("PRAGMA user_version=1")
    with closing(Store(tmp_path)) as store:
        assert workspace_version(store) == 2
        assert store.get(kind, item["id"])[field] == binding
    with closing(Store(tmp_path)) as store:
        assert workspace_version(store) == 2


def test_shared_workspace_stays_compatible_until_checkout_binding_commits(tmp_path):
    binding = {"branch": "chaathans/chat-123456789abcdef0", "path": str(tmp_path / "work"), "project_id": "p"}
    with closing(Store(tmp_path)) as store:
        store.add("project", chat_worktrees=True)
        chat = store.add("chat", worktree=None)
        store.add("run", pr_followup={"path": "already supported"})
        store.add("preview", worktree=None, pr_followup=None)
        store.add("approval", kind="file_edit")
        assert workspace_version(store) == 1
    with closing(Store(tmp_path)) as store:
        assert workspace_version(store) == 1
        with pytest.raises(ValueError, match="abort"):
            with store.transaction():
                store.update("chat", chat["id"], worktree=binding)
                assert workspace_version(store) == 2
                raise ValueError("abort")
        assert workspace_version(store) == 1
        assert store.get("chat", chat["id"])["worktree"] is None
        store.update("chat", chat["id"], worktree=binding)
        assert workspace_version(store) == 2
        store.db.execute("PRAGMA user_version=3")
    with pytest.raises(RuntimeError, match="newer Chaathans host"):
        Store(tmp_path)


def test_new_chats_keep_their_own_branches_and_indexes_across_restart(repo, tmp_path):
    (repo / "a.py").write_text("staged on main\n")
    git(repo, "add", "a.py")
    (repo / "a.py").write_text("local changes\n")
    (repo / "other.py").write_text("untracked\n")
    data = tmp_path / "store"
    runtime = Runtime()
    with client(data, runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(post, http, "/chats", {"project_id": project["id"]}) for _ in range(2)]
            chats = [job.result() for job in jobs]
        first = turn(http, chats[0], "write example")
        turn(http, chats[1])
        a, b = [Path(call["cwd"]) for call in runtime.calls]
        assert len({repo, a, b}) == 3
        assert (a / "example.py").is_file() and not (b / "example.py").exists()
        for root, chat in zip((a, b), chats):
            assert (root / "a.py").read_text() == "original\n"
            assert not (root / "other.py").exists()
            assert git(root, "branch", "--show-current") == chat["worktree"]["branch"]
            assert git(root, "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
        assert chats[0]["worktree"]["branch"] != chats[1]["worktree"]["branch"]
        store = http.app.state.host.store
        change = record_proposal(store, store.get("run", first["id"]), {
            "tool": "draft_git_action", "arguments": {"action": "stage", "paths": ["example.py"]},
        })
        url = "/api/projects/" + project["id"]
        params = {"chat_id": chats[0]["id"]}
        assert Path(http.get(url, params=params).json()["path"]) == a
        assert Path(http.get(url).json()["path"]) == repo
        directory = tmp_path / "other"
        directory.mkdir()
        other = post(http, "/projects", {"path": str(directory)})
        assert http.get("/api/projects/" + other["id"], params=params).status_code == 409
        assert http.get(url + "/file", params={**params, "path": "example.py"}).is_success
        assert http.get(url + "/file", params={"chat_id": chats[1]["id"], "path": "example.py"}).status_code == 404
        assert "example.py" in http.get(url + "/changes", params=params).text
        assert "value = 3" in http.get(url + "/diff", params={**params, "path": "example.py", "scope": "untracked"}).text
    with client(data, runtime) as http:
        post(http, "/approvals/" + change["approval_id"] + "/approve")
        assert git(a, "show", ":example.py") == "value = 3"
        assert not git(b, "status", "--porcelain")
        git(a, "-c", "commit.gpgsign=false", "commit", "-m", "Chat edit")
        turn(http, chats[0])
        side = post(http, f"/chats/{chats[0]['id']}/side-chat")
        turn(http, side)
        assert all(Path(call["cwd"]) == a for call in runtime.calls[-2:])
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "show", ":a.py") == "staged on main"
    assert (repo / "a.py").read_text() == "local changes\n"
    assert not (repo / "example.py").exists()


def test_checkout_prefix_does_not_hide_deep_changes_from_git(repo, tmp_path):
    from chaathans import git_actions

    # A file that fits in a short project can exceed MAX_PATH in the chat.
    path = "x" * max(8, 245 - len(str(repo)) - len("//sample.py")) + "/sample.py"
    target = repo / path
    target.parent.mkdir()
    target.write_text("before\n")
    # Attribute lookup must still find the nested file after the longer
    # checkout prefix pushes it beyond MAX_PATH.
    attributes = target.parent / ".gitattributes"
    attributes.write_text("*.py text eol=lf\n")
    git(repo, "-c", "core.longpaths=true", "add", "--", path, attributes.relative_to(repo).as_posix())
    git(repo, "-c", "core.longpaths=true", "-c", "commit.gpgsign=false", "commit", "-m", "Deep file")
    with client(tmp_path / "store") as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        work = Path(chat["worktree"]["path"]) / path
        assert len(str(work)) > 260 and work.read_text() == "before\n"
        work.write_bytes(b"after\r\n")
        if os.name == "nt":
            import subprocess

            from chaathans import project_shell

            # Git can return success with an empty status and only a warning
            # on stderr if the linked checkout crosses the Windows path limit.
            folder = Path(chat["worktree"]["path"])
            env = project_shell.shell_environment(folder)
            status = subprocess.check_output(["git", "status", "--porcelain"], cwd=folder, env=env)
            assert status.decode().splitlines() == [" M " + path]
            assert "GIT_CONFIG_COUNT" not in project_shell.shell_environment(repo)
        url = "/api/projects/" + project["id"]
        params = {"chat_id": chat["id"]}
        changes = http.get(url + "/changes", params=params).json()
        assert [item["path"] for item in changes["groups"]["unstaged"]] == [path]
        patch = http.get(url + "/diff", params={**params, "path": path, "scope": "unstaged"}).json()
        assert "+after" in patch["content"]
        store = http.app.state.host.store
        run = store.get("run", turn(http, chat)["id"])
        change = record_proposal(store, run, {
            "tool": "draft_git_action", "arguments": {"action": "stage", "paths": [path]},
        })
        preview = store.get("approval", change["approval_id"])["value"]
        assert "+after\n" in preview["diff"]
        post(http, "/approvals/" + change["approval_id"] + "/approve")
        assert git_actions.git(chat["worktree"]["path"], "show", ":" + path) == b"after\n"
        assert target.read_text() == "before\n"


def test_filtered_content_and_submodules_need_an_explicit_shared_checkout(repo, tmp_path):
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        (repo / ".gitattributes").write_text("*.py filter=lfs\n")
        git(repo, "add", ".gitattributes")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Require filter")
        response = http.post("/api/chats", json={"project_id": project["id"]})
        assert response.status_code == 409 and "Shared project folder" in response.text
        git(repo, "rm", ".gitattributes")
        git(repo, "update-index", "--add", "--cacheinfo", "160000", git(repo, "rev-parse", "HEAD"), "module")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Add gitlink")
        response = http.post("/api/chats", json={"project_id": project["id"]})
        assert response.status_code == 409 and "Shared project folder" in response.text
        http.patch("/api/projects/" + project["id"], json={"chat_worktrees": False}).raise_for_status()
        assert not post(http, "/chats", {"project_id": project["id"]}).get("worktree")


def test_wrong_branch_blocks_run_and_inspection_without_fallback(repo, tmp_path):
    runtime = Runtime()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        work = Path(chat["worktree"]["path"])
        git(work, "switch", "-c", "other-task")
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "write example", "provider": "test"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "blocked")
        assert not runtime.calls
        assert not (repo / "example.py").exists()
        files = f"/api/projects/{project['id']}/files"
        params = {"chat_id": chat["id"]}
        blocked = http.get(files, params=params)
        assert blocked.status_code == 409
        assert chat["worktree"]["branch"] in blocked.text and str(work) in blocked.json()["detail"]
        git(work, "switch", chat["worktree"]["branch"])
        assert http.get(files, params=params).is_success


@pytest.mark.parametrize("provider", ["test", "claude"])
def test_branch_changed_during_snapshot_blocks_dispatch(repo, tmp_path, monkeypatch, provider):
    from chaathans import acp_workspace
    from test_chat_permission_modes import Agents

    runtime = Runtime() if provider == "test" else Agents()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"], "provider": provider})
        work = Path(chat["worktree"]["path"])
        original = acp_workspace.snapshot

        def snapshot(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if not kwargs.get("review"):
                git(work, "switch", "-c", "other-task")
            return result

        monkeypatch.setattr(acp_workspace, "snapshot", snapshot)
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "write example"})["run"]

        def finished():
            current = http.get("/api/runs/" + run["id"]).json()
            return current if current["status"] in {"completed", "failed", "blocked"} else None

        result = eventually(finished)
        assert git(work, "branch", "--show-current") == "other-task"
        assert result["status"] == "blocked" and chat["worktree"]["branch"] in result["summary"]
        assert not runtime.calls and not (work / "example.py").exists()


@pytest.mark.parametrize("edits,provider", [("native", "claude"), ("review", "codex")])
def test_branch_changed_during_adapter_startup_blocks_prompt(repo, tmp_path, monkeypatch, edits, provider):
    from test_chat_permission_modes import Agents

    runtime = Agents()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": edits}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"], "provider": provider,
                                     "permission_mode": "full" if edits == "native" else "auto"})
        work = Path(chat["worktree"]["path"])
        original = runtime.run_agent

        async def launch(*, before_prompt=None, **kwargs):
            git(work, "switch", "-c", "other-task")
            if before_prompt:
                before_prompt()
            return await original(**kwargs)

        monkeypatch.setattr(runtime, "run_agent", launch)
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "write example"})["run"]

        def finished():
            current = http.get("/api/runs/" + run["id"]).json()
            return current if current["status"] in {"completed", "failed", "blocked"} else None

        result = eventually(finished)
        assert git(work, "branch", "--show-current") == "other-task"
        assert result["status"] == "blocked" and chat["worktree"]["branch"] in result["summary"]
        assert not runtime.calls
        assert not (work / "example.py").exists() and not (repo / "example.py").exists()


@pytest.mark.parametrize("change", ["branch", "policy"])
def test_worktree_guard_preserves_revision_checks(repo, tmp_path, change):
    from tempfile import TemporaryDirectory

    from chaathans import agent_runtime
    from test_review_loop import LoopRuntime, setup_chat, settled

    class Opening(LoopRuntime):
        async def run_agent(self, **call):
            if self.writes and not call["review"]:
                if change == "branch":
                    git(Path(call["cwd"]), "switch", "-c", "other-task")
                else:
                    store.update("project", project_id, file_edits="review")
                await agent_runtime.check_before_prompt(call.get("before_prompt"))
            return await super().run_agent(**call)

    runtime = Opening([True, False])
    # Leave room for the nested Windows review session path.
    with TemporaryDirectory(dir=tmp_path.parent) as data, client(Path(data), runtime) as http:
        store = http.app.state.host.store
        path, project_path = setup_chat(http, tmp_path)
        project_id = project_path.rsplit("/", 1)[-1]
        http.patch(project_path, json={"file_edits": "native"}).raise_for_status()
        post(http, path + "/messages", {"content": "Fix the parser"})
        detail = settled(http, path)
        revisions = [r for r in detail["runs"] if r.get("review_parent_id")]
        assert len(revisions) == 1, [(r["status"], r.get("summary")) for r in detail["runs"]]
        revision = revisions[0]
        assert revision["status"] == ("blocked" if change == "branch" else "cancelled")
        assert len(runtime.writes) == 1


def test_branch_may_advance_but_cannot_disappear(repo, tmp_path):
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        work = Path(chat["worktree"]["path"])
        url = "/api/projects/" + project["id"] + "/files"
        params = {"chat_id": chat["id"]}
        git(work, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "Advance")
        assert http.get(url, params=params).is_success
        git(work, "update-ref", "-d", "refs/heads/" + chat["worktree"]["branch"])
        assert http.get(url, params=params).status_code == 409


def test_opt_out_and_existing_chats_keep_their_folder(repo, tmp_path):
    runtime = Runtime()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        url = "/api/projects/" + project["id"]
        http.patch(url, json={"chat_worktrees": False}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"]})
        http.patch(url, json={"chat_worktrees": True}).raise_for_status()
        turn(http, chat)
        assert Path(runtime.calls[-1]["cwd"]) == repo
        other = post(http, "/chats", {"project_id": project["id"]})
        assert Path(other["worktree"]["path"]) != repo


def test_approved_file_edit_targets_only_the_chat_checkout(repo, tmp_path):
    with client(tmp_path / "store") as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": "review"}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"]})
        store = http.app.state.host.store
        writer = store.get("run", turn(http, chat)["id"])
        work = Path(chat["worktree"]["path"])
        event = {"path": "a.py", "content": "reviewed change\n", "base_sha256": digest((work / "a.py").read_bytes())}
        proposal = drafts.create_draft(store, writer, event)
        assert proposal["status"] == "pending"
        applied = post(http, "/approvals/" + proposal["id"] + "/approve")
        assert Path(applied["applied_checkout"]) == work
        assert (work / "a.py").read_text().strip() == "reviewed change"
        assert not git(repo, "status", "--porcelain")
        assert (repo / "a.py").read_text().strip() == "original"


def test_checkout_mismatch_keeps_draft_retryable_until_content_changes(repo, tmp_path, monkeypatch):
    with client(tmp_path / "store") as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": "review"}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"]})
        store = http.app.state.host.store
        writer = store.get("run", turn(http, chat)["id"])
        work = Path(chat["worktree"]["path"])
        target = work / "a.py"
        for changed in (False, True):
            proposal = drafts.create_draft(store, writer, {
                "path": "a.py", "content": "new text\n", "base_sha256": digest(target.read_bytes()),
            })
            endpoint = "/api/approvals/" + proposal["id"] + "/approve"
            git(work, "switch", "--detach")
            assert http.post(endpoint).status_code == 409
            assert store.get("approval", proposal["id"])["status"] == "pending"
            git(work, "switch", chat["worktree"]["branch"])
            if changed:
                target.write_text("another change\n")
                assert http.post(endpoint).status_code == 409
                assert store.get("approval", proposal["id"])["status"] == "stale"
                assert target.read_text() == "another change\n"
            else:
                verify = drafts.verify_destination

                def detach_before_publish(*args):
                    git(work, "switch", "--detach")
                    verify(*args)

                with monkeypatch.context() as patch:
                    patch.setattr(drafts, "verify_destination", detach_before_publish)
                    assert http.post(endpoint).status_code == 409
                pending = store.get("approval", proposal["id"])
                assert pending["status"] == "pending" and not pending["applying"]
                assert target.read_text() == "original\n"
                git(work, "switch", chat["worktree"]["branch"])
                http.post(endpoint).raise_for_status()
                assert target.read_text() == "new text\n"
        assert (repo / "a.py").read_text() == "original\n"


@pytest.mark.parametrize("change_during_setup", [True, False])
def test_registry_mode_rechecks_edit_policy_during_setup_and_dispatch(repo, tmp_path, monkeypatch, change_during_setup):
    import sys
    from chaathans import agent_runtime, registry_runtime

    provider = "registry-example"
    selection = {"config_id": "choice", "value": "custom"}
    runtime = Runtime()
    monkeypatch.setattr(agent_runtime, "run_agent", runtime.run_agent)
    with client(tmp_path / "store", runtime) as http:
        host = http.app.state.host
        host.store.add("registry_agent", identifier=provider, registry_id="example", name="Example",
                       version="1", path=sys.executable, argv=[], env={}, connection_id="test")
        project = post(http, "/projects", {"path": str(repo)})
        url = "/api/projects/" + project["id"]
        http.patch(url, json={"file_edits": "native"}).raise_for_status()

        async def options(*args):
            if change_during_setup:
                host.store.update("project", project["id"], file_edits="review")
            return {"options": [{"id": "choice", "category": "mode", "type": "select",
                                 "options": [{"value": "custom", "name": "Custom"}]}]}

        monkeypatch.setattr(host, "provider_options", options)
        response = http.post("/api/chats", json={"project_id": project["id"], "provider": provider,
                                                  "permission_provider": provider, "registry_mode": selection})
        if change_during_setup:
            assert response.status_code == 409 and response.json()["detail"] == registry_runtime.REVIEW_EDITS_MESSAGE
            assert not host.store.items("chat", project_id=project["id"])
            return
        response.raise_for_status()
        chat = response.json()
        endpoint = f"/chats/{chat['id']}/messages"
        http.patch(url, json={"file_edits": "review"}).raise_for_status()
        run = post(http, endpoint, {"content": "Read the checkout"})["run"]
        def finished():
            current = host.store.get("run", run["id"])
            return current if current["status"] in {"completed", "failed", "blocked"} else None
        blocked = eventually(finished)
        assert blocked["status"] == "blocked" and blocked["summary"] == registry_runtime.REVIEW_EDITS_MESSAGE
        assert not runtime.calls
        http.patch(url, json={"file_edits": "native"}).raise_for_status()
        completed(http, post(http, endpoint, {"content": "Read the checkout"})["run"])
        assert runtime.calls[-1]["extensions"]["registry_mode"] == selection
        assert runtime.calls[-1]["cwd"] == chat["worktree"]["path"]


def test_chat_setup_validation_and_insert_failure_reuse_the_same_checkout(repo, tmp_path, monkeypatch):
    from chaathans import permission_modes
    from chaathans.store import Problem
    from test_chat_permission_modes import Agents

    with client(tmp_path / "store", Agents()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": "native"}).raise_for_status()
        request = {"project_id": project["id"], "provider": "claude", "permission_mode": "full"}
        store = http.app.state.host.store
        key = "pending-chat-checkout:" + project["id"] + ":" + git(repo, "rev-parse", "HEAD")
        pending = []
        original_validate = permission_modes.validate
        original_add = store.add

        def reject(mode, provider, current, preferences, *args, **kwargs):
            if current and current.get("path") != str(repo):
                raise Problem(409, "Policy changed")
            return original_validate(mode, provider, current, preferences, *args, **kwargs)

        def fail(kind, **kwargs):
            if kind == "chat":
                raise Problem(409, "Chat insert failed")
            return original_add(kind, **kwargs)

        for obj, name, func in [(permission_modes, "validate", reject), (store, "add", fail)]:
            with monkeypatch.context() as patch:
                patch.setattr(obj, name, func)
                assert http.post("/api/chats", json=request).status_code == 409
            assert not store.items("chat", project_id=project["id"])
            pending.append(store.setting(key, None)["binding"])
            assert workspace_version(store) == 1
        created = post(http, "/chats", request)
        assert pending[0] == pending[1] == created["worktree"]
        assert store.setting(key, None) is None
        branches = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/chaathans/chat-*")
        assert branches == created["worktree"]["branch"]
        assert Path(created["worktree"]["path"]).is_dir()
        assert workspace_version(store) == 2


def test_interrupted_setup_recovers_only_the_intended_untouched_checkout(repo, tmp_path):
    from chaathans import chat_worktrees

    data = tmp_path / "store"
    with client(data, Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        store = http.app.state.host.store
        key = "pending-chat-checkout:" + project["id"]
        # Simulate a stop between the Git command and recording the chat.
        binding, revision = chat_worktrees._plan(store.directory, project)
        store.set_setting(key, {"binding": binding, "revision": revision})
        chat_worktrees._create(store.directory, project, binding, revision, False)
    with client(data, Runtime()) as http:
        values = {"project_id": project["id"]}
        chat = post(http, "/chats", values)
        assert chat["worktree"] == binding
        store = http.app.state.host.store
        assert store.setting(key, None) is None
        assert post(http, "/chats", values)["worktree"] != binding
        # A stop before Git runs, or after just the branch was created,
        # cannot authorize deleting or repurposing an existing branch.
        for branch_only in (False, True):
            pending, revision = chat_worktrees._plan(store.directory, project)
            store.set_setting(key, {"binding": pending, "revision": revision})
            if branch_only:
                git(repo, "branch", pending["branch"], revision)
            created = post(http, "/chats", values)
            assert created["worktree"] != pending
            assert store.setting(key, None) is None
            if branch_only:
                assert git(repo, "rev-parse", pending["branch"]) == revision


@pytest.mark.parametrize("partial", [True, False])
def test_unusable_pending_checkout_allows_fresh_chat_at_same_commit_after_restart(repo, tmp_path, partial):
    from chaathans import chat_worktrees

    data = tmp_path / "store"
    with client(data) as http:
        project = post(http, "/projects", {"path": str(repo)})
        store = http.app.state.host.store
        binding, revision = chat_worktrees._plan(store.directory, project)
        key = "pending-chat-checkout:" + project["id"]
        if partial:
            key += ":" + revision
        store.set_setting(key, {"binding": binding, "revision": revision})
        chat_worktrees._create(store.directory, project, binding, revision, False)
        work = Path(binding["path"])
        if partial:
            # A checkout interrupted before all tracked files were written
            # can have a valid branch and HEAD but an incomplete worktree.
            (work / "a.py").unlink()
            assert chat_worktrees.resolve(store.directory, project, binding)["path"] == str(work)
            assert git(work, "status", "--porcelain")
        else:
            git(work, "switch", "-c", "reassigned")
        (work / "notes.txt").write_text("keep me")
        branch = git(work, "branch", "--show-current")

    values = {"project_id": project["id"]}
    with client(data) as http:
        response = http.post("/api/chats", json=values)
        assert response.status_code == 409
        store = http.app.state.host.store
        assert store.setting(key, None) is None
        assert str(work) in response.json()["detail"] and "retry" in response.json()["detail"].lower()
        assert not store.items("chat", project_id=project["id"])

    with client(data) as http:
        fresh = post(http, "/chats", values)["worktree"]
        assert fresh["path"] != binding["path"] and fresh["branch"] != binding["branch"]
        assert git(fresh["path"], "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD") == revision
        assert (work / "notes.txt").read_text() == "keep me"
        assert git(work, "branch", "--show-current") == branch
        assert git(repo, "rev-parse", binding["branch"]) == revision
        if partial:
            assert not (work / "a.py").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_interrupted_setup_does_not_block_new_commits_or_discard_older_checkout(repo, tmp_path, legacy):
    from chaathans import chat_worktrees

    data = tmp_path / "store"
    with client(data) as http:
        project = post(http, "/projects", {"path": str(repo)})
        store = http.app.state.host.store
        key = "pending-chat-checkout:" + project["id"]
        binding, revision = chat_worktrees._plan(store.directory, project)
        if not legacy:
            key += ":" + revision
        store.set_setting(key, {"binding": binding, "revision": revision})
        chat_worktrees._create(store.directory, project, binding, revision, False)
    git(repo, "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "Advance")
    with client(data) as http:
        values = {"project_id": project["id"]}
        fresh = post(http, "/chats", values)["worktree"]
        assert fresh != binding
        assert git(fresh["path"], "rev-parse", "HEAD") == git(repo, "rev-parse", "HEAD")
        assert git(binding["path"], "rev-parse", "HEAD") == revision
        # Even an untouched checkout may have been opened outside Chaathans.
        # Keep its reservation and use it only when its commit is current again.
        git(repo, "switch", "--detach", revision)
        assert post(http, "/chats", values)["worktree"] == binding


def test_failed_insert_preserves_ignored_files_writing_during_cleanup(repo, tmp_path, monkeypatch):
    from chaathans import git_actions
    from chaathans.store import Problem

    (repo / ".gitignore").write_text("notes.txt\n")
    git(repo, "add", ".gitignore")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Ignore notes")
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        store = http.app.state.host.store
        original_git = git_actions.git
        original_add = store.add
        targets = []

        def fail(kind, **kwargs):
            if kind == "chat":
                targets.append(Path(kwargs["worktree"]["path"]) / "notes.txt")
                raise Problem(409, "Chat insert failed")
            return original_add(kind, **kwargs)

        def external_write(root, *args, **kwargs):
            if "worktree" in args and "remove" in args:
                targets[0].write_text("keep me")
            return original_git(root, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(store, "add", fail)
            patch.setattr(git_actions, "git", external_write)
            assert http.post("/api/chats", json={"project_id": project["id"]}).status_code == 409
        assert targets[0].parent.is_dir()
        targets[0].write_text("keep me")
        assert http.post("/api/chats", json={"project_id": project["id"]}).status_code == 409
        assert targets[0].read_text() == "keep me"


def test_failed_insert_cannot_remove_changes_or_commit_an_unbound_chat(repo, tmp_path, monkeypatch):
    from chaathans.store import Problem

    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        store = http.app.state.host.store
        original_add = store.add
        values = {"project_id": project["id"]}
        kept = []

        def fail(kind, **kwargs):
            result = original_add(kind, **kwargs)
            if kind == "chat":
                work = Path(kwargs["worktree"]["path"])
                target = work / "notes.txt"
                target.write_text("keep me")
                kept.append(target)
                raise Problem(409, "Interrupted insert")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(store, "add", fail)
            assert http.post("/api/chats", json=values).status_code == 409
        assert workspace_version(store) == 1
        assert not store.items("chat", project_id=project["id"])
        assert http.post("/api/chats", json=values).status_code == 409
        assert kept[0].read_text() == "keep me"
        assert not store.items("chat", project_id=project["id"])


def test_plain_and_unborn_repositories_and_failed_creation(tmp_path, monkeypatch):
    from chaathans import github_worktrees
    from chaathans.store import Problem

    folder = tmp_path / "project"
    folder.mkdir()
    with client(tmp_path / "store") as http:
        project = post(http, "/projects", {"path": str(folder)})
        values = {"project_id": project["id"]}
        assert not post(http, "/chats", values).get("worktree")
        git(folder, "init", "-b", "main")
        assert not post(http, "/chats", values).get("worktree")
        git(folder, "-c", "user.name=Test", "-c", "user.email=test@example.org",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "First commit")

        def fail(*args):
            raise Problem(409, "Git failed")

        monkeypatch.setattr(github_worktrees, "add_worktree", fail)
        response = http.post("/api/chats", json=values)
        assert response.status_code == 409 and "worktree" in response.text
        assert len(http.app.state.host.store.items("chat", project_id=project["id"])) == 2


def test_attached_schedule_uses_chat_worktree_and_rechecks_branch(repo, tmp_path):
    runtime = Runtime()
    with client(tmp_path / "state", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        chat = post(http, "/chats", {"project_id": project["id"], "provider": "test"})
        work = Path(chat["worktree"]["path"])
        watch = post(http, "/watches", {"chat_id": chat["id"], "kind": "schedule",
                                        "prompt": "Read project files", "cron": "0 9 * * 1"})
        check = f"/watches/{watch['id']}/check"
        first = completed(http, post(http, check)["agent_run"])
        assert Path(runtime.calls[-1]["cwd"]) == work
        assert first["worktree"] == chat["worktree"]
        git(work, "switch", "-c", "different")
        second = post(http, check)["agent_run"]
        eventually(lambda: http.get("/api/runs/" + second["id"]).json()["status"] == "blocked")
        assert len(runtime.calls) == 1


def test_chat_requested_project_move_releases_old_binding_without_removing_files(repo, tmp_path):
    from chaathans import chat_projects

    other = tmp_path / "other"
    other.mkdir()
    runtime = Runtime()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        target = post(http, "/projects", {"path": str(other)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        original = Path(chat["worktree"]["path"])
        store = http.app.state.host.store
        with store.transaction():
            chat_projects.move(store, chat, target)
        assert not store.get("chat", chat["id"]).get("worktree")
        assert (original / "a.py").read_text() == "original\n"
        turn(http, chat)
        assert Path(runtime.calls[-1]["cwd"]) == other


def test_project_subfolder_never_expands_to_the_parent_repository(repo, tmp_path):
    sub = repo / "only-this"
    sub.mkdir()
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(sub)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        assert not chat.get("worktree")
        assert http.get("/api/projects/" + project["id"] + "/file?path=a.py").status_code != 200


def test_retained_preview_rechecks_worktree_before_start_and_restore(repo, tmp_path, monkeypatch):
    import asyncio
    from chaathans import chat_worktrees
    from chaathans.preview_services import PreviewServices

    async def check():
        store = Store(tmp_path / "store")
        project = store.add("project", path=str(repo), is_git=True)
        async with chat_worktrees.create(store, project) as binding:
            chat = store.add("chat", project_id=project["id"], worktree=binding)
        run = {"chat_id": chat["id"], "project_id": project["id"], "worktree": binding}
        preview = PreviewServices(store)
        attempted = []

        async def launch(*args, **kwargs):
            attempted.append(args)
            raise OSError("Unexpected launch")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
        try:
            work = Path(binding["path"])
            git(work, "switch", "-c", "reassigned")
            receipt = preview.ensure(run, work, ["node", "dev.js"], {"name": "Local"})
            await preview.workers[receipt["id"]].task
            assert not attempted
            assert store.get("preview", receipt["id"])["status"] == "failed"
            store.update("preview", receipt["id"], status="starting")
            preview.restore()
            await preview.workers[receipt["id"]].task
            assert not attempted
            assert store.get("preview", receipt["id"])["status"] == "failed"

            from datetime import UTC, datetime, timedelta
            from types import SimpleNamespace
            from chaathans import github_drafts, preview_services

            git(work, "switch", binding["branch"])
            clock = datetime.now(UTC)
            original = github_drafts.followup_project

            def slow_lookup(*args):
                nonlocal clock
                project = original(*args)
                clock += timedelta(minutes=2)
                return project

            monkeypatch.setattr(github_drafts, "followup_project", slow_lookup)
            monkeypatch.setattr(preview_services, "time", SimpleNamespace(time=lambda: clock.timestamp()))
            policy = {"name": "Short", "until": (clock + timedelta(minutes=1)).isoformat()}
            short = preview.ensure(run, work, ["node", "dev.js"], policy)
            await preview.workers[short["id"]].task
            assert not attempted
            assert store.get("preview", short["id"])["status"] == "expired"

            valid = preview.ensure(run, work, ["node", "dev.js"], {"name": "Until stopped"})
            await preview.workers[valid["id"]].task
            assert len(attempted) == 1
            assert str(work) in attempted[0]
        finally:
            await preview.close()
            store.close()

    asyncio.run(check())


@pytest.mark.parametrize("phase", ["resolve", "snapshot", "startup"])
def test_full_access_rechecks_policy_while_preparing_worktree(repo, tmp_path, monkeypatch, phase):
    import asyncio
    from chaathans import acp_workspace, chat_worktrees
    from test_chat_permission_modes import Agents

    runtime = Agents()
    with client(tmp_path / "store", runtime) as http:
        store = http.app.state.host.store
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": "native"}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"], "provider": "claude", "permission_mode": "full"})
        original_checkout = chat_worktrees.for_chat
        original_worker = asyncio.to_thread
        original_agent = runtime.run_agent

        def require_review():
            store.update("project", project["id"], file_edits="review")

        async def resolve(*args):
            result = await original_checkout(*args)
            if phase == "resolve":
                require_review()
            return result

        async def worker(action, *args, **kwargs):
            result = await original_worker(action, *args, **kwargs)
            if phase == "snapshot" and action is acp_workspace.snapshot:
                require_review()
            return result

        async def launch(*, before_prompt=None, **kwargs):
            if phase == "startup":
                require_review()
            if before_prompt:
                before_prompt()
            return await original_agent(**kwargs)

        monkeypatch.setattr(chat_worktrees, "for_chat", resolve)
        monkeypatch.setattr(asyncio, "to_thread", worker)
        monkeypatch.setattr(runtime, "run_agent", launch)
        run = post(http, f"/chats/{chat['id']}/messages", {"content": "Read fixture"})["run"]

        def finished():
            result = store.get("run", run["id"])
            return result if result["status"] in {"completed", "failed", "blocked"} else None

        result = eventually(finished)
        assert store.get("project", project["id"])["file_edits"] == "review"
        assert result["status"] == "blocked" and "review" in result["summary"]
        assert not runtime.calls


def test_codex_permissions_follow_the_existing_chat_checkout(repo, tmp_path):
    from test_chat_permission_modes import Agents, finished

    runtime = Agents()
    with client(tmp_path / "store", runtime) as http:
        project = post(http, "/projects", {"path": str(repo)})
        http.patch("/api/projects/" + project["id"], json={"file_edits": "native"}).raise_for_status()
        chat = post(http, "/chats", {"project_id": project["id"], "provider": "codex"})
        path = "/api/chats/" + chat["id"]
        checkout = Path(chat["worktree"]["path"])
        (repo / ".codex").mkdir()
        (repo / ".codex" / "config.toml").write_text("")
        grant = {"permission_mode": "full", "permission_provider": "codex"}
        http.patch(path, json=grant).raise_for_status()
        response = http.post(path + "/messages", json={"content": "Read fixture", "permission_mode": "full"})
        response.raise_for_status()
        finished(http, response.json()["run"])
        assert Path(runtime.calls[-1]["cwd"]) == checkout
        (repo / ".codex" / "config.toml").unlink()
        (checkout / ".codex").mkdir()
        (checkout / ".codex" / "config.toml").write_text("")
        assert http.patch(path, json=grant).status_code == 409
        assert http.post(path + "/messages", json={"content": "Read fixture", "permission_mode": "full"}).status_code == 409
        assert len(runtime.calls) == 1


def test_codex_permission_change_on_move_uses_destination_not_old_worktree(repo, tmp_path):
    from test_chat_permission_modes import Agents

    with client(tmp_path / "store", Agents()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        other = tmp_path / "other"
        other.mkdir()
        target = post(http, "/projects", {"path": str(other)})
        http.patch("/api/projects/" + target["id"], json={"file_edits": "native"}).raise_for_status()
        for destination in (None, target["id"]):
            chat = post(http, "/chats", {"project_id": project["id"], "provider": "codex"})
            path = "/api/chats/" + chat["id"]
            change = {"project_id": destination, "permission_mode": "full", "permission_provider": "codex"}
            response = http.patch(path, json=change)
            response.raise_for_status()
            assert response.json()["project_id"] == destination and not response.json().get("worktree")
        (other / ".codex").mkdir()
        (other / ".codex" / "config.toml").write_text("")
        chat = post(http, "/chats", {"project_id": project["id"], "provider": "codex"})
        assert http.patch("/api/chats/" + chat["id"], json=change).status_code == 409


def test_new_chat_grant_checks_committed_runtime_config(repo, tmp_path):
    from test_chat_permission_modes import Agents

    with client(tmp_path / "store", Agents()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        path = "/api/projects/" + project["id"]
        http.patch(path, json={"file_edits": "native"}).raise_for_status()
        grant = {"provider": "codex", "permission_mode": "full"}
        request = {**grant, "project_id": project["id"]}
        config = repo / ".codex" / "config.toml"
        config.parent.mkdir()
        config.write_text("")
        http.post(path + "/check-permissions", json=grant).raise_for_status()
        chat = post(http, "/chats", request)
        assert chat["permission_mode"] == "full"
        assert not (Path(chat["worktree"]["path"]) / ".codex").exists()
        git(repo, "add", ".codex/config.toml")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "fixture runtime config")
        config.unlink()
        assert http.post(path + "/check-permissions", json=grant).status_code == 409
        assert http.post("/api/chats", json=request).status_code == 409
        assert len(list((tmp_path / "store" / "chat-worktrees").iterdir())) == 1
        http.patch(path, json={"chat_worktrees": False}).raise_for_status()
        assert not post(http, "/chats", request).get("worktree")


def test_cannot_remove_project_or_finish_update_during_chat_setup(repo, tmp_path, monkeypatch):
    from threading import Event
    from chaathans import chat_worktrees

    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "local-proof")
    headers = {"X-Chaathans-Desktop": "local-proof"}
    started, resume = Event(), Event()
    original = chat_worktrees._create

    def paused(*args):
        started.set()
        assert resume.wait(15)
        return original(*args)

    monkeypatch.setattr(chat_worktrees, "_create", paused)
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        path = "/api/projects/" + project["id"]
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(post, http, "/chats", {"project_id": project["id"]})
            try:
                assert started.wait(15)
                assert http.delete(path).status_code == 409
                drain = http.post("/api/desktop/update-drain", json={"enabled": True}, headers=headers).json()
                assert drain["active_tasks"] == 1 and drain["active_titles"] == ["Creating a chat"]
                assert http.get("/api/desktop/activity").json()["drain_tasks"] == 1
                assert http.post("/api/desktop/update-backup", json={}, headers=headers).status_code == 409
                assert http.post("/api/chats", json={"project_id": project["id"]}).status_code == 409
            finally:
                resume.set()
            chat = job.result()
        assert http.get("/api/desktop/activity").json()["drain_tasks"] == 0
        snapshot = http.post("/api/desktop/update-backup", json={}, headers=headers)
        assert snapshot.status_code == 200 and snapshot.json()["storage_version"] == 2
        assert http.post("/api/chats", json={"project_id": project["id"]}).status_code == 409
        http.post("/api/desktop/update-drain", json={"enabled": False}, headers=headers).raise_for_status()
        post(http, "/chats", {"project_id": project["id"]})
        http.delete(path).raise_for_status()
        assert http.app.state.host.store.get("chat", chat["id"])["archived"]


def test_cancelled_setup_keeps_project_busy_until_checkout_is_bound(repo, tmp_path, monkeypatch):
    import asyncio
    from threading import Event

    from chaathans import chat_worktrees
    from chaathans.models import ChatCreate
    from chaathans.store import Problem

    started, resume = Event(), Event()
    original = chat_worktrees._create

    def paused(*args):
        started.set()
        assert resume.wait(15)
        return original(*args)

    monkeypatch.setattr(chat_worktrees, "_create", paused)
    with client(tmp_path / "store", Runtime()) as http:
        project = post(http, "/projects", {"path": str(repo)})
        handlers = {r.name: r.endpoint for r in http.app.routes if hasattr(r, "endpoint")}

        async def check():
            task = asyncio.create_task(handlers["create_chat"](ChatCreate(project_id=project["id"])))
            try:
                assert await asyncio.to_thread(started.wait, 10)
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0)
                assert not task.done()
                assert "Creating a chat" in http.app.state.host.drain_activity()["active_titles"]
                assert chat_worktrees._creation_locks[project["path"]].locked()
                with pytest.raises(Problem, match="Wait for chat setup"):
                    await handlers["remove_project"](project["id"])
            finally:
                resume.set()
                with pytest.raises(asyncio.CancelledError):
                    await task

        http.portal.call(check)
        assert not http.app.state.host.creating_chats
        chats = http.app.state.host.store.items("chat", project_id=project["id"])
        assert len(chats) == 1
        assert Path(chats[0]["worktree"]["path"]).is_dir()
        http.delete("/api/projects/" + project["id"]).raise_for_status()
