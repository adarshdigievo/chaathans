"""Opt-in retention rules. Never infer a chat's PR from the current branch."""

import asyncio
from datetime import datetime, timedelta

from . import chat_lifecycle, github_inbox, pull_requests
from .github_source import SourceError
from .models import AutoArchive


def rules(store):
    return AutoArchive.model_validate(store.setting("preferences", {}).get("auto_archive", {}))


def timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def reference(store, chat):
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
            if run.get("remote_kind") == "pr":
                subject = pull_requests.identity(run.get("repository"), run.get("subject_number"))
                if not subject:
                    return False
                subjects.add(subject)
            elif run.get("remote_kind") == "issue":
                subjects.add(None)
            else:
                # Earlier versions only saved the URL of the last subject.
                return False
        return next(iter(subjects), None) if len(subjects) <= 1 else False
    native = chat.get("native_import") or {}
    if "pull_request" in native:
        pr = native["pull_request"] or {}
        return pull_requests.identity(pr.get("repository"), pr.get("number")) or False
    return None


def merge_time(repo, number):
    try:
        row, _ = github_inbox.gh_json(f"/repos/{repo}/pulls/{number}")
        pr = pull_requests.metadata(row, repo, number)
        if pr and pr["state"] == "merged" and row["state"] == "closed":
            return timestamp(row.get("merged_at"))
    except (SourceError, OSError, ValueError, TypeError):
        pass
    return None


def protected(store, chat):
    if any(chat.get(field) for field in ("archived", "sidebar_pinned", "top_pinned", "initial_draft", "parent_chat_id")):
        return True
    identifier = chat["id"]
    if chat_lifecycle.archive_block(store, identifier):
        return True
    if store.db.execute(
        "SELECT 1 FROM objects WHERE kind='chat' AND json_extract(data,'$.parent_chat_id')=? "
        "AND NOT coalesce(json_extract(data,'$.archived'),0) LIMIT 1", (identifier,),
    ).fetchone():
        return True
    if any(w.get("enabled") for w in store.items("watch", chat_id=identifier)):
        return True
    drafts = store.directory / "desktop" / "composer-drafts"
    return any((drafts / f"{identifier}.{field}").is_file() for field in ("draft", "attachments"))


def eligible(store, settings, instant, chat):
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
    ref = reference(store, chat)
    if ref is False or (ref and not settings.merged) or (not ref and not settings.inactive):
        return False
    days = settings.merged_days if ref else settings.inactive_days
    if last > instant - timedelta(days=days) or protected(store, chat):
        return False
    return ref


async def matches(store, stamp, ids=None):
    settings = rules(store)
    if not (settings.inactive or settings.merged):
        return []
    instant = datetime.fromisoformat(stamp)
    candidates = {}
    for chat in store.items("chat"):
        if ids is not None and chat["id"] not in ids:
            continue
        ref = eligible(store, settings, instant, chat)
        if ref is not False:
            candidates[chat["id"]] = ref
    # Deduplicate shared PRs, keep GitHub reads off the dispatch loop and
    # never hold a database transaction while awaiting the network.
    merged = {}
    refs = list(dict.fromkeys(ref for ref in candidates.values() if ref))
    for start in range(0, len(refs), 4):
        batch = refs[start:start + 4]
        times = await asyncio.gather(*(asyncio.to_thread(merge_time, *ref) for ref in batch))
        merged.update(zip(batch, times))
        if rules(store) != settings:
            return []
    result = []
    for chat in store.items("chat"):
        identifier = chat["id"]
        if identifier not in candidates:
            continue
        ref = candidates[identifier]
        if ref and (not merged[ref] or merged[ref] > instant - timedelta(days=settings.merged_days)):
            continue
        if eligible(store, settings, instant, chat) != ref:
            continue
        reason = f"PR #{ref[1]} merged" if ref else f"Inactive for {settings.inactive_days} days"
        result.append({"id": identifier, "title": chat["title"], "reason": reason})
    return result


async def apply(store, stamp, ids=None):
    targets = await matches(store, stamp, ids)
    with store.transaction():
        for target in targets:
            store.update("chat", target["id"], archived=True, archived_at=stamp, touch=False,
                         archive_reason="Auto-archived · " + target["reason"])
    return len(targets)


async def daily(store, stamp):
    settings = rules(store)
    if not (settings.inactive or settings.merged):
        return
    previous = timestamp(store.setting("archive-checked", None))
    if previous and datetime.fromisoformat(stamp) - previous < timedelta(days=1):
        return
    await apply(store, stamp)
    store.set_setting("archive-checked", stamp)
