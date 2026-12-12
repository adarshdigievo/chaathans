"""Compact evidence and explicit owner decisions from idle project experiments."""

import json
import math
import re
from collections import defaultdict
from .store import Problem, now


# a is an approval row. Only finished local file proposals can wait for adoption
# while independent work continues. Older proposals need no extra marker.
OPTIONAL_FILE_REVIEW = """(
    json_extract(a.data,'$.kind') IS 'file_edit' AND json_extract(a.data,'$.status') IS 'pending'
    AND coalesce(json_extract(a.data,'$.applying'),0) IS 0
    AND json_type(a.data,'$.path') IS 'text' AND length(json_extract(a.data,'$.path'))>0
    AND json_extract(a.data,'$.feedback_target') IS NULL AND json_extract(a.data,'$.github_work') IS NULL
    AND EXISTS (SELECT 1 FROM objects r WHERE r.kind='run' AND r.id=json_extract(a.data,'$.run_id')
        AND json_extract(r.data,'$.experiment') IS 1 AND json_extract(r.data,'$.status') IS 'completed'
        AND json_extract(r.data,'$.github_work') IS NULL
        AND length(json_extract(a.data,'$.chat_id'))>0
        AND json_extract(a.data,'$.chat_id')=json_extract(r.data,'$.chat_id')
        AND length(json_extract(a.data,'$.project_id'))>0
        AND json_extract(a.data,'$.project_id')=json_extract(r.data,'$.project_id'))
)"""


def optional_file_ids(store, approvals):
    candidates = [item["id"] for item in approvals if item.get("kind") == "file_edit" and item["status"] == "pending"]
    if not candidates:
        return set()
    rows = store.db.execute(f"""SELECT a.id FROM objects a WHERE a.kind='approval'
        AND a.id IN (SELECT value FROM json_each(?)) AND {OPTIONAL_FILE_REVIEW}""", (json.dumps(candidates),))
    return {row[0] for row in rows}


def measured_verdict(evidence):
    """Compare only the same host-run suite on the original and candidate."""
    pairs = {}
    partial = False
    for entry in evidence if isinstance(evidence, list) else []:
        if not isinstance(entry, dict) or entry.get("source") != "experiment_eval" or entry.get("kind") != "check":
            continue
        suite, phase, code = entry.get("suite"), entry.get("phase"), entry.get("exit_code")
        if not suite and phase == "baseline" and entry.get("title") == "Baseline · No matching tests":
            # A new check can subsequently be replayed on both copies.
            continue
        if not isinstance(suite,str) or not suite or phase not in ("baseline", "candidate") or type(code) is not int or code < 0:
            partial = True
            continue
        pair = pairs.setdefault(suite, {})
        if phase in pair:
            partial = True
        pair[phase] = entry

    trends = set()
    same_metric = still_fails = False
    for pair in pairs.values():
        if set(pair) != {"baseline", "candidate"}:
            partial = True
            continue
        before, after = pair["baseline"], pair["candidate"]
        if before["exit_code"] or after["exit_code"]:
            if before["exit_code"] and after["exit_code"]:
                still_fails = True
            else:
                trends.add("improved" if after["exit_code"] == 0 else "regressed")
            continue
        base = before.get("metrics", {})
        candidate = after.get("metrics", {})
        if not isinstance(base,dict) or not isinstance(candidate,dict) or base.keys() != candidate.keys():
            partial = True
            continue
        for name, value in base.items():
            measured = candidate[name]
            if (not isinstance(name, str) or type(value) not in {int, float} or type(measured) not in {int, float}
                    or abs(value) > 1e100 or abs(measured) > 1e100 or not math.isfinite(value) or not math.isfinite(measured)):
                partial = True
                continue
            key = name.lower()
            if key in {"total", "cases", "samples", "tests", "count", "n", "total_cases", "num_samples", "n_samples"}:
                partial |= measured != value
            elif measured == value:
                same_metric = True
            elif re.fullmatch(r"(accuracy|correct|passed|tests passed|cases passed)( \(out of \d+\))?|score \(out of \d+\)", key):
                trends.add("improved" if measured > value else "regressed")
            elif key in {"error_rate", "error rate", "errors", "failures", "latency_ms", "latency_seconds"}:
                trends.add("improved" if measured < value else "regressed")
            else:
                # Arbitrary JSON measurements carry no preferred direction.
                trends.add("changed")
    if not pairs or partial:
        return "incomplete"
    if {"improved", "regressed"} <= trends or ("improved" in trends and still_fails):
        return "mixed"
    if "changed" in trends:
        return "changed"
    if trends:
        return next(iter(trends))
    if still_fails:
        return "still_fails"
    return "unchanged" if same_metric else "passing"


