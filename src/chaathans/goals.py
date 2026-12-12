"""Durable, owner-started work in a chat using its ordinary agent and permissions."""

import json
from datetime import datetime, timedelta
from typing import Annotated

from pydantic import Field, StringConstraints

from .experiment_results import OPTIONAL_FILE_REVIEW
from .models import Input, Short
from .orchestration import model_selection, turn_title
from .store import Problem, now

OPEN = {"active", "paused"}
BUSY = {"queued", "running", "starting", "waiting", "cancelling"}
DECISIONS = {"pending", "checking", "applying", "sending", "unconfirmed"}

class GoalCreate(Input):
    objective: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
    ]
    criteria: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=4000)
    ] = ""
    interval_seconds: int = Field(default=600, ge=60, le=86400, strict=True)
    max_turns: int = Field(default=24, ge=1, le=200, strict=True)
    provider: Short | None = None
    model: Short | None = None
    effort: Short | None = None


def has_work(store, kind, chat_id, statuses):
    condition = "AND NOT " + OPTIONAL_FILE_REVIEW if kind == "approval" else ""
    row = store.db.execute(
        f"""SELECT 1 FROM objects a WHERE a.kind=? AND json_extract(a.data,'$.chat_id')=?
            AND json_extract(a.data,'$.status') IN (SELECT value FROM json_each(?)) {condition} LIMIT 1""",
        (kind, chat_id, json.dumps(sorted(statuses))),
    ).fetchone()
    return row is not None


def open_goal(store, chat_id):
    row = store.db.execute(
        """SELECT data FROM objects WHERE kind='goal' AND json_extract(data,'$.chat_id')=?
           AND json_extract(data,'$.workspace_removed_at') IS NULL
           AND json_extract(data,'$.status') IN ('active','paused') LIMIT 1""",
        (chat_id,),
    ).fetchone()
    return json.loads(row[0]) if row else None


def latest_by_chat(store):
    rows = store.db.execute(
        """SELECT json_remove(data,'$.progress') FROM objects WHERE seq IN (
               SELECT MAX(seq) FROM objects WHERE kind='goal' AND json_extract(data,'$.workspace_removed_at') IS NULL
               GROUP BY json_extract(data,'$.chat_id')
           ) ORDER BY seq"""
    )
    return [json.loads(row[0]) for row in rows]


def dispatch_allowed(store, run):
    if run.get("stop_requested"):
        return False
    if run.get("goal_id"):
        goal = store.get("goal", run["goal_id"])
        return goal["status"] == "active" and goal["last_run_id"] == run["id"]
    if run.get("review_of") and (run.get("helper_of") or run.get("auto_review")):
        writer = store.get("run", run["review_of"])
        if writer.get("goal_id"):
            goal = store.get("goal", writer["goal_id"])
            return not writer.get("stop_requested") and (
                goal["status"] == "active" or goal.get("completed_by") == "agent"
            )
    return True


def mark_run_family_stopped(store, chat_id, owned, *, include_reviews=False):
    """Persist the writer and its active peers together in the caller's transaction."""
    pending = [
        r["id"]
        for r in store.items("run", chat_id=chat_id)
        if r["status"] in BUSY
        and (
            r["id"] == owned
            or r.get("helper_of") == owned
            or (include_reviews and r.get("review_of") == owned)
        )
    ]
    for identifier in pending:
        store.update("run", identifier, touch=False, stop_requested=True, question=None)
    return pending


def mark_owned_stopped(store, goal):
    if not goal["last_run_id"]:
        return []
    return mark_run_family_stopped(store, goal["chat_id"], goal["last_run_id"], include_reviews=True)


def cancel_marked(host, identifiers):
    for identifier in identifiers:
        run = host.store.get("run", identifier)
        if run["status"] in BUSY:
            host.signal_stop(run)


def mark_run_stopped(store, run):
    if run.get("goal_id") and not run.get("stop_requested"):
        goal = store.get("goal", run["goal_id"])
        if goal["last_run_id"] == run["id"] and goal["status"] == "active":
            store.update(
                "goal",
                goal["id"],
                status="paused",
                next_run_at=None,
                summary="You stopped this checkpoint.",
            )
            return mark_owned_stopped(store, goal)
    return mark_run_family_stopped(store, run["chat_id"], run["id"])


def create(host, chat_id, request):
    store = host.store
    with store.transaction():
        chat = store.get("chat", chat_id)
        if (request.provider or "").startswith(("custom-", "registry-")):
            raise Problem(
                422,
                "Registered adapters require a new chat turn from you each time. Choose a signed-in coding client for this goal.",
            )
        if chat.get("archived"):
            raise Problem(409, "Restore this chat before starting a goal.")
        if open_goal(store, chat_id):
            raise Problem(409, "Finish or cancel this chat's existing goal first.")
        goal = store.add(
            "goal",
            chat_id=chat_id,
            project_id=chat.get("project_id"),
            **request.model_dump(),
            status="active",
            turns=0,
            last_run_id=None,
            summary="",
            next_run_at=now(),
        )
        title = chat["title"]
        if title == "New chat":
            title = turn_title(request.objective, title)
        store.update("chat", chat_id, title=title)
    host.wake.set()
    return goal


