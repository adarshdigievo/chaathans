"""Open verified GitHub issues and pull requests in a checkout and review new issues before posting."""

import asyncio
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import Query
from pydantic import Field

from . import artifacts, github_inbox, project_lifecycle, project_picker, role_watches
from .acp_workspace import SECRET
from .github_source import SourceError, SourceMissing, repo_name
from .github_watcher import PREFIX
from .models import ChatCreate, Input, LocalPath, ProjectCreate, Short
from .paths import git_project
from .store import Problem

DRAFT = "github_issue_draft"


class OpenItem(Input):
    repository: Short
    number: int = Field(gt=0, le=2**31 - 1, strict=True)
    kind: Literal["issue", "pr"]
    project_id: Short | None = None
    mode: Literal["open", "clone"] | None = None
    path: LocalPath | None = None


class NewIssue(Input):
    repository: Short
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(max_length=65536)
    request_id: UUID


def read(endpoint):
    try:
        row, _ = github_inbox.gh_json(endpoint)
    except SourceMissing as exc:
        raise Problem(404, "This GitHub item is unavailable to the signed-in account.") from exc
    except SourceError as exc:
        raise Problem(503, str(exc)) from exc
    if not isinstance(row, dict):
        raise Problem(503, "GitHub returned an unreadable record.")
    return row


def identity():
    row = read("/user")
    if not isinstance(row, dict) or not isinstance(row.get("login"), str) or type(row.get("id")) is not int:
        raise Problem(503, "GitHub could not identify the signed-in account.")
    return {"account_id": row["id"], "account": row["login"]}


def item_context(row, repository, number, kind):
    url = f"https://github.com/{repository}/{'pull' if kind == 'pr' else 'issues'}/{number}"
    if (not isinstance(row, dict) or row.get("number") != number or str(row.get("html_url", "")).casefold() != url
            or bool(row.get("pull_request")) != (kind == "pr") or not isinstance(row.get("title"), str)):
        raise Problem(409, "The GitHub item no longer matches this repository and item type.")
    body = SECRET.sub("[redacted]", str(row.get("body") or ""))
    return {"repository": repository, "number": number, "kind": kind, "url": url,
            "title": SECRET.sub("[redacted]", row["title"])[:256], "state": row.get("state"), "author": (row.get("user") or {}).get("login"),
            "body": body[:24000], "body_truncated": len(body) > 24000}


def lookup_item(repository, number, kind):
    row = read(f"/repos/{repository}/issues/{number}")
    item = item_context(row, repository, number, kind)
    if kind == "pr":
        pull = read(f"/repos/{repository}/pulls/{number}")
        if (pull.get("number") != number or str(pull.get("html_url", "")).casefold() != item["url"]):
            raise Problem(409, "GitHub could not confirm this PR.")
        head = pull.get("head") or {}
        if remote := (head.get("repo") or {}).get("full_name"):
            item["head_repository"] = repo_name(remote)
        item.update(head_branch=head.get("ref"), head_revision=head.get("sha"))
    return item


def local_relations(store):
    return {(w["project_id"], w["checkout_repository"], w["repository"]) for w in store.items("watch")
            if w.get("follows_project_role") and w.get("resolve_fork_parent") and w.get("account")
            and w.get("checkout_repository") and w.get("repository") and not w.get("role_retired")}


