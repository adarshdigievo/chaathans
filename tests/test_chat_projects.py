import asyncio
import os
from contextlib import closing
from pathlib import Path

import pytest

from chaathans import chat_projects
from chaathans.store import Store
from test_core_api import Runtime, client, eventually, post, project


class Agent(Runtime):
    def providers(self):
        return [{"id": "copilot", "available": True}]

    async def run_agent(self, *, emit, **kwargs):
        self.results = []
        for request in self.requests:
            self.results.append(await emit({"type": "task_workspace", "arguments": request}))
        return await super().run_agent(emit=emit, **kwargs)


def finish(http, run):
    path = "/api/runs/" + run["id"]
    eventually(lambda: http.get(path).json()["status"] == "completed")


def answer(http, run, decision):
    store = http.app.state.host.store
    question = eventually(lambda: store.get("run", run["id"]).get("question"))
    assert question["kind"] == "permission"
    post(http, "/runs/" + run["id"] + "/answer", {"question_id": question["id"], "values": {"option": decision}})
    finish(http, run)
    return question["message"]


def test_auto_chat_moves_with_drafts_and_its_unattended_schedule(tmp_path, monkeypatch):
    driver = Agent()
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    state = tmp_path / "state"
    with client(state, driver) as http:
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        store = http.app.state.host.store
        store.update("chat", chat, sidebar_pinned=True)
        watch = post(http, "/watches", {"kind": "schedule", "chat_id": chat, "cron": "0 9 * * *",
                                       "prompt": "Check this integration.", "web_research": True})
        task = state / "task-workspaces" / chat / "workspace"
        source = task / "alpha" / "review"
        source.mkdir(parents=True)
        (source / "fix.patch").write_text("original")
        (source / ".env").write_text("do not copy")
        if os.name != "nt":
            (source / "linked").symlink_to(source / ".env")
        create = dict(action="create_project", project_name="my_experiments", move_chat=True,
                      folders=[{"name": "Alpha", "source": "alpha/review"}])
        driver.requests = [create, {"action": "info"}]
        run = post(http, f"/chats/{chat}/messages", {"content": "Move this chat to my_experiments"})["run"]
        assert "without further approval" in answer(http, run, "allow")
        result, info = driver.results
        path = root / "my_experiments"
        assert result["moved"] and info["managed_project"] == path.name
        assert info["project_folders"] == ["Alpha"]
        assert [p.name for p in (path / "Alpha").iterdir()] == ["fix.patch"]
        assert (path / "Alpha/fix.patch").read_text() == (source / "fix.patch").read_text()
        current = store.get("chat", chat)
        assert current["sidebar_pinned"] and current["permission_mode"] == "auto"
        assert store.get("project", current["project_id"])["path"] == str(path)
        after = store.get("watch", watch["id"])
        assert after["project_id"] == current["project_id"] and after["enabled"]
        assert after["next_check_at"] == watch["next_check_at"]
        assert store.get("run", run["id"]).get("project_id") is None
        store.update("watch", watch["id"], next_check_at="2000-01-01T00:00:00.000+00:00")

    (source / "fix.patch").write_text("new")
    save = {"action": "save_folders", "folders": [{"name": "Beta", "source": "alpha/review"}]}
    driver.requests = [create, {"action": "move_chat", "project_name": path.name}, save,
                       {**save, "folders": [{"name": "Unused"}, {"name": "Alpha"}]}]
    with client(state, driver) as http:
        store = http.app.state.host.store
        eventually(lambda: store.get("chat", chat).get("latest_result_id"))
        run = store.get("run", store.get("chat", chat)["latest_result_id"])
        assert run["status"] == "completed" and not run["manual_trigger"]
        assert run["project_id"] == current["project_id"] and run["web_research"]
        assert "error" in driver.results[0] and "error" in driver.results[1]
        assert driver.results[2]["folders"] == [{"name": "Beta", "files": 1}]
        assert "error" in driver.results[3] and not (path / "Unused").exists()
        assert (path / "Beta/fix.patch").read_text() == "new"
        assert (path / "Alpha/fix.patch").read_text() == "original"
        assert (source / "fix.patch").read_text() == "new"
        assert not store.items("approval", chat_id=chat)
        driver.requests = [{"action": "info"}]
        finish(http, post(http, f"/chats/{chat}/messages", {"content": "Check project"})["run"])
        assert Path(driver.calls[-1]["cwd"]) == path
        assert driver.results[0]["project_folders"] == ["Alpha", "Beta"]


