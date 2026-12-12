"""Local, optional ideas. Starting one creates an unsent draft in its own chat."""

import hashlib
import json
from contextlib import nullcontext

from pydantic import ValidationError

from .acp_workspace import SECRET
from . import suggestion_evidence, suggestion_freshness
from .models import ChatCreate, SuggestionCreate
from .store import Problem, now


def _active_chat(store, identifier):
    chat = store.get("chat", identifier)
    if chat.get("archived"):
        raise Problem(409, "Restore the source chat to use this suggestion.")
    return chat


def discovery_pool(store):
    preferences = store.setting("preferences", {})
    selected = set(preferences.get("suggestion_project_ids") or ())
    if not selected or preferences.get("initiative", "medium") not in {"medium", "high"}:
        return set()
    # A GitHub role controls repository work. Cross-project context is the owner's separate selection.
    return selected.intersection(p["id"] for p in store.items("project"))


def resolve_sources(store, project_id, chat_id, sources):
    if project_id:
        store.get("project", project_id)
    if chat_id and _active_chat(store, chat_id).get("project_id") != project_id:
        raise Problem(409, "The suggestion’s source chat has a different project.")
    refs = dict.fromkeys((s["kind"], s["id"]) for s in sources)
    if chat_id:
        refs["chat", chat_id] = None
    allowed_related = set()
    result = []
    for kind, identifier in refs:
        row = _active_chat(store, identifier) if kind == "chat" else store.get(kind, identifier)
        if kind == "run":
            run_chat = _active_chat(store, row["chat_id"])
            if row.get("project_id") != project_id or run_chat.get("project_id") != project_id:
                raise Problem(422, "A cited run must belong to the suggestion’s project.")
            if row.get("origin") == "user" and not row.get("review_of") and chat_id == row["chat_id"]:
                allowed_related.update(row.get("context_chat_ids") or row.get("related_chat_ids") or [])
        result.append((kind, identifier, row))
    resolved = []
    for kind, identifier, row in result:
        scope = identifier if kind == "project" else row.get("project_id")
        if scope != project_id:
            if kind != "chat" or (identifier not in allowed_related and not {scope, project_id} <= discovery_pool(store)):
                raise Problem(422, "The source needs an explicitly shared chat or two projects selected for discovery.")
        resolved.append({"kind": kind, "id": identifier, "title": (row.get("title") or row.get("name") or kind.title())[:240]})
    return resolved


def record(store, *, dedupe_key, kind, title, reason, prompt, project_id=None, chat_id=None, sources=(), planning_peers=(), release=None, checkout_fingerprint=None, requires_open_url=None):
    """Deduplicate by local scope and producer key, including previously dismissed ideas."""
    try:
        value = SuggestionCreate(dedupe_key=dedupe_key, kind=kind, title=title, reason=reason, prompt=prompt,
                                 project_id=project_id, chat_id=chat_id, sources=list(sources)).model_dump()
    except ValidationError as exc:
        raise Problem(422, "The suggestion has invalid content or source references.") from exc
    scope = [value["project_id"], value["chat_id"], value.pop("dedupe_key")]
    identifier = hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()
    # Discovery may use its own transaction for a batch and its durable cursor.
    with (nullcontext() if store.db.in_transaction else store.transaction()):
        row = store.db.execute("SELECT data FROM objects WHERE kind='suggestion' AND id=?", (identifier,)).fetchone()
        previous = json.loads(row[0]) if row else {}
        if previous and previous["status"] != "outdated":
            return previous
        value["sources"] = resolve_sources(store, value["project_id"], value["chat_id"], value["sources"])
        if planning_peers:
            value["planning_peers"] = list(dict.fromkeys(planning_peers))
        if release:
            value["release"] = release
        if checkout_fingerprint:
            value["checkout_fingerprint"] = checkout_fingerprint
        if requires_open_url:
            value.update(requires_open_url=requires_open_url, github_state="open", github_checked_at=now())
        checks = suggestion_evidence.bindings(store, value)
        value["source_review"] = checks
        if checks.get("url") and not requires_open_url:
            value["requires_open_url"] = checks["url"]
        if checks.get("revision"):
            value.update(github_state=None, github_checked_at=None)
        value["verified_through"] = store.db.execute("SELECT coalesce(MAX(seq),0) FROM objects").fetchone()[0]
        value["watch_results"] = {s["id"]: store.get("watch", s["id"]).get("last_run_id")
                                  for s in value["sources"] if s["kind"] == "watch"}
        if row:
            # A fresh proposal with the same title may have different supporting evidence.
            for field in ("planning_peers", "release", "checkout_fingerprint", "requires_open_url", "github_state",
                          "github_checked_at", "finding_checked_at", "outdated_reason"):
                if field in previous and field not in value:
                    value[field] = [] if field == "planning_peers" else None
            item = store.update("suggestion", identifier, status="pending", **value)
        else:
            item = store.add("suggestion", identifier=identifier, status="pending", **value)
        if release:
            from .desktop_notices import suggestion_created
            suggestion_created(store, item)
        return item


