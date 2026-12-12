"""Display-only records. These never become user prompts or continuation context."""

import json

from .model_catalogs import choices
from .orchestration import model_selection


def record_selection(store, chat, delta, defaults, names):
    project_id = delta.get("project_id", chat.get("project_id"))
    project = store.get("project", project_id) if project_id else {}
    before = model_selection(defaults, project, chat)
    after = model_selection(defaults, project, {**chat, **delta})
    if before != after:
        latest = store.db.execute("""
            SELECT id FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?
            ORDER BY seq DESC LIMIT 1
        """, (chat["id"],)).fetchone()
        event = store.add("chat_event", chat_id=chat["id"], mode="model_change", **after,
                          **{k + "_name": names[k] for k in ("model", "effort") if names.get(k) and delta.get(k)},
                          after_message_id=latest[0] if latest else None)
        delta["pending_model_change_id"] = event["id"]


def notices(store, chat_id, runs):
    entries = store.items("chat_event", chat_id=chat_id)
    previous = None
    for run in runs:
        if run.get("origin") != "user" or not run.get("message_id"):
            continue
        handoff = run.get("handoff") or {}
        if (handoff.get("reason") == "new_session" and previous
                and not run.get("model_change_id") and model_selection(previous) != model_selection(run)):
            # Older pickers kept their choice in the renderer. The first request
            # using that choice is the earliest recoverable point in the thread.
            run["model_change_id"] = "selection-" + run["id"]
            selection = model_selection(run)
            for option in run.get("options") or []:
                field = {"model": "model", "thought_level": "effort"}.get(option.get("category"))
                if field and field in selection:
                    match = next((c for c in choices(option) if c["value"] == selection[field]), None)
                    if match:
                        selection[field + "_name"] = match["name"]
            entries.append({"id": run["model_change_id"], "mode": "model_change",
                            "before_message_id": run["message_id"], "created_at": run["created_at"],
                            **selection})
        previous = run

    rows = store.db.execute("""
        SELECT seq, run_id, data FROM events WHERE
          run_id IN (SELECT id FROM objects WHERE kind='run' AND json_extract(data,'$.chat_id')=?)
          AND json_extract(data,'$.type')='permission' AND json_type(data,'$.decision') IS NOT NULL
        ORDER BY seq
    """, (chat_id,))
    for seq, run_id, body in rows:
        event = json.loads(body)
        label, _, tool = event.get("text", "").partition(" · ")
        entries.append({"id": f"permission-{seq}", "mode": "permission", "run_id": run_id,
                        "created_at": event["at"], "first_event_seq": seq,
                        "content": event.get("choice_label") or label or event.get("decision") or "Submitted",
                        "question": event.get("tool_title") or tool})
    return entries


def legacy_timeline(db, run):
    messages = db.execute("""
        SELECT id, CASE WHEN json_extract(data,'$.first_event_seq') IS NULL
                        THEN json_extract(data,'$.content') END, json_extract(data,'$.first_event_seq')
        FROM objects WHERE kind='message' AND json_extract(data,'$.chat_id')=?
          AND json_extract(data,'$.run_id')=? AND json_extract(data,'$.role')='assistant'
        ORDER BY seq
    """, (run.get("chat_id"), run["id"])).fetchall()
    if not messages or any(anchor is not None for _, _, anchor in messages):
        return {}

    # Never replay tokens into the chat polling path. Only inspect the opened legacy
    # run, and leave unusually large or ambiguous histories in their original form.
    if any(not isinstance(body, str) for _, body, _ in messages) or sum(len(body) for _, body, _ in messages) > 1_000_000:
        return {}
    events = db.execute("""
        SELECT seq, json_extract(data,'$.type'), json_extract(data,'$.message_id'),
               json_extract(data,'$.text'), json_extract(data,'$.id'), json_extract(data,'$.session_id')
        FROM events WHERE run_id=? AND json_extract(data,'$.type') IN ('delta','tool','reasoning')
        ORDER BY seq LIMIT 16385
    """, (run["id"],))
    ids = {}
    seen_tools = set()
    positions = [0] * len(messages)
    units = [0] * len(messages)
    parts = [[] for _ in messages]
    named = None
    after_progress = False
    for i, (seq, kind, message_id, text, tool_id, session_id) in enumerate(events):
        if i >= 16384:
            return {}
        if kind == "tool":
            tool = (session_id, tool_id)
            if tool_id and tool not in seen_tools:
                seen_tools.add(tool)
                after_progress = True
            continue
        if kind == "reasoning":
            after_progress = after_progress or bool(text)
            continue
        if not isinstance(text, str) or not text:
            continue
        has_id = isinstance(message_id, str) and bool(message_id)
        if named is None:
            named = has_id
        if named != has_id or (not named and len(messages) != 1):
            return {}
        index = ids.setdefault(message_id, len(ids)) if named else 0
        if index >= len(messages):
            return {}
        body = messages[index][1]
        if not body.startswith(text, positions[index]):
            return {}
        current = not named or index == len(ids) - 1
        if not parts[index] or (current and after_progress):
            # Offset into the saved JavaScript string, including surrogate pairs.
            parts[index].append({"seq": seq, "offset": units[index]})
        positions[index] += len(text)
        units[index] += len(text.encode("utf-16-le", errors="surrogatepass")) // 2
        if current:
            after_progress = False
    if any(not spans or end != len(body) for (_, body, _), spans, end in zip(messages, parts, positions)):
        return {}
    result = {"message_parts": {identifier: spans for (identifier, _, _), spans in zip(messages, parts)}}
    if after_progress:
        result["ended_with_activity"] = True
    return result