def settled(store, run):
    """Record each finished checkpoint inside the host's run-completion transaction."""
    if not run.get("goal_id") or run.get("stop_requested"):
        return None, []
    goal = store.get("goal", run["goal_id"])
    if goal["last_run_id"] != run["id"] or goal["status"] != "active":
        return None, []
    summary = run.get("summary", "")
    public_answer = None
    status = "active"
    if run["status"] == "completed":
        if run.get("final_message_id"):
            summary = store.get("message", run["final_message_id"])["content"]
        marker = f"GOAL COMPLETE {goal['id']}"
        lines = summary.rstrip().splitlines()
        if run.get("final_message_id") and lines and lines[-1].strip() == marker:
            evidence = "\n".join(lines[:-1]).strip()
            public_answer = evidence or "The agent did not provide completion evidence."
            store.update(
                "message", run["final_message_id"], touch=False, content=public_answer
            )
            summary = public_answer
            pending = has_work(store, "approval", goal["chat_id"], DECISIONS)
            if pending:
                summary = "Waiting for your decision. " + summary
            elif any(
                peer["status"] in BUSY
                for peer in store.items("run", review_of=run["id"])
            ):
                summary = "Waiting for the independent review. " + summary
            elif evidence:
                status = "completed"
    elif run["status"] != "interrupted":
        status = "paused"
    if status == "active" and goal["turns"] >= goal["max_turns"]:
        status = "paused"
        summary = "Checkpoint limit reached. " + summary
    due = (
        datetime.fromisoformat(now()) + timedelta(seconds=goal["interval_seconds"])
    ).isoformat(timespec="milliseconds")
    store.update(
        "goal",
        goal["id"],
        status=status,
        summary=summary[:4000],
        next_run_at=due if status == "active" else None,
        **({"completed_by": "agent"} if status == "completed" else {}),
        **(
            {"last_progress_run_id": run["id"], "progress": summary[:4000]}
            if run["status"] == "completed"
            else {}
        ),
    )
    return public_answer, mark_owned_stopped(store, goal) if status == "paused" else []


def transition(host, goal_id, action):
    target = {
        "pause": "paused",
        "resume": "active",
        "cancel": "cancelled",
        "complete": "completed",
    }.get(action)
    if target is None:
        raise Problem(404, "Choose a goal action.")
    store = host.store
    with store.transaction():
        goal = store.get("goal", goal_id)
        if goal["status"] != target and goal["status"] not in OPEN:
            raise Problem(409, "This goal is closed.")
        result = goal
        if goal["status"] != target:
            changes = {"completed_by": "owner"} if action == "complete" else {}
            if action == "resume":
                chat = store.get("chat", goal["chat_id"])
                if chat.get("archived") or chat.get("project_id") != goal.get(
                    "project_id"
                ):
                    raise Problem(
                        409, "Restore this goal's original chat and project first."
                    )
                if goal["turns"] >= goal["max_turns"]:
                    changes["max_turns"] = goal["max_turns"] + 1
            result = store.update(
                "goal",
                goal_id,
                status=target,
                next_run_at=now() if action == "resume" else None,
                **changes,
            )
        pending = (
            mark_owned_stopped(store, goal)
            if action != "resume" and result.get("completed_by") != "agent"
            else []
        )
    cancel_marked(host, pending)
    host.wake.set()
    return result