class ProjectMatcher:
    def __init__(self):
        self.forks = {}
        self.fork_lists = {}

    async def listed_forks(self, repository, account_id):
        key = (account_id, repository)
        cached = self.fork_lists.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            rows, headers = await asyncio.to_thread(github_inbox.gh_json, f"/repos/{repository}/forks?per_page=100")
        except SourceError:
            return None
        if not isinstance(rows, list):
            return None
        names = {r["full_name"].lower() for r in rows if isinstance(r, dict) and isinstance(r.get("full_name"), str)}
        result = names, 'rel="next"' not in headers.get("link", "")
        self.fork_lists[key] = (time.monotonic() + 300, result)
        return result

    async def matches(self, store, item, account, *, projects=None):
        projects = store.items("project") if projects is None else projects
        repository = item["repository"]
        target = {repository, item.get("head_repository")} - {None}
        known = local_relations(store)
        semaphore = asyncio.Semaphore(8)

        async def inventory(project):
            async with semaphore:
                return project, set((await asyncio.to_thread(role_watches.github_remotes, project)).values())

        checkouts = await asyncio.gather(*(inventory(p) for p in projects))
        direct = [
            p for p, remotes in checkouts
            if remotes & target or any((p.get("id"), r, repository) in known for r in remotes)
        ]
        all_remotes = {r for _, remotes in checkouts for r in remotes}
        if direct or not all_remotes:
            return direct
        # One lookup normally covers an entire workspace. Large fork networks
        # check likely remotes within a fixed budget. An explicitly selected
        # checkout always gets its own verification, even after a rename.
        if len(all_remotes) > 8:
            listed = await self.listed_forks(repository, account["account_id"])
            if listed is not None:
                forks, complete = listed
                found = [p for p, remotes in checkouts if remotes & forks]
                if found or complete:
                    return found
            same_name = repository.split("/")[1]
            all_remotes = set(sorted(
                (remote for remote in all_remotes if remote.split("/")[1] == same_name
                 or remote.split("/")[0] == account["account"].lower()),
                key=lambda remote: (remote.split("/")[1] != same_name, remote),
            )[:8])

        async def parent_of(remote):
            key = (account["account_id"], remote)
            cached = self.forks.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            async with semaphore:
                try:
                    row = await asyncio.to_thread(read, "/repos/" + remote)
                except Problem:
                    return None
            if str(row.get("full_name", "")).lower() == remote:
                parent = ((row.get("parent") or {}).get("full_name") or "").lower() if row.get("fork") else ""
                self.forks[key] = (time.monotonic() + 300, parent)
                return parent

        ordered = sorted(all_remotes)
        parents = dict(zip(ordered, await asyncio.gather(*(parent_of(r) for r in ordered)), strict=True))
        return [p for p, remotes in checkouts if any(parents.get(r) == repository for r in remotes)]


def open_chat(store, project, item, account):
    project = store.get("project", project["id"])
    title = f"{item['repository']}#{item['number']} · {item['title']}"[:240]
    key = f"gh-chat:{account['account_id']}:{project['id']}:{item['repository']}:{item['number']}"
    context = artifacts.save(store.directory, json.dumps(item, ensure_ascii=False).encode())
    reference = {k: v for k, v in item.items() if k != "body"}
    reference["digest"] = context
    with store.transaction():
        chat = None
        if previous := store.setting(key, None):
            try:
                chat = store.get("chat", previous)
            except Problem as exc:
                if exc.status not in (404, 410):
                    raise
        if not chat or chat.get("project_id") != project["id"] or chat.get("archived"):
            chat = store.add("chat", **ChatCreate(project_id=project["id"], title=title).model_dump(),
                             origin="user", author="You", archived=False, github_work_item=reference)
            content = f"{item['title']}\n{item['url']}"
            store.add("message", chat_id=chat["id"], role="system", content=content)
            store.set_setting(key, chat["id"])
        elif chat.get("github_work_item") != reference:
            chat = store.update("chat", chat["id"], github_work_item=reference)
        for (identifier,) in store.db.execute("""
            SELECT id FROM objects WHERE kind=? AND json_extract(data,'$.account_id')=?
              AND json_extract(data,'$.repository')=? AND json_extract(data,'$.number')=?
              AND json_extract(data,'$.chat_id') IS NOT ?
        """, (DRAFT, account["account_id"], item["repository"], item["number"], chat["id"])).fetchall():
            store.update(DRAFT, identifier, chat_id=chat["id"], project_id=project["id"])
    return {"status": "opened", "project": project, "chat": chat}


