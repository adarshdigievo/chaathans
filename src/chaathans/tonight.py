"""Bounded, owner-scheduled work on this host's existing background queue."""

import json
import socket
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Request
from pydantic import Field

from . import goals, orchestration, suggestions
from .experiment_results import OPTIONAL_FILE_REVIEW
from .models import ChatCreate, Input, Short
from .store import Problem, now
from .suggestion_planner import background_used


class TonightCreate(Input):
    instruction: str = Field(min_length=1, max_length=8000)
    digest_instruction: str = Field(default="", max_length=2000)
    project_id: Short | None = None
    chat_id: Short | None = None
    starts_at: Short | None = None
    ends_at: Short
    keep_awake: bool = False
    quiet: bool = False
    request_id: Short | None = None


def instant(value):
    try:
        dt = datetime.fromisoformat(value)
        if dt.utcoffset() is None:
            raise ValueError
        return dt.astimezone(UTC)
    except (TypeError, ValueError, OverflowError) as exc:
        raise Problem(422, "Choose a date and time with a timezone.") from exc


def timestamp(value):
    return value.astimezone(UTC).isoformat(timespec="milliseconds")


def availability_changes(prefs, changes):
    changes = dict(changes)
    if "evening_reminder_timezone" in changes:
        try:
            ZoneInfo(changes["evening_reminder_timezone"])
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise Problem(422, "Choose a valid timezone for the evening reminder.") from exc
    if not {"availability", "availability_until"}.intersection(changes):
        return changes
    mode = changes.get("availability", prefs["availability"])
    if mode not in {"available", "sleeping"}:
        raise Problem(422, "Choose Available or Quiet.")
    if mode == "available":
        changes["availability_until"] = None
        return changes
    current = instant(now())
    end = (
        instant(changes["availability_until"])
        if changes.get("availability_until")
        else current + timedelta(hours=8)
    )
    if not current < end <= current + timedelta(days=7):
        raise Problem(422, "Choose a quiet period ending within the next seven days.")
    changes["availability_until"] = timestamp(end)
    return changes


def schedule(plan):
    """Feed the same instruction and chat context into the existing schedule runner."""
    digest = (
        plan["digest_instruction"]
        or "Summarize what you verified, any unfinished work and decisions I need to make."
    )
    return {
        "id": plan["id"],
        "kind": "schedule",
        "name": plan["title"],
        "project_id": plan["project_id"],
        "chat_id": plan["chat_id"],
        "context_through_seq": plan["context_through_seq"],
        "web_research": True,
        "prompt": f"{plan['instruction']}\n\nFinish by {plan['ends_at']}. In your final report, follow these instructions:\n{digest}",
    }


def create(host, request, desktop):
    store = host.store
    if request.keep_awake and not desktop:
        raise Problem(403, "Use the desktop app to keep this computer awake.")
    instruction = request.instruction.strip()
    if not instruction:
        raise Problem(422, "Enter an instruction for the agent.")
    with store.transaction():
        if request.request_id:
            prior = store.items("tonight", request_id=request.request_id)
            if prior:
                if prior[0].get("request_signature") != orchestration.fingerprint(request.model_dump()):
                    raise Problem(409, "This request already created a different plan.")
                return describe(store, prior[0])
        current = instant(now())
        start = instant(request.starts_at) if request.starts_at else current
        end = instant(request.ends_at)
        if (
            end <= current
            or end <= start
            or end - start > timedelta(days=1)
            or start > current + timedelta(days=7)
        ):
            raise Problem(
                422,
                "Choose a window of up to 24 hours that ends in the future and starts within seven days.",
            )
        chat = store.get("chat", request.chat_id) if request.chat_id else None
        project_id = request.project_id or (chat or {}).get("project_id")
        if project_id:
            store.get("project", project_id)
        if chat and (chat.get("archived") or chat.get("project_id") != project_id):
            raise Problem(409, "Choose an active chat in the selected project.")
        title = orchestration.turn_title(instruction, "Tonight")
        if not chat:
            values = ChatCreate(title=title, project_id=project_id).model_dump()
            chat = store.add("chat", **values, archived=False, origin="user", author="You")
        plan = store.add(
            "tonight",
            title=title,
            instruction=instruction,
            digest_instruction=request.digest_instruction.strip(),
            chat_id=chat["id"],
            project_id=project_id,
            starts_at=timestamp(start),
            ends_at=timestamp(end),
            keep_awake=request.keep_awake,
            quiet=request.quiet,
            status="scheduled",
            summary="",
            run_id=None,
            request_id=request.request_id,
            request_signature=orchestration.fingerprint(request.model_dump()),
            context_through_seq=store.db.execute("SELECT coalesce(max(seq),0) FROM objects").fetchone()[0],
        )
        store.add("message", chat_id=chat["id"], role="user", content=instruction, tonight_id=plan["id"])
        store.update("chat", chat["id"])
    host.wake.set()
    return describe(store, plan)


