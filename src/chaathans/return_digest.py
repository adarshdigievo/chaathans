"""Finish the morning receipt for work already due or in flight when the owner returned."""

import json

from .store import Problem
from .orchestration import watch_enabled


def group(snapshot, project_id, name):
    for entry in snapshot["projects"]:
        if entry["project_id"] == project_id:
            return entry
    value = {"project_id": project_id, "name": name, "items": []}
    snapshot["projects"].append(value)
    return value


def retire_items(store, ids):
    receipt = store.setting("morning_digest", None)
    if not receipt or not ids:
        return
    changed = False
    for project in receipt["projects"]:
        kept = []
        for item in project["items"]:
            members = item.get("approval_ids")
            if members and any(member in ids for member in members):
                changed = True
                remaining = [member for member in members if member not in ids]
                if not remaining:
                    continue
                title = "1 file change" if len(remaining) == 1 else f"{len(remaining)} file changes"
                item.update(id=remaining[0], approval_ids=remaining, title=title)
            elif item["id"] in ids:
                changed = True
                continue
            kept.append(item)
        project["items"] = kept
    if not changed:
        return
    receipt["projects"] = [g for g in receipt["projects"] if g["items"]]
    receipt["count"] = sum(len(g["items"]) for g in receipt["projects"])
    store.set_setting("morning_digest", receipt)


def start(host, since):
    store = host.store
    receipt = host.digest(since)
    pending = {"checks": {}, "runs": []}
    projects = {p["id"]: p for p in store.items("project")}
    preferences = host.preferences()
    for watch in store.items("watch"):
        p = projects.get(watch["project_id"], {})
        if not watch_enabled(watch, p, preferences):
            continue
        lock = host.watches.locks.get(watch["id"])
        if watch["next_check_at"] > receipt["until"] and not (lock and lock.locked()):
            continue
        pending["checks"][watch["id"]] = [watch.get("last_run_id"), watch["last_checked_at"]]
        group(receipt, p.get("id"), p.get("name", "One-off chats"))["items"].append(
            {
                "kind": "catchup_pending",
                "id": watch["id"],
                "chat_id": watch.get("chat_id"),
                "title": watch["name"],
                "summary": "A check was due when you returned.",
            }
        )
    pending["runs"] = [row[0] for row in store.db.execute("""
        SELECT id FROM objects WHERE kind='run' AND json_extract(data,'$.source_run_id') IS NOT NULL
          AND json_extract(data,'$.status') IN ('queued','running')
    """)]
    receipt["count"] = sum(len(g["items"]) for g in receipt["projects"])
    store.set_setting("morning_digest", receipt)
    store.set_setting("morning_pending", pending)


def read(host, observed=None):
    store = host.store
    receipt = store.setting("morning_digest", None)
    if not receipt:
        return None
    pending = store.setting("morning_pending", {})
    checks = dict(pending.get("checks", {}))
    tracked = set(pending.get("runs", []))
    if not checks and not tracked:
        return receipt

    replace = set()
    for identifier, (prior_run, prior_check) in list(checks.items()):
        lock = host.watches.locks.get(identifier)
        changed = observed if observed and observed["watch"]["id"] == identifier else None
        try:
            watch = store.get("watch", identifier)
            if changed:
                rows = changed.get("results") or [changed]
                for row in rows:
                    tracked.update(row[key]["id"] for key in ("run", "agent_run") if row.get(key))
                status = changed["status"]
            elif lock and lock.locked():
                continue
            elif not watch_enabled(watch, store.get("project", watch["project_id"]) if watch.get("project_id") else {},
                                   host.preferences()):
                status = "paused"
            elif watch["last_checked_at"] != prior_check and watch["last_status"] != "checking":
                # The host may have stopped between committing the check and updating this receipt.
                status = watch["last_status"]
                if watch.get("last_run_id") and watch["last_run_id"] != prior_run:
                    tracked.add(watch["last_run_id"])
            else:
                continue
        except Problem:
            status = "removed"
            watch = {}
        for project in receipt["projects"]:
            for item in project["items"]:
                if item["id"] == identifier and item["kind"] == "catchup_pending":
                    item.update(kind="catchup", summary="Check on return: " + status.replace("_", " ") + ".")
                    if watch.get("last_error"):
                        item.update(kind="gap", summary=watch["last_error"])
                    if watch.get("last_run_id") and watch["last_run_id"] != prior_run:
                        replace.add(identifier)
        del checks[identifier]
    if tracked:
        runs = [json.loads(row[0]) for row in store.db.execute("""
            WITH sources(id) AS (
                SELECT coalesce(json_extract(data,'$.source_run_id'),id) FROM objects
                WHERE kind='run' AND id IN (SELECT value FROM json_each(?))
            )
            SELECT data FROM objects WHERE kind='run' AND
                (id IN sources OR json_extract(data,'$.source_run_id') IN sources) ORDER BY seq
        """, (json.dumps(sorted(tracked)),))]
        linked = [r["id"] for r in runs]
        approvals = [json.loads(row[0]) for row in store.db.execute("""
            SELECT data FROM objects WHERE kind='approval'
              AND json_extract(data,'$.run_id') IN (SELECT value FROM json_each(?)) ORDER BY seq
        """, (json.dumps(linked),))]
        replace.update(linked)
        replace.update(a["id"] for a in approvals)
        fresh = host.digest(receipt["since"], runs=runs, approvals=approvals, watches=[])
        tracked = {r["id"] for r in runs if r["status"] in {"queued", "running"}}
    else:
        fresh = {"projects": []}
    for project in receipt["projects"]:
        project["items"] = [i for i in project["items"] if i["id"] not in replace]
    for project in fresh["projects"]:
        rows = [i for i in project["items"] if i["id"] in replace]
        if rows:
            group(receipt, project["project_id"], project["name"])["items"].extend(rows)
    receipt["projects"] = [g for g in receipt["projects"] if g["items"]]
    receipt["count"] = sum(len(g["items"]) for g in receipt["projects"])
    if (
        receipt != store.setting("morning_digest", None)
        or checks != pending.get("checks")
        or sorted(tracked) != pending.get("runs")
    ):
        store.set_setting("morning_digest", receipt)
        store.set_setting("morning_pending", {"checks": checks, "runs": sorted(tracked)})
    return receipt
