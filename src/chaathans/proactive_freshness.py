"""Reconcile unanswered automatic work with the source used to produce it."""

import asyncio
import re
from datetime import datetime, timedelta

from . import chat_lifecycle, drafts, return_digest
from .paths import digest
from .store import Problem

OWNER_FIELDS = ("manual_trigger", "requested_schedule", "schedule_owner_chat_id", "goal_id", "tonight_id",
                "answers", "retry_of", "retry_run_id", "helper_of", "review_of", "github_feedback_approval_id")


def unattended(store, run, sensor, watch, chat):
    scope = (run.get("project_id"), run.get("chat_id"), run.get("watch_id"))
    if (not all(scope) or scope != (sensor.get("project_id"), sensor.get("chat_id"), sensor.get("watch_id"))
            or chat.get("project_id") != scope[0] or watch.get("project_id") != scope[0]
            or chat.get("origin") != "watch" or chat.get("archived") or watch.get("kind") == "schedule"
            or any(row.get(key) for row in (sensor, run) for key in OWNER_FIELDS)
            or sensor.get("origin") != "watch" or run.get("origin") != "watch" or run.get("experiment_feedback")):
        return False
    pattern = run.get("experiment_pattern") or {}
    if pattern.get("original_chat_id") or pattern.get("decision") not in (None, "pending"):
        return False
    if run["id"] == sensor["id"] and "manual_trigger" not in sensor:
        # Earlier check receipts saved the manual trigger only on the assessment.
        triggers = store.db.execute("""
            SELECT json_extract(data,'$.manual_trigger') FROM objects WHERE kind='run'
            AND json_extract(data,'$.source_run_id')=? AND json_extract(data,'$.review_of') IS NULL
        """, (run["id"],)).fetchall()
        if not triggers or any(flag != 0 for flag, in triggers):
            return False
    return not chat_lifecycle.owner_engaged(store, chat)


def revision_reason(sensor, watch):
    if reason := sensor.get("github_resolved") or sensor.get("github_outdated_reason"):
        return reason
    if (watch.get("kind") in {"local", "github_release"} and sensor.get("revision") and watch.get("last_hash")
            and watch.get("last_run_id") and watch["last_run_id"] != sensor["id"]
            and sensor["revision"] != watch["last_hash"]):
        return "The watch has recorded a newer revision of the same source."


def queued_reason(store, run, watch):
    if not run.get("source_run_id") or not watch:
        return None
    try:
        sensor = store.get("run", run["source_run_id"])
        if reason := revision_reason(sensor, watch):
            if unattended(store, run, sensor, watch, store.get("chat", run["chat_id"])):
                return reason
    except Problem:
        return None


def changed(project, path, expected):
    if not isinstance(path, str) or (expected is not None and not re.fullmatch(r"[a-f0-9]{64}", str(expected))):
        return False
    try:
        target = drafts.destination(project, path)
        try:
            target.stat()
        except FileNotFoundError:
            return expected is not None
        current = drafts.original(target)
        return current is not None and digest(current) != expected
    except (OSError, ValueError, RuntimeError, Problem):
        return False


def local_evidence(project, run, approvals, inputs):
    # A private trial measured its candidate files together. A changed base invalidates the trial.
    paths = dict(inputs.get("hashes") or {}) if run.get("experiment") else {}
    obsolete = {}
    for row in approvals:
        if row.get("kind") == "file_edit" and "base_sha256" in row:
            if run.get("experiment"):
                paths[row["path"]] = row["base_sha256"]
            elif changed(project, row["path"], row["base_sha256"]):
                obsolete[row["id"]] = f"The base file {row['path']} changed after this draft was prepared."
        if row.get("watch_id") and row.get("revision"):
            for field, expected in (("source_path", row.get("source_hash") or row["revision"]),
                                    ("sample_path", row.get("sample_hash"))):
                if row.get(field) and expected:
                    paths[row[field]] = expected
    for path, expected in paths.items():
        if changed(project, path, expected):
            return f"The project file {path} changed after this work was prepared. Run a fresh experiment before applying its changes.", {}
    return None, obsolete


def pending_decisions(store, run):
    rows = store.items("approval", run_id=run["id"])
    if any(row.get("applying") or row["status"] not in {"pending", "stale", "superseded"} for row in rows):
        return None
    return [row for row in rows if row["status"] == "pending"]