def account_client(account):
    """Bind this one operation to the reviewed login, even if the active CLI account changes."""
    cli = github_inbox.gh_executable()
    if not cli:
        raise Problem(409, "Install GitHub CLI and sign in before continuing.")
    env = github_inbox.gh_environment()
    try:
        token = subprocess.run([cli, "auth", "token", "--hostname", "github.com", "--user", account["account"]],
                               capture_output=True, text=True, env=env, timeout=8, check=True).stdout.strip()
        if not token:
            raise ValueError
        env["GH_TOKEN"] = token
        user = subprocess.run([cli, "api", "--hostname", "github.com", "--method", "GET", "/user"],
                              capture_output=True, text=True, env=env, timeout=15, check=True)
        if json.loads(user.stdout).get("id") != account["account_id"]:
            raise ValueError
    except (AttributeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        raise Problem(409, "Sign in again with the GitHub account that prepared this action.") from exc
    return cli, env


def post_issue(client, repository, title, body):
    cli, env = client
    result = subprocess.run([cli, "api", "--include", "--hostname", "github.com", "--method", "POST",
                             f"repos/{repository}/issues", "--input", "-"],
                            input=json.dumps({"title": title, "body": body}), capture_output=True, text=True,
                            env=env, timeout=35)
    headers, _, response = result.stdout.replace("\r\n", "\n").partition("\n\n")
    code = re.match(r"HTTP/[\d.]+ (\d{3})\b", headers)
    status = int(code[1]) if code else None
    rejected = {401: "Sign in to GitHub again.", 403: "Check your permission to create issues in this repository.",
                404: "Check the repository name and access.", 410: "Check whether this repository accepts issues.",
                422: "Check the issue title, body and repository settings.", 429: "Wait for the GitHub rate limit to reset."}
    if status in rejected:
        raise Problem(409, f"GitHub declined this issue (HTTP {status}). {rejected[status]}")
    if result.returncode or status != 201:
        raise ValueError("GitHub did not confirm issue creation.")
    return json.loads(response)


def register_work_items(app, db, host, require_enabled, create_project):
    matcher = ProjectMatcher()

    async def start():
        enabled = require_enabled()
        account = await asyncio.to_thread(identity)
        verify(enabled)
        return enabled, account

    def verify(enabled):
        if require_enabled() is not enabled:
            raise Problem(409, "GitHub Watcher settings changed. Refresh this view.")

    async def recheck(enabled, account):
        verify(enabled)
        latest = await asyncio.to_thread(identity)
        verify(enabled)
        if latest["account_id"] != account["account_id"]:
            raise Problem(409, "The active GitHub account changed. Refresh GitHub Watcher.")

    def receipt(store, draft):
        if draft["status"] == "submitting" and draft["id"] not in host().github_issue_posts:
            return store.update(DRAFT, draft["id"], status="unconfirmed")
        return draft

    def owned(store, identifier, account):
        draft = store.get(DRAFT, identifier)
        if draft["account_id"] != account["account_id"]:
            raise Problem(409, "Switch back to the GitHub account that prepared this draft.")
        return receipt(store, draft)

    @app.get(PREFIX + "/projects")
    async def projects(repository: str = Query(..., max_length=140)):
        repository = repo_name(repository)
        enabled, account = await start()
        matches = await matcher.matches(db(), {"repository": repository}, account)
        await recheck(enabled, account)
        return {"matches": matches}

    @app.post(PREFIX + "/open")
    async def open_item(request: OpenItem):
        repository = repo_name(request.repository)
        if bool(request.mode) != bool(request.path) or (request.project_id and request.path):
            raise Problem(422, "Choose a project, or a folder with Open or Clone.")
        enabled, account = await start()
        item = await asyncio.to_thread(lookup_item, repository, request.number, request.kind)
        store = db()
        if request.path:
            raw = Path(request.path).expanduser()
            path = raw.resolve()
            if not raw.is_absolute() or not project_picker.selectable(path, store.directory):
                raise Problem(422, "Choose an absolute project folder outside the service directory.")
            verify(enabled)
            if request.mode == "clone" and not project_lifecycle.by_folder(store, path):
                _, env = await asyncio.to_thread(account_client, account)
                verify(enabled)
                await git_project("clone", path, f"https://github.com/{repository}", github_auth=env)
            existing = project_lifecycle.by_folder(store, path)
            candidate = existing or {"path": str(path)}
            if not await matcher.matches(store, item, account, projects=[candidate]):
                raise Problem(409, "This checkout's GitHub remotes do not match the selected item.")
            await recheck(enabled, account)
            if existing and not existing.get("workspace_removed_at"):
                project = store.get("project", existing["id"])
            else:
                try:
                    project = await create_project(ProjectCreate(path=str(path), mode="open"))
                except project_lifecycle.ProjectAlreadyOpen as exc:
                    project = exc.project
        else:
            selected = [store.get("project", request.project_id)] if request.project_id else None
            matches = await matcher.matches(store, item, account, projects=selected)
            if selected and not matches:
                raise Problem(409, "The selected project no longer matches this GitHub item.")
            await recheck(enabled, account)
            if len(matches) != 1:
                return {"status": "choose_project", "matches": matches}
            project = matches[0]
        verify(enabled)
        return open_chat(store, project, item, account)

    @app.get(PREFIX + "/issues/drafts")
    async def drafts():
        _, account = await start()
        store = db()
        return {"drafts": [receipt(store, d) for d in reversed(store.items(DRAFT)) if d["account_id"] == account["account_id"]]}

    @app.post(PREFIX + "/issues/drafts")
    async def draft_issue(request: NewIssue):
        repository = repo_name(request.repository)
        title = request.title.strip()
        if not title or any(ord(c) < 32 for c in title):
            raise Problem(422, "Use one line for the issue title.")
        enabled, account = await start()
        store = db()
        identifier = request.request_id.hex
        try:
            draft = owned(store, identifier, account)
        except Problem as exc:
            if exc.status != 404:
                raise
        else:
            if (draft["repository"], draft["title"], draft["body"]) != (repository, title, request.body):
                raise Problem(409, "This draft already contains a different issue. Start a new draft.")
            return draft
        repo = await asyncio.to_thread(read, "/repos/" + repository)
        if str(repo.get("full_name", "")).casefold() != repository or repo.get("has_issues") is False or repo.get("archived"):
            raise Problem(409, "This repository cannot receive new issues.")
        await recheck(enabled, account)
        # Another request can prepare the same draft while GitHub verifies the repository.
        if store.db.execute("SELECT 1 FROM objects WHERE kind=? AND id=?", (DRAFT, identifier)).fetchone():
            prior = owned(store, identifier, account)
            if (prior["repository"], prior["title"], prior["body"]) != (repository, title, request.body):
                raise Problem(409, "This request ID already belongs to a different draft.")
            return prior
        return store.add(DRAFT, identifier=identifier, **account, repository=repository, title=title, body=request.body, status="pending")

    @app.post(PREFIX + "/issues/drafts/{identifier}/discard")
    async def discard(identifier: str):
        _, account = await start()
        store = db()
        draft = owned(store, identifier, account)
        if draft["status"] == "pending":
            return store.update(DRAFT, identifier, status="discarded")
        return draft

    async def submit(store, draft, client, enabled, account):
        identifier = draft["id"]
        try:
            row = await asyncio.to_thread(post_issue, client, draft["repository"], draft["title"], draft["body"])
        except Problem as exc:
            store.update(DRAFT, identifier, status="pending", last_error=str(exc))
            raise
        except (OSError, ValueError, subprocess.SubprocessError):
            return store.update(DRAFT, identifier, status="unconfirmed",
                                last_error="Check GitHub for this issue. Chaathans did not receive confirmation.")
        try:
            number = row["number"]
            if type(number) != int or number < 1:
                raise ValueError
            item = item_context(row, draft["repository"], number, "issue")
        except (AttributeError, KeyError, TypeError, ValueError, Problem):
            return store.update(DRAFT, identifier, status="unconfirmed")
        result = store.update(DRAFT, identifier, status="created", number=number, url=item["url"])
        if host().stopping:
            return result
        try:
            verify(enabled)
            matches = await matcher.matches(store, item, account)
            if len(matches) == 1:
                await recheck(enabled, account)
                open_chat(store, matches[0], item, account)
                result = store.get(DRAFT, identifier)
        except Problem:
            pass  # The remote receipt is durable even when the local project or account changed.
        return result

    @app.post(PREFIX + "/issues/drafts/{identifier}/confirm")
    async def confirm(identifier: str):
        enabled, account = await start()
        store = db()
        draft = owned(store, identifier, account)
        if draft["status"] != "pending":
            return draft
        client = await asyncio.to_thread(account_client, account)
        verify(enabled)
        if host().draining or host().stopping:
            raise Problem(409, "Wait for the host to finish restarting, then review this draft again.")
        draft = owned(store, identifier, account)
        if draft["status"] != "pending":
            return draft
        store.update(DRAFT, identifier, status="submitting", last_error=None)
        task = asyncio.create_task(submit(store, draft, client, enabled, account))
        posting = host().github_issue_posts
        posting[identifier] = task
        def finished(done):
            posting.pop(identifier, None)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)
