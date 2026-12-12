"""Turn repeated, project-local requests for an existing check into a single trial."""

import re
from pathlib import PurePosixPath

from .experiment_workspace import suite_inputs
from .orchestration import fingerprint
from .store import Problem

ACTION = re.compile(r"\b(?:run|rerun|re-run|execute|try|repeat)\b", re.I)
NEGATION = re.compile(r"\b(?:not|never|skip|avoid|stop|without|don't|don’t|instead of)\b", re.I)
FAMILIES = {"eval": r"\b(?:evals?|evaluations?)\b", "bench": r"\bbenchmarks?\b"}


def mentions(request, target):
    """Require an action and its check in the same clause of the owner's request."""
    for clause in re.split(r"[\n;.!?](?:\s+|$)", request):
        action = ACTION.search(clause)
        if not action or NEGATION.search(clause) or re.search(r"\b(?:how (?:do|can) I|what (?:if|happens)|should I)\b", clause, re.I):
            continue
        subject = clause[action.end():action.end() + 100]
        if re.search(r"(?<![\w./-])" + re.escape(target) + r"(?![\w./-])", subject, re.I):
            return True
    return False


def history(store, project_id, since):
    from .suggestion_planner import RECENT, imported_activity, quoted

    rows = store.db.execute(
        "SELECT c.id, json_extract(c.data,'$.title'), substr(json_extract(m.data,'$.content'),1,850) "
        + RECENT + " AND json_extract(r.data,'$.project_id')=? ORDER BY r.seq DESC LIMIT 40",
        (since, project_id),
    )
    evidence = []
    for chat_id, title, raw in rows:
        if request := quoted(raw, 850):
            evidence.append({"chat_id": chat_id, "title": quoted(title, 100) or request[:80], "request": request})
    for chat in imported_activity(store, project_id, since, set()):
        if not any(e["chat_id"] == chat["id"] for e in evidence):
            evidence.append({"chat_id": chat["id"], "title": chat["request"][:80], "request": chat["request"]})
    return evidence


def select(rules, hashes, evidence):
    # Only explicit paths from the owner's own requests select a check.
    requests = [(entry, entry["request"].casefold()) for entry in evidence]
    for target in hashes:
        rule = rules.get(target)
        if rule:
            if rule["decision"] == "always":
                digest = fingerprint(sorted(suite_inputs(hashes, [target]).items()))
                if rule["digest"] != digest:
                    return {"target": target, "sources": rule["sources"], "digest": digest,
                            "original_chat_id": rule["chat_id"]}
            continue
        sources = {}
        folded = target.casefold()
        for entry, request in requests:
            if folded in request and mentions(entry["request"], target):
                sources.setdefault(entry["chat_id"], entry)
        if len(sources) >= 2:
            digest = fingerprint(sorted(suite_inputs(hashes, [target]).items()))
            return {"target": target, "sources": list(sources.values())[:3], "digest": digest}
    return None


def conflicts(store, project_id, target, *, exclude=None):
    rows = store.db.execute("""
        SELECT r.id, json_extract(r.data,'$.origin'),
               coalesce(json_extract(m.data,'$.content'),json_extract(r.data,'$.title'),'')
        FROM objects r LEFT JOIN objects m ON m.kind='message' AND m.id=json_extract(r.data,'$.message_id')
        WHERE r.kind='run' AND json_extract(r.data,'$.project_id')=?
          AND json_extract(r.data,'$.status') IN ('queued','running','starting','cancelling','waiting')
          AND NOT coalesce(json_extract(r.data,'$.detached'),0)
          AND r.id IS NOT ?
          AND (? IS NULL OR json_extract(r.data,'$.origin')='user'
               OR json_extract(r.data,'$.status')!='queued'
               OR r.seq < (SELECT seq FROM objects WHERE kind='run' AND id=?))""", (project_id, exclude, exclude, exclude))
    family = next((key for key in FAMILIES if key in target.casefold()), None)
    for _, origin, request in rows:
        if origin != "user" or not request or PurePosixPath(target).name.casefold() in request.casefold():
            return True
        if family and re.search(FAMILIES[family], request, re.I):
            return True
    return False


def legacy_replay(store, run, target):
    """An approved routine can reuse the legacy runner that actually measured its original trial."""
    pattern = run.get("experiment_pattern") or {}
    if not target or pattern.get("target") != target or not pattern.get("original_chat_id"):
        return False
    prior = store.db.execute(
        "SELECT json_extract(data,'$.experiment_run_id') FROM objects WHERE kind='chat' AND id=? "
        "AND json_extract(data,'$.project_id')=?", (pattern["original_chat_id"], run["project_id"]),
    ).fetchone()
    if not prior or not prior[0]:
        return False
    inputs = store.setting("experiment-inputs:" + prior[0], {})
    return not inputs.get("all_files") and target in inputs.get("entries", ())


def policy(store, run_id, decision):
    with store.transaction():
        run = store.get("run", run_id)
        pattern = run.get("experiment_pattern")
        stopped = run["status"] in {"failed", "blocked", "interrupted", "cancelled"}
        if (not pattern or run.get("proactive_outdated") or pattern.get("original_chat_id") or run.get("retry_run_id")
                or not (run["status"] == "completed" or stopped and decision in {"mute", "undo"})):
            raise Problem(409, "Open the latest trial. It must finish before you can make it a routine.")
        watch = store.get("watch", run["watch_id"])
        rules = watch.get("learned_checks", {}).copy()
        key = pattern["target"]
        rule = rules.get(key)
        if not rule or rule["chat_id"] != run["chat_id"]:
            raise Problem(409, "This trial is no longer current.")
        choice = "pending" if decision == "undo" else decision
        if rule["decision"] != choice and choice != "pending" and rule["decision"] != "pending":
            raise Problem(409, "Undo the existing choice before choosing again.")
        rules[key] = {**rule, "decision": choice}
        store.update("watch", watch["id"], touch=False, learned_checks=rules)
        return store.update("run", run_id, touch=False, experiment_pattern={**pattern, "decision": choice})
