"""Correct older Copilot turns that stored retry diagnostics as the answer."""

import json

from .copilot_adapter import RETRY_NOTICE, response_failure

RETRY_REPAIR = "migration:copilot-retry-failures-v2"


def _recorded_failure(store, run_id, first, content, watch_kind):
    # Scheduled retries reuse a run ID. Only the latest attempt can own
    # the saved answer, and its first delta must still match the message.
    after = 0
    if watch_kind == "schedule":
        after = store.db.execute("""
            SELECT max(seq) FROM events WHERE run_id=? AND json_extract(data,'$.type')='queued'
        """, (run_id,)).fetchone()[0] or 0
    # A notice (for example, a CI result) can arrive after the turn ended.
    # Ignore ancillary events, but never classify a partial page of history.
    rows = store.db.execute("""
        SELECT seq, data FROM events
        WHERE run_id=? AND seq>? AND json_extract(data,'$.type') IN ('delta','status')
        ORDER BY seq LIMIT 501
    """, (run_id, after))
    frames = [dict(json.loads(body), seq=seq) for seq, body in rows]
    if not 3 <= len(frames) <= 500 or frames[0]["seq"] != first:
        return None
    *notices, error, end = frames
    if end["type"] != "status" or end.get("status") != "completed" or end.get("text") != content[:200]:
        return None
    if any(e["type"] != "delta" or e.get("message_id") for e in frames[:-1]):
        return None
    if any(e.get("text") != RETRY_NOTICE for e in notices):
        return None
    last = error.get("text")
    if not isinstance(last, str) or len(last.splitlines()) != 1 or content != RETRY_NOTICE * len(notices) + last:
        return None
    failure = response_failure(last)
    if failure and failure.retries == str(len(notices)):
        return failure, error["seq"], end["seq"]


def _restore_result(store, run, *, original_status="completed"):
    # Undo the promotion in Host.finish only if no newer result replaced it.
    original = run["revision_of"]
    changed = store.db.execute("""
        UPDATE objects SET data=json_set(data,'$.latest_result_id',?)
        WHERE kind='chat' AND id=? AND json_extract(data,'$.latest_result_id')=?
          AND EXISTS (
            SELECT 1 FROM objects r WHERE r.kind='run' AND r.id=?
              AND json_extract(r.data,'$.chat_id')=? AND json_extract(r.data,'$.status')=?
              AND json_extract(r.data,'$.source_run_id')=?
          )
    """, (original, run["chat_id"], run["id"], original, run["chat_id"], original_status, run["source_run_id"]))
    if changed.rowcount:
        notices = store.setting("proactive-notices", [])
        if any(n.get("run") == run["id"] for n in notices):
            store.set_setting("proactive-notices", [
                {**n, "run": original} if n.get("run") == run["id"] else n for n in notices
            ])


def _restore_goal(store, run, content):
    # Removed workspaces can be reopened. Include their paused goals, but
    # never overwrite a newer checkpoint or resume an owner-stopped goal.
    row = store.db.execute("SELECT data FROM objects WHERE kind='goal' AND id=?", (run["goal_id"],)).fetchone()
    if not row:
        return
    original = json.loads(row[0])
    goal = original.copy()
    if goal.get("chat_id") != run["chat_id"]:
        return
    if goal.get("last_progress_run_id") == run["id"]:
        prior = store.db.execute("""
            SELECT r.id, coalesce(json_extract(m.data,'$.content'), json_extract(r.data,'$.summary'), '')
            FROM objects r LEFT JOIN objects m ON m.kind='message' AND m.id=json_extract(r.data,'$.final_message_id')
                AND json_extract(m.data,'$.run_id')=r.id AND json_extract(m.data,'$.chat_id')=?
                AND json_extract(m.data,'$.role')='assistant'
            WHERE r.kind='run' AND r.seq < (SELECT seq FROM objects WHERE kind='run' AND id=?)
              AND json_extract(r.data,'$.chat_id')=? AND json_extract(r.data,'$.goal_id')=?
              AND json_extract(r.data,'$.status')='completed' AND NOT coalesce(json_extract(r.data,'$.stop_requested'),0)
            ORDER BY r.seq DESC LIMIT 1
        """, (run["chat_id"], run["id"], run["chat_id"], run["goal_id"])).fetchone()
        goal["last_progress_run_id"], goal["progress"] = (prior[0], prior[1][:4000]) if prior else (None, "")
        if goal.get("summary") in (content[:4000], ("Checkpoint limit reached. " + content)[:4000]):
            goal["summary"] = goal["progress"] or run["summary"]
    if goal.get("last_run_id") == run["id"] and goal.get("status") == "active":
        goal.update(status="paused", next_run_at=None, summary=run["summary"])
    if goal != original:
        store.db.execute("UPDATE objects SET data=? WHERE kind='goal' AND id=?", (json.dumps(goal), run["goal_id"]))


