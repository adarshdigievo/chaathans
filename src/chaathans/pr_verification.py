"""Resume a requested PR check in its original chat when its runner becomes available."""

import hashlib
import json
import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import PureWindowsPath

from . import pr_review
from .store import Problem, now


def _after(stamp, seconds):
    return (datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _pending(store, run_id):
    return store.db.execute("""
        SELECT count(*) FROM objects WHERE kind='review_check' AND json_extract(data,'$.run_id')=?
        AND json_extract(data,'$.next_at') IS NOT NULL
    """, (run_id,)).fetchone()[0]


def record(store, writer, sensor, arguments, result):
    """Only persist deferred work. Repeating a tool call must not enqueue a duplicate."""
    key = json.dumps([writer["id"], sensor["revision"], arguments], sort_keys=True, separators=(",", ":"))
    identifier = hashlib.sha256(key.encode()).hexdigest()
    with nullcontext() if store.db.in_transaction else store.transaction():
        existing = store.db.execute("SELECT id FROM objects WHERE kind='review_check' AND id=?", (identifier,)).fetchone()
        if result.get("retryable") is True:
            if existing:
                return
            watch = store.get("watch", writer.get("pr_test_watch_id") or writer["watch_id"])
            store.add("review_check", identifier=identifier, run_id=writer["id"], chat_id=writer["chat_id"],
                      project_id=writer["project_id"], sensor_id=sensor["id"], revision=sensor["revision"],
                      watch_id=watch["id"], account=watch["account"].casefold(),
                      repository=sensor["repository"], number=sensor["subject_number"],
                      arguments=arguments, next_at=_after(now(), 60), attempts=0)
            store.event(writer["id"], {"type": "notice", "text": "Verification is waiting. Chaathans will retry this check on the same PR revision."})
        elif existing:
            store.remove("review_check", identifier)
        else:
            return
        store.update("run", writer["id"], pending_verification=_pending(store, writer["id"]), touch=False)


def _context(store, job):
    writer = store.get("run", job["run_id"])
    source_kind = "github_feedback_source" if writer.get("github_feedback_approval_id") else "run"
    sensor = store.get(source_kind, job["sensor_id"])
    chat = store.get("chat", job["chat_id"])
    watch = pr_review.active_maintainer_watch(store, writer)
    configured_feedback = (writer.get("github_work") == "feedback_fix" and writer.get("pr_check_grant")
                           and job["arguments"] == {"runner": "configured"})
    private_review = writer.get("github_feedback_approval_id") and pr_review.tests_available(writer, sensor)
    watched_review = writer.get("origin") == "watch" and (writer.get("github_work") == "pr_review" or configured_feedback)
    if (not (private_review or watched_review)
            or writer.get("source_run_id") != sensor["id"] or sensor.get("revision") != job["revision"]
            or sensor.get("github_resolved") or chat.get("archived") or writer.get("stop_requested")
            or not watch or watch["id"] != job["watch_id"] or sensor.get("watch_id") != job["watch_id"]
            or str(watch.get("account")).casefold() != job["account"]
            or sensor.get("repository") != job["repository"] or sensor.get("subject_number") != job["number"]
            or (watch.get("repository") and watch["repository"].casefold() != job["repository"].casefold())
            or (watch.get("organization") and watch["organization"].casefold() != job["repository"].split("/")[0].casefold())
            or not all(row.get("project_id") == job["project_id"] for row in (chat, writer, sensor, watch))
            or not all(row.get("chat_id") == chat["id"] for row in (writer, sensor))):
        return None
    return writer


def _finish(store, job, result=None):
    with store.transaction():
        store.remove("review_check", job["id"])
        try:
            writer = store.get("run", job["run_id"])
        except Problem:
            return
        store.update("run", writer["id"], pending_verification=_pending(store, writer["id"]), touch=False)
        if result is None:
            return
        outcome = result.get("outcome", "incomplete")
        # Command output belongs in the inspector. Only the verified status goes in the timeline.
        label = {"passed": "passed", "failed": "failed", "obsolete": "is no longer applicable"}.get(outcome, "could not be completed")
        selected = job["arguments"]
        command = selected.get("argv", [])
        if command:
            program = PureWindowsPath(command[0]).name
            name = f"Project check (`{program}`)" if re.fullmatch(r"[A-Za-z0-9_.+-]{1,64}", program) else "Project check"
        else:
            name = "Configured project check" if selected.get("runner") == "configured" else "Project check"
        text = f"{name} {label} at commit `{job['revision'][:12]}`."
        if result.get("command_required"):
            text += " The saved request specified test targets without a command. Ask the reviewer to select the project's command."
            source_kind = "github_feedback_source" if writer.get("github_feedback_approval_id") else "run"
            for kind, run_id in (("run", writer["id"]), (source_kind, job["sensor_id"])):
                run = store.get(kind, run_id)
                for entry in run.get("evidence", []):
                    if (entry.get("source") == "pr_project_check" and entry.get("revision") == job["revision"]
                            and entry.get("selection") == selected and entry.get("retryable")):
                        entry.pop("retryable")
                        entry["content"] += "\n" + text
                        store.update(kind, run_id, evidence=run["evidence"], touch=False)
                        break
        store.add("message", chat_id=job["chat_id"], run_id=None, role="system", content=text)
        store.event(writer["id"], {"type": "notice", "text": text})
        store.update("chat", job["chat_id"])


async def refresh(store, stamp):
    # The host holds an exclusive workspace lock. Scheduling the next attempt before I/O
    # lets a restarted host recover an interrupted check without immediately repeating it.
    rows = store.db.execute("""
        SELECT id FROM objects WHERE kind='review_check' AND json_extract(data,'$.next_at')<=?
        ORDER BY json_extract(data,'$.next_at'),seq LIMIT 2
    """, (stamp,)).fetchall()
    for row in rows:
        try:
            job = store.get("review_check", row[0])
        except Problem:
            continue
        if job["next_at"] > stamp:
            continue
        try:
            writer = _context(store, job)
        except Problem:
            writer = None
        if not writer or writer["status"] not in {"completed", "running", "waiting", "starting", "queued"}:
            _finish(store, job)
            continue
        if set(job["arguments"]) == {"targets"}:
            _finish(store, job, {"outcome": "incomplete", "command_required": True})
            continue
        if writer["status"] != "completed":
            store.update("review_check", job["id"], next_at=_after(stamp, 60), touch=False)
            continue
        attempts = job["attempts"] + 1
        delay = min(1800, 60 * 2 ** min(attempts, 5))
        store.update("review_check", job["id"], attempts=attempts, next_at=_after(stamp, delay), touch=False)
        result = await pr_review.execute_selected_check(store, writer, job["arguments"], retry=True)
        # Deleting or archiving a chat while a check ran must not recreate it.
        try:
            store.get("review_check", job["id"])
        except Problem:
            continue
        try:
            active = _context(store, job)
        except Problem:
            active = None
        if not active:
            _finish(store, job)
        elif not result.get("retryable"):
            _finish(store, job, result)
