"""Owner-only chat retention and removal from the local workspace."""

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from . import suggestions
from .preview_services import ACTIVE_STATES as PREVIEW_ACTIVE
from .store import Problem

ACTIVE = {"queued", "starting", "running", "waiting", "cancelling"}
OUTSTANDING = {"preparing", "pending", "checking", "applying", "sending", "unconfirmed"}
CHILDREN = ("run", "message", "chat_visual", "chat_event", "approval", "memory", "visual_reminder", "goal", "watch", "tonight", "preview", "github_feedback_source", "review_check", "github_ci_poll")


def activity_at(chat):
    """Return the last known chat activity, including local work after an import."""
    updated = chat["updated_at"]
    source = chat.get("native_import")
    if source and updated == source.get("imported_at", chat.get("created_at")):
        return source.get("last_activity_at")
    return updated


def activity_order(chat):
    stamp = activity_at(chat)
    if stamp:
        try:
            moment = datetime.fromisoformat(stamp)
            if moment.tzinfo is not None:
                return moment
        except (TypeError, ValueError):
            pass
    return datetime.min.replace(tzinfo=UTC)


def open_side_chat(store, chat_id):
    """Get the persistent conversation beside this chat, including on concurrent opens."""
    with store.transaction():
        parent = store.get("chat", chat_id)
        if parent.get("archived") or parent.get("parent_chat_id"):
            raise Problem(409, "Open an active main chat to start a side chat.")
        existing = store.db.execute(
            """SELECT id FROM objects WHERE kind='chat' AND json_extract(data,'$.parent_chat_id')=?
               AND json_extract(data,'$.project_id') IS ? AND NOT coalesce(json_extract(data,'$.archived'),0)
               ORDER BY seq DESC LIMIT 1""", (chat_id, parent.get("project_id")),
        ).fetchone()
        if existing:
            return store.get("chat", existing[0])
        # A restored historical side chat remains accessible as its own chat.
        # Only this new conversation should reopen from the parent's sidebar.
        store.db.execute(
            """UPDATE objects SET data=json_remove(data,'$.parent_chat_id') WHERE kind='chat'
               AND json_extract(data,'$.parent_chat_id')=? AND json_extract(data,'$.archived')""",
            (chat_id,),
        )
        settings = {k: parent[k] for k in ("provider", "model", "effort", "permission_mode",
                                             "permission_provider", "worktree") if k in parent}
        return store.add("chat", title="New chat", origin="user", author="You", archived=False,
                         project_id=parent.get("project_id"), parent_chat_id=chat_id, **settings)


def detach_side_chats(store, chat_id):
    """A moved or removed chat must never pull in context from its old workspace."""
    store.db.execute(
        """UPDATE objects SET data=json_remove(data,'$.parent_chat_id') WHERE kind='chat'
           AND (id=? OR json_extract(data,'$.parent_chat_id')=?) AND json_type(data,'$.parent_chat_id')='text'""",
        (chat_id, chat_id),
    )


def owner_engaged(store, chat):
    chat_id = chat["id"]
    owner_work = store.db.execute("""
        SELECT 1 FROM objects WHERE (kind='chat' AND json_extract(data,'$.parent_chat_id')=?) OR
        (json_extract(data,'$.chat_id')=? AND ((kind='message' AND json_extract(data,'$.role')='user') OR
         (kind='approval' AND json_extract(data,'$.status') IN ('approved','applied','rejected','deferred')) OR
         (kind='watch' AND json_extract(data,'$.enabled')) OR kind IN ('goal','tonight') OR
         (kind='run' AND (json_extract(data,'$.origin')='user' OR json_extract(data,'$.manual_trigger')
          OR json_array_length(data,'$.answers')>0 OR json_extract(data,'$.experiment_feedback') IS NOT NULL
          OR json_extract(data,'$.github_feedback_approval_id') IS NOT NULL OR json_extract(data,'$.retry_of') IS NOT NULL)))) LIMIT 1
    """, (chat_id, chat_id)).fetchone()
    drafts = store.directory / "desktop" / "composer-drafts"
    saved_draft = re.fullmatch(r"[a-f0-9]{32}", chat_id) and any(
        (drafts / f"{chat_id}.{field}").is_file() for field in ("draft", "attachments"))
    return bool(owner_work or saved_draft or chat.get("initial_draft") or chat.get("sidebar_pinned")
                or chat.get("top_pinned"))


