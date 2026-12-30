"""Git checkout ownership for ordinary project chats."""

import asyncio
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4
from weakref import WeakValueDictionary

from . import git_actions, github_worktrees, project_inspect
from .store import Problem

_creation_locks = WeakValueDictionary()


class CheckoutPolicyChanged(Exception):
    """A native turn lost permission before sending its prompt."""


class _UnusableCheckout(github_worktrees.CheckoutRequired):
    """An interrupted setup left a checkout we cannot safely reuse."""


def current_project(store, checkout):
    """Keep the verified checkout path and refresh settings after Git yields."""
    return {**store.get("project", checkout["id"]), "path": checkout["path"]}


def _location(directory, token):
    return directory / project_inspect.CHAT_WORKTREES / token


def resolve(directory, project, binding):
    """Revalidate the stored location and branch. Commits on that branch are fine."""
    error = github_worktrees.CheckoutRequired(
        "The chat worktree is unavailable or changed. Restore its folder and branch before continuing."
    )
    branch = binding["branch"]
    match = re.fullmatch(r"chaathans/chat-([a-f0-9]{16})", branch)
    if not match or project["id"] != binding["project_id"]:
        raise error
    work = _location(directory, match[1])
    if Path(binding["path"]) != work:
        raise error
    error = github_worktrees.CheckoutRequired(
        f"The chat worktree is unavailable or changed. Check {work} and restore branch {branch} "
        "before continuing. If a rebase is paused, finish or abort it in that folder first."
    )
    try:
        root = project_inspect.checkout_root(project["path"])
        if work.resolve(strict=True) != work or not (work / ".git").is_file():
            raise error
        project_inspect.checkout_root(work)
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        origin = github_worktrees.local_text(root, *common)
        actual = github_worktrees.local_text(work, *common)
        if (not origin or not actual or Path(origin) != Path(actual)
                or github_worktrees.local_text(work, "symbolic-ref", "--quiet", "HEAD") != "refs/heads/" + branch
                or not github_worktrees.local_text(work, "rev-parse", "--verify", "HEAD^{commit}")):
            raise error
        return {**project, "path": str(work)}
    except github_worktrees.CheckoutRequired:
        raise
    except (OSError, ValueError, RuntimeError, Problem) as exc:
        raise error from exc


async def _finish_git(action, *args):
    # Cancellation can't stop a Git operation in its worker thread. Keep the
    # setup lock until Git finishes, then bind before cancelling.
    worker = asyncio.create_task(asyncio.to_thread(action, *args))
    cancelled = None
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError as exc:
            cancelled = exc
    worker.result()
    return cancelled


@asynccontextmanager
async def create(store, project):
    # Concurrent New chat requests can contend for the same Git metadata.
    # Only serialize setup, never the subsequent turns.
    lock = _creation_locks.setdefault(project["path"], asyncio.Lock())
    async with lock:
        directory = store.directory
        plan = await asyncio.to_thread(_plan, directory, project)
        if plan is None:
            yield None
            return
        binding, revision = plan
        # Recover only at the original commit. Keep an interrupted checkout
        # intact if the project advances, even when its status looks clean.
        key = "pending-chat-checkout:" + project["id"]
        previous = store.setting(key, None)
        if not previous or previous["revision"] != revision:
            # Older builds saved a single receipt per project.
            key += ":" + revision
            previous = store.setting(key, None)
        recovering = bool(previous and os.path.lexists(previous["binding"]["path"]))
        if recovering:
            binding = previous["binding"]
        # Record ownership before Git starts. Committing the chat and removing
        # this receipt in one transaction distinguishes a crash from a chat
        # that was later moved or deleted and intentionally kept its checkout.
        store.set_setting(key, {"binding": binding, "revision": revision})
        try:
            cancelled = await _finish_git(_create, directory, project, binding, revision, recovering)
        except _UnusableCheckout:
            # Retire just this receipt. The branch and directory may already
            # contain the owner's work. A retry will allocate a fresh pair.
            store.db.execute("DELETE FROM settings WHERE id=?", (key,))
            raise
        # If validation or insertion fails, retain the receipt for a retry.
        # Git removal can discard ignored files even after a clean status check.
        with store.transaction():
            yield binding
            store.db.execute("DELETE FROM settings WHERE id=?", (key,))
        if cancelled:
            raise cancelled


