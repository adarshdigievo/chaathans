"""Opt-in retention rules. Never infer a chat's PR from the current branch."""

import asyncio
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from math import ceil
from time import monotonic

from . import chat_lifecycle, github_inbox, native_history, native_pull_requests, pull_requests, watch_chats
from .github_source import SourceError
from .models import AutoArchive
from .role_watches import SEARCH_STREAMS


def rules(store):
    return AutoArchive.model_validate(store.setting("preferences", {}).get("auto_archive", {}))


def timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def reference(store, chat, current):
    """Return an exact owner/repo and PR number, None for ordinary chats, or False if ambiguous."""
    item = chat.get("github_work_item") or {}
    if item.get("kind") == "pr":
        return pull_requests.identity(item.get("repository"), item.get("number")) or False
    if chat.get("origin") == "watch":
        # A single inbox chat can contain unrelated notifications. A merge of
        # the most recent PR must not hide an earlier open review.
        subjects = set()
        for run in store.items("run", chat_id=chat["id"]):
            if run.get("provider") != "github-inbox":
                continue
            kind = run.get("remote_kind")
            if kind == "issue":
                subjects.add(None)
                continue
            evidence = run.get("evidence") or []
            first = evidence[0] if isinstance(evidence, list) and evidence else None
            source = first.get("content") if isinstance(first, dict) else None
            subject = pull_requests.inbox_reference(kind, run.get("repository"), run.get("subject_number"), source)
            if not subject:
                return False
            subjects.add(subject)
        return next(iter(subjects), None) if len(subjects) <= 1 else False
    native = chat.get("native_import") or {}
    if current is False and native:
        return False
    if native.get("provider") == "copilot":
        # Never downgrade a previously linked PR to inactivity on a missing link.
        return current if current or "pull_request" not in native else False
    if "pull_request" in native:
        pr = native["pull_request"] or {}
        return pull_requests.identity(pr.get("repository"), pr.get("number")) or False
    return None


def merge_time(repo, number):
    """Return merge time, retry delay, and whether to pause GitHub requests."""
    try:
        row, _ = github_inbox.gh_json(f"/repos/{repo}/pulls/{number}")
        pr = pull_requests.metadata(row, repo, number)
        if pr and pr["state"] != "merged":
            return None, 0, False
        if pr and row["state"] == "closed" and (merged := timestamp(row.get("merged_at"))):
            return merged, 0, False
    except SourceError as error:
        return None, error.retry_after, getattr(error, "status", None) == "rate_limited"
    except (OSError, ValueError, TypeError):
        pass
    return None, 300, False


def active_chats(store, chats):
    result = {c["parent_chat_id"] for c in chats if c.get("parent_chat_id") and not c.get("archived")}
    # Reconciliation and freshness checks skip archived chats. Protect work
    # awaiting a reviewer or a remote decision even after its local run ends.
    result.update(row[0] for row in store.db.execute("""
        SELECT json_extract(s.data,'$.chat_id') FROM github_task_sources s
        WHERE json_extract(s.data,'$.remote_kind') IN ('issue','pr')
          AND json_extract(s.data,'$.github_resolved') IS NULL
          -- A paused or removed inbox no longer reconciles completed PR reports. Let
          -- reference() require a single PR and scan() verify its merge.
          AND NOT EXISTS (
              SELECT 1 FROM objects c
              WHERE c.id=json_extract(s.data,'$.chat_id') AND c.kind='chat'
                AND json_extract(c.data,'$.origin')='watch'
                AND length(json_extract(s.data,'$.watch_id'))>0
                AND NOT EXISTS (
                    SELECT 1 FROM objects w WHERE w.kind='watch' AND w.id=json_extract(s.data,'$.watch_id')
                      AND (json_extract(w.data,'$.kind') IS NOT 'github_notifications'
                           OR json_extract(w.data,'$.enabled') IS NOT 0)
                )
                AND json_extract(c.data,'$.github_work_item') IS NULL
                AND json_extract(s.data,'$.provider')='github-inbox'
                AND json_extract(s.data,'$.remote_kind')='pr'
                AND json_extract(s.data,'$.status')='completed'
          )
    """))
    for watch in store.items("watch"):
        if not watch.get("enabled"):
            continue
        if watch.get("chat_id"):
            result.add(watch["chat_id"])
            continue
        if watch.get("kind") == "github_notifications" and watch.get("inbox_mode") in SEARCH_STREAMS:
            # new_report records the latest delivery, not a reusable result chat.
            continue
        bound = watch.get("watch_chat_id") or watch.get("schedule_chat_id")
        result.add(bound or (watch_chats.latest_run(store, watch) or {}).get("chat_id"))
    return result


