"""Resolve the pull request attached to a chat or to a checkout's current head."""

import asyncio
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlencode

from . import git_actions, github_inbox, native_history, role_watches
from .github_source import REPOSITORY, SourceError, repo_name
from .store import Problem


def identity(repository, number):
    if (
        not isinstance(repository, str)
        or not REPOSITORY.fullmatch(repository)
        or repository.split("/")[1] in (".", "..")
        or type(number) is not int
        or not 0 < number <= 2**31 - 1
    ):
        return None
    return repository.lower(), number


def watch_reference(store, chat):
    # The inbox can deliver several notifications into one chat. Use its latest
    # observed subject, even when that subject was an issue rather than a PR.
    row = store.db.execute(
        """
        SELECT json_extract(data,'$.remote_kind'),json_extract(data,'$.repository'),
               json_extract(data,'$.subject_number'),json_extract(data,'$.evidence[0].content')
        FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
          AND json_extract(data,'$.provider')='github-inbox'
          AND json_extract(data,'$.origin')='watch' ORDER BY seq DESC LIMIT 1
    """,
        (chat["id"],),
    ).fetchone()
    if not row:
        return None
    return inbox_reference(*row)


def inbox_reference(kind, repository, number, source):
    if kind:
        return identity(repository, number) if kind == "pr" else None
    # Older notification runs store the verified subject URL in their first source.
    match = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/pull/([1-9][0-9]{0,9})", source if isinstance(source, str) else "", re.I)
    if match and match[1].lower() == str(repository).lower():
        return identity(repository, int(match[2]))
    return None


def checkout_root(project, native):
    if not project or not project.get("path"):
        return None
    folder = Path(project["path"])
    if not native:
        return folder
    cwd = native_history.source_path(native.get("cwd"))
    if not cwd or not cwd.is_dir():
        return None
    root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
    if root == folder:
        return root
    # Linked worktrees share a Git directory regardless of the provider's folder layout.
    if root and (root / ".git").is_file() and (folder / ".git").exists():
        args = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        common = git_actions.text(root, *args, optional=True)
        if common and common == git_actions.text(folder, *args, optional=True):
            return root
    return None


def remote_repo(path, remote, setting="url"):
    raw = git_actions.text(
        path, "config", "--local", "--no-includes", "--get-all", f"remote.{remote}.{setting}", optional=True
    )
    if not raw and setting == "pushurl":
        return remote_repo(path, remote)
    match = role_watches.REMOTE.fullmatch(raw.rstrip("/"))
    return repo_name(match[1].removesuffix(".git")) if match else None


def checkout_head(project, native):
    try:
        path = checkout_root(project, native)
        if not path or not (path / ".git").exists():
            return None, False
        ref = git_actions.text(path, "symbolic-ref", "--quiet", "HEAD", optional=True)
        if not ref.startswith("refs/heads/"):
            return None, False
        fmt = "%(objectname)%00%(upstream:remotename)%00%(upstream:remoteref)%00%(push:remotename)%00%(push:remoteref)"
        fields = (
            git_actions.git(path, "for-each-ref", "--count=1", "--format=" + fmt, "--", ref)
            .decode()
            .rstrip("\r\n")
            .split("\x00")
        )
        if len(fields) != 5:  # Includes unborn branches.
            return None, False
        sha, upstream_remote, upstream_ref, push_remote, push_ref = fields
        base = remote_repo(path, "upstream")
        head_remote = push_remote or upstream_remote
        if not head_remote:
            names = git_actions.text(path, "remote").splitlines()
            head_remote = "origin" if "origin" in names else names[0] if len(names) == 1 else None
        if not head_remote or head_remote == ".":
            return None, False
        head = remote_repo(path, head_remote, "pushurl")
        named_ref = push_ref or (upstream_ref if head_remote == upstream_remote else None) or ref
        if not head or not named_ref.startswith("refs/heads/"):
            return None, False
        return (head, named_ref.removeprefix("refs/heads/"), sha, base), path != Path(project["path"])
    except (Problem, OSError, UnicodeError, ValueError, RuntimeError):
        return None, False


def metadata(row, repo, number):
    if not isinstance(row, dict) or identity(repo, row.get("number")) != (repo, number):
        return None
    url = f"https://github.com/{repo}/pull/{number}"
    if not isinstance(row.get("html_url"), str) or row["html_url"].lower() != url:
        return None
    if not isinstance(row.get("title"), str) or row.get("state") not in ("open", "closed"):
        return None
    state = row["state"]
    if row.get("merged_at") or row.get("merged") is True:
        state = "merged"
    elif state == "open" and row.get("draft") is True:
        state = "draft"
    return {"number": number, "title": row["title"][:256], "url": url, "state": state}