def pending(store):
    visible = []
    cutoff = suggestion_freshness.remote_cutoff()
    for item in reversed(store.items("suggestion", status="pending")):
        try:
            resolve_sources(store, item["project_id"], item["chat_id"], item["sources"])
            item = suggestion_freshness.bind_sources(store, item)
            if item.get("github_state") == "unknown" or suggestion_freshness.needs_remote_check(item, cutoff):
                continue
        except Problem:
            # Source rows can be archived, detached, moved, or deleted after discovery.
            continue
        visible.append(item)
    return visible


def _draft(store, item, sources):
    notes = []
    if release := item.get("release"):
        notes.append(f'{release["title"]} ({release["date"]}) · {release["url"]}')
    for source in sources:
        kind = source["kind"]
        if kind == "chat":
            continue  # The composer offers chat attachments separately.
        row = store.get(kind, source["id"])
        detail = ""
        if kind == "run":
            detail = row.get("summary") or row.get("status") or ""
        elif kind == "watch":
            detail = row.get("last_status") or ""
        label = f'{kind.title()} · {source["title"]} [{kind}:{source["id"]}]'
        if detail and not SECRET.search(detail):
            excerpt = " ".join(detail.split())
            label += " · " + (excerpt[:319] + "…" if len(excerpt) > 320 else excerpt)
        notes.append(label)
    return item["prompt"] + ("\n\nSources\n" + "\n".join(notes) if notes else "")


def start(store, identifier):
    with store.transaction():
        item = store.get("suggestion", identifier)
        if item["status"] == "outdated":
            raise Problem(409, "The source changed. Chaathans will check for a fresh suggestion.")
        if item["status"] == "dismissed":
            raise Problem(409, "This suggestion was dismissed.")
        sources = resolve_sources(store, item["project_id"], item["chat_id"], item["sources"])
        if item["status"] == "started":
            chat = store.get("chat", item["started_chat_id"])
            if chat.get("archived") or chat.get("project_id") != item["project_id"]:
                raise Problem(409, "The draft chat was archived or moved. Open it from its current location.")
        else:
            chat = store.add("chat", **ChatCreate(title=item["title"], project_id=item["project_id"]).model_dump(),
                             origin="user", author="You", archived=False, suggestion_id=identifier,
                             suggestion_sources=sources, initial_draft=_draft(store, item, sources))
            item = store.update("suggestion", identifier, status="started", started_chat_id=chat["id"])
        return {"chat": chat, "prompt": chat.get("initial_draft") or item["prompt"], "suggestion": item}


def dismiss(store, identifier, feedback=None):
    with store.transaction():
        item = store.get("suggestion", identifier)
        if item["status"] == "started":
            raise Problem(409, "This suggestion already has a draft chat.")
        if feedback and SECRET.search(feedback):
            raise Problem(422, "Remove credentials or private keys before saving feedback.")
        if item["status"] == "dismissed" and (not feedback or item.get("dismissal_feedback") == feedback):
            return item
        return store.update("suggestion", identifier, status="dismissed",
                            **({"dismissal_feedback": feedback} if feedback else {}))


def forget_chat(store, chat_id, child_ids):
    """Release optional suggestions inside the owner's chat-deletion transaction."""
    store.db.execute("""UPDATE objects SET data=json_remove(json_set(data,'$.status','dismissed'),'$.started_chat_id')
        WHERE kind='suggestion' AND json_extract(data,'$.started_chat_id')=?""", (chat_id,))
    # Started drafts retain their own provenance. The standard shared-history guard
    # still protects any source used by another durable chat.
    store.db.execute("""DELETE FROM objects WHERE kind='suggestion' AND (
        json_extract(data,'$.chat_id')=? OR EXISTS (
            SELECT 1 FROM json_each(data,'$.sources') WHERE json_extract(value,'$.id') IN (SELECT value FROM json_each(?))
        ))""", (chat_id, child_ids))