def describe(store, plan):
    data = {
        key: value
        for key, value in plan.items()
        if key not in {"context_through_seq", "request_signature", "request_id"}
    }
    run_id = plan.get("run_id")
    reviews = automatic_reviews(store, run_id) if run_id else []
    states = {row["status"] for row in reviews}
    data["pending_reviews"] = sum(row["status"] in goals.BUSY for row in reviews)
    data["total_reviews"] = len(reviews)
    data["review_status"] = next(
        (state for state in ("waiting", "running", "queued") if state in states), None
    )
    if reviews and not data["review_status"]:
        if states.intersection({"failed", "interrupted", "blocked"}):
            data["review_status"] = "failed"
        elif "cancelled" in states:
            data["review_status"] = "cancelled"
        else:
            data["review_status"] = "completed"
    if run_id:
        run = store.get("run", run_id)
        if plan["status"] == "queued":
            data["status"] = run["status"]
            if run.get("question"):
                data["summary"] = run["question"].get("message") or "The agent has a question."
            elif run["status"] == "queued":
                data["summary"] = queue_reason(store, run)
        data["started_at"] = run.get("started_at")
        data["delayed"] = False
        if run.get("started_at"):
            data["delayed"] = instant(run["started_at"]) - instant(plan["starts_at"]) >= timedelta(
                minutes=1
            )
        approvals = store.db.execute(
            f"""SELECT a.id FROM objects a WHERE a.kind='approval' AND
            (json_extract(a.data,'$.run_id')=? OR (? AND json_extract(a.data,'$.chat_id')=?))
            AND (json_extract(a.data,'$.status')='pending' OR
                 (json_extract(a.data,'$.status')='unconfirmed' AND json_extract(a.data,'$.tool')='draft_git_action'
                  AND json_extract(a.data,'$.value.action')='push'))
            AND NOT {OPTIONAL_FILE_REVIEW}
            ORDER BY a.seq""",
            (run_id, data["status"] == "queued", plan["chat_id"]),
        ).fetchall()
    else:
        approvals = []
    data["pending_approvals"] = len(approvals)
    data["pending_approval_id"] = approvals[0][0] if approvals else None
    return data


def automatic_reviews(store, writer_id):
    rows = store.db.execute(
        """SELECT id,json_extract(data,'$.status') FROM objects WHERE kind='run'
        AND json_extract(data,'$.review_of')=? AND json_extract(data,'$.auto_review')=1
        AND json_extract(data,'$.ends_at') IS NOT NULL ORDER BY seq""",
        (writer_id,),
    )
    return [{"id": identifier, "status": status} for identifier, status in rows]


def queue_reason(store, run):
    if goals.has_work(store, "approval", run["chat_id"], goals.DECISIONS):
        return "Review the pending decision in this chat."
    if goals.has_work(store, "run", run["chat_id"], {"waiting"}):
        return "The agent is waiting for an answer in this chat."
    limit = store.setting("preferences", {}).get("background_daily_limit", 0)
    if limit and background_used(store, now()[:10]) >= limit and not run.get("started_at"):
        return "The daily background limit has been reached."
    return "Waiting for an available background slot."


def activate(host, plan, stamp):
    store = host.store
    evidence = [{"kind": "request", "title": "Tonight plan", "content": plan["instruction"]}]
    delayed = (instant(stamp) - instant(plan["starts_at"])).total_seconds() >= 60
    if delayed:
        evidence.append(
            {
                "kind": "coverage",
                "title": "Delayed start",
                "content": f"Due {plan['starts_at']}. Queued {stamp}.",
            }
        )
    with store.transaction():
        sensor = store.add(
            "run",
            chat_id=plan["chat_id"],
            project_id=plan["project_id"],
            origin="watch",
            title="Tonight schedule triggered",
            status="completed",
            summary="Tonight plan became due.",
            started_at=stamp,
            finished_at=stamp,
            outcome="triggered",
            evidence=evidence,
        )
        run = orchestration.queue_watch(store, schedule(plan), sensor, requested_schedule=True)
        store.update(
            "run",
            run["id"],
            title=plan["title"],
            tonight_id=plan["id"],
            ends_at=plan["ends_at"],
            touch=False,
        )
        store.update("tonight", plan["id"], status="queued", run_id=run["id"], queued_at=stamp)
        if plan["quiet"] and plan["ends_at"] > now():
            prefs = host.preferences()
            if prefs["availability"] != "sleeping" or prefs["availability_until"] < plan["ends_at"]:
                # Keep a sub-second window closing during this transaction from stopping the scheduler.
                try:
                    host.preferences_update(
                        {"availability": "sleeping", "availability_until": plan["ends_at"]}
                    )
                except Problem as exc:
                    if exc.status != 422 or plan["ends_at"] > now():
                        raise


def settled(store, run):
    plan = store.get("tonight", run["tonight_id"])
    if plan["status"] == "queued":
        store.update(
            "tonight",
            plan["id"],
            status=run["status"],
            summary=run["summary"],
            finished_at=run["finished_at"],
        )
    store.update("chat", run["chat_id"], latest_result_id=run["id"])