def archive_block(store, chat_id):
    for kind, statuses, reason in (
        ("preview", PREVIEW_ACTIVE, "Stop this chat’s active preview"),
        ("run", ACTIVE, "Finish or stop this chat’s active work"),
        ("approval", OUTSTANDING, "Resolve this chat’s outstanding approval"),
        ("visual_reminder", {"scheduled"}, "Finish or cancel this chat’s scheduled reminders"),
        ("goal", {"active"}, "Pause or finish this chat’s goal"),
        ("tonight", {"scheduled", "queued"}, "Finish or cancel this chat’s Tonight plan"),
    ):
        if store.db.execute(
            """SELECT 1 FROM objects WHERE kind=? AND json_extract(data,'$.chat_id')=?
               AND json_extract(data,'$.status') IN (SELECT value FROM json_each(?)) LIMIT 1""",
            (kind, chat_id, json.dumps(sorted(statuses))),
        ).fetchone():
            return reason
    return None


def check_move(store, chat, changes, *, moving_run=None):
    """Apply the same scope checks to a sidebar move and a chat-requested move."""
    from . import goals, native_history

    destination = changes["project_id"]
    project = store.get("project", destination) if destination else None
    identifier = chat["id"]
    if any(r["status"] in ACTIVE and r["id"] != moving_run for r in store.items("run", chat_id=identifier)):
        raise Problem(409, "Wait for the active turn before changing this chat's project.")
    if destination != chat.get("project_id"):
        changes["worktree"] = None
        if goals.open_goal(store, identifier):
            raise Problem(409, "Finish or cancel this chat's goal before moving it.")
        if goals.has_work(store, "tonight", identifier, {"scheduled", "queued"}):
            raise Problem(409, "Finish or cancel this chat's Tonight plan before moving it.")
    if source := chat.get("native_import"):
        if source.get("scope_project_id") and destination != source["scope_project_id"]:
            raise Problem(403, "This registered adapter's chat belongs to its trusted project.")
        changes["native_import"] = native_history.mapped_import(
            {**source, "destination": "project" if project else "standalone"}, project
        )


def pause_schedules(store, chat_id, project_id, *, keep_chat_schedules=False):
    for watch in store.items("watch", chat_id=chat_id):
        # A new, private project for a standalone chat has no unrelated project sources.
        if (keep_chat_schedules and watch.get("kind") == "schedule" and not watch.get("project_id")
                and not watch.get("notebook_target") and not watch.get("cue_sources")):
            store.update("watch", watch["id"], project_id=project_id)
            continue
        changes = {"enabled": False, "last_status": "paused", "project_id": project_id}
        if watch.get("project_id") != project_id and (target := watch.get("notebook_target")):
            notebook = store.get("extension", target["extension_id"])
            if notebook.get("project_id") not in (None, project_id):
                changes["notebook_target"] = None
        store.update("watch", watch["id"], **changes)


