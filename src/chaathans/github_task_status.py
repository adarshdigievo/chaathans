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
        SELECT s.id,s.data,w.data FROM github_task_sources s
        JOIN objects c ON c.kind='chat' AND c.id=json_extract(s.data,'$.chat_id')
        JOIN objects w ON w.kind='watch' AND w.id=json_extract(s.data,'$.watch_id')
        WHERE json_extract(s.data,'$.remote_kind') IN ('pr','issue')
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


def commit_sha(value):
    if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{40}", value):
        return value.lower()
    return None


def revision_writers(store, sensor, watch, runs, *, closed):
    """Closure covers all verified revisions of this PR. A new head supersedes only the observed revision."""
    revision = commit_sha(sensor.get("revision"))
    if not closed and revision is None:
        return set()
    sources = {
        s["id"] for s in store.items("github_feedback_source", chat_id=sensor["chat_id"])
        if s.get("watch_id") == watch["id"] and s.get("project_id") == sensor["project_id"]
        and s.get("remote_kind") == "pr" and s.get("subject_number") == sensor["subject_number"]
        and str(s.get("repository")).casefold() == sensor["repository"].casefold()
        and str(s.get("account")).casefold() == watch["account"].casefold()
        and (source_revision := commit_sha(s.get("revision"))) and (closed or source_revision == revision)
    }
    return {r["id"] for r in runs if r.get("github_feedback_approval_id") and r.get("source_run_id") in sources
            and r.get("project_id") == sensor["project_id"]}