def _remove_failed_context(store, message_ids):
    # Schedules and selected chats store bounded copies, sometimes truncated
    # or redacted. Match the source IDs, never the text of a quoted example.
    rows = store.db.execute("""
        SELECT id, json_extract(data,'$.context') FROM objects
        WHERE kind='run' AND json_type(data,'$.context')='array'
    """)
    changed = {}
    for run_id, raw in rows:
        context = json.loads(raw)
        for group in context:
            if not isinstance(group, dict) or not isinstance(group.get("messages"), list):
                continue
            messages = group["messages"]
            kept = [m for m in messages if not (isinstance(m, dict) and isinstance(m.get("message_id"), str)
                                                 and m["message_id"] in message_ids)]
            if len(kept) != len(messages):
                group["messages"] = kept
                changed[run_id] = context
    for run_id, context in changed.items():
        store.update("run", run_id, touch=False, context=context)


def retire_schedule_revision(store, writer, *, repaired=None):
    # The retry reuses this writer's ID. Even when no revision was
    # requested, feedback on the failed answer belongs only in history.
    if writer.get("watch_kind") != "schedule":
        return
    revision_id = writer.get("revision_run_id")
    if revision_id:
        store.update("run", writer["id"], touch=False, revision_run_id=None)
    stale = set()
    for child in store.items("run", chat_id=writer["chat_id"]):
        if child.get("helper_of"):
            continue
        if (child["id"] == revision_id and child.get("revision_of") == writer["id"]
                and writer.get("source_run_id") and child.get("source_run_id") == writer["source_run_id"]
                and child.get("watch_id") == writer.get("watch_id")):
            _restore_result(store, child, original_status=writer["status"])
        elif child.get("review_of") != writer["id"]:
            continue
        if not child.get("proactive_outdated"):
            store.update("run", child["id"], touch=False, proactive_outdated="The original scheduled report failed.")
        stale.update(m["id"] for m in store.items("message", run_id=child["id"]) if m["role"] == "assistant")
    if repaired is not None:
        repaired.update(stale)
    elif stale:
        _remove_failed_context(store, stale)


