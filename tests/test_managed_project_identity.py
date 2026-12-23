"""A schedule may only publish into the folder its chat actually created."""
import asyncio

import pytest

from chaathans import chat_projects
from chaathans.store import Store


@pytest.mark.parametrize("change", ["replacement", "reused_inode", "parent_checkout", "parent_worktree"])
def test_schedule_checks_created_directory_identity_after_restart(tmp_path, monkeypatch, change):
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(chat_projects, "projects_root", lambda: root)
    state = tmp_path / "state"
    store = Store(state)
    try:
        chat = store.add("chat", title="Reports")
        staged = root / "staged"
        staged.mkdir()
        chat_projects.create(store, chat, "Reports", staged, move_chat=False)
        project = store.items("project")[0]
        store.update("chat", chat["id"], project_id=project["id"])
        watch = store.add("watch", kind="schedule", chat_id=chat["id"], project_id=project["id"], enabled=True)
        run = store.add("run", origin="watch", chat_id=chat["id"], project_id=project["id"],
                        watch_kind="schedule", watch_id=watch["id"], requested_schedule=True, status="running")
    finally:
        store.close()

    store = Store(state)
    try:
        def save(name):
            request = {"action": "save_folders", "folders": [{"name": name}]}
            return asyncio.run(chat_projects.handle(store, run, request, tmp_path, owner=False, ask=None))

        path = root / "Reports"
        save("First")
        assert (path / "First").is_dir()
        if change == "parent_checkout":
            (root / ".git").mkdir()
        elif change == "parent_worktree":
            (root / ".git").write_text("gitdir: fixture", encoding="utf-8")
        else:
            path.rename(root / "Original")
            path.mkdir()
            if change == "reused_inode":
                monkeypatch.setattr(chat_projects, "folder_identity", lambda _: project["task_folder_id"])
        with pytest.raises(ValueError, match="managed project"):
            save("Second")
        assert not (path / "Second").exists()
    finally:
        store.close()
