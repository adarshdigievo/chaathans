"""Compact owner-only notification targets for the desktop host."""
import json
from collections import defaultdict, deque

from .experiment_results import OPTIONAL_FILE_REVIEW
from .store import Problem


def pending(store, preferences):
    if not preferences.get("desktop_notifications") or preferences.get("availability") == "sleeping":
        return None
    return request_targets(store, with_reminders=True) + proactive_targets(store)


def issue_file_groups(store, identifiers, *, include_single=False):
    """Link alerts and digest entries to one review without loading the file bodies."""
    if not identifiers or (len(identifiers) == 1 and not include_single):
        return {}
    groups = defaultdict(list)
    for run, identifier in store.db.execute("""
        SELECT r.id, a.id FROM objects a
        JOIN objects r ON r.kind='run' AND r.id=json_extract(a.data,'$.run_id')
        WHERE a.kind='approval' AND a.id IN (SELECT value FROM json_each(?))
          AND json_extract(a.data,'$.status')='pending' AND json_extract(a.data,'$.kind')='file_edit'
          AND json_extract(a.data,'$.github_work')='issue_fix' AND json_extract(r.data,'$.github_work')='issue_fix'
          AND json_extract(r.data,'$.status')='completed' AND NOT coalesce(json_extract(r.data,'$.experiment'),0)
          AND length(json_extract(r.data,'$.source_run_id'))>0
          AND json_extract(a.data,'$.feedback_target') IS NULL AND NOT coalesce(json_extract(a.data,'$.applying'),0)
          AND length(json_extract(a.data,'$.path'))>0
          AND json_extract(a.data,'$.project_id')=json_extract(r.data,'$.project_id')
          AND json_extract(a.data,'$.chat_id')=json_extract(r.data,'$.chat_id')
        ORDER BY a.seq
    """, (json.dumps(identifiers),)):
        groups[run].append(identifier)
    return {identifier: ids for ids in groups.values() if include_single or len(ids) > 1 for identifier in ids}


def request_targets(store, *, with_reminders=False):
    targets = []
    kinds = [("approval", ("pending", "unconfirmed")), ("run", ("waiting",))]
    if with_reminders:
        kinds.append(("visual_reminder", ("due",)))
    for kind, statuses in kinds:
        for status in statuses:
            rows = store.db.execute(
                f"""SELECT a.id, json_extract(a.data,'$.value.action'), nullif(json_extract(a.data,'$.question'),'{{}}'),
                    json_extract(a.data,'$.question.id'), json_extract(a.data,'$.chat_id'), json_extract(a.data,'$.github_work'),
                    json_extract(a.data,'$.run_id')
                    FROM objects a WHERE a.kind=? AND json_extract(a.data,'$.status')=?
                   AND NOT (a.kind='approval' AND {OPTIONAL_FILE_REVIEW}) ORDER BY a.seq""",
                (kind, status),
            ).fetchall()
            groups = {}
            if kind == "approval" and status == "pending":
                # Keep the same notification and sound receipt even for the final pending file.
                groups = issue_file_groups(store, [row[0] for row in rows if row[5] == "issue_fix"], include_single=True)
            for identifier, action, question, question_id, chat, _, run_id in rows:
                if kind == "approval":
                    if status == "unconfirmed" and action != "push":
                        continue
                    if identifier in groups and identifier != groups[identifier][0]:
                        continue
                    target = "approval-" + identifier
                    key = "issue-files-" + run_id if identifier in groups else target
                    targets.append({"id": key, "kind": "approval", "target": target})
                elif kind == "run":
                    if not question:
                        continue
                    key = "-".join(filter(None, ("run", identifier, question_id)))
                    targets.append({"id": key, "kind": "question", "target": key})
                else:
                    targets.append({"id": identifier, "kind": "reminder", "target": chat})
    return targets


def input_ids(store, notifications=None):
    pending = notifications if notifications is not None else request_targets(store)
    yield from (item["id"] for item in pending if item["kind"] in ("approval", "question"))
    # A provider records 'since' only after a previously working connection is lost.
    # Repeated rejections during that outage keep the same ID.
    for key, since in store.db.execute("""
        SELECT id, json_extract(data,'$.since') FROM settings
        WHERE id GLOB 'provider_signin:*' AND json_extract(data,'$.since') IS NOT NULL ORDER BY id
    """):
        yield f"signin-{key.removeprefix('provider_signin:')}-{since}"


class DesktopSounds:
    """A pollable snapshot of new attention requests and completed tasks for this host session."""

    def __init__(self, store):
        self.store = store
        self.mode = "off"
        self.input_baseline = set()
        self.completions = deque(maxlen=32)
        self.configure(store.setting("preferences", {}))

    def configure(self, preferences):
        mode = "off" if preferences.get("availability") == "sleeping" else preferences.get("notification_sounds", "off")
        if mode == self.mode:
            return
        if mode in ("input", "both") and self.mode not in ("input", "both"):
            # Enabling a sound or waking the app must not announce existing requests.
            self.input_baseline = set(input_ids(self.store))
        if mode not in ("completion", "both"):
            self.completions.clear()
        self.mode = mode

    def completed(self, run, *, finding=False):
        if self.mode not in ("completion", "both") or run["status"] != "completed":
            return
        if run.get("goal_id"):
            goal = self.store.get("goal", run["goal_id"])
            if goal["status"] != "completed" or goal["last_run_id"] != run["id"]:
                return
        elif run.get("origin") != "user" and not (finding or run.get("tonight_id") or run.get("manual_trigger")):
            return
        if run.get("review_of") or run.get("helper_of"):
            return
        identifier = "completion-" + (run.get("final_message_id") or run["id"])
        if identifier not in self.completions:
            self.completions.append(identifier)

    def events(self, notifications):
        events = [{"id": key, "kind": "completion"} for key in self.completions]
        if self.mode in ("input", "both"):
            events.extend({"id": key, "kind": "input"} for key in input_ids(self.store, notifications)
                          if key not in self.input_baseline)
        return events


