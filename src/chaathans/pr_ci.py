"""Read GitHub check runs and legacy commit statuses for the exact reviewed commit."""

import asyncio
import json
import re
from datetime import datetime, timedelta

from . import github_inbox
from .acp_workspace import SECRET
from .github_source import LOGIN, REPOSITORY, SourceError
from .store import Problem, now


PENDING = {"queued", "requested", "waiting", "pending", "in_progress"}
CONCLUSIONS = {"success", "failure", "timed_out", "cancelled", "action_required", "skipped", "neutral", "stale", "startup_failure"}


def _label(value):
    if not isinstance(value, str):
        return "Unnamed"
    value = re.sub(r"(?i)\b[a-z][a-z0-9+.-]*://\S+", "[link omitted]", value)
    value = "".join(c if c.isprintable() else " " for c in SECRET.sub("[redacted]", value))
    return " ".join(value.split())[:120] or "Unnamed"


def _read(repository, revision, which):
    commit = f"/repos/{repository}/commits/{revision}"
    endpoint = "/check-runs?filter=latest&per_page=100" if which == "Checks" else "/status?per_page=100"
    try:
        body, headers = github_inbox.gh_json(commit + endpoint)
        key = "check_runs" if which == "Checks" else "statuses"
        rows, count = body[key], body["total_count"]
        if not isinstance(rows, list) or type(count) is not int or count < len(rows):
            raise ValueError
        complete = count == len(rows) and 'rel="next"' not in headers.get("link", "")
        if which == "Commit status" and body["sha"] != revision:
            raise ValueError
        states = []
        for row in rows:
            if which == "Checks":
                if row["head_sha"] != revision:
                    raise ValueError
                state = row["status"]
                if state == "completed":
                    state = row["conclusion"] if row.get("conclusion") in CONCLUSIONS else "unknown"
                elif state not in PENDING:
                    state = "unknown"
                label = _label(row.get("name"))
            else:
                state = row["state"] if row.get("state") in {"success", "error", "failure", "pending"} else "unknown"
                label = _label(row.get("context"))
            states.append((state, which, label))
        return states, complete
    except (SourceError, OSError, KeyError, TypeError, ValueError):
        return [], False


def _outcome(states, complete):
    if states & {"failure", "error", "timed_out", "startup_failure"}:
        return "failed"
    if not complete:
        return "incomplete"
    if not states:
        return "missing"
    if states & PENDING:
        return "pending"
    if not states <= {"success", "skipped", "neutral"}:
        return "incomplete"
    return "passed" if "success" in states else "not_run"


async def collect(repository, revision, login, *, number=None):
    """Identity is checked around the two read-only calls; never accept job output or external URLs."""
    receipt = {"kind": "check", "source": "github_ci", "title": "GitHub CI", "outcome": "unavailable",
               "content": "GitHub CI could not be verified for this review."}
    if (not isinstance(repository, str) or not REPOSITORY.fullmatch(repository)
            or repository.partition("/")[2] in {".", ".."}
            or not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision)
            or not isinstance(login, str) or not LOGIN.fullmatch(login)
            or number is not None and (type(number) is not int or number < 1)):
        return receipt
    repository = repository.lower()
    receipt["revision"] = revision
    try:
        before, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        if str(before["login"]).casefold() != login.casefold():
            return receipt
        checks, statuses = await asyncio.gather(
            asyncio.to_thread(_read, repository, revision, "Checks"),
            asyncio.to_thread(_read, repository, revision, "Commit status"),
        )
        current = True
        if number is not None:
            pull, _ = await asyncio.to_thread(github_inbox.gh_json, f"/repos/{repository}/pulls/{number}")
            if (pull["number"] != number or pull["html_url"].casefold() != f"https://github.com/{repository}/pull/{number}"
                    or pull["state"] not in {"open", "closed"} or not re.fullmatch("[0-9a-f]{40}", pull["head"]["sha"])):
                return receipt
            current = pull["state"] == "open" and pull["head"]["sha"] == revision
        after, _ = await asyncio.to_thread(github_inbox.gh_json, "/user")
        if str(after["login"]).casefold() != login.casefold():
            return receipt
        if not current:
            return {**receipt, "outcome": "obsolete"}
    except (SourceError, OSError, TypeError, KeyError, AttributeError):
        return receipt

    rows = checks[0] + statuses[0]
    complete = checks[1] and statuses[1]
    states = {state for state, _, _ in rows}
    outcome = _outcome(states, complete)
    if not rows and not complete:
        return receipt
    url = f"https://github.com/{repository}/commit/{revision}/checks"
    content = [f"GitHub CI at {revision}: {outcome}. {url}"]
    if not complete:
        content.append("Only part of the checks or commit statuses could be verified.")
    if not rows:
        content.append("GitHub reported no checks or commit statuses for this exact commit.")
    # Keep failed and in-progress jobs visible when a repository has a large test matrix.
    rows.sort(key=lambda row: (row[0] in {"success", "skipped", "neutral"}, row[0] in PENDING, row[2]))
    content.extend(f"{kind} · {label} · {state}" for state, kind, label in rows[:16])
    if len(rows) > 16:
        content.append(f"{len(rows) - 16} additional entries in the commit checks link.")
    return {**receipt, "url": url, "outcome": outcome, "has_pending": bool(states & PENDING),
            "complete": complete, "content": "\n".join(content)}