def protected(store, chat, active):
    if any(chat.get(field) for field in ("archived", "sidebar_pinned", "top_pinned", "initial_draft", "parent_chat_id")):
        return True
    identifier = chat["id"]
    if chat_lifecycle.archive_block(store, identifier):
        return True
    if identifier in active:
        return True
    return saved_draft(store, identifier)


def saved_draft(store, identifier):
    drafts = store.directory / "desktop" / "composer-drafts"
    try:
        # The desktop renames each temporary file into place. Check the
        # temporary names first so a rename cannot slip between the two reads.
        for field in ("draft.tmp", "attachments.tmp", "draft-context.tmp", "draft", "attachments"):
            try:
                (drafts / f"{identifier}.{field}").lstat()
            except FileNotFoundError:
                continue
            return True
        # The desktop composer writes the literal JSON array [] when cleared.
        return (drafts / f"{identifier}.draft-context").read_bytes().strip() != b"[]"
    except FileNotFoundError:
        return False
    except OSError:
        return True


def eligible(store, settings, instant, chat, active, current):
    source = chat.get("native_import")
    if source is not None and (not isinstance(source, dict) or not source):
        return False
    last = timestamp(chat_lifecycle.activity_at(chat))
    if last is None:
        return False
    if restored := timestamp(chat.get("restored_at")):
        last = max(last, restored)
    if last > instant - timedelta(days=min(settings.inactive_days, settings.merged_days)) or chat.get("archived"):
        return False
    ref = reference(store, chat, current)
    if ref is False or (ref and not settings.merged) or (not ref and not settings.inactive):
        return False
    days = settings.merged_days if ref else settings.inactive_days
    if last > instant - timedelta(days=days) or protected(store, chat, active):
        return False
    return ref


def live_links(chats, projects):
    links = {}
    for chat in chats:
        source = chat.get("native_import")
        if not isinstance(source, dict) or chat.get("archived"):
            continue
        ref = None
        if source.get("provider") == "copilot":
            ref = native_pull_requests.imported_pull_request(source, require_current=True)
        if ref is None and source.get("cwd") and chat.get("project_id") and not source.get("pull_request"):
            # A distinct checkout can carry a chat-linked PR even without a
            # saved number. Never infer a merge from a moving branch.
            root = native_history.source_path(projects.get(chat["project_id"]))
            cwd = native_history.source_path(source["cwd"])
            if not root or not cwd or not cwd.is_relative_to(root):
                ref = False
            else:
                while cwd != root:
                    if (cwd / ".git").exists():
                        ref = False
                        break
                    cwd = cwd.parent
        links[chat["id"]] = ref
    return links


def final_links(chats, projects):
    # Each Copilot link is read through its own read-only connection. Detect
    # commits between those reads without locking Copilot out of its database.
    imports = {c["id"] for c in chats if (c.get("native_import") or {}).get("provider") == "copilot"}
    if not imports:
        return live_links(chats, projects)
    try:
        path = native_pull_requests.copilot_database()
        if not path.is_symlink() and path.is_file():
            identity = path.stat()
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                before = db.execute("PRAGMA data_version").fetchone()
                links = live_links(chats, projects)
                if (before == db.execute("PRAGMA data_version").fetchone()
                        and not path.is_symlink() and os.path.samestat(identity, path.stat())):
                    return links
    except (OSError, sqlite3.Error, RuntimeError):
        pass
    # A changing or inaccessible cache must not block unrelated local chats.
    return live_links([c for c in chats if c["id"] not in imports], projects)


