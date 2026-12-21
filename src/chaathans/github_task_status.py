"""Reconcile local work with its exact GitHub issue or pull request, without posting."""

import asyncio
import json
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from . import chat_lifecycle, github_inbox, proactive_freshness, return_digest
from .github_source import REPOSITORY, SourceError
from .role_watches import active_github_retry
from .upstream import next_time


def candidates(store, stamp):
    """Oldest first so even a large backlog, or an inaccessible item, cannot starve another."""
    before = (datetime.fromisoformat(stamp) - timedelta(minutes=10)).isoformat(timespec="milliseconds")
    rows = store.db.execute("""
        SELECT s.id,s.data,w.data FROM objects s
        JOIN objects c ON c.kind='chat' AND c.id=json_extract(s.data,'$.chat_id')
        JOIN objects w ON w.kind='watch' AND w.id=json_extract(s.data,'$.watch_id')
        WHERE s.kind='run' AND json_extract(s.data,'$.provider')='github-inbox'
          AND json_extract(s.data,'$.remote_kind') IN ('pr','issue')
          AND json_extract(s.data,'$.github_resolved') IS NULL
          AND coalesce(json_extract(s.data,'$.github_checked_at'),'') <= ?
          AND NOT coalesce(json_extract(c.data,'$.archived'),0)
          AND json_extract(c.data,'$.origin')='watch'
          AND json_extract(c.data,'$.project_id')=json_extract(w.data,'$.project_id')
          AND json_extract(s.data,'$.project_id')=json_extract(c.data,'$.project_id')
          AND json_extract(w.data,'$.workspace_removed_at') IS NULL
          AND json_extract(w.data,'$.enabled') AND json_extract(w.data,'$.account') IS NOT NULL
        ORDER BY coalesce(json_extract(s.data,'$.github_checked_at'),''),s.seq LIMIT 8
    """, (before,))
    groups = {}
    for _, data, watch in rows:
        sensor, watch = json.loads(data), json.loads(watch)
        repo, n = sensor.get("repository", ""), sensor.get("subject_number")
        if (not REPOSITORY.fullmatch(repo) or ".." in repo.split("/") or type(n) is not int or n < 1
                or (watch.get("repository") and repo.casefold() != watch["repository"].casefold())
                or (watch.get("organization") and repo.split("/")[0].casefold() != watch["organization"].casefold())):
            store.update("run", sensor["id"], github_checked_at=stamp, touch=False)
            continue
        groups.setdefault((watch["account"].casefold(), repo.casefold(), sensor["remote_kind"], n), []).append(sensor)
    return groups


def observe(login, repo, kind, number, review_since):
    segment = "pulls" if kind == "pr" else "issues"
    endpoint = f"/repos/{repo}/{segment}/{number}"
    row, _ = github_inbox.gh_json(endpoint)
    url = f"https://github.com/{repo}/{'pull' if kind == 'pr' else 'issues'}/{number}"
    if (not isinstance(row, dict) or row.get("number") != number or str(row.get("html_url")).casefold() != url
            or row.get("state") not in {"open", "closed"}):
        raise SourceError("GitHub did not confirm the task's current status.")
    state = "merged" if kind == "pr" and row.get("merged_at") else row["state"]
    head = (row.get("head") or {}).get("sha")
    reviewed = None
    requested_again = any(str(user.get("login", "")).casefold() == login
                          for user in row.get("requested_reviewers") or [] if isinstance(user, dict))
    if state == "open" and review_since and head and not requested_again:
        reviewed = last_owner_review(endpoint, login, head, datetime.fromisoformat(review_since))
    return state, head, reviewed


def last_owner_review(endpoint, login, head, since):
    endpoint += "/reviews?per_page=100"
    first, headers = github_inbox.gh_json(endpoint)
    page = 1
    if 'rel="next"' in headers.get("link", ""):
        last = re.search(r'<([^>]+)>; rel="last"', headers["link"])
        number = parse_qs(urlsplit(last[1]).query).get("page", [""])[0] if last else ""
        if not re.fullmatch(r"[1-9][0-9]{0,6}", number):
            raise SourceError("GitHub did not confirm the latest review page.")
        page = int(number)
    # GitHub returns reviews in chronological order. Stop at the first matching
    # decision or once this task's entire lifetime has been checked.
    while page >= 1:
        reviews = first if page == 1 else github_inbox.gh_json(f"{endpoint}&page={page}")[0]
        if not isinstance(reviews, list):
            raise SourceError("GitHub did not confirm the review history.")
        for review in reversed(reviews):
            if not isinstance(review, dict):
                continue
            try:
                submitted = datetime.fromisoformat(review["submitted_at"])
            except (KeyError, TypeError, ValueError):
                continue
            if not submitted.tzinfo:
                continue
            if submitted < since:
                return None
            if (str((review.get("user") or {}).get("login", "")).casefold() == login
                    and review.get("state") in {"APPROVED", "CHANGES_REQUESTED"} and review.get("commit_id") == head):
                return submitted
        page -= 1
    return None