def remember(store, item):
    # Called inside the transaction that creates the suggestion or completes the run.
    # Recording here avoids replaying the workspace history when notifications are enabled.
    recent = store.setting("proactive-notices", [])
    if not any(entry["id"] == item["id"] for entry in recent):
        store.set_setting("proactive-notices", [*recent[-31:], item])


def acknowledge_findings(store, chat_id):
    recent = store.setting("proactive-notices", [])
    remaining = [item for item in recent if item["kind"] != "finding" or item["target"] != chat_id]
    if len(remaining) != len(recent):
        store.set_setting("proactive-notices", remaining)


def suggestion_created(store, item):
    if (store.setting("preferences", {}).get("desktop_notifications") and item.get("release")
            and item.get("chat_id") and any(source["kind"] == "run" for source in item["sources"])):
        remember(store, {"id": "suggestion-" + item["id"], "kind": "suggestion", "target": item["chat_id"]})


def finding_completed(store, run):
    source_id = run.get("source_run_id")
    if (not source_id or run["status"] != "completed" or run.get("review_of") or run.get("requested_schedule")
            or run.get("origin") != "watch" or run.get("manual_trigger")):
        return
    try:
        sensor = store.get("run", source_id)
    except Problem:
        return
    if (sensor.get("chat_id") != run.get("chat_id") or sensor.get("origin") != "watch"
            or sensor.get("status") != "completed" or sensor.get("outcome") in {"unchanged", "baseline", "below threshold"}):
        return
    # A scheduled trigger alone is uninformative. A measured compatibility result or
    # new evidence from the assessment can justify notifying the owner.
    measured = sensor.get("outcome") in {"passed", "failed", "inconclusive"} and any(
        e.get("kind") == "check" and e.get("content") for e in sensor.get("evidence", [])
    )
    worked = any(e.get("kind") in {"check", "diff", "artifact"} and e.get("content") for e in run.get("evidence", []))
    # Native scheduled instructions can return a text answer with no tools or file changes.
    # Keep the in-app receipt in the workspace, independently of OS notification preferences.
    if measured or worked or (run.get("summary") or "").strip():
        store.update("chat", run["chat_id"], latest_result_id=run["id"])
    requested_report = (bool(run.get("schedule_owner_chat_id")) and run["schedule_owner_chat_id"] == run["chat_id"]
                        and bool((run.get("summary") or "").strip()))
    if not (measured or worked or requested_report):
        return
    if store.db.execute(f"""
        SELECT 1 FROM objects a WHERE a.kind='approval' AND json_extract(a.data,'$.run_id')=?
        AND json_extract(a.data,'$.status') IN ('pending','unconfirmed')
        AND NOT {OPTIONAL_FILE_REVIEW} LIMIT 1
    """, (run["id"],)).fetchone():
        return
    if store.setting("preferences", {}).get("desktop_notifications"):
        remember(store, {"id":"finding-" + source_id, "kind":"finding", "target":run["chat_id"], "run":run["id"]})
    return True


def proactive_targets(store):
    from .suggestions import resolve_sources
    from .suggestion_freshness import conversation_changed, needs_remote_check, remote_cutoff

    targets = []
    cutoff = remote_cutoff()
    for item in store.setting("proactive-notices", []):
        try:
            if item["kind"] == "suggestion":
                suggestion = store.get("suggestion", item["id"].removeprefix("suggestion-"))
                if (suggestion["status"] != "pending" or suggestion.get("github_state") == "unknown"
                        or needs_remote_check(suggestion, cutoff)):
                    continue
                resolve_sources(store, suggestion["project_id"], suggestion["chat_id"], suggestion["sources"])
                if conversation_changed(store, suggestion):
                    continue
            else:
                if not store.db.execute("""
                    SELECT 1 FROM objects c JOIN objects r ON r.kind='run' AND r.id=?
                    WHERE c.kind='chat' AND c.id=? AND NOT coalesce(json_extract(c.data,'$.archived'),0)
                    AND json_extract(r.data,'$.chat_id')=c.id AND json_extract(r.data,'$.status')='completed'
                    AND json_extract(r.data,'$.proactive_outdated') IS NULL
                    AND (json_extract(c.data,'$.seen_result_id') IS NULL OR
                         (json_extract(c.data,'$.seen_result_id') IS NOT r.id AND
                          json_extract(c.data,'$.seen_result_id') IS NOT json_extract(c.data,'$.latest_result_id')))
                """, (item["run"], item["target"])).fetchone():
                    continue
        except Problem:
            continue
        targets.append(item)
    return targets
