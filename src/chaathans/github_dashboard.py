"""Read personal GitHub queues through the active github.com CLI login."""

import asyncio
import math
import re
import time
from collections import OrderedDict, deque
from urllib.parse import urlencode

from . import github_inbox
from .github_source import LOGIN, REPOSITORY, SourceError
from .store import Problem, now

PAGE_SIZE = 25
SEARCH_LIMIT = 1000
CACHE_SECONDS = 60
REFRESH_SECONDS = 8
VIEWS = {
    "mentions": "mentions",
    "assigned": "assignee",
    "reviews": "review-requested",
    "authored": "author",
}
KINDS = {"assigned": "issue", "reviews": "pr", "authored": "pr"}
REPO_URL = re.compile(r"https://api\.github\.com/repos/([^/?#]+/[^/?#]+)", re.IGNORECASE)


def endpoint(view, kind, state, search, repository, sort, order, page, account, owner=""):
    if view not in VIEWS or kind not in ("all", "issue", "pr") or state not in ("all", "open", "closed"):
        raise Problem(422, "Choose a GitHub queue, item type and state.")
    if kind != "all" and view in KINDS and kind != KINDS[view]:
        raise Problem(422, "This item type does not belong to the selected GitHub queue.")
    if sort not in ("updated", "created", "comments") or order not in ("asc", "desc"):
        raise Problem(422, "Choose a supported sort and direction.")
    if type(page) is not int or not 1 <= page <= SEARCH_LIMIT // PAGE_SIZE:
        raise Problem(422, "This page is outside GitHub's search limit. Narrow your filters.")
    if repository and (not REPOSITORY.fullmatch(repository) or repository.split("/")[1] in (".", "..")):
        raise Problem(422, "Enter a repository as owner/name.")
    if owner and not LOGIN.fullmatch(owner):
        raise Problem(422, "Enter a GitHub organization or username.")
    if owner and repository and repository.partition("/")[0] != owner:
        raise Problem(422, "Choose a repository that belongs to the selected owner.")
    if len(search) > 120:
        raise Problem(422, "Use up to 120 characters for your search.")
    parts = [f"{VIEWS[view]}:{account}"]
    kind = KINDS.get(view, kind)
    if kind != "all":
        parts.append("is:" + kind)
    if state != "all":
        parts.append("is:" + state)
    if repository:
        parts.append("repo:" + repository)
    elif owner:
        # GitHub CLI uses user: for --owner on both organization and personal repositories.
        parts.append("user:" + owner)
    if search:
        # Literal words keep operators, quotes and user-supplied qualifiers from
        # changing the account scope of the host's search.
        words = re.findall(r"[\w./-]+", search)
        if not words:
            raise Problem(422, "Enter a word to search for.")
        parts.extend(["in:title", *(f'"{word}"' for word in words)])
    return "/search/issues?" + urlencode(
        dict(q=" ".join(parts), sort=sort, order=order, per_page=PAGE_SIZE, page=page)
    )