def resolve(store, sensor, reason, stamp, *, merged=False):
    chat_id = sensor["chat_id"]
    chat = store.get("chat", chat_id)
    if chat.get("archived") or chat.get("project_id") != sensor["project_id"]:
        return
    source_ids = {sensor["id"]}
    source_ids.update(r["id"] for r in store.items("run", chat_id=chat_id)
                      if r.get("source_run_id") == sensor["id"])
    expired = set()
    for a in store.items("approval", chat_id=chat_id, status="pending"):
        if (a.get("run_id") in source_ids and not a.get("applying") and
                (a.get("tool") == "draft_github_reply" or a.get("feedback_target"))):
            store.update("approval", a["id"], status="stale", decided_at=stamp, description=reason)
            expired.add(a["id"])
    return_digest.retire_items(store, expired)
    store.update("run", sensor["id"], github_outdated_reason=reason, touch=False)
    watch = store.get("watch", sensor["watch_id"])
    for rid in source_ids - {sensor["id"]}:
        run = store.get("run", rid)
        if (run.get("status") in {"completed", "failed", "blocked", "interrupted"} and not run.get("proactive_outdated")
                and proactive_freshness.unattended(store, run, sensor, watch, chat)):
            rows = proactive_freshness.pending_decisions(store, run)
            if rows is not None:
                proactive_freshness.retire(store, run, reason, rows, stamp)
    if chat_lifecycle.archive_block(store, chat_id):
        return  # Revisit once in-flight work and unrelated decisions have settled.
    store.update("run", sensor["id"], github_resolved=reason, touch=False)
    # A chat can contain multiple deliveries. Retire only a wholly resolved automated chat.
    other_open = store.db.execute("""
        SELECT 1 FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?
        AND json_extract(data,'$.provider')='github-inbox' AND json_extract(data,'$.github_resolved') IS NULL LIMIT 1
    """, (chat_id,)).fetchone()
    if merged and store.setting("preferences", {}).get("auto_archive", {}).get("merged"):
        return  # The owner chose to retain PR chats until the post-merge interval has passed.
    if not other_open and not chat_lifecycle.owner_engaged(store, chat):
        store.update("chat", chat_id, archived=True, archived_at=stamp, archive_reason=reason)


async def refresh(store, stamp):
    groups = candidates(store, stamp)
    if not groups or active_github_retry(store, stamp):
        return
    # Reserve this poll before I/O; a transient failure leaves every decision available for retry.
    for sensors in groups.values():
        for sensor in sensors:
            store.update("run", sensor["id"], github_checked_at=stamp, touch=False)
    try:
        user, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        login = str(user["login"]).casefold()
        observed = []
        for (account, repo, kind, n), sensors in groups.items():
            if account != login:
                continue
            try:
                data = await asyncio.to_thread(observe, login, repo, kind, n,
                                               min((s["created_at"] for s in sensors if s.get("github_work") == "pr_review"), default=None))
            except github_inbox.AccountError:
                raise
            except (SourceError, OSError, ValueError, TypeError, KeyError):
                continue
            observed.append((sensors, data))
        if not observed:
            return
        verified, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        if str(verified["login"]).casefold() != login:
            return
    except github_inbox.AccountError as error:
        if error.status == "rate_limited":
            store.set_setting("github-role-retry-at", max(store.setting("github-role-retry-at", ""), next_time(error.retry_after)))
        return
    except (SourceError, OSError, ValueError, TypeError, KeyError):
        return
    with store.transaction():
        for sensors, (state, head, reviewed) in observed:
            for sensor in sensors:
                row = store.db.execute("SELECT data FROM objects WHERE kind='watch' AND id=?", (sensor["watch_id"],)).fetchone()
                watch = json.loads(row[0]) if row else {}
                if (not watch.get("enabled") or watch.get("workspace_removed_at") or
                        str(watch.get("account", "")).casefold() != login or watch.get("project_id") != sensor["project_id"]
                        or (watch.get("repository") and watch["repository"].casefold() != sensor["repository"].casefold())
                        or (watch.get("organization") and watch["organization"].casefold() != sensor["repository"].split("/")[0].casefold())):
                    continue
                label = "Pull request" if sensor["remote_kind"] == "pr" else "Issue"
                if state in {"merged", "closed"}:
                    resolve(store, sensor, f"{label} {state} on GitHub.", stamp, merged=state == "merged")
                elif sensor.get("github_work") in {"pr_review", "feedback_fix"} and isinstance(head, str) and re.fullmatch("[0-9a-f]{40}", head):
                    if re.fullmatch("[0-9a-f]{40}", sensor.get("revision") or "") and sensor["revision"] != head:
                        resolve(store, sensor, "A newer commit replaced this pull request revision.", stamp)
                    elif sensor["github_work"] == "pr_review" and reviewed and reviewed >= datetime.fromisoformat(sensor["created_at"]):
                        resolve(store, sensor, "You reviewed this revision on GitHub.", stamp)