def retire(store, run, reason, rows, stamp):
    for row in rows:
        store.update("approval", row["id"], status="stale", description=reason, decided_at=stamp)
    store.update("run", run["id"], touch=False, proactive_outdated=reason)
    chat = store.get("chat", run["chat_id"])
    if chat.get("latest_result_id") == run["id"]:
        store.update("chat", chat["id"], touch=False, latest_result_id=None)
    return_digest.retire_items(store, {run["id"], *(row["id"] for row in rows)})
    pattern = run.get("experiment_pattern") or {}
    if target := pattern.get("target"):
        watch = store.get("watch", run["watch_id"])
        rules = dict(watch.get("learned_checks", {}))
        rule = rules.get(target, {})
        if rule.get("decision") == "pending" and rule.get("chat_id") == chat["id"]:
            del rules[target]
            store.update("watch", watch["id"], touch=False, learned_checks=rules)


async def review(store, identifier, stamp):
    run = store.get("run", identifier)
    store.update("run", identifier, touch=False, proactive_checked_at=stamp)
    sensor = store.get("run", run.get("source_run_id") or identifier)
    watch = store.get("watch", run["watch_id"])
    chat = store.get("chat", run["chat_id"])
    if not unattended(store, run, sensor, watch, chat):
        return
    rows = pending_decisions(store, run)
    if rows is None:
        return
    reason = revision_reason(sensor, watch)
    project = store.get("project", run["project_id"])
    obsolete = {}
    local = not run.get("github_work") and sensor.get("provider") != "github-inbox"
    if not reason and run.get("github_work") == "issue_fix" and sensor.get("repository"):
        from .pr_checks import checkout_matches
        local = await asyncio.to_thread(checkout_matches, project, watch, sensor["repository"])
    if not reason and local:
        inputs = store.setting("experiment-inputs:" + identifier, {})
        evidence = rows
        if sensor["id"] != run["id"] and watch.get("kind") in {"local", "github_release"}:
            evidence = rows + [row for row in store.items("approval", run_id=sensor["id"])
                               if row.get("kind") != "file_edit" and row.get("watch_id") == watch["id"]
                               and row.get("revision") == sensor.get("revision")]
        reason, obsolete = await asyncio.to_thread(local_evidence, project, run, evidence, inputs)
    for row in rows:
        if row.get("followup_watch") and not reason:
            source = row["followup_watch"].get("source") or {}
            repository = row.get("value", {}).get("repository")
            if repository and any(w.get("kind") == "github_release" and w.get("repository") == repository
                                  for w in store.items("watch", project_id=project["id"])):
                obsolete[row["id"]] = "A release watch already exists for this repository."
            elif source.get("sha256") and await asyncio.to_thread(changed, project, source.get("path"), source["sha256"]):
                obsolete[row["id"]] = "The project document cited by this watch proposal changed."
    if obsolete and rows and all(row["id"] in obsolete for row in rows) and not run.get("experiment"):
        reason = next(iter(obsolete.values())) if len(rows) == 1 else "The pending proposals from this run are outdated."
    if not reason and not obsolete:
        return
    with store.transaction():
        current = store.get("run", identifier)
        if (current != {**run, "proactive_checked_at": stamp} or store.get("project", project["id"])["path"] != project["path"]
                or store.get("watch", watch["id"]) != watch or pending_decisions(store, current) != rows
                or not unattended(store, current, store.get("run", sensor["id"]), watch, store.get("chat", chat["id"]))):
            return
        if reason:
            retire(store, current, reason, rows, stamp)
        else:
            return_digest.retire_items(store, set(obsolete))
            for aid, why in obsolete.items():
                store.update("approval", aid, status="stale", description=why, decided_at=stamp)


async def refresh(store, stamp):
    cutoff = (datetime.fromisoformat(stamp) - timedelta(minutes=10)).isoformat(timespec="milliseconds")
    rows = store.db.execute("""
        SELECT r.id FROM objects r JOIN objects c ON c.kind='chat' AND c.id=json_extract(r.data,'$.chat_id')
        WHERE r.kind='run' AND json_extract(r.data,'$.origin')='watch'
          AND json_extract(r.data,'$.watch_id') IS NOT NULL AND json_extract(c.data,'$.origin')='watch'
          AND NOT coalesce(json_extract(c.data,'$.archived'),0)
          AND json_extract(r.data,'$.status') IN ('completed','blocked','failed','interrupted')
          AND json_extract(r.data,'$.proactive_outdated') IS NULL
          AND coalesce(json_extract(r.data,'$.proactive_checked_at'),'')<=?
          AND (json_extract(c.data,'$.latest_result_id')=r.id OR json_extract(r.data,'$.experiment') OR EXISTS (
            SELECT 1 FROM objects a WHERE a.kind='approval' AND json_extract(a.data,'$.run_id')=r.id
            AND json_extract(a.data,'$.status')='pending'))
        ORDER BY coalesce(json_extract(r.data,'$.proactive_checked_at'),''),r.seq LIMIT 16
    """, (cutoff,)).fetchall()
    for identifier, in rows:
        try:
            await review(store, identifier, stamp)
        except Problem as exc:
            if exc.status not in (404, 410):
                raise