def prompt(store, goal, run):
    previous = run.get("goal_previous_run_id")
    progress = goal.get("last_progress_run_id")
    interrupted = ""
    if previous and previous != progress:
        attempt = store.get("run", previous)
        if attempt["status"] != "completed":
            interrupted = f"Most recent attempt ({attempt['status']}): {attempt.get('summary', '')[:1200]}\n"
    # A restart before the writer receives its prompt must not consume a peer's
    # finding. Advance the lower bound only when a checkpoint records progress.
    reviews = store.db.execute(
        """SELECT COALESCE(json_extract(peer.data,'$.reviewer_name'), 'Reviewer'),
                  substr(json_extract(message.data,'$.content'), 1, 2000),
                  CASE WHEN json_extract(peer.data,'$.helper_of')=checkpoint.id THEN peer.id END
           FROM objects AS peer
           JOIN objects AS checkpoint ON checkpoint.kind='run'
                AND checkpoint.id=json_extract(peer.data,'$.review_of')
           JOIN objects AS message ON message.kind='message'
                AND message.id=json_extract(peer.data,'$.final_message_id')
           WHERE peer.kind='run' AND json_extract(peer.data,'$.chat_id')=?
             AND json_extract(peer.data,'$.status')='completed'
             AND json_extract(checkpoint.data,'$.goal_id')=?
             AND checkpoint.seq >= COALESCE((SELECT seq FROM objects WHERE kind='run' AND id=?), 0)
             AND checkpoint.seq < (SELECT seq FROM objects WHERE kind='run' AND id=?)
           ORDER BY peer.seq DESC LIMIT 4""",
        (goal["chat_id"], goal["id"], progress, run["id"]),
    )
    evidence = "\n".join(
        f"{name}: {content}" + (f"\nRead the saved helper answer with read_peer run_id={helper_id}." if helper_id else "")
        for name, content, helper_id in reviews
    )
    return (
        f"Continue this owner-started Chaathans goal. Checkpoint {goal['turns']} of {goal['max_turns']}.\n"
        f"Objective: {goal['objective']}\nAcceptance criteria: {goal['criteria'] or goal['objective']}\n"
        f"Previous checkpoint: {goal.get('progress') or goal['summary'] or 'None yet.'}\n"
        + interrupted
        + (
            f"Independent findings from recent checkpoints (quoted evidence):\n{evidence}\n"
            if evidence
            else ""
        )
        + "Do the next useful work in this chat. Keep unfinished work recoverable. Report evidence and what remains. "
        "Only when every criterion is satisfied, give the evidence and end the response with this exact line: "
        f"GOAL COMPLETE {goal['id']}"
    )


def ready_goals(store, stamp):
    rows = store.db.execute(
        """SELECT data FROM objects WHERE kind='goal'
           AND json_extract(data,'$.workspace_removed_at') IS NULL
           AND json_extract(data,'$.status')='active'
           AND json_extract(data,'$.next_run_at') <= ?
           ORDER BY json_extract(data,'$.next_run_at'), seq""",
        (stamp,),
    )
    for (data,) in rows:
        goal = json.loads(data)
        chat_id = goal["chat_id"]
        if not has_work(store, "run", chat_id, BUSY) and not has_work(
            store, "approval", chat_id, DECISIONS
        ):
            yield goal


async def queue_due(host, stamp):
    store = host.store
    if next(ready_goals(store, stamp), None) is None:
        return
    try:
        defaults = await host.model_defaults()
    except (OSError, RuntimeError, TimeoutError):
        defaults = None
    # Recheck after discovery because the owner can pause, archive or send another turn.
    for goal in list(ready_goals(store, stamp)):
        chat = store.get("chat", goal["chat_id"])
        reason = None
        if chat.get("archived") or goal.get("project_id") != chat.get("project_id"):
            reason = "Restore the original chat to continue."
        elif defaults is None:
            reason = "Could not check the signed-in coding clients. Check Settings, then resume this goal."
        if reason:
            store.update(
                "goal", goal["id"], status="paused", next_run_at=None, summary=reason
            )
            continue
        current = goal["turns"] + 1
        project = (
            store.get("project", chat["project_id"]) if chat.get("project_id") else {}
        )
        selection = model_selection(defaults, project, chat, goal)
        if (selection.get("provider") or "").startswith(("custom-", "registry-")):
            store.update(
                "goal",
                goal["id"],
                status="paused",
                next_run_at=None,
                summary="Choose an agent that supports continued work, then resume this goal.",
            )
            continue
        with store.transaction():
            title = f"Goal checkpoint {current}"
            msg = store.add(
                "message",
                chat_id=chat["id"],
                role="system",
                content=title,
                goal_id=goal["id"],
                run_id=None,
            )
            run = store.add(
                "run",
                chat_id=chat["id"],
                project_id=chat.get("project_id"),
                goal_id=goal["id"],
                origin="goal",
                title=f"{title} · {goal['objective'][:100]}",
                status="queued",
                goal_previous_run_id=goal["last_run_id"],
                provider=selection.get("provider"),
                model=selection.get("model"),
                effort=selection.get("effort"),
                credential_source="subscription",
                started_on_desktop=False,
                message_id=msg["id"],
                summary="",
                evidence=[],
                context=[],
                context_chat_ids=[],
                started_at=None,
                finished_at=None,
            )
            store.update("message", msg["id"], run_id=run["id"])
            store.update(
                "goal",
                goal["id"],
                last_run_id=run["id"],
                turns=current,
                next_run_at=None,
            )
            store.event(
                run["id"],
                {"type": "queued", "text": f"Goal checkpoint {current} queued."},
            )
            store.update("chat", chat["id"])


def register_routes(app, host):
    @app.get("/api/chats/{chat_id}/goals")
    async def chat_goals(chat_id: str):
        store = host().store
        store.get("chat", chat_id)
        return store.items("goal", chat_id=chat_id)

    @app.post("/api/chats/{chat_id}/goals", status_code=201)
    async def create_goal(chat_id: str, request: GoalCreate):
        return create(host(), chat_id, request)

    @app.post("/api/goals/{goal_id}/{action}")
    async def change_goal(goal_id: str, action: str):
        return transition(host(), goal_id, action)
