"""Verify the evidence used by a suggestion before offering it as new work."""

import asyncio
import hashlib
import re
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from os import lstat
from pathlib import Path

from . import git_actions, suggestion_evidence
from .acp_workspace import SECRET
from .store import Problem, now
from .github_source import REPOSITORY, SourceError


def github_target(url):
    if not isinstance(url, str):
        return None
    match = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/(pull|issues)/([1-9][0-9]{0,12})", url, re.I)
    if match and REPOSITORY.fullmatch(match[1]) and not set(match[1].split("/")) & {".", ".."}:
        return match[1].casefold(), "pr" if match[2].lower() == "pull" else "issue", int(match[3])


async def github_observation(url):
    from .github_task_status import observe
    target = github_target(url)
    if not target:
        return "unknown", None
    try:
        state, head, _ = await asyncio.to_thread(observe, "", *target, False)
        return state, head
    except (SourceError, OSError, TypeError, KeyError, ValueError):
        return "unknown", None


async def github_status(url):
    state, _ = await github_observation(url)
    return state


def needs_remote_check(item, cutoff):
    return bool(item.get("requires_open_url") and (item.get("github_checked_at") or "") <= cutoff)


def remote_cutoff():
    return (datetime.now(UTC) - timedelta(minutes=10)).isoformat(timespec="milliseconds")


def still_pending(store, item):
    try:
        current = store.get("suggestion", item["id"])
    except Problem:
        return False
    return (current["status"] == "pending" and current["updated_at"] == item["updated_at"]
            and current.get("verified_through") == item.get("verified_through"))


def checked_remote(store, item, state, head=None):
    if not still_pending(store, item):
        return
    expected = item.get("checked_head") or (item.get("source_review") or {}).get("revision")
    if state in {"merged", "closed"}:
        retire(store, item, f"GitHub reports this item is {state}.")
    elif state == "open" and expected and re.fullmatch(r"[a-f0-9]{40}", head or "") and head != expected:
        mark_for_review(store, item, f"PR head changed from {expected} to {head}.", checked_head=head)
        store.update("suggestion", item["id"], github_state=state, github_checked_at=now(), touch=False)
    else:
        if expected and not re.fullmatch(r"[a-f0-9]{40}", head or ""):
            state = "unknown"
        store.update("suggestion", item["id"], github_state=state, github_checked_at=now(), touch=False)


async def refresh_remote(store, items):
    url = items[0]["requires_open_url"]
    if any((item.get("source_review") or {}).get("revision") for item in items):
        state, head = await github_observation(url)
    else:
        state, head = await github_status(url), None
    for item in items:
        checked_remote(store, item, state, head)


def checkout(path):
    """Only inspect the selected checkout. Bind local edits as well as the committed revision."""
    root = Path(path)
    if not (root / ".git").exists():
        return None
    history = git_actions.text(root, "log", "-5", "--format=%H%x09%s", "HEAD", optional=True, timeout=5)
    status = git_actions.git(root, "status", "--porcelain=v1", "-z", "--no-renames",
                             "--untracked-files=normal", timeout=8)
    digest = hashlib.sha256(history.encode() + b"\0" + status)
    changed = []
    for entry in status.split(b"\0"):
        if not entry:
            continue
        path = entry[3:].decode("utf-8", "replace")
        try:
            info = lstat(root / path)
            digest.update(f"{info.st_size}/{info.st_mtime_ns}\n".encode())
        except FileNotFoundError:
            pass
        if len(changed) < 24 and not SECRET.search(path):
            changed.append(path[:220])
    return {"fingerprint": digest.hexdigest(), "recent_commits": [
        line[:270] for line in history.splitlines() if not SECRET.search(line)], "changed_paths": changed}


def conversation_changed(store, item):
    """Insertion order also works for imported messages and old suggestions without a fingerprint."""
    marker = item.get("verified_through")
    if marker is None:
        marker = store.db.execute("SELECT seq FROM objects WHERE kind='suggestion' AND id=?", (item["id"],)).fetchone()[0]
    chats = set(item.get("planning_peers", []))
    for source in item.get("sources", []):
        if source["kind"] == "chat":
            chats.add(source["id"])
        elif source["kind"] == "run":
            run = store.get("run", source["id"])
            if run.get("github_resolved") or run.get("github_outdated_reason") or run.get("proactive_outdated"):
                return True
            if run.get("chat_id"):
                chats.add(run["chat_id"])
        elif source["kind"] == "watch":
            watch = store.get("watch", source["id"])
            if not watch.get("enabled", True):
                return True
            if watch.get("last_run_id") != item.get("watch_results", {}).get(source["id"]) and "watch_results" in item:
                return True
    return any(store.db.execute("""
        SELECT 1 FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=? AND seq>?
        AND json_extract(data,'$.role') IN ('user','assistant') LIMIT 1
    """, (cid, marker)).fetchone() for cid in chats)