def fetch_number(repo, number):
    row, _ = github_inbox.gh_json(f"/repos/{repo}/pulls/{number}")
    return metadata(row, repo, number)


def fetch_branch(head_repo, branch, sha, upstream):
    bases = [head_repo]
    if not upstream:
        repo, _ = github_inbox.gh_json(f"/repos/{head_repo}")
        if isinstance(repo, dict) and str(repo.get("full_name")).lower() == head_repo and repo.get("fork"):
            parent = repo.get("parent")
            if isinstance(parent, dict) and isinstance(parent.get("full_name"), str):
                upstream = repo_name(parent["full_name"])
    if upstream and upstream != head_repo:
        bases.insert(0, upstream)
    query = urlencode(
        {
            "head": head_repo.split("/")[0] + ":" + branch,
            "state": "all",
            "sort": "updated",
            "direction": "desc",
            "per_page": 40,
        }
    )
    matches = []
    for base in bases:
        rows, headers = github_inbox.gh_json(f"/repos/{base}/pulls?" + query)
        if not isinstance(rows, list) or 'rel="next"' in headers.get("link", ""):
            return None
        for row in rows:
            head = row.get("head") if isinstance(row, dict) else None
            if not isinstance(head, dict) or head.get("ref") != branch or not isinstance(head.get("repo"), dict):
                continue
            if str(head["repo"].get("full_name")).lower() != head_repo:
                continue
            pr = metadata(row, base, row.get("number"))
            if pr and (pr["state"] in ("open", "draft") or head.get("sha") == sha):
                matches.append(pr)
    active = [pr for pr in matches if pr["state"] in ("open", "draft")]
    candidates = active or matches
    return candidates[0] if len(candidates) == 1 else None


class PullRequests:
    def __init__(self):
        self.cache = OrderedDict()
        self.pending = {}
        self.retry_at = 0

    async def get(self, fetch, *args):
        key = (fetch, *args)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        if self.retry_at > time.monotonic():
            return None
        if key not in self.pending:
            if len(self.pending) >= 12:
                return None
            self.pending[key] = asyncio.create_task(self._read(key, fetch, args))
        return await asyncio.shield(self.pending[key])

    async def _read(self, key, fetch, args):
        ttl = 60
        try:
            try:
                value = await asyncio.to_thread(fetch, *args)
            except SourceError as exc:
                value = None
                ttl = 30
                if isinstance(exc, github_inbox.AccountError) and exc.status == "rate_limited":
                    ttl = exc.retry_after
                    self.retry_at = max(self.retry_at, time.monotonic() + ttl)
            except Problem:
                value = None
            self.cache[key] = (time.monotonic() + ttl, value)
            self.cache.move_to_end(key)
            if len(self.cache) > 256:
                self.cache.popitem(last=False)
            return value
        finally:
            self.pending.pop(key, None)


def register(app, db):
    requests = PullRequests()

    async def exact(ref):
        pr = await requests.get(fetch_number, *ref) if ref else None
        return {"pull_request": pr, "chat_linked": bool(pr)}

    async def branch(project, native=None):
        key, linked = await asyncio.to_thread(checkout_head, project, native)
        pr = await requests.get(fetch_branch, *key) if key else None
        return {"pull_request": pr, "chat_linked": bool(pr and linked)}

    @app.get("/api/projects/{identifier}/pull-request")
    async def project_pr(identifier: str):
        return await branch(db().get("project", identifier))

    @app.get("/api/chats/{identifier}/pull-request")
    async def chat_pr(identifier: str):
        store = db()
        chat = store.get("chat", identifier)
        if item := chat.get("github_work_item"):
            return await exact(
                identity(item.get("repository"), item.get("number")) if item.get("kind") == "pr" else None
            )
        if chat.get("origin") == "watch":
            return await exact(watch_reference(store, chat))
        native = chat.get("native_import")
        if native:
            from .native_pull_requests import imported_pull_request

            if pair := await asyncio.to_thread(imported_pull_request, native):
                return await exact(identity(*pair))
        project = store.get("project", chat["project_id"]) if chat.get("project_id") else None
        if chat.get("worktree") and project:
            from . import chat_worktrees
            try:
                project = await chat_worktrees.for_chat(store, project, identifier)
            except Problem:
                return await exact(None)
            result = await branch(project)
            return {**result, "chat_linked": bool(result["pull_request"])}
        return await branch(project, native)
