"""Correct older Copilot turns that stored retry diagnostics as the answer."""

from .copilot_adapter import RETRY_NOTICE, response_failure


def _recorded_failure(store, run_id, first, content):
    # A notice (for example, a CI result) can arrive after the turn ended.
    # Ignore ancillary events, but never classify a partial page of history.
    events = store.events(run_id, limit=501)
    if len(events) > 500:
        return None
    frames = [e for e in events if e.get("type") in ("delta", "status")]
    if len(frames) < 3 or frames[0]["seq"] != first:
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
        return failure


def repair_retry_failures(store):
    # A message alone could be a quoted log. Require the original untagged
    # frames, the unchanged final message and its matching completion event.
    with store.transaction():
        candidates = store.db.execute("""
            SELECT r.id, m.id, json_extract(m.data,'$.first_event_seq'), json_extract(m.data,'$.content')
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
        for run_id, message_id, first, content in candidates:
            failure = _recorded_failure(store, run_id, first, content)
            if not failure:
                continue
            # Preserve message links, original dates and the raw activity log.
            # Running Host.finish here would also trigger normal delivery actions.
            summary = str(failure)
            store.update("message", message_id, touch=False, mode="run_failure", content=summary)
            run = store.update("run", run_id, touch=False, status="failed", stop_reason="provider_error",
                               summary=summary, review_digest=None)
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