def remove(store, chat_id, confirmation, *, archive_first=False):
    with store.transaction():
        chat = store.get("chat", chat_id)
        if confirmation != chat_id:
            raise Problem(422, "Confirm the archived chat you want to delete.")
        if not chat.get("archived"):
            if not archive_first:
                raise Problem(409, "Archive the chat before deleting it.")
            # A blocked deletion rolls this back along with all other changes.
            store.update("chat", chat_id, archived=True, touch=False)
        if reason := archive_block(store, chat_id):
            raise Problem(409, reason + " before deleting it.")
        if any(a["status"] in {"approved", "applied"} for a in store.items("approval", chat_id=chat_id)):
            raise Problem(409, "This chat preserves the receipt for an approved action. Keep it archived.")
        children = store.db.execute(
            """SELECT kind,id,json_extract(data,'$.session_key') FROM objects
               WHERE json_extract(data,'$.chat_id')=? AND kind IN (SELECT value FROM json_each(?))""",
            (chat_id, json.dumps(CHILDREN)),
        ).fetchall()
        ids = json.dumps([chat_id, *(child[1] for child in children)])
        suggestions.forget_chat(store, chat_id, ids)
        detach_side_chats(store, chat_id)
        # Deleting the creator revokes future exports. Keep the project and its files.
        store.db.execute(
            """UPDATE objects SET data=json_remove(data,'$.task_chat_id')
               WHERE kind='project' AND json_extract(data,'$.task_chat_id')=?""",
            (chat_id,),
        )
        # Typed source references include selected-message citations, historical check
        # inputs, project/global rules, review packets, view cards and schedule results.
        # Refuse the entire operation when another durable object still needs a source.
        shared = store.db.execute(
            """WITH owned(id) AS (SELECT value FROM json_each(?))
               SELECT kind FROM objects WHERE id NOT IN owned AND EXISTS (
                 SELECT 1 FROM json_tree(objects.data) WHERE type='text' AND atom IN owned
               ) LIMIT 1""",
            (ids,),
        ).fetchone()
        if shared:
            kind = {"memory": "saved rule", "watch": "watch", "run": "run", "message": "message"}.get(
                shared[0], "workspace record"
            )
            raise Problem(
                409,
                f"Another {kind} cites this chat’s history. Keep the source archived while that reference exists.",
            )

        receipt = store.setting("morning_digest", None)
        if receipt:
            for group in receipt["projects"]:
                group["items"] = [item for item in group["items"] if item.get("chat_id") != chat_id]
            receipt["projects"] = [group for group in receipt["projects"] if group["items"]]
            receipt["count"] = sum(len(group["items"]) for group in receipt["projects"])
            store.set_setting("morning_digest", receipt)
        run_ids = [identifier for kind, identifier, _ in children if kind == "run"]
        pending = store.setting("morning_pending", {})
        if pending and set(run_ids).intersection(pending.get("runs", [])):
            pending["runs"] = [r for r in pending["runs"] if r not in set(run_ids)]
            store.set_setting("morning_pending", pending)
        # Source deduplication outlives the visible report. Keep a handled marker
        # so revisiting a notification never recreates an erased report.
        store.db.execute(
            """UPDATE settings SET data='true' WHERE (id GLOB 'github-role:*' OR id GLOB 'github-notification:*')
               AND json_extract(data,'$') IN (SELECT value FROM json_each(?))""",
            (json.dumps(run_ids),),
        )
        bindings = [binding for kind, _, binding in children if kind == "run" and binding]
        store.db.execute(
            "DELETE FROM events WHERE run_id IN (SELECT value FROM json_each(?))", (json.dumps(run_ids),)
        )
        store.db.executemany(
            "DELETE FROM settings WHERE id=?", [("native:" + binding,) for binding in bindings]
        )
        store.db.executemany(
            "DELETE FROM settings WHERE id=?", [("experiment-inputs:" + run_id,) for run_id in run_ids]
        )
        store.db.execute(
            """DELETE FROM objects WHERE json_extract(data,'$.chat_id')=?
                         AND kind IN (SELECT value FROM json_each(?))""",
            (chat_id, json.dumps(CHILDREN)),
        )
        store.remove("chat", chat_id)
        store.db.execute("DELETE FROM released_chat_images WHERE chat_id=?", (chat_id,))
        # SQL triggers remove image bytes and both forms of the message search index.
        store.set_setting("cleanup-chat:" + chat_id, run_ids)
    return bindings


def clean_files(store, chat_id):
    """Retry safe removal of host-managed private session copies after the DB commits."""
    key = "cleanup-chat:" + chat_id
    runs = store.setting(key, None)
    if runs is None:
        return
    entries = [("sessions", chat_id)] + [("review-inputs", run_id) for run_id in runs]
    roots = [
        Path(row[0]).resolve()
        for row in store.db.execute(
            """SELECT json_extract(data,'$.path') FROM objects WHERE kind='project' AND json_extract(data,'$.path') IS NOT NULL"""
        )
    ]
    for folder, ident in entries:
        if not re.fullmatch(r"[a-f0-9]{32}", ident):
            continue
        parent = store.directory / folder
        path = parent / ident
        if parent.is_symlink() or path.is_symlink() or not path.is_dir():
            continue
        if any(root == path or root in path.parents or path in root.parents for root in roots):
            continue
        try:
            shutil.rmtree(path)
        except OSError:
            return  # A provider may still have a handle open. Retry on next host start.
    store.db.execute("DELETE FROM settings WHERE id=?", (key,))