def backfill_verdicts(db):
    rows = db.execute("""SELECT id,CASE WHEN json_type(data,'$.evidence')='array' THEN json_extract(data,'$.evidence')
        ELSE '[]' END,json_extract(data,'$.experiment_result')
        FROM objects WHERE kind='run' AND json_type(data,'$.experiment_result')='object'
        AND json_type(data,'$.experiment_result.verdict') IS NULL""")
    for identifier, raw, report_json in rows:
        evidence = json.loads(raw)
        if not any(isinstance(e,dict) and e.get("source") == "experiment_eval" for e in evidence):
            # Old reports also kept the host-authenticated phase and original suite title.
            report = json.loads(report_json)
            evidence = []
            checks = report.get("checks")
            for check in checks if isinstance(checks,list) else []:
                if not isinstance(check,dict):
                    continue
                phase = check.get("phase")
                if phase in ("baseline", "candidate"):
                    title = check.get("title")
                    prefix, _, suite = (title if isinstance(title,str) else "").partition(" · ")
                    if prefix != phase.capitalize() and not (phase == "baseline" and prefix == "Baseline replay"):
                        suite = None
                    evidence.append({**check, "kind":"check", "source":"experiment_eval", "suite":suite})
            # Summary-only metric tables omit unpaired measurements and their original keys.
            if report.get("metrics"):
                evidence.append({"kind":"check", "source":"experiment_eval"})
        db.execute("UPDATE objects SET data=json_set(data,'$.experiment_result.verdict',?) WHERE kind='run' AND id=?",
                   (measured_verdict(evidence), identifier))


def file_changes(fingerprints):
    """Display unambiguous content-preserving moves while retaining both individual file decisions."""
    added, deleted = defaultdict(list), defaultdict(list)
    for path, (before, after) in fingerprints.items():
        if before is None and after is not None:
            added[after].append(path)
        elif before is not None and after is None:
            deleted[before].append(path)
    moves = {names[0]: deleted[key][0] for key, names in added.items()
             if len(names) == 1 and len(deleted.get(key, ())) == 1}
    sources = set(moves.values())
    changes = []
    for path, (before, after) in fingerprints.items():
        if path in moves:
            changes.append({"operation": "renamed", "from_path": moves[path], "path": path})
        elif path not in sources:
            operation = "deleted" if after is None else "added" if before is None else "modified"
            changes.append({"operation": operation, "path": path})
    return changes


