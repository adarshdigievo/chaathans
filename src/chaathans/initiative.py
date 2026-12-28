"""Turn a project's local experiment policy and recent work into a native assignment."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import acp_workspace, experiment_patterns, experiment_results, watch_chats
from .account_usage import FRESH_SECONDS
from .experiment_workspace import maintained_snapshot, suite_inputs
from .orchestration import fingerprint, queue_watch
from .store import Problem

NAME = "Explore recent project work"
INSTRUCTION = (
    "Choose one concrete improvement for this project. Start from the supplied source, recent work, "
    "previous experiments and owner decisions. Read the project's development instructions, manifests "
    "and scripts to choose a test, benchmark or eval that demonstrates the change. Run the baseline "
    "in your isolated workspace, make a candidate change "
    "when warranted, then repeat the same check. When run_experiment_command is available, use it to "
    "inspect, create, edit, rename or delete files in the private copy, and run local tests and benchmarks. "
    "Read each result, investigate failures and retry without waiting for owner approval. "
    "Report what you measured, the comparison, any "
    "limitations and your recommendation. Leave promising changes for the owner to review. If "
    "nothing improves, explain the result. Do not publish, buy capacity or change accounts. "
    "If a measured finding warrants repeating the check on future releases, look for the official "
    "upstream GitHub repository in this project's manifest or documentation. Use propose_watch "
    "with kind github_release, repository, source_path (the file linking to it), evidence_check "
    "(the relevant baseline check title or suite), research_focus "
    "(the check to run) and interval_seconds. "
    "The host attaches recorded evidence and the owner decides whether to start the watch."
)


def stamp(d):
    return d.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def discover(store, projects, current, activated=()):
    for project in projects.values():
        if not project["experiments_enabled"]:
            continue
        watches = store.items("watch", project_id=project["id"])
        existing = next((w for w in watches if w.get("kind") == "initiative"), None)
        if existing:
            if existing["enabled"] and project["id"] in activated:
                store.update("watch", existing["id"], next_check_at=current)
            continue
        store.add(
            "watch",
            kind="initiative",
            name=NAME,
            prompt=INSTRUCTION,
            project_id=project["id"],
            enabled=True,
            path=None,
            interval_seconds=900,
            last_checked_at=None,
            last_status="waiting for idle time",
            next_check_at=current,
        )


def current_windows(store, provider, current):
    report = store.setting("allowances", {}).get(provider, {})
    timestamp = current.timestamp()
    merged = {}
    for observation in (report, report.get("last_event") or {}):
        observed = observation.get("observed_at")
        if not isinstance(observed, (int, float)) or not -5 <= timestamp - observed <= FRESH_SECONDS:
            continue
        for window in observation.get("windows", []):
            name = window.get("name")
            merged[name] = {**merged.get(name, {}), **window}
    return [w for w in merged.values() if not isinstance(w.get("resets_at"), (int, float))
            or w["resets_at"] > timestamp]


def exhausted(windows):
    return any(w.get("status") == "exhausted" or w.get("remaining_percent") == 0 for w in windows)


def expiring_windows(store, provider, current):
    report = store.setting("allowances", {}).get(provider, {})
    if any(item.get("reset_eligible") is False for item in (report, report.get("last_event") or {})):
        return []
    windows = current_windows(store, provider, current)
    if exhausted(windows):
        return []
    return [
        w for w in windows
        if w.get("name") and isinstance(w.get("remaining_percent"), (int, float))
        and w["remaining_percent"] > 0 and isinstance(w.get("resets_at"), (int, float))
        and w["resets_at"] - current.timestamp() <= 7200
    ]


def project_busy(store, project, current, manual, *, foreground_only=False):
    latest, busy = store.db.execute("""
        SELECT max(CASE WHEN json_extract(data,'$.origin')='user' THEN
                   coalesce(json_extract(data,'$.finished_at'), json_extract(data,'$.updated_at')) END),
               max((NOT ? OR json_extract(data,'$.origin')='user')
                   AND json_extract(data,'$.status') IN ('queued','running','starting','cancelling','waiting')
                   AND NOT coalesce(json_extract(data,'$.detached'),0))
        FROM objects WHERE kind='run' AND json_extract(data,'$.project_id')=?
    """, (foreground_only, project["id"])).fetchone()
    if busy:
        return True
    last = max(project["updated_at"], latest or project["created_at"])
    return not manual and current - datetime.fromisoformat(last) < timedelta(minutes=30)


def source_signals(project, data_dir, include_untracked=False):
    """Summarize only the bounded, shareable source visible in the experiment workspace."""
    path = project.get("path")
    if not path:
        return None
    try:
        root = Path(path).resolve()
        if not root.is_dir():
            return None
        if data_dir.is_relative_to(root) or root.is_relative_to(data_dir):
            return {}
        files = acp_workspace.snapshot(root) if include_untracked else maintained_snapshot(root)
    except (OSError, RuntimeError):
        return None
    return {name: item["sha256"] for name, item in sorted(files.items())}


def matches_approved_edits(store, watch, hashes):
    """Does reverting just our accepted drafts reconstruct the last source fingerprint?"""
    if not watch.get("experiment_source_at"):
        return False
    approvals = store.db.execute("""
        SELECT json_extract(a.data,'$.path'), json_extract(a.data,'$.base_sha256'),
               json_extract(a.data,'$.result_sha256')
        FROM objects a JOIN objects r ON r.kind='run' AND r.id=json_extract(a.data,'$.run_id')
        WHERE a.kind='approval' AND json_extract(a.data,'$.kind')='file_edit'
          AND json_extract(a.data,'$.status')='approved' AND json_extract(r.data,'$.watch_id')=?
          AND json_extract(a.data,'$.decided_at')>=?
        ORDER BY json_extract(a.data,'$.decided_at') DESC, a.seq DESC LIMIT 128
    """, (watch["id"], watch["experiment_source_at"])).fetchall()
    if not approvals:
        return False
    before = hashes.copy()
    for path, base, result in approvals:
        if before.get(path) != result:
            continue
        if base is None:
            before.pop(path, None)
        else:
            before[path] = base
    return fingerprint(sorted(before.items())) == watch.get("experiment_source_digest")



def reset_dispatch(store, run, prefs, current):
    """Recheck a queued allowance experiment against the window that authorized it."""
    try:
        project = store.get("project", run["project_id"])
        watch = store.get("watch", run["watch_id"])
        if not project["experiments_enabled"] or not watch["enabled"]:
            return "cancel"
        sensor = store.get("run", run["source_run_id"])
    except Problem as exc:
        if exc.status in (404, 410):
            return "cancel"
        raise
    revision = sensor.get("revision") or ""
    provider = run.get("provider") or "codex"
    busy = project_busy(store, project, current, run.get("manual_trigger"), foreground_only=True)
    pattern = run.get("experiment_pattern")
    if pattern:
        target = pattern["target"]
        rule = watch.get("learned_checks", {}).get(target)
        if not rule or pattern.get("original_chat_id") and rule["decision"] != "always":
            return "cancel"
        busy = experiment_patterns.conflicts(store, project["id"], target, exclude=run["id"])
    if not revision.startswith("reset:"):
        if busy or exhausted(current_windows(store, provider, current)):
            return "wait"
        return "ready"
    try:
        reset = float(revision.removeprefix("reset:"))
    except ValueError:
        return "cancel"
    if prefs.get("initiative") != "high" or not prefs.get("use_expiring_allowance") or reset <= current.timestamp():
        return "cancel"
    expected_account = run.get("allowance_account_fingerprint")
    if not expected_account:
        # Older queued jobs did not record which account supplied the balance.
        return "cancel"
    account = store.setting("allowance_bindings", {}).get(provider)
    if not account:
        return "wait"
    if fingerprint(account) != expected_account:
        return "cancel"
    if not busy and any(w["resets_at"] == reset for w in expiring_windows(store, provider, current)):
        return "ready"
    return "wait"


async def check(watches, watch, project, manual=False):
    store = watches.store
    current = datetime.now(timezone.utc)
    check_at = stamp(current)
    next_check = stamp(current + timedelta(minutes=15))

    def pause(reason):
        return {
            "status": reason,
            "watch": store.update(
                "watch",
                watch["id"],
                last_status=reason,
                last_checked_at=check_at,
                next_check_at=next_check,
            ),
        }

    # A native source snapshot may touch several megabytes of files. Keep this
    # outside the event loop and recheck the live settings before queuing work.
    source = None
    pattern_source = None
    catalog = None
    while True:
        try:
            project = store.get("project", project["id"])
            watch = store.get("watch", watch["id"])
        except Problem as exc:
            if exc.status in (404, 410):
                return {"status": "removed"}
            raise
        if not project["experiments_enabled"] or not watch["enabled"]:
            return pause("paused")
        prefs = store.setting("preferences", {})
        busy = project_busy(store, project, current, manual)
        learned = watch.get("learned_checks", {})
        recent = experiment_patterns.history(store, project["id"], stamp(current - timedelta(days=30)))
        could_learn = len({entry["chat_id"] for entry in recent}) >= 2 or any(
            rule["decision"] == "always" for rule in learned.values())
        if busy and not could_learn:
            return pause("waiting for idle time")
        rows = store.db.execute("""
            SELECT r.id, json_extract(r.data,'$.provider'), json_extract(r.data,'$.chat_id'),
                   substr(coalesce(json_extract(m.data,'$.content'),json_extract(r.data,'$.title'),''),1,850),
                   substr(coalesce(json_extract(r.data,'$.summary'),''),1,1200)
            FROM objects r LEFT JOIN objects m ON m.kind='message' AND m.id=json_extract(r.data,'$.message_id')
            WHERE r.kind='run' AND json_extract(r.data,'$.project_id')=?
              AND json_extract(r.data,'$.origin')='user' AND json_extract(r.data,'$.status')='completed'
            ORDER BY r.seq DESC LIMIT 5
        """, (project["id"],)).fetchall()
        history = [dict(zip(("id", "provider", "chat_id", "title", "content"), row)) for row in reversed(rows)]
        selected = project.get("provider") or prefs.get("provider")
        provider = selected or (history[-1].get("provider") if history else None)
        if catalog is None and getattr(watches, "providers", None):
            catalog = await watches.providers()
        if catalog is not None:
            ready = [r["id"] for r in catalog if r.get("background", True)
                     and r.get("subscription_available", r.get("available")) and not r.get("disabled")]
            if not provider and ready:
                provider = ready[0]
            if provider not in ready:
                return pause(f"{provider or 'An agent'} is unavailable for this experiment")
        provider = provider or "codex"
        routing = {"provider": provider}
        if exhausted(current_windows(store, provider, current)):
            return pause("waiting for provider allowance")
        account = store.setting("allowance_bindings", {}).get(provider)
        windows = expiring_windows(store, provider, current) if account and prefs.get("initiative") == "high" and prefs.get("use_expiring_allowance") else []
        slot = "reset:" + str(min(w["resets_at"] for w in windows)) if windows else "day:" + current.date().isoformat()
        checked_slot = store.setting("last-initiative:" + watch["id"] + ":" + slot, False)
        if checked_slot and not could_learn:
            return pause("checked this period")
        if source is not None:
            if could_learn and pattern_source is None:
                pattern_source = await asyncio.to_thread(source_signals, project, store.directory, True)
                if pattern_source is None:
                    return pause("waiting for project folder")
                continue
            break
        source = await asyncio.to_thread(source_signals, project, store.directory)
        if source is None:
            return pause("waiting for project folder")

    from .suggestion_planner import imported_activity

    pattern = experiment_patterns.select(learned, pattern_source, recent) if could_learn else None
    hashes = pattern_source if pattern else source
    if pattern and pattern.get("original_chat_id") and matches_approved_edits(store, watch, hashes):
        # Applying this trial's draft must not trigger its own recurring check.
        target = pattern["target"]
        learned = {**learned, target: {**learned[target], "digest": pattern["digest"]}}
        store.update("watch", watch["id"], touch=False, learned_checks=learned)
        pattern = None
        hashes = source
    if busy and (not pattern or experiment_patterns.conflicts(store, project["id"], pattern["target"])):
        return pause("waiting for idle time")
    if checked_slot and not pattern:
        return pause("checked this period")
    paths = list(hashes)[:12]
    source_digest = fingerprint(sorted(hashes.items()))
    seen = {r.get("chat_id") for r in history}
    imported = list(imported_activity(store, project["id"], stamp(current - timedelta(days=7)), seen))
    if not history and not paths and not imported:
        return pause("waiting for project sources")
    decisions = experiment_results.owner_decisions(store, project["id"])
    # Feedback guides the next distinct experiment. A rating alone must not restart
    # the very experiment the owner just declined.
    inputs = fingerprint([[r["id"] for r in history], [(c["id"], c["observed_at"]) for c in imported]])
    known = [path for path in learned if path in hashes]
    reserved = suite_inputs(hashes, known) if known else {}
    work = {path: value for path, value in hashes.items() if path not in reserved}
    work_digest = fingerprint(sorted(work.items()))
    focus = pattern["target"] if pattern else "project"
    if not pattern:
        if reserved and not work:
            return pause("waiting for new project work")
        if inputs == watch.get("history_fingerprint"):
            previous = watch.get("experiment_work_digest", watch.get("experiment_source_digest"))
            if source_digest != watch.get("experiment_source_digest") and matches_approved_edits(store, watch, hashes):
                store.update("watch", watch["id"], touch=False, experiment_source_digest=source_digest,
                             experiment_source_at=check_at, experiment_work_digest=work_digest)
                previous = work_digest
            if previous == work_digest and not manual and not windows:
                return pause("waiting for new project work")
    title = ("Evaluate " + focus) if focus != "project" else ("Experiment · " + project["name"])
    summary = f"Selected {focus} for a local project experiment." if focus != "project" else "Started a local project experiment."
    if pattern:
        summary = (f"Inputs to {focus} changed. Your project routine requested another check."
                   if pattern.get("original_chat_id") else
                   f"You requested this check in {len(pattern['sources'])} project chats. Started a trial of {focus}.")
    with store.transaction():
        messages = list(decisions)
        if pattern:
            for item in pattern["sources"]:
                messages.append({"kind": "history", "chat_id": item["chat_id"], "title": item["title"],
                                 "content": item["request"]})
        if known and not pattern:
            messages.append({"kind": "history", "title": "Existing check routines",
                             "content": "Choose a different experiment. These checks already have owner decisions: "
                                        + ", ".join(known)})
        if paths:
            messages.append({"kind": "source", "title": "Project source",
                             "content": (f"Selected check: {focus}. " if pattern else "") + "Visible paths include " + ", ".join(paths)
                             + ". Source fingerprint: " + source_digest})
        for chat in imported:
            messages.append({"kind": "history", "title": chat["request"], "content": chat["outcome"]})
        for run in history:
            messages.append({"kind": "history", "run_id": run["id"], "title": run["title"], "content": run["content"]})
        previous = store.db.execute("""
            SELECT id,json_extract(data,'$.status'),substr(json_extract(data,'$.summary'),1,1200) FROM objects
            WHERE kind='run' AND json_extract(data,'$.project_id')=? AND json_extract(data,'$.watch_id')=?
              AND json_extract(data,'$.source_run_id') IS NOT NULL AND json_extract(data,'$.finished_at') IS NOT NULL
              AND length(json_extract(data,'$.summary'))>0 ORDER BY seq DESC LIMIT 3
        """, (project["id"], watch["id"])).fetchall()
        for identifier, status, report in reversed(previous):
            messages.append({"kind": "history", "title": "Earlier experiment · " + status,
                             "content": f"Run {identifier}: {report}"})
        if windows:
            messages.append(
                {
                    "kind": "allowance",
                    "title": "Reported allowance nearing reset",
                    "content": ", ".join(
                        str(w["name"])
                        + " · "
                        + str(w["remaining_percent"])
                        + "% remaining"
                        for w in windows
                    ),
                }
            )
        chat = watch_chats.new_report(store, watch, title[:160])
        sensor = store.add(
            "run",
            chat_id=chat["id"],
            project_id=project["id"],
            watch_id=watch["id"],
            origin="watch",
            status="completed",
            title=title[:160],
            watch_kind="initiative",
            summary=summary,
            outcome="triggered",
            evidence=messages,
            revision=slot,
            experiment_focus=focus,
            maintained_sources=not pattern,
            started_at=check_at,
            finished_at=check_at,
        )
        store.add(
            "message",
            chat_id=chat["id"],
            run_id=sensor["id"],
            role="system",
            content=sensor["summary"],
        )
        assignment = (f"Run one isolated experiment for {focus}. Use the cited earlier requests only as evidence. "
                      "Keep the comparison focused on this check. " + INSTRUCTION) if pattern else INSTRUCTION
        agent = queue_watch(store, {**watch, "prompt": assignment}, sensor, manual_trigger=manual)
        if pattern:
            if pattern.get("original_chat_id"):
                learned = {**learned, focus: {**learned[focus], "digest": pattern["digest"]}}
            else:
                learned = {**learned, focus: {"decision": "pending", "digest": pattern["digest"],
                                               "sources": pattern["sources"], "chat_id": chat["id"]}}
            agent = store.update("run", agent["id"], experiment_pattern=pattern)
        if windows:
            routing.update(provider=provider, allowance_account_fingerprint=fingerprint(account))
        agent = store.update("run", agent["id"], experiment=True, watch_kind="initiative", **routing)
        store.update("chat", chat["id"], experiment_run_id=agent["id"])
        store.set_setting("last-initiative:" + watch["id"] + ":" + slot, True)
        watch = store.update(
            "watch",
            watch["id"],
            last_run_id=sensor["id"],
            history_fingerprint=inputs,
            learned_checks=learned,
            experiment_source_digest=source_digest,
            experiment_source_at=check_at,
            experiment_work_digest=work_digest,
            last_status="queued",
            last_checked_at=check_at,
            next_check_at=next_check,
        )
    return {
        "status": "queued",
        "watch": watch,
        "agent_run": agent,
        "chat_id": chat["id"],
    }
