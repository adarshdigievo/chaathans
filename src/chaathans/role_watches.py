"""Keep each GitHub checkout's automatic watch in sync with its project role."""

import asyncio
import os
import re
import subprocess
from pathlib import Path

from . import github_source
from .models import WatchCreate
from .store import Problem, now

ROLES = {"maintainer", "contributor"}
REMOTE = re.compile(r"(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)([^?#\s]+)", re.I)


def _read_remotes(project):
    """Return None when the checkout cannot be read, e.g. an unmounted drive."""
    if not (folder := project.get("path")):
        return {}
    try:
        if not Path(folder).is_dir():
            return None
        if not (Path(folder) / ".git").exists():
            return {}
        result = subprocess.run(
            ["git", "-C", folder, "config", "--local", "--no-includes", "--get-regexp",
             r"^remote\..+\.url$"],
            # The desktop service owns stdin for its lifetime. Git for Windows
            # can block its launcher duplicating that pipe during a role refresh.
            stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=3,
            env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode not in (0, 1):  # 1 means no matching remote was configured.
        return None
    remotes = {}
    configured = set()
    for line in result.stdout.splitlines():
        key, _, value = line.partition(" ")
        name = key.removeprefix("remote.").removesuffix(".url")
        configured.add(name)
        match = REMOTE.fullmatch(value.rstrip("/"))
        if match:
            try:
                remotes[name] = github_source.repo_name(match[1].removesuffix(".git"))
            except Problem:
                continue
    standard = {name: remotes[name] for name in ("origin", "upstream") if name in remotes}
    if not standard and len(configured) == 1 and remotes:
        return {"origin": next(iter(remotes.values()))}
    return standard


def github_remotes(project):
    return _read_remotes(project) or {}


def scope_current(watch, project):
    return not watch.get("follows_project_role") or (
        bool(project) and project.get("github_role_watch", True) and not watch.get("role_retired")
        and watch["inbox_mode"] == (project.get("role") or "").strip().casefold()
    )


def reconcile(store, project, remotes):
    from .upstream import register

    role = (project.get("role") or "").strip().casefold()
    remote = remotes.get("upstream") if role == "contributor" else None
    resolve_parent = role == "contributor" and not remote
    repository = remote or remotes.get("origin") or remotes.get("upstream")
    if role not in ROLES or not project.get("github_role_watch", True):
        repository = None
    watches = store.items("watch", project_id=project["id"])
    covered = paused = False
    with store.transaction():
        for watch in watches:
            if watch.get("kind") != "github_notifications":
                continue
            same_role = watch.get("inbox_mode") == role
            if not watch.get("follows_project_role"):
                if same_role and repository and (watch.get("repository") == repository
                        or watch.get("organization") == repository.partition("/")[0]):
                    covered = True
                continue
            same_scope = same_role and watch.get("checkout_repository") == repository and watch.get("resolve_fork_parent") == resolve_parent
            if watch.get("role_retired"):
                if same_scope:
                    paused = watch.get("role_was_paused", False)
                continue
            if same_scope:
                covered = True
            else:
                store.update("watch", watch["id"], enabled=False, role_retired=True,
                             role_was_paused=not watch.get("enabled"))
        if not repository or covered:
            return
        request = WatchCreate(kind="github_notifications", project_id=project["id"], inbox_mode=role,
                              repository=repository, name=f"{project['role']} · {repository}")
        watch = register(store, project, request)
        stamp = now()
        store.update("watch", watch["id"], follows_project_role=True, checkout_repository=repository,
                     resolve_fork_parent=resolve_parent, role_retired=False, enabled=not paused,
                     role_started_at=stamp, next_check_at=stamp)


SEARCH_STREAMS = {"assigned": 1, "contributor": 2, "maintainer": 3}


def active_github_retry(store, current):
    retry = store.setting("github-role-retry-at", "")
    return retry if retry > current else None


def poll_schedule(watch, github_retry):
    """Expose the earliest possible automatic check without changing a watch or its cursors."""
    if not github_retry or watch.get("kind") != "github_notifications" or watch.get("inbox_mode") not in SEARCH_STREAMS:
        return watch
    return {**watch, "github_retry_at": github_retry, "next_check_at": max(watch.get("next_check_at") or "", github_retry)}


class RoleWatches:
    def __init__(self):
        self.checked = {}
        self.next_search_poll = 0.0

    def reserve_poll(self, store, watch, current, monotonic):
        """Spread automatic GitHub searches across repositories after a wake or restart."""
        if watch.get("kind") != "github_notifications" or watch.get("inbox_mode") not in SEARCH_STREAMS:
            return True
        if monotonic < self.next_search_poll or active_github_retry(store, current):
            return False
        # Each stream makes one search request. Leave headroom for interactive GitHub work.
        self.next_search_poll = monotonic + 3 * SEARCH_STREAMS[watch["inbox_mode"]]
        return True

    async def refresh(self, store, projects, stamp):
        # Re-read a bounded batch of local configs after startup and when roles change.
        self.checked = {key: value for key, value in self.checked.items() if key in projects}
        pending = []
        for project in projects.values():
            key = (project.get("path"), project.get("role"), project.get("github_role_watch", True))
            last_key, last_time = self.checked.get(project["id"], (None, 0))
            if key != last_key or stamp - last_time >= 300:
                pending.append((project, key))
                if len(pending) == 8:
                    break
        if not pending:
            return
        remotes = await asyncio.gather(*(asyncio.to_thread(_read_remotes, p) for p, _ in pending))
        for (project, key), config in zip(pending, remotes, strict=True):
            try:
                fresh = store.get("project", project["id"])
            except Problem:
                continue
            if key != (fresh.get("path"), fresh.get("role"), fresh.get("github_role_watch", True)):
                continue
            # The sidebar can identify a checkout by its origin even when the owner disables GitHub watches.
            # Keep the last successful reading when a drive is temporarily unavailable.
            if config is not None and config != fresh.get("github_remotes", {}):
                store.update("project", fresh["id"], touch=False, github_remotes=config)
            if config is not None or not fresh.get("github_role_watch", True) or (key[1] or "").strip().casefold() not in ROLES:
                reconcile(store, fresh, config or {})
            self.checked[fresh["id"]] = key, stamp