def repair_retry_failures(store):
    from .store import now

    # Store already owns the workspace lock. Avoid taking a SQLite writer
    # lock or scanning history once this database has been repaired.
    if store.setting(RETRY_REPAIR, False):
        return

    # A message alone could be a quoted log. Require the original untagged
    # frames, the unchanged final message and its matching completion event.
    with store.transaction():
        # The notebook may have been edited since delivery. Repair chat
        # independently and keep a retry from appending another entry.
        candidates = store.db.execute("""
            SELECT r.id, m.id, json_extract(m.data,'$.first_event_seq'), json_extract(m.data,'$.content'),
                   json_extract(r.data,'$.watch_kind'),
                   json_extract(r.data,'$.notebook_delivery.status') IS 'saved'
                       OR EXISTS (SELECT 1 FROM notebook_deliveries d WHERE d.run_id=r.id)
            FROM objects r JOIN objects m ON m.kind='message' AND m.id=json_extract(r.data,'$.final_message_id')
            WHERE r.kind='run' AND json_extract(r.data,'$.status')='completed'
              AND json_extract(r.data,'$.provider')='copilot' AND json_extract(r.data,'$.stop_reason')='end_turn'
              AND json_extract(r.data,'$.summary') LIKE ?
              AND json_extract(r.data,'$.summary')=substr(json_extract(m.data,'$.content'),1,200)
              AND json_extract(m.data,'$.run_id')=r.id
              AND json_extract(m.data,'$.chat_id')=json_extract(r.data,'$.chat_id')
              AND json_extract(m.data,'$.mode') IS NULL AND json_extract(m.data,'$.proposal') IS NULL
              AND json_extract(m.data,'$.role')='assistant' AND NOT coalesce(json_extract(m.data,'$.imported'),0)
        """, (RETRY_NOTICE + "%",)).fetchall()
        revisions = []
        checkpoints = []
        repaired = set()
        for run_id, message_id, first, content, watch_kind, delivered in candidates:
            evidence = _recorded_failure(store, run_id, first, content, watch_kind)
            if not evidence:
                continue
            # The inspector and paged history expose both frames. Keep their
            # sequence numbers, timestamps and unrelated activity intact.
            failure, error_seq, end_seq = evidence
            summary = str(failure)
            store.db.execute("""
                UPDATE events SET data=json_set(data,'$.text',?) WHERE run_id=? AND seq IN (?,?)
            """, (summary, run_id, error_seq, end_seq))
            store.update("message", message_id, touch=False, mode="run_failure", content=summary)
            repaired.add(message_id)
            run = store.update("run", run_id, touch=False, status="failed", stop_reason="provider_error",
                               summary=summary, review_digest=None,
                               **({"notebook_entry_preserved": True} if delivered else {}))
            if delivered:
                store.event(run_id, {
                    "type": "notice",
                    "text": "The existing notebook entry is unchanged. A retry will return the result in chat only.",
                })
            if run.get("goal_id"):
                checkpoints.append((run, content))
            if run.get("experiment") or run.get("github_work"):
                # A failed writer cannot release proposals. Preserve decisions
                # and receipts for file writes interrupted during application.
                for proposal in store.items("approval", run_id=run_id):
                    if proposal["status"] in {"pending", "preparing"} and not proposal.get("applying"):
                        store.update("approval", proposal["id"], touch=False, status="superseded")
            # Reviews and revisions depend on the invalid answer. Waiting
            # questions can requeue them after restart. Helpers share review_of
            # but have their own assignments and do not use the review packet.
            retire_schedule_revision(store, run, repaired=repaired)
            for child in store.items("run", chat_id=run["chat_id"]):
                if child["status"] not in {"queued", "waiting"} or child.get("helper_of"):
                    continue
                if not any(child.get(key) == run_id for key in ("review_of", "review_parent_id", "revision_of")):
                    continue
                reason = "Review cancelled because the original Copilot turn failed."
                store.update("run", child["id"], touch=False, status="cancelled", finished_at=now(),
                             summary=reason, review_digest=None, network_retry_at=None, question=None, detached=False)
                store.event(child["id"], {"type": "status", "status": "cancelled", "text": reason})
                if run.get("revision_run_id") == child["id"]:
                    store.update("run", run_id, touch=False, revision_run_id=None)
            # Match Host.finish without changing timestamps, sending alerts
            # or replacing the status of a newer schedule check.
            if (run.get("schedule_owner_chat_id") and run.get("source_run_id") and run.get("watch_id")
                    and not run.get("tonight_id") and not run.get("revision_of")):
                store.db.execute("""
                    UPDATE objects SET data=json_set(data,'$.last_status','failed')
                    WHERE kind='watch' AND id=? AND json_extract(data,'$.last_run_id')=?
                      AND json_extract(data,'$.last_status')='completed'
                """, (run["watch_id"], run["source_run_id"]))
            store.event(run_id, {"type": "status", "status": "failed", "text": summary})
            if run.get("revision_of") and run.get("source_run_id"):
                revisions.append(run)
        if repaired:
            _remove_failed_context(store, repaired)
        for run, content in checkpoints:
            _restore_goal(store, run, content)
        # The original may itself have needed repair in this transaction.
        for revision in revisions:
            _restore_result(store, revision)
        store.set_setting(RETRY_REPAIR, True)