def stop(host, plan, status, reason):
    store = host.store
    if plan["status"] not in {"scheduled", "queued"}:
        if plan["run_id"]:
            for review in automatic_reviews(store, plan["run_id"]):
                if review["status"] in goals.BUSY:
                    host.cancel(review["id"])
        return describe(store, plan)
    with store.transaction():
        pending = []
        if plan["run_id"]:
            run = store.get("run", plan["run_id"])
            pending = goals.mark_run_family_stopped(store, plan["chat_id"], run["id"], include_reviews=True)
            if run.get("question") and run["question"].get("message"):
                reason += " The agent asked: " + run["question"]["message"]
        else:
            run = store.add(
                "run",
                origin="watch",
                tonight_id=plan["id"],
                chat_id=plan["chat_id"],
                project_id=plan["project_id"],
                title=plan["title"],
                schedule_owner_chat_id=plan["chat_id"],
                status="cancelled",
                started_at=None,
                finished_at=now(),
                summary=reason,
                evidence=[],
            )
        store.update(
            "tonight", plan["id"], status=status, summary=reason, run_id=run["id"], finished_at=now()
        )
        if not pending:
            msg = store.add(
                "message", role="assistant", chat_id=plan["chat_id"], run_id=run["id"], content=reason
            )
            store.update("run", run["id"], final_message_id=msg["id"])
            store.update("chat", plan["chat_id"], latest_result_id=run["id"])
    goals.cancel_marked(host, pending)
    return describe(store, store.get("tonight", plan["id"]))


def tick(host, stamp):
    store = host.store
    rows = store.db.execute(
        """SELECT data FROM objects WHERE kind='tonight' AND
        ((json_extract(data,'$.status')='scheduled' AND json_extract(data,'$.starts_at')<=?) OR
         (json_extract(data,'$.status')='queued' AND json_extract(data,'$.ends_at')<=?)) ORDER BY seq""",
        (stamp, stamp),
    ).fetchall()
    for (raw,) in rows:
        plan = json.loads(raw)
        if stamp >= plan["ends_at"]:
            started = plan["run_id"] and store.get("run", plan["run_id"]).get("started_at")
            reason = (
                "The time window ended before the agent finished."
                if started
                else "The time window ended before the agent could start. No work ran."
            )
            stop(host, plan, "expired", reason)
        else:
            activate(host, plan, stamp)
    # A writer can finish just before the deadline and leave an automatic reviewer running.
    for (identifier,) in store.db.execute(
        """SELECT id FROM objects WHERE kind='run' AND json_extract(data,'$.ends_at')<=?
        AND json_extract(data,'$.status') IN ('queued','running','waiting') AND NOT coalesce(json_extract(data,'$.stop_requested'),0)""",
        (stamp,),
    ).fetchall():
        host.cancel(identifier)


def awake_until(store, stamp):
    row = store.db.execute(
        """SELECT max(json_extract(p.data,'$.ends_at')) FROM objects p JOIN objects r
        ON r.kind='run' AND r.id=json_extract(p.data,'$.run_id') WHERE p.kind='tonight'
        AND json_extract(p.data,'$.status')='queued' AND json_extract(p.data,'$.keep_awake')=1
        AND json_extract(p.data,'$.ends_at')>? AND json_extract(r.data,'$.status')='running'
        AND NOT coalesce(json_extract(r.data,'$.stop_requested'),0) AND NOT EXISTS (SELECT 1 FROM objects a
            WHERE a.kind='approval' AND json_extract(a.data,'$.run_id')=r.id AND json_extract(a.data,'$.status') IN ('pending','unconfirmed'))""",
        (stamp,),
    ).fetchone()
    return row[0]


def evening_notice(store, prefs, current):
    if not prefs.get("evening_reminder_enabled") or prefs["availability"] == "sleeping":
        return None
    local = current.astimezone(ZoneInfo(prefs["evening_reminder_timezone"]))
    hour, minute = map(int, prefs["evening_reminder_time"].split(":"))
    scheduled = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local < scheduled:
        scheduled -= timedelta(days=1)
    # Skip stale nudges when the laptop next opens in the morning.
    if not timedelta(0) <= local - scheduled < timedelta(hours=2):
        return None
    if store.db.execute(
        """SELECT 1 FROM objects WHERE kind='tonight' AND json_extract(data,'$.ends_at')>?
             AND json_extract(data,'$.starts_at')<? AND json_extract(data,'$.status')!='cancelled' LIMIT 1""",
        (timestamp(scheduled), timestamp(scheduled + timedelta(hours=12))),
    ).fetchone():
        return None
    if not suggestions.pending(store):
        return None
    return {"id": "tonight-" + scheduled.date().isoformat(), "kind": "tonight", "target": "tonight"}


def register_routes(app, host, from_desktop):
    @app.get("/api/tonight")
    async def list_plans():
        store = host().store
        return {
            "host": socket.gethostname(),
            "plans": [describe(store, plan) for plan in reversed(store.items("tonight"))],
        }

    @app.post("/api/tonight", status_code=201)
    async def create_plan(body: TonightCreate, request: Request):
        return create(host(), body, from_desktop(request))

    @app.post("/api/tonight/{identifier}/cancel")
    async def cancel_plan(identifier: str):
        owner = host()
        return stop(owner, owner.store.get("tonight", identifier), "cancelled", "You cancelled this plan.")