def committed_runtime_config(project):
    """Check a future worktree without allocating it. None uses the shared folder."""
    path = Path(project["path"])
    if not project.get("chat_worktrees", True) or not os.path.lexists(path / ".git"):
        return None
    try:
        root = project_inspect.checkout_root(path)
        revision = github_worktrees.local_text(root, "rev-parse", "--verify", "HEAD^{commit}")
        if not revision:
            return None

        def entries(tree):
            raw = git_actions.git(root, "ls-tree", "-z", tree, env=project_inspect.LOCAL_GIT_ENV)
            for item in raw.split(b"\0"):
                if item:
                    meta, _, name = item.partition(b"\t")
                    mode, _, oid = meta.split()
                    yield name.lower(), mode, oid.decode("ascii")

        for name, mode, oid in entries(revision):
            if name == b".codex":
                if mode == b"120000":
                    return True
                if mode == b"040000" and any(
                    child in (b"config.toml", b"hooks.json") for child, _, _ in entries(oid)
                ):
                    return True
        return False
    except (OSError, ValueError, RuntimeError) as exc:
        raise Problem(409, "Could not verify runtime settings for the chat checkout.") from exc


def _needs_shared_checkout(root, revision):
    # Inspect committed attributes, never the owner's staged files. No checkout,
    # external filters, network or recursive submodule initialization is needed.
    with tempfile.TemporaryDirectory(prefix="chat-index-") as folder:
        env = {**project_inspect.LOCAL_GIT_ENV, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        git_actions.git(root, "read-tree", revision, env=env)
        entries = git_actions.git(root, "ls-files", "--stage", "-z", env=env).split(b"\0")
        if any(entry.startswith(b"160000 ") for entry in entries):
            return True
        paths = b"".join(entry.partition(b"\t")[2] + b"\0" for entry in entries if entry)
        attrs = git_actions.git(root, "check-attr", "--cached", "-z", "--stdin", "filter", data=paths, env=env)
        return any(value not in (b"unspecified", b"unset") for value in attrs.split(b"\0")[2::3])


def _plan(directory, project):
    """Reserve a fresh branch from committed HEAD, leaving the owner's index alone."""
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
        if _needs_shared_checkout(root, revision):
            raise github_worktrees.CheckoutRequired(
                "This commit uses Git filters or submodules. Choose Shared project folder in project settings "
                "to use the prepared checkout."
            )
        token = uuid4().hex[:16]
        work = _location(directory, token)
        branch = "chaathans/chat-" + token
        if (work.resolve() != work or os.path.lexists(work)
                or github_worktrees.local_text(root, "rev-parse", "--verify", "refs/heads/" + branch)):
            raise ValueError("Invalid chat folder or branch")
        return {"path": str(work), "branch": branch, "project_id": project["id"]}, revision
    except github_worktrees.CheckoutRequired:
        raise
    except (OSError, ValueError, RuntimeError, Problem) as exc:
        raise Problem(409, "Could not create the chat worktree. Check Git and the project’s HEAD, "
                           "or choose the shared checkout in project settings.") from exc


def _untouched(directory, project, binding, revision):
    work = Path(resolve(directory, project, binding)["path"])
    if github_worktrees.local_text(work, "rev-parse", "--verify", "HEAD") != revision:
        return False
    env = project_inspect.LOCAL_GIT_ENV
    # A clean status can hide paths marked assume-unchanged or skip-worktree.
    entries = git_actions.git(work, "ls-files", "-v", "-z", env=env)
    if any(not entry.startswith(b"H ") for entry in entries.split(b"\0") if entry):
        return False
    # An external process may already have created ignored files here.
    return not git_actions.git(work, *github_worktrees.worktree_config(work), "status", "--porcelain",
                               "--ignored", "--untracked-files=all", env=env)


def _create(directory, project, binding, revision, recovering):
    work = Path(binding["path"])
    try:
        root = project_inspect.checkout_root(project["path"])
        if recovering:
            try:
                reusable = _untouched(directory, project, binding, revision)
            except (OSError, ValueError, RuntimeError, Problem):
                reusable = False
            if not reusable:
                raise _UnusableCheckout(
                    f"An interrupted setup left a checkout at {work}. It was preserved. Retry to create a new checkout."
                )
            if github_worktrees.local_text(root, "rev-parse", "--verify", "HEAD") != revision:
                raise github_worktrees.CheckoutRequired("The project commit changed during setup. Try again.")
            return
        if work.resolve() != work or os.path.lexists(work):
            raise ValueError("Invalid chat folder")
        work.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        github_worktrees.add_worktree(root, work, revision, "-b", binding["branch"], "--no-track")
        resolve(directory, project, binding)
    except github_worktrees.CheckoutRequired:
        raise
    except (OSError, ValueError, RuntimeError, Problem) as exc:
        raise Problem(409, "Could not create the chat worktree. Check Git and the project's HEAD, "
                           "or choose the shared checkout in project settings.") from exc


async def for_chat(store, project, chat_id):
    chat = store.get("chat", chat_id)
    if chat.get("project_id") != project["id"] or not chat.get("worktree"):
        raise Problem(409, "This chat has no worktree in the selected project.")
    return await asyncio.to_thread(resolve, store.directory, project, chat["worktree"])
