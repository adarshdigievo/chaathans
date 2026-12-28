"""Opt-in retention rules. Never infer a chat's PR from the current branch."""

import asyncio
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from math import ceil
from time import monotonic

from . import chat_lifecycle, github_inbox, native_history, native_pull_requests, pull_requests, watch_chats
from .github_source import SourceError
from .models import AutoArchive
from .role_watches import SEARCH_STREAMS, active_github_retry


SWEEP_KEYS = {"inactive": "archive-sweep-inactive", "merged": "archive-sweep"}
CACHE_UNAVAILABLE = object()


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


def rules_by_age(settings, instant, chat):
    source = chat.get("native_import")
    if source is not None and (not isinstance(source, dict) or not source):
        return set()
    last = timestamp(chat_lifecycle.activity_at(chat))
    if last is None or chat.get("archived"):
        return set()
    if restored := timestamp(chat.get("restored_at")):
        last = max(last, restored)
    return {rule for rule in SWEEP_KEYS if getattr(settings, rule)
            and last <= instant - timedelta(days=getattr(settings, rule + "_days"))}


def eligible(store, settings, instant, chat, active, current):
    possible = rules_by_age(settings, instant, chat)
    if not possible:
        return False
    ref = reference(store, chat, current)
    if ref is False or ("merged" if ref else "inactive") not in possible or protected(store, chat, active):
        return False
    return ref


def live_links(chats, projects):
    links = {}
    unavailable = set()
    for chat in chats:
        source = chat.get("native_import")
        if not isinstance(source, dict) or chat.get("archived"):
            continue
        ref = None
        if source.get("provider") == "copilot":
            ref = native_pull_requests.imported_pull_request(source, for_retention=True, unavailable=CACHE_UNAVAILABLE)
            if ref is CACHE_UNAVAILABLE:
                unavailable.add(chat["id"])
                # Check whether an unlinked workspace could qualify by inactivity.
                ref = None
        if ref is None and source.get("cwd") and chat.get("project_id") and not source.get("pull_request"):
            # A distinct checkout can carry a chat-linked PR even without a
            # saved number. Never infer a merge from a moving branch.
            root = native_history.source_path(projects.get(chat["project_id"]))
            cwd = native_history.source_path(source["cwd"])
            if not root or not cwd or not cwd.is_relative_to(root):
                ref = False
            else:
                while cwd != root:
                    try:
                        (cwd / ".git").lstat()
                    except FileNotFoundError:
                        cwd = cwd.parent
                        continue
                    except OSError:
                        # An unreadable marker is as ambiguous as a visible one.
                        pass
                    ref = False
                    break
        links[chat["id"]] = ref
    return links, unavailable


def final_links(chats, projects):
    """Return current links and the Copilot imports we could not verify."""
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
                links, unavailable = live_links(chats, projects)
                if (before == db.execute("PRAGMA data_version").fetchone()
                        and not path.is_symlink() and os.path.samestat(identity, path.stat())):
                    return links, unavailable | {i for i in imports if links.get(i, False) is False}
    except (OSError, sqlite3.Error, RuntimeError):
        pass
    # A changing or inaccessible cache must not block unrelated local chats.
    links, _ = live_links([c for c in chats if c["id"] not in imports], projects)
    return links, imports