@pytest.mark.parametrize("name,folder", [
    ("Cafe\u0301", "Notes"), ("Reports", "Re\u0301sume\u0301"), ("Reports", "കുറിപ്പ്"),
])
def test_managed_project_keeps_combining_marks_in_names(tmp_path, monkeypatch, name, folder):
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    task = tmp_path / "task"
    (task / folder).mkdir(parents=True)
    (task / folder / "notes.txt").write_bytes(b"first")

    async def allow(question):
        assert str(root / name) in question["message"]
        return {"option": "allow"}

    with closing(Store(tmp_path / "state")) as store:
        chat = store.add("chat", title="Reports")
        run = store.add("run", chat_id=chat["id"], status="running")
        create = dict(action="create_project", project_name=name, move_chat=True)
        asyncio.run(chat_projects.handle(store, run, create, task, owner=True, ask=allow))
        save = dict(action="save_folders", folders=[{"name": folder, "source": folder}])
        asyncio.run(chat_projects.handle(store, run, save, task, owner=True, ask=None))
        (task / folder / "notes.txt").write_bytes(b"second")
        with pytest.raises(ValueError, match="already exists"):
            asyncio.run(chat_projects.handle(store, run, save, task, owner=True, ask=None))
        assert (root / name / folder / "notes.txt").read_bytes() == b"first"


def test_managed_name_respects_linux_filesystem_byte_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_projects, "projects_root", lambda: tmp_path / "projects")
    if chat_projects.sys.platform != "linux":
        monkeypatch.setattr(chat_projects.sys, "platform", "linux")
        monkeypatch.setattr(os, "pathconf", lambda path, key: 255, raising=False)
    elif os.pathconf(tmp_path, "PC_NAME_MAX") != 255:
        pytest.skip("This filesystem has a different component length limit.")
    name = "കു" * 42 + "ക"
    assert len(os.fsencode(name)) == 255
    assert chat_projects.component(name) == name
    with pytest.raises(ValueError, match="shorter"):
        chat_projects.component(name + "ു")


@pytest.mark.parametrize("names", [
    ("Café", "Cafe\u0301"),
    ("α\u0345\u0301", "α\u0301\u0345"),
])
def test_canonically_equivalent_project_names_are_ambiguous(tmp_path, names):
    async def unexpected(question):
        pytest.fail("An ambiguous project should never be offered for approval.")

    with closing(Store(tmp_path / "state")) as store:
        for index, name in enumerate(names):
            path = tmp_path / str(index)
            path.mkdir()
            store.add("project", name=name, path=str(path))
        chat = store.add("chat", title="Reports")
        run = store.add("run", chat_id=chat["id"], status="running")
        move = dict(action="move_chat", project_name=names[0])
        with pytest.raises(ValueError, match="unique open project"):
            asyncio.run(chat_projects.handle(store, run, move, tmp_path, owner=True, ask=unexpected))
        assert not store.get("chat", chat["id"]).get("project_id")


@pytest.mark.parametrize("action", ["create_project", "move_chat"])
def test_equivalent_name_opened_during_approval_blocks_the_change(tmp_path, monkeypatch, action):
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    with closing(Store(tmp_path / "state")) as store:
        chat = store.add("chat", title="Reports")
        run = store.add("run", chat_id=chat["id"], status="running")
        if action == "move_chat":
            target = tmp_path / "target"
            target.mkdir()
            store.add("project", name="Café", path=str(target))

        async def allow(question):
            other = tmp_path / "other"
            other.mkdir()
            store.add("project", name="Cafe\u0301", path=str(other))
            return {"option": "allow"}

        args = dict(action=action, project_name="Café", move_chat=True)
        with pytest.raises(ValueError, match="destination changed|name is open"):
            asyncio.run(chat_projects.handle(store, run, args, tmp_path, owner=True, ask=allow))
        assert not store.get("chat", chat["id"]).get("project_id")
        assert not (root / "Café").exists()
        assert len(store.items("project")) == (2 if action == "move_chat" else 1)


@pytest.mark.parametrize("name,requested", [
    ("R&D (C++)", "R&D (C++)"), ("Cafe\u0301", "CAFÉ"), ("\u1fb4", "\u1fb3\u0301"),
])
def test_existing_project_requires_owner_choice_and_preserves_scope(tmp_path, monkeypatch, name, requested):
    driver = Agent()
    monkeypatch.setattr(chat_projects, "projects_root", lambda: tmp_path / "projects")
    with client(tmp_path / "state", driver) as http:
        target = project(http, tmp_path, name=name)
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        store = http.app.state.host.store
        watch = post(http, "/watches", {"kind": "schedule", "chat_id": chat,
                                       "cron": "0 9 * * *", "prompt": "check once"})
        for choice in ("deny", "allow"):
            driver.requests = [{"action": "move_chat", "project_name": requested}]
            run = post(http, f"/chats/{chat}/messages", {"content": "Move to this project"})["run"]
            assert target["path"] in answer(http, run, choice)
            assert store.get("chat", chat).get("project_id") == (target["id"] if choice == "allow" else None)
            assert store.get("watch", watch["id"])["enabled"] == (choice == "deny")
        driver.requests = [{"action": "save_folders", "folders": [{"name": "No"}]}]
        finish(http, post(http, f"/chats/{chat}/messages", {"content": "Save draft"})["run"])
        assert "error" in driver.results[0] and not Path(target["path"], "No").exists()


