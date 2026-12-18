"""Git checkout ownership for ordinary project chats."""

import asyncio
import os
import re
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from . import git_actions, github_worktrees, project_inspect
from .store import Problem

_creation_locks = WeakValueDictionary()


def _location(directory, token):
    return directory / "chat-worktrees" / token


def resolve(directory, project, binding):
    """Revalidate the stored location and branch. Commits on that branch are fine."""
    error = Problem(409, "The chat worktree is unavailable or changed. Restore its folder and branch before continuing.")
    branch = binding["branch"]
    match = re.fullmatch(r"chaathans/chat-([a-f0-9]{16})", branch)
    if not match or project["id"] != binding["project_id"]:
        raise error
    work = _location(directory, match[1])
    if Path(binding["path"]) != work:
        raise error
    try:
        root = project_inspect.checkout_root(project["path"])
        if work.resolve(strict=True) != work or not (work / ".git").is_file():
            raise error
        project_inspect.checkout_root(work)
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        origin = github_worktrees.local_text(root, *common)
        actual = github_worktrees.local_text(work, *common)
        if (not origin or not actual or Path(origin) != Path(actual)
                or github_worktrees.local_text(work, "symbolic-ref", "--quiet", "HEAD") != "refs/heads/" + branch):
            raise error
        return {**project, "path": str(work)}
    except (OSError, ValueError, RuntimeError) as exc:
        raise error from exc


async def create(directory, project):
    # Concurrent New chat requests can contend for the same Git metadata.
    # Only serialize setup, never the subsequent turns.
    lock = _creation_locks.setdefault(project["path"], asyncio.Lock())
    async with lock:
        return await asyncio.to_thread(_create, directory, project)


def _create(directory, project):
    """Allocate a fresh branch from committed HEAD, leaving the owner's index alone."""
    if not project.get("chat_worktrees", True):
        return None
    path = Path(project["path"])
    if not project.get("is_git") and not os.path.lexists(path / ".git"):
        return None
    try:
        root = project_inspect.checkout_root(path)
        revision = github_worktrees.local_text(root, "rev-parse", "--verify", "HEAD^{commit}")
        if not revision:
            # An initialized, empty repository has no commit to check out.
            if (github_worktrees.local_text(root, "symbolic-ref", "--quiet", "HEAD").startswith("refs/heads/")
                    and not git_actions.git(root, "for-each-ref", "--count=1", env=project_inspect.LOCAL_GIT_ENV)):
                return None
            raise ValueError("Missing HEAD")
        token = uuid4().hex[:16]
        work = _location(directory, token)
        if work.resolve() != work or os.path.lexists(work):
            raise ValueError("Invalid chat folder")
        work.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        branch = "chaathans/chat-" + token
        github_worktrees.add_worktree(root, work, revision, "-b", branch, "--no-track")
        binding = {"path": str(work), "branch": branch, "project_id": project["id"]}
        resolve(directory, project, binding)
        return binding
    except (OSError, ValueError, RuntimeError, Problem) as exc:
        raise Problem(409, "Could not create the chat worktree. Check Git and the project’s HEAD, "
                           "or choose the shared checkout in project settings.") from exc


async def for_chat(store, project, chat_id):
    chat = store.get("chat", chat_id)
    if chat.get("project_id") != project["id"] or not chat.get("worktree"):
        raise Problem(409, "This chat has no worktree in the selected project.")
    return await asyncio.to_thread(resolve, store.directory, project, chat["worktree"])