def _after(stamp, seconds):
    return (datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _evidence(store, row, receipt, **changes):
    current = store.get("run", row["id"])
    entries = [item for item in current.get("evidence", []) if item.get("source") != "github_ci"]
    entries.append(receipt)
    if entries != current.get("evidence", []) or any(current.get(k) != v for k, v in changes.items()):
        store.update("run", row["id"], evidence=entries, touch=False, **changes)


def record(store, writer, sensor, receipt, login):
    """Called in the preparation transaction, after verifying the PR and watch account."""
    pending = bool(receipt.get("has_pending"))
    _evidence(store, sensor, receipt)
    _evidence(store, writer, receipt, github_ci_pending=pending)
    key = writer["id"]
    prior = store.db.execute("SELECT 1 FROM objects WHERE kind='github_ci_poll' AND id=?", (key,)).fetchone()
    if not pending:
        if prior:
            store.remove("github_ci_poll", key)
        return
    fields = dict(chat_id=writer["chat_id"], project_id=writer["project_id"], sensor_id=sensor["id"],
                  watch_id=writer["watch_id"], repository=sensor["repository"], revision=sensor["revision"],
                  number=sensor["subject_number"], account=login)
    if prior:
        old = store.get("github_ci_poll", key)
        if all(old.get(k) == v for k, v in fields.items()):
            return
        store.remove("github_ci_poll", key)
    store.add("github_ci_poll", identifier=key, **fields, next_at=_after(now(), 60), attempts=0)


def _scope(store, job):
    from .pr_review import active_maintainer_watch

    try:
        writer = store.get("run", job["id"])
        chat = store.get("chat", job["chat_id"])
        sensor = store.get("run", job["sensor_id"])
        watch = active_maintainer_watch(store, writer)
    except Problem:
        return None
    if (not watch or writer.get("watch_id") != job["watch_id"] or sensor.get("watch_id") != watch["id"]
            or writer.get("origin") != "watch" or writer.get("github_work") != "pr_review"
            or writer.get("source_run_id") != sensor["id"] or sensor.get("remote_kind") != "pr"
            or writer.get("stop_requested") or writer.get("status") in {"failed", "cancelled", "interrupted"}
            or chat.get("archived") or sensor.get("github_resolved") or sensor.get("revision") != job["revision"]
            or sensor.get("repository") != job["repository"] or sensor.get("subject_number") != job["number"]
            or str(watch.get("account")).casefold() != job["account"].casefold()
            or not (watch.get("repository") == job["repository"] or watch.get("organization") == job["repository"].partition("/")[0])
            or any(r.get("project_id") != job["project_id"] for r in (chat, writer, sensor, watch))
            or any(r.get("chat_id") != chat["id"] for r in (writer, sensor))):
        return None
    return writer, sensor


def _clear(store, job):
    store.remove("github_ci_poll", job["id"])
    try:
        store.update("run", job["id"], github_ci_pending=False, touch=False)
    except Problem:
        pass


async def refresh_pending(store, stamp):
    """Poll only due PRs, and append a single terminal notice in the original chat."""
    rows = store.db.execute("""SELECT data FROM objects WHERE kind='github_ci_poll' AND json_extract(data,'$.next_at')<=?
        ORDER BY json_extract(data,'$.next_at'), seq LIMIT 2""", (stamp,)).fetchall()
    for row in rows:
        job = json.loads(row[0])
        # Claim before network I/O so a host restart or an overlapping tick cannot repeat a notice.
        with store.transaction():
            if not _due_version(store, job):
                continue
            if not _scope(store, job):
                _clear(store, job)
                continue
            attempts = job["attempts"] + 1
            job = store.update("github_ci_poll", job["id"], attempts=attempts, touch=False,
                               next_at=_after(stamp, min(1800, 60 * 2 ** min(attempts, 5))))
        result = await collect(job["repository"], job["revision"], job["account"], number=job["number"])
        with store.transaction():
            if not _due_version(store, job):
                continue
            scope = _scope(store, job)
            if not scope or result["outcome"] == "obsolete":
                _clear(store, job)
                continue
            if result["outcome"] == "unavailable":
                continue
            writer, sensor = scope
            pending = result["has_pending"] or not result["complete"]
            _evidence(store, sensor, result)
            _evidence(store, writer, result, github_ci_pending=pending)
            if pending:
                continue
            _clear(store, job)
            label = {"passed": "passed", "failed": "failed", "missing": "has no reported checks",
                     "not_run": "finished with only skipped or neutral checks"}.get(result["outcome"], "finished without a conclusive result")
            text = f"GitHub CI {label} for {job['repository']}#{job['number']} at `{job['revision'][:12]}`. [View checks]({result['url']})"
            store.add("message", chat_id=job["chat_id"], role="system", content=text)
            store.update("chat", job["chat_id"])
            store.event(writer["id"], {"type": "notice", "text": text})


def _due_version(store, job):
    try:
        return store.get("github_ci_poll", job["id"]) == job
    except Problem:
        return False
