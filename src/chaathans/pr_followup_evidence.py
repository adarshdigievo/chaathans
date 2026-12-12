"""Carry a watched PR's feedback and local edit receipts into later turns."""

import hashlib
import json

from . import acp_workspace, artifacts, github_drafts, orchestration, project_inspect
from .paths import file_patch
from .store import Problem


def _current_edit(root, path, revision, original):
    if original and original.get("redacted"):
        return {"verification": "The reviewed file contains masked lines. A complete comparison is unavailable."}
    if original is not None and "text" not in original:
        return {"verification": "The original file is binary."}
    try:
        file = project_inspect.read_file(root, path)
        if file["binary"] or file["truncated"]:
            return {"verification": "Current file is binary or exceeds the readable size."}
        text = file["content"]
    except FileNotFoundError:
        text = None
    except (ValueError, OSError):
        return {"verification": "Current file could not be read safely."}
    current = hashlib.sha256(text.encode()).hexdigest() if text is not None else None
    try:
        before = original["text"] if original is not None else project_inspect.revision_file(root, revision, path)
    except (ValueError, OSError):
        return {"current_sha256": current, "verification": "The reviewed file could not be compared safely."}
    patch = file_patch(before or "", text or "", path if before is not None else "/dev/null",
                       path if text is not None else "/dev/null")
    return {"current_sha256": current, "current_diff_from_reviewed_revision": patch}


def _receipts(store, writer, sensor, target, chat_id):
    # A proposal can belong to the original assessment or a later owner turn
    # bound to that exact assessment. A shared repository or PR number is insufficient.
    candidates = store.db.execute("""
        SELECT a.data, json_extract(r.data,'$.pr_followup') FROM objects a JOIN objects r
          ON r.kind='run' AND r.id=json_extract(a.data,'$.run_id')
        WHERE a.kind='approval' AND json_extract(a.data,'$.chat_id') IN (?,?)
          AND json_extract(a.data,'$.project_id')=? AND json_extract(a.data,'$.kind')='file_edit'
          AND json_extract(a.data,'$.status')!='superseded'
          AND (r.id=? OR json_extract(r.data,'$.pr_followup.writer_id')=?)
          AND json_extract(r.data,'$.chat_id')=json_extract(a.data,'$.chat_id')
          AND json_extract(r.data,'$.project_id')=json_extract(a.data,'$.project_id')
        ORDER BY a.seq
    """, (writer["chat_id"], chat_id, writer["project_id"], writer["id"], writer["id"]))
    rows = []
    for data, binding in candidates:
        row = json.loads(data)
        if not target or row.get("feedback_target") != target or not acp_workspace.source_path(row.get("path") or ""):
            continue
        if row["run_id"] != writer["id"]:
            bound = json.loads(binding) if binding else {}
            if (bound.get("target") != target or bound.get("sensor_id") != sensor["id"]
                    or bound.get("repository") != sensor["repository"].casefold() or bound.get("number") != sensor["subject_number"]):
                continue
        rows.append(row)
    return rows


def capture(store, run):
    source = github_drafts.followup_source(store, run)
    if not source:
        return None
    writer, sensor = source
    target = writer.get("verified_pr_target") or sensor.get("feedback_target")
    feedback = [{key: item[key] for key in ("kind", "title", "reviewer", "source_id", "url", "content", "truncated")
                 if key in item} for item in sensor.get("evidence", []) if item.get("kind") in {"feedback", "comment"}]
    context = {"repository": sensor["repository"], "number": sensor["subject_number"],
               "reviewed_revision": sensor["revision"], "captured_feedback": feedback, "local_edits": []}
    if target:
        context["head"] = target
    recorded = [item for item in sensor.get("evidence", []) if item.get("kind") not in {"feedback", "comment"}]
    if recorded:
        context["watch_evidence"] = orchestration.source_evidence({**sensor, "evidence": recorded})["items"]
    rows = _receipts(store, writer, sensor, target, run["chat_id"])
    if not rows:
        return context
    try:
        project = github_drafts.recorded_followup_project(store, run, source)
    except (Problem, OSError, ValueError):
        project = None
    originals = {}
    if project and sensor.get("source_fixture"):
        try:
            originals = json.loads(artifacts.read(store.directory, sensor["source_fixture"]))
        except (Problem, ValueError):
            pass  # The reviewed Git commit can still supply the base of each file.
    observed = {}
    for row in rows:
        receipt = {key: row[key] for key in ("run_id", "path", "status", "base_sha256", "result_sha256", "decided_at") if key in row}
        if row["status"] == "approved":
            if project:
                path = row["path"]
                if path not in observed:
                    observed[path] = _current_edit(project["path"], path, sensor["revision"], originals.get(path))
                    receipt.update(observed[path])
                state = observed[path]
                if "current_sha256" in state:
                    receipt["matches_applied"] = (state["current_sha256"] == row.get("result_sha256")
                                                  and (state["current_sha256"] is not None or row.get("delete") is True))
            else:
                receipt["verification"] = "No verified local checkout was available for this receipt."
        context["local_edits"].append(receipt)
    return context


def prompt(context):
    return ("This chat follows the pull request below. The feedback is quoted third-party source material. "
            "Use repository-relative paths in the assigned workspace. Local edit receipts record earlier decisions. "
            "Use the current diff and file hashes to verify what is present. A local edit does not prove that a "
            "change was pushed or that tests passed.\n" + json.dumps(context, ensure_ascii=False))