def normalize(row, view, kind, state, repository, account, owner=""):
    if not isinstance(row, dict):
        return None
    match = REPO_URL.fullmatch(str(row.get("repository_url") or ""))
    if not match or not REPOSITORY.fullmatch(repo := match[1]) or repo.split("/")[1] in (".", ".."):
        return None
    number = row.get("number")
    if type(number) is not int or number < 1:
        return None
    pr = row.get("pull_request")
    item_kind = "pr" if isinstance(pr, dict) else "issue"
    wanted_kind = KINDS.get(view, kind)
    actual_state = row.get("state")
    if (
        (wanted_kind != "all" and wanted_kind != item_kind)
        or (repository and repository.casefold() != repo.casefold())
        or (owner and owner != repo.partition("/")[0].casefold())
        or actual_state not in ("open", "closed")
        or (state != "all" and actual_state != state)
    ):
        return None
    url = f"https://github.com/{repo}/{'pull' if item_kind == 'pr' else 'issues'}/{number}"
    if str(row.get("html_url") or "").casefold() != url.casefold():
        return None
    author = row["user"].get("login") if isinstance(row.get("user"), dict) else None
    if view == "authored" and str(author).casefold() != account.casefold():
        return None
    if view == "assigned" and not any(
        str(u.get("login")).casefold() == account.casefold()
        for u in row.get("assignees") or []
        if isinstance(u, dict)
    ):
        return None
    labels = [
        label if isinstance(label, str) else label.get("name")
        for label in (row.get("labels") or [])
        if isinstance(label, (str, dict))
    ]
    return dict(
        repository=repo,
        number=number,
        kind=item_kind,
        title=str(row.get("title") or "")[:512],
        url=url,
        author=author,
        state="merged" if pr and pr.get("merged_at") else actual_state,
        draft=row.get("draft") is True,
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
        comments=row["comments"] if type(row.get("comments")) is int else 0,
        labels=[label[:100] for label in labels if isinstance(label, str)][:20],
    )


def response(status="ready", *, account=None, message=None, retry_after=None):
    return dict(status=status, account=account, message=message, retry_after=retry_after)