def result(run, proposals=()):
    checks, paths = [], {}
    restrictions = []
    measurements = {}
    workspace = None
    fingerprints = {}
    for item in run.get("evidence", []):
        kind = item.get("kind")
        if kind == "workspace" and item.get("source") == "experiment_workspace":
            workspace = {"title": item["title"], "detail": item.get("content", "")[:400]}
            if item.get("command_access") in ("isolated", "unavailable"):
                workspace["command_access"] = item["command_access"]
        elif kind == "permission" and item.get("source") == "background_policy" and item.get("content"):
            restrictions.append(item["content"])
        elif kind == "diff" and isinstance(item.get("path"), str) and item["path"]:
            paths[item["path"]] = None
            if ("base_sha256" in item and "result_sha256" in item
                    and all(v is None or isinstance(v, str) for v in (item["base_sha256"], item["result_sha256"]))
                    and (item["base_sha256"] or item["result_sha256"])):
                fingerprints[item["path"]] = item["base_sha256"], item["result_sha256"]
        elif kind == "check":
            code = item.get("exit_code")
            check = {"title": item["title"], "outcome": "unknown", "detail": item.get("content", "")[:640]}
            if type(code) is int:
                check.update(exit_code=code, outcome="passed" if code == 0 else "failed")
            if item.get("source") == "experiment_eval" and item.get("phase") in {"baseline", "candidate"}:
                check["phase"] = item["phase"]
                if check["outcome"] == "passed" and item.get("suite") and isinstance(item.get("metrics"), dict):
                    measurements.setdefault(item["suite"], {})[item["phase"]] = item["metrics"]
            checks.append(check)
    metrics = []
    for suite, phases in measurements.items():
        candidate = phases.get("candidate", {})
        for name, baseline in phases.get("baseline", {}).items():
            if name in candidate:
                metrics.append({"suite": suite, "name": name, "baseline": baseline, "candidate": candidate[name]})
    # Tool activity and logs can consume the evidence budget before the final scan.
    # Every persisted file proposal still belongs in the experiment report.
    for proposal in proposals:
        if proposal.get("kind") == "file_edit" and proposal.get("path") and proposal.get("status") != "superseded":
            path = proposal["path"]
            paths[path] = None
            if "base_sha256" in proposal and "result_sha256" in proposal:
                fingerprints[path] = proposal["base_sha256"], proposal["result_sha256"]
    return {"workspace": workspace, "changed_files": list(paths), "checks": checks, "metrics": metrics,
            **({"file_changes": file_changes(fingerprints)} if fingerprints and len(fingerprints) == len(paths) else {}),
            **({"restrictions": restrictions} if restrictions else {}),
            "verdict": measured_verdict(run.get("evidence", []))}


def reserve_evaluation(existing, entry):
    if entry.get("source") != "experiment_eval" or entry.get("phase") not in {"baseline", "candidate"}:
        return False
    # A host-authenticated measurement needs both receipts, even when the
    # agent used many other tools or selected several independent commands.
    recorded = {(old.get("phase"), old.get("title")) for old in existing
                if old.get("source") == "experiment_eval"}
    return (entry["phase"], entry["title"]) not in recorded


def recorded_summary(run):
    """Give a tool-only experiment a written result without inventing an agent verdict."""
    report = result(run)
    lines = ["Chaathans recorded these results. The agent ended its turn without a written recommendation."]
    for metric in report["metrics"][:6]:
        lines.append(f'{metric["suite"]} measured {metric["name"]} at {metric["baseline"]} before and {metric["candidate"]} after.')
    checks = [c for c in report["checks"] if c.get("phase")]
    for check in checks[:8]:
        if not report["metrics"] or check["outcome"] != "passed":
            lines.append(f'{check["title"]} — {check["outcome"]}.')
    if paths := report["changed_files"]:
        lines.append("The private copy contains changes to " + ", ".join(paths[:8]) + (" …" if len(paths) > 8 else "."))
    if not checks:
        commands = [e for e in run.get("evidence", []) if e.get("source") == "experiment_command"]
        if commands:
            code = commands[-1].get("exit_code")
            lines.append((f"The last isolated command exited with code {code}." if isinstance(code, int) else
                          "The last isolated command has no exit code.") + " No baseline and candidate comparison was recorded.")
        else:
            lines.append("No evaluation results were recorded.")
    lines.extend(report.get("restrictions", []))
    return "\n\n".join(lines)


def proposal_status(store, run):
    if not (run.get("experiment") or run.get("github_work")):
        return "pending"
    current = store.get("run", run["id"])["status"]
    if current in {"failed", "interrupted", "blocked", "cancelled"}:
        return "superseded"
    if run.get("github_work"):
        return "preparing"
    return "pending" if current == "completed" else "preparing"


