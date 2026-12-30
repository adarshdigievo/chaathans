"""Calendar schedules enqueue the same native-agent runs as source watches."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter

from . import notebook_pages, watch_chats
from .orchestration import queue_watch, schedule_web_research
from .store import Problem, now


def next_occurrence(expression, zone, after):
    if len((expression or "").split()) != 5:
        raise Problem(
            422, "Use five cron fields: minute, hour, day, month and weekday."
        )
    try:
        start = after.astimezone(ZoneInfo(zone))
        due = croniter(expression, start, max_years_between_matches=10).get_next(
            datetime
        )
    except (ValueError, KeyError, ZoneInfoNotFoundError) as exc:
        raise Problem(422, "Choose a valid cron schedule and IANA timezone.") from exc
    return due.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def create(store, request, project):
    if not request.prompt or not request.cron:
        raise Problem(422, "Enter the instruction and its cron schedule.")
    due = next_occurrence(request.cron, request.timezone, datetime.now(timezone.utc))
    target = request.notebook_target.model_dump() if request.notebook_target else None
    if target:
        notebook_pages.target_label(store, target, project.get("id"))
    return store.add(
        "watch",
        kind="schedule",
        name=request.name or request.prompt[:65],
        project_id=project.get("id"),
        **({"chat_id": request.chat_id, "context_through_seq": store.db.execute(
            "SELECT coalesce(max(seq),0) FROM objects"
        ).fetchone()[0]} if request.chat_id else {}),
        cron=request.cron,
        timezone=request.timezone,
        prompt=request.prompt,
        web_research=request.web_research if request.web_research is not None else bool(request.chat_id),
        notebook_target=target,
        enabled=True,
        path=None,
        interval_seconds=None,
        last_status="scheduled",
        last_checked_at=None,
        next_check_at=due,
    )


def update(store, watch, changes):
    if changes.get("enabled") and watch.get("chat_id"):
        watch_chats.result_chat(store, watch)
    if changes.get("notebook_target"):
        notebook_pages.target_label(store, changes["notebook_target"], watch["project_id"])
    if "interval_seconds" in changes:
        raise Problem(422, "Use a cron schedule for a scheduled instruction.")
    if (changes.get("cron", watch["cron"]) != watch["cron"]
            or changes.get("timezone", watch["timezone"]) != watch["timezone"]
            or (changes.get("enabled") and not watch["enabled"])):
        changes["next_check_at"] = next_occurrence(
            changes.get("cron", watch["cron"]), changes.get("timezone", watch["timezone"]),
            datetime.now(timezone.utc),
        )
    if "prompt" in changes and watch["name"] == watch["prompt"][:65]:
        changes.setdefault("name", changes["prompt"][:65])
    chat = watch_chats.result_chat(store, watch) if "name" in changes and not watch.get("chat_id") else None
    with store.transaction():
        if chat and chat["title"] == watch["name"]:
            store.update("chat", chat["id"], title=changes["name"])
        return store.update("watch", watch["id"], **changes)


def retire_results(store, watch):
    rows = store.db.execute("""
        SELECT id,json_extract(data,'$.chat_id'),json_extract(data,'$.status')
        FROM objects WHERE kind='run' AND json_extract(data,'$.watch_id')=?
    """, (watch["id"],)).fetchall()
    if any(status in {"running", "waiting", "starting", "cancelling"} for _, _, status in rows):
        raise Problem(409, "Finish or stop the active schedule run, then remove the schedule.")
    for identifier, _, status in rows:
        if status == "queued":
            summary = "Queued run cancelled when its schedule was removed."
            store.update("run", identifier, status="cancelled", finished_at=now(), summary=summary)
            store.event(identifier, {"type":"status", "status":"cancelled", "text":summary})
    if watch.get("chat_id"):
        return
    chat_ids = {chat_id for _, chat_id, _ in rows if chat_id}
    if watch.get("schedule_chat_id"):
        chat_ids.add(watch["schedule_chat_id"])
    for chat_id in chat_ids:
        # Keep a chat visible when the user continued the conversation, moved it,
        # or still has a decision, reminder, or independent run to attend to.
        store.db.execute("""
            UPDATE objects SET data=json_set(data,'$.archived',json('true'),'$.updated_at',?)
            WHERE kind='chat' AND id=? AND json_extract(data,'$.origin')='watch'
              AND json_extract(data,'$.project_id')=?
              AND NOT EXISTS (
                SELECT 1 FROM objects child WHERE json_extract(child.data,'$.chat_id')=? AND (
                  (child.kind='message' AND json_extract(child.data,'$.role')='user') OR
                  (child.kind='approval' AND json_extract(child.data,'$.status') IN ('pending','unconfirmed','applying')) OR
                  (child.kind='visual_reminder' AND json_extract(child.data,'$.status')='scheduled') OR
                  (child.kind='run' AND json_extract(child.data,'$.status') IN ('queued','running','waiting'))
                )
              )
        """, (now(), chat_id, watch["project_id"], chat_id))


def same_instruction(run, watch):
    return (watch.get("kind") == "schedule" and run.get("assignment") == watch.get("prompt")
            and run.get("notebook_target") == watch.get("notebook_target")
            and run.get("web_research", bool(run.get("schedule_owner_chat_id"))) == schedule_web_research(watch))


# Give unattended runs up to two hours of backoff without holding an agent slot.
NETWORK_RETRY_MINUTES = (1, 2, 4, 8) + (15,) * 7


def add_report_actions(store, watches, runs, *, summary):
    by_id = {w["id"]: w for w in watches if w.get("kind") == "schedule" and w.get("last_run_id")}
    if not by_id:
        return
    for run in runs:
        if run.get("watch_kind") != "schedule" or run.get("review_of") or run.get("tonight_id"):
            continue
        watch = by_id.get(run.get("watch_id"))
        if not watch or watch["last_run_id"] != run.get("source_run_id"):
            continue
        recovered = run.get("status") == "completed" and run.get("owner_retried") and not run.get("revision_of")
        if not recovered and run.get("status") not in {"failed", "blocked", "interrupted", "cancelled"}:
            continue
        report = store.get("run", run["id"]) if summary else run
        if not same_instruction(report, watch):
            continue
        if recovered:
            watch.setdefault("current_recovered_report_ids", []).append(run["id"])
        elif not report.get("revision_of") or current_report_watch(store, report):
            watch.setdefault("retryable_report_ids", []).append(run["id"])


def needs_report_check(run):
    # Revisions have their own IDs, so check the original writer even
    # when the revision itself has never been retried.
    return run.get("watch_kind") == "schedule" and bool(run.get("owner_retried") or run.get("revision_of"))


def current_report_watch(store, run, *, retry=False):
    """Return the schedule only while this occurrence still owns its report."""
    if not run.get("watch_id") or not run.get("source_run_id"):
        return None
    try:
        watch = store.get("watch", run["watch_id"])
        if (watch.get("kind") != "schedule" or watch.get("last_run_id") != run["source_run_id"]
                or ((retry or run.get("owner_retried")) and not same_instruction(run, watch))
                or watch.get("project_id") != run.get("project_id")
                or watch.get("chat_id") != run.get("schedule_owner_chat_id")):
            return None
        # A project schedule can acquire a replacement chat without a new occurrence.
        chat = watch_chats.result_chat(store, watch)
        if not chat or chat["id"] != run.get("chat_id"):
            return None
        if run.get("revision_of"):
            writer = store.get("run", run["revision_of"])
            if (writer["status"] != "completed" or not writer.get("final_message_id")
                    or writer.get("revision_run_id") != run["id"]
                    or (writer.get("owner_retried") and not same_instruction(writer, watch))
                    or any(writer.get(k) != run.get(k) for k in ("chat_id", "watch_id", "source_run_id"))):
                return None
    except Problem as exc:
        if exc.status in {404, 409, 410}:
            return None
        raise
    return watch


def defer_offline(store, run):
    if (run.get("provider") != "copilot" or run.get("watch_kind") != "schedule"
            or not run.get("source_run_id") or run.get("manual_trigger") or run.get("owner_retried")
            or run.get("requested_schedule") or run.get("revision_of") or run.get("tonight_id")):
        return False
    attempt = run.get("network_retries", 0)
    if attempt >= len(NETWORK_RETRY_MINUTES):
        return False
    minutes = NETWORK_RETRY_MINUTES[attempt]
    retry = datetime.fromisoformat(now()) + timedelta(minutes=minutes)
    text = f"Copilot could not reach GitHub. Retrying in {minutes} minute{'s' if minutes != 1 else ''}."
    with store.transaction():
        if store.get("run", run["id"]).get("stop_requested"):
            return False
        store.update("run", run["id"], status="queued", started_at=None, summary=text,
                     network_retry_at=retry.isoformat(timespec="milliseconds"), network_retries=attempt + 1)
        store.event(run["id"], {"type": "queued", "text": text})
    return True


async def check(watches, watch, project, manual=False):
    store = watches.store
    stamp = now()
    slot = watch["next_check_at"]
    if not manual and slot > stamp:
        return {"status": "scheduled", "watch": watch}
    due = next_occurrence(
        watch["cron"], watch["timezone"], datetime.fromisoformat(stamp)
    )
    sources = watch.get("cue_sources") or []
    source_evidence, updates = [], {}
    changed = 0
    if sources:
        from . import project_cues
        observed, source_evidence, changed = project_cues.collect(store, project, sources, watch.get("cue_baseline"))
        source_error = "Some sources are unavailable." if any(not v["digest"] for v in observed.values()) else None
        if not manual and changed < watch["minimum_changed"]:
            saved = store.update("watch", watch["id"], last_checked_at=stamp, next_check_at=due,
                                 last_status="unchanged" if not changed else "below threshold",
                                 last_error=source_error)
            return {"status": saved["last_status"], "watch": saved}
        updates["cue_baseline"] = observed
        updates["last_error"] = source_error
        if watch.get("last_run_id"):
            source_evidence.append({"kind":"source","title":"Previous observation","content":"Previous local report: "+watch["last_run_id"]})
    # A second click can reuse the current worker only if its recorded inputs still match.
    if watch.get("last_run_id") and not changed:
        active = watch_chats.latest_assessment(store, watch)
        if (active and same_instruction(active, watch)
                and active["status"] in ({"queued", "running", "waiting"} if manual else {"queued"})):
            # Do not resubmit a pending instruction for every missed tick, or on a double click.
            # A manual check must not consume the next automatic slot.
            if manual and active["status"] == "queued" and not active.get("requested_schedule"):
                active = store.update("run", active["id"], requested_schedule=True,
                                      **({"network_retry_at": None, "summary": ""} if active.get("network_retry_at") else {}))
                store.event(active["id"], {"type": "queued", "text": "You requested the queued instruction."})
            elif not manual:
                watch = store.update("watch", watch["id"], last_checked_at=stamp, next_check_at=due,
                                     last_status="already queued")
            return {"status": active["status"], "watch": watch, "chat_id": active["chat_id"], "agent_run": active}
    with store.transaction():
        # A delayed host runs the overdue instruction once, then advances from now.
        chat = watch_chats.ensure(store, watch)
        event = {
            "kind": "schedule",
            "title": "Requested instruction" if manual else "Scheduled instruction",
            "content": watch["prompt"],
        }
        if not manual and next_occurrence(watch["cron"], watch["timezone"], datetime.fromisoformat(slot)) <= stamp:
            source_evidence.append({
                "kind": "coverage", "title": "Schedule catch-up",
                "content": f"The earliest due slot was {slot}. One run covers the missed slots through {stamp}.",
            })
        occurrence = datetime.fromisoformat(stamp if manual else slot).astimezone(ZoneInfo(watch["timezone"]))
        label = occurrence.isoformat(sep=" ", timespec="milliseconds" if manual else "minutes")
        sensor = store.add(
            "run",
            project_id=project.get("id"),
            chat_id=chat["id"],
            watch_id=watch["id"],
            watch_name=watch["name"],
            origin="watch",
            title=f"{watch['name']} · {label}",
            status="completed",
            outcome="triggered",
            manual_trigger=manual,
            started_at=stamp,
            finished_at=stamp,
            summary=watch["prompt"],
            evidence=[event, *source_evidence],
            revision=stamp if manual else slot,
        )
        store.add(
            "message",
            chat_id=chat["id"],
            run_id=sensor["id"],
            role="system",
            content=watch["prompt"],
        )
        store.event(
            sensor["id"],
            {"type": "schedule", "text": watch["cron"] + " · " + watch["timezone"]},
        )
        agent = queue_watch(store, watch, sensor, requested_schedule=manual)
        watch = store.update(
            "watch",
            watch["id"],
            last_checked_at=stamp,
            next_check_at=slot if manual else due,
            last_status="queued" if agent else "paused",
            last_run_id=sensor["id"],
            schedule_chat_id=chat["id"],
            **updates,
        )
    return {
        "status": watch["last_status"],
        "watch": watch,
        "chat_id": chat["id"],
        "run": sensor,
        "agent_run": agent,
    }