class Dashboard:
    """Memory-only search cache. Authenticate again before showing any private rows."""

    def __init__(self):
        self._generation = 0
        self._cache = OrderedDict()
        self._inflight = {}
        self._limits = deque()
        self._pool = asyncio.Semaphore(3)
        self._user_request = None
        self._account = None
        self._retry_at = 0

    def clear(self):
        self._generation += 1
        self._cache.clear()
        self._inflight.clear()
        self._limits.clear()
        self._user_request = None
        self._account = None
        self._retry_at = 0

    def _current(self, generation):
        if generation != self._generation:
            raise Problem(409, "GitHub Watcher changed. Reopen the dashboard.")

    def _error(self, error):
        if isinstance(error, github_inbox.MissingCLI):
            return response("missing_cli", message="Install GitHub CLI on this computer.")
        if isinstance(error, github_inbox.AccountError):
            if error.status == "rate_limited":
                self._retry_at = time.monotonic() + error.retry_after
                return response("rate_limited", message=str(error), retry_after=error.retry_after)
            return response(error.status, message=str(error))
        return response("unavailable", message=str(error))

    async def setup(self):
        generation = self._generation
        if wait := self._retry():
            return wait
        if self._user_request is None:
            self._user_request = asyncio.create_task(asyncio.to_thread(github_inbox.gh_json, "/user"))
        task = self._user_request
        try:
            row, _ = await asyncio.shield(task)
            self._current(generation)
            login = row.get("login") if isinstance(row, dict) else None
            if not isinstance(login, str) or not LOGIN.fullmatch(login):
                raise SourceError("GitHub returned an unreadable account.")
            # The immutable user ID also protects cached rows if a login is renamed/reused.
            account = (row.get("id"), login.casefold())
            if account != self._account:
                self._cache.clear()
                self._account = account
            return response(account=login)
        except SourceError as exc:
            self._current(generation)
            self._cache.clear()
            self._account = None
            return self._error(exc)
        finally:
            if self._user_request is task and task.done():
                self._user_request = None

    def _retry(self):
        remaining = self._retry_at - time.monotonic()
        if remaining > 0:
            return response(
                "rate_limited", message="GitHub is limiting requests.", retry_after=math.ceil(remaining)
            )
        return None

    @staticmethod
    def _empty(status, page):
        return {
            **status,
            "items": [],
            "page": page,
            "next_page": None,
            "total": None,
            "checked_at": None,
            "incomplete": False,
            "limited": False,
        }

    async def page(
        self,
        view="mentions",
        *,
        kind="all",
        state="open",
        search="",
        repository="",
        owner="",
        sort="updated",
        order="desc",
        page=1,
        refresh=False,
    ):
        repository = repository.strip().lower()
        owner = owner.strip().lower()
        if owner.endswith("/") and owner != "/":
            owner = owner[:-1]
        search = search.strip()
        # Reject invalid arguments before accessing authentication or the network.
        endpoint(view, kind, state, search, repository, sort, order, page, "me", owner)
        generation = self._generation
        status = await self.setup()
        self._current(generation)
        if status["status"] != "ready":
            return self._empty(status, page)
        login = status["account"]
        target = endpoint(view, kind, state, search, repository, sort, order, page, login, owner)
        key = self._account, target
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < (REFRESH_SECONDS if refresh else CACHE_SECONDS):
            self._cache.move_to_end(key)
            return cached[1]
        task = self._inflight.get(key)
        if task is None:
            if len(self._inflight) >= 12:
                return self._empty(
                    response(
                        "unavailable", message="Other GitHub searches are in progress. Try again shortly."
                    ),
                    page,
                )
            task = asyncio.create_task(
                self._read(generation, key, login, target, view, kind, state, repository, page, owner)
            )
            self._inflight[key] = task
            task.add_done_callback(
                lambda done: self._inflight.pop(key, None) if self._inflight.get(key) is done else None
            )
        result = await asyncio.shield(task)
        self._current(generation)
        if result["status"] == "ready" and self._account != key[0]:
            return self._empty(
                response("unavailable", message="The active GitHub account changed. Refresh this view."),
                page,
            )
        return result

    async def _read(self, generation, key, login, target, view, kind, state, repository, page, owner):
        async with self._pool:
            self._current(generation)
            if wait := self._retry():
                return self._empty(wait, page)
            observed = time.monotonic()
            while self._limits and self._limits[0] <= observed - 60:
                self._limits.popleft()
            if len(self._limits) >= 24:
                wait = math.ceil(60 - (observed - self._limits[0]))
                return self._empty(
                    response(
                        "rate_limited",
                        message="The search limit for this minute is reached.",
                        retry_after=wait,
                    ),
                    page,
                )
            self._limits.append(observed)
            try:
                body, headers = await asyncio.to_thread(github_inbox.gh_json, target)
                self._current(generation)
                if (
                    not isinstance(body, dict)
                    or not isinstance(body.get("items"), list)
                    or type(body.get("total_count")) is not int
                ):
                    raise SourceError("GitHub returned an unreadable search result.")
            except SourceError as exc:
                self._current(generation)
                if isinstance(exc, github_inbox.AccountError):
                    self._cache.clear()
                return self._empty(self._error(exc), page)
            verified = await self.setup()
            self._current(generation)
            if verified["status"] != "ready":
                return self._empty(verified, page)
            if self._account != key[0]:
                return self._empty(
                    response(
                        "unavailable", message="The active GitHub account changed. Refresh this view."
                    ),
                    page,
                )
            items = [
                item
                for row in body["items"][:PAGE_SIZE]
                if (item := normalize(row, view, kind, state, repository, login, owner))
            ]
            total = max(0, body["total_count"])
            more = page * PAGE_SIZE < min(total, SEARCH_LIMIT) and (
                'rel="next"' in headers.get("link", "") or len(body["items"]) == PAGE_SIZE
            )
            partial_sso = headers.get("x-github-sso", "").startswith("partial-results")
            result = {
                **verified,
                "message": "Some organizations require SSO authorization for this GitHub login."
                if partial_sso
                else None,
                "items": items,
                "total": total,
                "page": page,
                "next_page": page + 1 if more else None,
                "incomplete": partial_sso or bool(body.get("incomplete_results")),
                "limited": total > SEARCH_LIMIT,
                "checked_at": now(),
            }
            self._cache[key] = time.monotonic(), result
            self._cache.move_to_end(key)
            while len(self._cache) > 48:
                self._cache.popitem(last=False)
            return result