def feedback(store, identifier, decision):
    with store.transaction():
        run = store.get("run", identifier)
        if run.get("proactive_outdated"):
            raise Problem(409, run["proactive_outdated"])
        if not run.get("experiment") or run["status"] != "completed":
            raise Problem(409, "Choose a completed project experiment.")
        store.get("project", run["project_id"])
        if store.db.execute(
            """SELECT 1 FROM objects WHERE kind='approval' AND json_extract(data,'$.run_id')=?
               AND coalesce(json_extract(data,'$.status'),'') NOT IN ('approved','rejected','stale','superseded','deferred') LIMIT 1""",
            (identifier,),
        ).fetchone():
            raise Problem(409, "Record your decision on the proposed change.")
        if (run.get("experiment_feedback") or {}).get("decision") == decision:
            return run
        return store.update("run", identifier, touch=False,
                            experiment_feedback={"decision": decision, "at": now()})


def finish(store, run):
    proposals = store.items("approval", run_id=run["id"])
    report = result(run, proposals)
    if run.get("followup_candidate"):
        from . import followup_watches
        followup_watches.finish(store, run)
    for proposal in proposals:
        if proposal["status"] == "preparing" and run["status"] == "completed":
            store.update("approval", proposal["id"], status="pending")
        elif proposal["status"] in {"preparing", "pending"} and run["status"] != "completed":
            store.update("approval", proposal["id"], status="superseded")
    if run["status"] in {"completed", "failed", "interrupted", "blocked"}:
        store.update("chat", run["chat_id"], latest_result_id=run["id"])
    return store.update("run", run["id"], touch=False, experiment_result=report)


def owner_decisions(store, project_id):
    """Return recent choices with their original scope, without file contents or inferred rules."""
    rows = store.db.execute("""
        WITH experiments AS (
            SELECT id, data, seq FROM objects
            WHERE kind='run' AND json_extract(data,'$.project_id')=?
              AND json_extract(data,'$.experiment')=1
        ), choices AS (
            SELECT a.id AS choice_id, r.id AS run_id, json_extract(a.data,'$.status') AS decision,
                   json_extract(a.data,'$.title') AS subject, json_extract(r.data,'$.summary') AS summary,
                   coalesce(json_extract(a.data,'$.decided_at'),json_extract(a.data,'$.updated_at')) AS stamp,
                   a.seq AS sequence
            FROM objects a JOIN experiments r ON r.id=json_extract(a.data,'$.run_id')
            WHERE a.kind='approval' AND json_extract(a.data,'$.status') IN ('approved','rejected')
            UNION ALL
            SELECT NULL, id, json_extract(data,'$.experiment_feedback.decision'),
                   json_extract(data,'$.title'), json_extract(data,'$.summary'),
                   json_extract(data,'$.experiment_feedback.at'), seq FROM experiments
            WHERE json_extract(data,'$.experiment_feedback.decision') IN ('useful','skip')
        ), ranked AS (
            SELECT *, row_number() OVER (PARTITION BY run_id ORDER BY stamp DESC,sequence DESC) AS run_rank,
                      row_number() OVER (PARTITION BY run_id,decision ORDER BY stamp DESC,sequence DESC) AS decision_rank
            FROM choices
        )
        -- Give each recent experiment one choice first, then represent mixed
        -- decisions before adding more files with the same outcome.
        SELECT choice_id,run_id,decision,substr(subject,1,320),substr(summary,1,320) FROM ranked
        ORDER BY (run_rank=1) DESC,decision_rank,stamp DESC,sequence DESC LIMIT 8
    """, (project_id,)).fetchall()
    return [
        {"kind": "feedback", "title": f"Owner decision: {decision}", "status": decision, "run_id": run_id,
         **({"approval_id": choice_id} if choice_id else {}),
         "content": f"{decision}: {subject or 'Experiment'}. Earlier report: {summary or ''}"}
        for choice_id, run_id, decision, subject, summary in rows
    ]