async def scan(store, stamp, ids=None, *, due=None, retry_by_rule=None):
    """Return candidates and retry seconds. Daily checks also collect delays by rule.

    None means the entire snapshot changed.
    """
    started = monotonic()
    saved = rules(store)
    settings = saved if due is None else saved.model_copy(update={k: k in due for k in ("inactive", "merged")})
    if not (settings.inactive or settings.merged):
        return [], 0
    instant = datetime.fromisoformat(stamp)
    all_chats = store.items("chat")
    chats = [c for c in all_chats if ids is None or c["id"] in ids]
    projects = {p["id"]: p.get("path") for p in store.items("project")}
    links, unavailable = await asyncio.to_thread(live_links, chats, projects)
    active = active_chats(store, all_chats)
    candidates = {}
    unverified = set()
    for chat in chats:
        identifier = chat["id"]
        if identifier in unavailable:
            possible = rules_by_age(settings, instant, chat)
            if reference(store, chat, links[identifier]) is not None:
                possible.discard("inactive")
            if possible and not protected(store, chat, active):
                unverified.update(possible)
            continue
        ref = eligible(store, settings, instant, chat, active, links.get(identifier, False))
        if ref is not False:
            candidates[identifier] = ref
    # Deduplicate shared PRs, keep GitHub reads off the dispatch loop and
    # never hold a database transaction while awaiting the network.
    merged = {}
    retry = 0
    refs = list(dict.fromkeys(ref for ref in candidates.values() if ref))
    rate_limit = 0
    for start in range(0, len(refs), 4):
        # Reconciliation uses the same signed-in CLI and may have observed
        # a rate limit while the previous batch was running.
        backoff = max(timestamp(active_github_retry(store, stamp)) or instant,
                      timestamp(store.setting("archive-retry-at", None)) or instant)
        if backoff > instant:
            retry = max(retry, ceil((backoff - instant).total_seconds()))
            break
        batch = refs[start:start + 4]
        times = await asyncio.gather(*(asyncio.to_thread(merge_time, *ref) for ref in batch))
        for ref, (when, delay, limited) in zip(batch, times):
            merged[ref] = when
            # Delays apply from receipt of the response, even late in a sweep.
            if delay:
                delay += ceil(monotonic() - started)
                retry = max(retry, delay)
                if limited:
                    rate_limit = max(rate_limit, delay)
        if rate_limit or rules(store) != saved:
            break
    if rate_limit:
        # Only an explicit rate limit should pause other users of the CLI.
        for key, delay in (("archive-retry-at", retry), ("github-role-retry-at", rate_limit)):
            retry_at = (instant + timedelta(seconds=delay)).isoformat()
            store.set_setting(key, max(store.setting(key, ""), retry_at))
    # A workspace can be relinked while GitHub replies. Re-read both the
    # external link and local protections immediately before archiving.
    original_sources = {c["id"]: c.get("native_import") for c in chats}
    current, uncertain = await asyncio.to_thread(final_links, [c for c in chats if c["id"] in candidates], projects)
    if rules(store) != saved:
        return [], None
    if projects != {p["id"]: p.get("path") for p in store.items("project")}:
        return [], None
    delays = {"merged": retry, "inactive": 0}
    if uncertain or unverified:
        delay = 300 + ceil(monotonic() - started)
        for identifier in uncertain:
            unverified.add("merged" if candidates.pop(identifier) else "inactive")
        for rule in unverified:
            delays[rule] = max(delays[rule], delay)
    if retry_by_rule is not None:
        retry_by_rule.update(delays)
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
    return result, max(delays.values())


def archive(store, stamp, targets):
    changes = {}
    with store.transaction():
        for target in targets:
            identifier = target["id"]
            if saved_draft(store, identifier):
                continue
            original = store.db.execute(
                "SELECT data FROM objects WHERE kind='chat' AND id=?", (identifier,)
            ).fetchone()
            updated = store.update("chat", identifier, archived=True, archived_at=stamp, touch=False,
                                   archive_reason="Auto-archived · " + target["reason"])
            changes[identifier] = (original[0], updated)
    # The desktop writes independently of SQLite. Check for saves through
    # COMMIT before yielding to the event loop. Never undo a later chat edit.
    restore = [(original, identifier, json.dumps(updated)) for identifier, (original, updated) in changes.items()
               if saved_draft(store, identifier)]
    if not restore:
        return len(changes)
    with store.transaction():
        restored = store.db.executemany(
            "UPDATE objects SET data=? WHERE kind='chat' AND id=? AND data=?", restore
        ).rowcount
    return len(changes) - restored


async def apply(store, stamp, ids=None):
    targets, retry = await scan(store, stamp, ids)
    return archive(store, stamp, targets), retry != 0


async def daily(store, stamp):
    settings = rules(store)
    if not (settings.inactive or settings.merged):
        return
    instant = datetime.fromisoformat(stamp)
    due = set()
    for rule, key in SWEEP_KEYS.items():
        if getattr(settings, rule):
            previous = timestamp(store.setting("archive-checked-" + rule, None))
            retry_at = timestamp(store.setting(key + "-retry", None))
            if (not previous or instant - previous >= timedelta(days=1)) and (not retry_at or instant >= retry_at):
                due.add(rule)
    if not due:
        return
    # A disable/re-enable can restore identical settings but starts a fresh
    # preview day. Never overwrite that newer check with a stale sweep.
    checked = {rule: store.setting("archive-checked-" + rule, None) for rule in due}
    delays = {}
    targets, retry = await scan(store, stamp, due=due, retry_by_rule=delays)
    if (retry is None or rules(store) != settings
            or any(store.setting("archive-checked-" + k, None) != value for k, value in checked.items())):
        return
    archive(store, stamp, targets)
    for rule in due:
        # Back off only the affected rule. Keep GitHub's delay if longer.
        key = SWEEP_KEYS[rule]
        previous_delay = store.setting(key + "-delay", 0)
        if delays.get(rule):
            delay = max(delays[rule], min(86400, previous_delay * 2))
            store.set_setting(key + "-delay", delay)
            store.set_setting(key + "-retry", (instant + timedelta(seconds=delay)).isoformat())
        else:
            if previous_delay:
                store.set_setting(key + "-delay", 0)
            store.set_setting("archive-checked-" + rule, stamp)