def resolve(store, sensor, reason, stamp, *, closed_pr=False, replacement=None, cancelled=None):
    chat_id = sensor["chat_id"]
    chat = store.get("chat", chat_id)
    if chat.get("archived") or chat.get("project_id") != sensor["project_id"]:
        return
    watch = store.get("watch", sensor["watch_id"])
    runs = store.items("run", chat_id=chat_id)
    assessments = [r for r in runs if r.get("source_run_id") == sensor["id"]]
    writers = {sensor["id"], *(r["id"] for r in assessments)}
    if closed_pr or replacement:
        writers.update(revision_writers(store, sensor, watch, runs, closed=closed_pr))
    expired = set()
    for a in store.items("approval", chat_id=chat_id):
        # Held drafts must not return to the inbox when a delayed reviewer finishes.
        if (a.get("status") in {"pending", "preparing"} and a.get("run_id") in writers and not a.get("applying") and
                (a.get("tool") == "draft_github_reply" or a.get("feedback_target"))):
            store.update("approval", a["id"], status="stale", decided_at=stamp, description=reason)
            expired.add(a["id"])
    return_digest.retire_items(store, expired)
    store.update("run", sensor["id"], github_outdated_reason=reason,
                 github_replacement_revision=replacement, touch=False)
    for run in assessments:
        # A saved question otherwise blocks archival forever, even after the PR merged.
        if (run.get("status") == "waiting" and (run.get("question") or {}).get("kind") == "elicitation"
                and not run.get("stop_requested") and not run.get("proactive_outdated")
                and proactive_freshness.unattended(store, run, sensor, watch, chat)
                and proactive_freshness.pending_decisions(store, run) == []):
            store.update("run", run["id"], status="cancelled", summary=reason, question=None,
                         detached=False, steering=False, finished_at=stamp)
            store.event(run["id"], {"type": "status", "status": "cancelled", "text": reason})
            proactive_freshness.retire(store, run, reason, [], stamp)
            if cancelled is not None:
                cancelled.append(run["id"])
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
        SELECT 1 FROM github_task_sources WHERE json_extract(data,'$.chat_id')=?
        AND json_extract(data,'$.github_resolved') IS NULL LIMIT 1
    """, (chat_id,)).fetchone()
    if store.setting("preferences", {}).get("auto_archive", {}).get("merged") and any(
        r.get("provider") == "github-inbox" and r.get("remote_kind") != "issue" for r in runs
    ):
        # Resolution may mean closure without merge, a new head, or just a review.
        # Leave the whole history to the retention check, including legacy deliveries.
        return
    if not other_open and not chat_lifecycle.owner_engaged(store, chat):
        store.update("chat", chat_id, archived=True, archived_at=stamp, archive_reason=reason)


def waiting_questions(store, sensor):
    return {r["id"]: r["question"] for r in store.items("run", chat_id=sensor["chat_id"])
            if r.get("source_run_id") == sensor["id"] and r.get("status") == "waiting"
            and (r.get("question") or {}).get("kind") == "elicitation"}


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
                requests = (s["created_at"] for s in sensors
                            if s.get("github_work") == "pr_review" and not s.get("owner_authored"))
                target = (login, repo, kind, n, min(requests, default=None))
                data = await asyncio.to_thread(observe, *target)
            except github_inbox.AccountError:
                raise
            except (SourceError, OSError, ValueError, TypeError, KeyError):
                continue
            observed.append((sensors, data, target))
        if not observed:
            return
        verified, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        if str(verified["login"]).casefold() != login:
            return
        # An unanswered question cannot be recovered after disconnect. Confirm
        # any observation that could end one, after the rest of the batch.
        confirmed = []
        for sensors, data, target in observed:
            state, head, reviewed = data
            questions = {s["id"]: waiting_questions(store, s) for s in sensors}
            if any(questions.values()) and (state != "open" or reviewed or any(
                    commit_sha(head) != commit_sha(s.get("revision")) for s in sensors)):
                current = await asyncio.to_thread(observe, *target)
                user, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
                if str(user["login"]).casefold() != login:
                    return
                if current != data:
                    continue
            confirmed.append((sensors, data, questions))
    except github_inbox.AccountError as error:
        if error.status == "rate_limited":
            store.set_setting("github-role-retry-at", max(store.setting("github-role-retry-at", ""), next_time(error.retry_after)))
        return
    except (SourceError, OSError, ValueError, TypeError, KeyError):
        return
    cancelled = []
    with store.transaction():
        for sensors, (state, head, reviewed), questions in confirmed:
            for sensor in sensors:
                if waiting_questions(store, sensor) != questions[sensor["id"]]:
                    continue
                # Dispatch can refresh a feedback snapshot to a new head during the network read.
                row = store.db.execute("""
                    SELECT w.data FROM objects w JOIN objects s ON s.kind='run' AND s.id=?
                    WHERE w.kind='watch' AND w.id=? AND json_extract(s.data,'$.revision') IS ?
                """, (sensor["id"], sensor["watch_id"], sensor.get("revision"))).fetchone()
                watch = json.loads(row[0]) if row else {}
                if (not watch.get("enabled") or watch.get("workspace_removed_at") or
                        str(watch.get("account", "")).casefold() != login or watch.get("project_id") != sensor["project_id"]
                        or (watch.get("repository") and watch["repository"].casefold() != sensor["repository"].casefold())
                        or (watch.get("organization") and watch["organization"].casefold() != sensor["repository"].split("/")[0].casefold())):
                    continue
                label = "Pull request" if sensor["remote_kind"] == "pr" else "Issue"
                if state in {"merged", "closed"}:
                    resolve(store, sensor, f"{label} {state} on GitHub.", stamp, closed_pr=sensor["remote_kind"] == "pr",
                            cancelled=cancelled)
                elif sensor.get("github_work") in {"pr_review", "feedback_fix"} and (current := commit_sha(head)):
                    if (revision := commit_sha(sensor.get("revision"))) and revision != current:
                        resolve(store, sensor, "A newer commit replaced this pull request revision.", stamp,
                                replacement=current, cancelled=cancelled)
                    elif sensor["github_work"] == "pr_review" and reviewed and reviewed >= datetime.fromisoformat(sensor["created_at"]):
                        resolve(store, sensor, "You reviewed this revision on GitHub.", stamp, cancelled=cancelled)
    return cancelled