def mark_for_review(store, item, reason, **observations):
    """Changed evidence needs a fresh judgment. Keep the suggestion actionable."""
    if (item.get("recheck_reason") == reason and all(item.get(k) == v for k,v in observations.items())) or not still_pending(store, item):
        return
    from .suggestion_planner import key
    with nullcontext() if store.db.in_transaction else store.transaction():
        marker = store.db.execute("SELECT max(seq) FROM objects").fetchone()[0]
        store.update("suggestion", item["id"], recheck_reason=reason, verified_through=marker, touch=False, **observations)
        planner = key(item.get("project_id"))
        state = store.setting(planner, {})
        store.set_setting(planner, {**state, "next_at": "", "seen": [], "status": "evidence_changed"})


def retire(store, item, reason="The activity cited by this suggestion changed."):
    from .suggestion_planner import key
    with nullcontext() if store.db.in_transaction else store.transaction():
        if not still_pending(store, item):
            return
        store.update("suggestion", item["id"], status="outdated", outdated_reason=reason)
        planner = key(item.get("project_id"))
        old = store.setting(planner, {})
        if old:
            store.set_setting(planner, {**old, "next_at": "", "seen": [], "status": "evidence_changed"})


async def refresh_checkout(store, project_id, items):
    project = store.get("project", project_id)
    observed = await asyncio.to_thread(checkout, project["path"])
    if observed is None:
        raise FileNotFoundError("The Git checkout is unavailable.")
    stamp = observed["fingerprint"]
    for item in items:
        if item.get("checkout_fingerprint") and item["checkout_fingerprint"] != stamp:
            mark_for_review(store, item, "The project checkout changed.", checkout_fingerprint=stamp)
    return observed


def bind_sources(store, item):
    previous = item.get("source_review") or {}
    if previous.get("version") == suggestion_evidence.BINDING_VERSION:
        return item
    # Re-evaluate legacy cards, including those for which an earlier matcher found nothing.
    # Keep the original quote and revision as the baseline for existing checks.
    checks = {**suggestion_evidence.bindings(store, item), **previous, "version": suggestion_evidence.BINDING_VERSION}
    changes = {}
    if checks.get("url") and not item.get("requires_open_url"):
        changes.update(requires_open_url=checks["url"], github_checked_at=None, github_state=None)
    return store.update("suggestion", item["id"], source_review=checks, touch=False, **changes)


async def refresh_finding(store, item):
    finding = item["source_review"]["finding"]
    chat = store.get("chat", finding["chat_id"])
    project = store.get("project", item["project_id"])
    cwd = (chat.get("native_import") or {}).get("cwd")
    if not cwd or chat.get("archived") or chat.get("project_id") != project["id"]:
        return
    changed = await asyncio.to_thread(suggestion_evidence.changed_quote_digest, project["path"], cwd, finding)
    if still_pending(store, item):
        if changed and changed != item.get("finding_digest"):
            mark_for_review(store, item, f"The code quoted by the review changed in {finding['file']}.",
                            finding_digest=changed, finding_checked_at=now())
        else:
            store.update("suggestion", item["id"], finding_digest=changed or None, finding_checked_at=now(), touch=False)


async def refresh_projects(store):
    from .suggestions import resolve_sources
    grouped = {}
    urls = {}
    findings = []
    due = remote_cutoff()
    for item in store.items("suggestion", status="pending"):
        try:
            resolve_sources(store, item["project_id"], item["chat_id"], item["sources"])
            if conversation_changed(store, item):
                mark_for_review(store, item, "New activity in the cited discussion.")
                item = store.get("suggestion", item["id"])
            item = bind_sources(store, item)
        except Problem:
            continue
        if item["source_review"].get("finding") and (item.get("finding_checked_at") or "") <= due:
            findings.append(item)
        if item.get("project_id") and item.get("checkout_fingerprint"):
            grouped.setdefault(item["project_id"], []).append(item)
        if needs_remote_check(item, due):
            urls.setdefault(item["requires_open_url"], []).append(item)
    oldest = sorted(urls, key=lambda url: min(i.get("github_checked_at") or "" for i in urls[url]))
    for url in oldest[:8]:
        await refresh_remote(store, urls[url])
    for item in findings:
        try:
            await refresh_finding(store, item)
        except (OSError, ValueError, RuntimeError, Problem):
            if still_pending(store, item):
                store.update("suggestion", item["id"], finding_checked_at=now(), touch=False)
    for pid, items in grouped.items():
        try:
            await refresh_checkout(store, pid, items)
        except (OSError, UnicodeError, Problem):
            continue  # A temporarily unavailable checkout is not evidence that work was finished.