async def scan(store, stamp, ids=None, *, due=None):
    """Return candidates and retry seconds. None means the entire snapshot changed."""
    started = monotonic()
    saved = rules(store)
    settings = saved if due is None else saved.model_copy(update={k: k in due for k in ("inactive", "merged")})
    if not (settings.inactive or settings.merged):
        return [], 0
    instant = datetime.fromisoformat(stamp)
    all_chats = store.items("chat")
    chats = [c for c in all_chats if ids is None or c["id"] in ids]
    projects = {p["id"]: p.get("path") for p in store.items("project")}
    links = await asyncio.to_thread(live_links, chats, projects)
    active = active_chats(store, all_chats)
    candidates = {}
    for chat in chats:
        identifier = chat["id"]
        ref = eligible(store, settings, instant, chat, active, links.get(identifier, False))
        if ref is not False:
            candidates[identifier] = ref
    # Deduplicate shared PRs, keep GitHub reads off the dispatch loop and
    # never hold a database transaction while awaiting the network.
    merged = {}
    retry = 0
    backoff = timestamp(store.setting("archive-retry-at", None))
    refs = list(dict.fromkeys(ref for ref in candidates.values() if ref))
    pause = False
    for start in range(0, len(refs), 4):
        if backoff and backoff > instant:
            retry = max(1, int((backoff - instant).total_seconds()))
            break
        batch = refs[start:start + 4]
        times = await asyncio.gather(*(asyncio.to_thread(merge_time, *ref) for ref in batch))
        for ref, (when, delay, limited) in zip(batch, times):
            pause |= limited
            merged[ref] = when
            # Delays apply from receipt of the response, even late in a sweep.
            if delay:
                retry = max(retry, delay + ceil(monotonic() - started))
        if pause or rules(store) != saved:
            break
    if pause:
        retry_at = (instant + timedelta(seconds=retry)).isoformat()
        store.set_setting("archive-retry-at", max(store.setting("archive-retry-at", ""), retry_at))
    # A workspace can be relinked while GitHub replies. Re-read both the
    # external link and local protections immediately before archiving.
    original_sources = {c["id"]: c.get("native_import") for c in chats}
    current = await asyncio.to_thread(final_links, [c for c in chats if c["id"] in candidates], projects)
    if rules(store) != saved:
        return [], None
    if projects != {p["id"]: p.get("path") for p in store.items("project")}:
        return [], None
    all_chats = store.items("chat")
    active = active_chats(store, all_chats)
    result = []
    for chat in all_chats:
        identifier = chat["id"]
        if identifier not in candidates or chat.get("native_import") != original_sources[identifier]:
            continue
        ref = candidates[identifier]
        if ref and (not merged.get(ref) or merged[ref] > instant - timedelta(days=settings.merged_days)):
            continue
        if eligible(store, settings, instant, chat, active, current.get(identifier, False)) != ref:
            continue
        reason = f"PR #{ref[1]} merged" if ref else f"Inactive for {settings.inactive_days} days"
        result.append({"id": identifier, "title": chat["title"], "reason": reason})
    return result, retry


def archive(store, stamp, targets):
    archived = 0
    with store.transaction():
        originals = {}
        for target in targets:
            identifier = target["id"]
            if saved_draft(store, identifier):
                continue
            originals[identifier] = store.db.execute(
                "SELECT data FROM objects WHERE kind='chat' AND id=?", (identifier,)
            ).fetchone()
            store.update("chat", identifier, archived=True, archived_at=stamp, touch=False,
                         archive_reason="Auto-archived · " + target["reason"])
        # SQLite does not lock the desktop composer. Undo just the rows whose
        # drafts appeared while writing the batch, before making it visible.
        for identifier, original in originals.items():
            if saved_draft(store, identifier):
                store.db.execute("UPDATE objects SET data=? WHERE kind='chat' AND id=?", (original[0], identifier))
            else:
                archived += 1
    return archived


async def apply(store, stamp, ids=None):
    targets, retry = await scan(store, stamp, ids)
    return archive(store, stamp, targets), retry != 0


async def daily(store, stamp):
    settings = rules(store)
    if not (settings.inactive or settings.merged):
        return
    instant = datetime.fromisoformat(stamp)
    due = set()
    for rule in ("inactive", "merged"):
        if getattr(settings, rule):
            previous = timestamp(store.setting("archive-checked-" + rule, None))
            if not previous or instant - previous >= timedelta(days=1):
                due.add(rule)
    retry_at = timestamp(store.setting("archive-sweep-retry", None))
    if retry_at and instant < retry_at:
        due.discard("merged")
    if not due:
        return
    # A disable/re-enable can restore identical settings but starts a fresh
    # preview day. Never overwrite that newer check with a stale sweep.
    checked = {rule: store.setting("archive-checked-" + rule, None) for rule in due}
    targets, retry = await scan(store, stamp, due=due)
    if (retry is None or rules(store) != settings
            or any(store.setting("archive-checked-" + k, None) != value for k, value in checked.items())):
        return
    archive(store, stamp, targets)
    if "merged" in due:
        # One unavailable PR must not make every linked chat poll all day.
        # Respect GitHub's delay and back off repeated sweeps up to once a day.
        if retry:
            previous_delay = store.setting("archive-sweep-delay", 0)
            delay = max(retry, min(86400, previous_delay * 2))
            store.set_setting("archive-sweep-delay", delay)
            store.set_setting("archive-sweep-retry", (instant + timedelta(seconds=delay)).isoformat())
            due.remove("merged")
        else:
            store.set_setting("archive-sweep-delay", 0)
    for rule in due:
        store.set_setting("archive-checked-" + rule, stamp)