def test_project_name_in_message_does_not_authorize_creation(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    driver = Agent()
    driver.requests = [{"action": "create_project", "project_name": "Reports", "move_chat": True}]
    with client(tmp_path / "state", driver) as http:
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        run = post(http, f"/chats/{chat}/messages", {"content": "Do I already have Reports?"})["run"]
        assert str(root / "Reports") in answer(http, run, "deny")
        assert "error" in driver.results[0]
        assert not root.exists() and not http.app.state.host.store.items("project")


def test_only_creator_can_save_and_review_mode_still_wins(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    driver = Agent()
    with client(tmp_path / "state", driver) as http:
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        driver.requests = [{"action": "create_project", "project_name": "Reports", "move_chat": True}]
        run = post(http, f"/chats/{chat}/messages", {"content": "Create Reports"})["run"]
        answer(http, run, "allow")
        store = http.app.state.host.store
        project_id = store.get("chat", chat)["project_id"]
        other = post(http, "/chats", {"provider": "copilot", "project_id": project_id})["id"]
        driver.requests = [{"action": "info"}, {"action": "save_folders", "folders": [{"name": "Today"}]}]

        def attempt(identifier):
            finish(http, post(http, f"/chats/{identifier}/messages", {"content": "Save today"})["run"])
            return driver.results

        info, result = attempt(other)
        assert "managed_project" not in info and "error" in result
        http.patch(f"/api/projects/{project_id}", json={"file_edits": "review"}).raise_for_status()
        info, result = attempt(chat)
        assert "managed_project" not in info and "error" in result
        folder = root / "Reports" / "Today"
        assert not folder.exists()
        http.patch(f"/api/projects/{project_id}", json={"file_edits": "native"}).raise_for_status()
        info, result = attempt(chat)
        assert info["managed_project"] == "Reports" and folder.is_dir()
        assert not store.items("approval", chat_id=chat)
        http.patch(f"/api/chats/{chat}", json={"archived": True}).raise_for_status()
        http.delete(f"/api/chats/{chat}", params={"confirm": chat}).raise_for_status()
        assert folder.is_dir() and not store.get("project", project_id).get("task_chat_id")


def test_pausing_a_schedule_while_staging_blocks_publication(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    path = root / "Reports"
    staged = root / "staged"
    staged.mkdir(parents=True)
    with client(tmp_path / "state") as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")["id"]
        chat_projects.create(store, store.get("chat", chat), path.name, staged, move_chat=False)
        project_id = store.items("project")[0]["id"]
        original = list(path.iterdir())
        store.update("chat", chat, project_id=project_id)
        watch = store.add("watch", kind="schedule", chat_id=chat, project_id=project_id, enabled=True)
        run = store.add("run", origin="watch", chat_id=chat, project_id=project_id,
                        watch_kind="schedule", watch_id=watch["id"], status="running")
        stage = chat_projects.stage_folders

        def pause(*args):
            folders = stage(*args)
            store.update("watch", watch["id"], enabled=False)
            return folders

        monkeypatch.setattr(chat_projects, "stage_folders", pause)
        request = {"action": "save_folders", "folders": [{"name": "Today"}]}
        with pytest.raises(ValueError):
            asyncio.run(chat_projects.handle(store, run, request, tmp_path, owner=False, ask=None))
        assert not store.get("watch", watch["id"])["enabled"]
        assert list(path.iterdir()) == original


@pytest.mark.parametrize("folder", [{"name": "../escape"}, {"name": ".git"}, {"name": "a", "source": "../outside"},
                                    {"name": "\u0301Notes"}, {"name": "Notes.\u0301"}, {"name": "Cafe\u0301/other"},
                                    {"name": "a", "source": "link"}, {"name": "a", "source": ""}])
def test_folder_exports_stay_inside_the_task(tmp_path, folder):
    task, stage = tmp_path / "task", tmp_path / "stage"
    task.mkdir()
    stage.mkdir()
    if folder.get("source") == "link":
        if os.name == "nt":
            pytest.skip("Creating symlinks on Windows requires developer mode.")
        (task / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        chat_projects.stage_folders(task, stage, [folder])
    assert not (tmp_path / "escape").exists()


def test_busy_or_occupied_move_does_not_leave_a_project(tmp_path, monkeypatch):
    from chaathans.store import Problem

    root = tmp_path / "projects"
    busy = root / "busy"
    occupied = root / "occupied"
    occupied.mkdir(parents=True)
    (occupied / "draft").write_text("Already here")
    staging = tmp_path / "staged"
    staging.mkdir()
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    with client(tmp_path / "state") as http:
        store = http.app.state.host.store
        chat = post(http, "/chats")
        with pytest.raises(ValueError):
            chat_projects.create(store, chat, occupied.name, staging, move_chat=True)
        assert (occupied / "draft").read_text() == "Already here"
        other = store.add("run", chat_id=chat["id"], status="waiting")
        with pytest.raises(Problem, match="active turn"):
            chat_projects.create(store, chat, busy.name, staging, move_chat=True, moving_run="different-turn")
        assert staging.is_dir() and not busy.exists()
        assert not store.items("project") and not store.get("chat", chat["id"]).get("project_id")
        store.update("run", other["id"], status="completed")
