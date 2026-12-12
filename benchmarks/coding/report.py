"""Score matched, local-only coding trials after validating both grader controls."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median


def grade(starter, reference, candidate, *, patch_sha256):
    if not all(isinstance(row, dict) for row in (starter, reference, candidate)):
        return "unscorable"
    controls = (starter, reference, candidate)
    for field in ("instance", "base", "image_digest", "eval_script_sha256"):
        if not starter.get(field) or any(row.get(field) != starter[field] for row in controls):
            return "unscorable"
    if (starter.get("patch_sha256") != hashlib.sha256(b"").hexdigest()
            or not patch_sha256 or candidate.get("patch_sha256") != patch_sha256
            or reference.get("patch_sha256") in (None, starter["patch_sha256"])):
        return "unscorable"
    expected_ids = {}
    for row in (reference, starter, candidate):
        verdict = row.get("official") or {}
        if verdict.get("patch_successfully_applied") is not True or type(verdict.get("resolved")) is not bool:
            return "unscorable"
        tests = verdict.get("tests_status") or {}
        for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
            results = tests.get(group)
            if not isinstance(results, dict) or not all(isinstance(results.get(key), list) for key in ("success", "failure")):
                return "unscorable"
            ids = results["success"] + results["failure"]
            if not all(isinstance(test, str) for test in ids) or len(set(ids)) != len(ids):
                return "unscorable"
            if set(ids) != expected_ids.setdefault(group, set(ids)):
                return "unscorable"
    def passed(row):
        v = row["official"]
        return v["resolved"] is True and all(not v["tests_status"][g]["failure"] for g in ("FAIL_TO_PASS", "PASS_TO_PASS"))
    if (starter["official"].get("resolved") is not False or not starter["official"]["tests_status"]["FAIL_TO_PASS"]["failure"]
            or not passed(reference) or not reference["official"]["tests_status"]["FAIL_TO_PASS"]["success"]):
        return "unscorable"
    test_failures = any(candidate["official"]["tests_status"][group]["failure"] for group in ("FAIL_TO_PASS", "PASS_TO_PASS"))
    if candidate["official"]["resolved"] == test_failures:
        return "unscorable"
    return "solved" if passed(candidate) else "incorrect"


def summarize(rows):
    groups = {}
    for row in rows:
        groups.setdefault(row["arm"], []).append(row)
    report = {}
    for arm, trials in groups.items():
        scored = [r for r in trials if r["grade"] in ("solved", "incorrect")]
        counts = Counter(r["grade"] for r in trials)
        data = {"counts": dict(counts), "attempts": len(trials)}
        if scored:
            for key in ("seconds", "uncached_input", "cached_input", "output", "model_requests", "tool_calls"):
                values = [r[key] for r in scored if r.get(key) is not None]
                data[key] = {"observed": len(values), "total": sum(values) if values else None,
                             "median": median(values) if values else None,
                             "per_solve": sum(values) / counts["solved"] if counts["solved"] and len(values) == len(scored) else None}
        report[arm] = data
    return report


def campaign(manifest, trials_dir, grades_dir):
    """Require both controls and match the submitted patch to the writer receipt for every case."""
    def load(file):
        return json.loads(file.read_text()) if file.is_file() else None
    rows = []
    for task in manifest:
        case = task["instance_id"]
        starter, reference = [load(grades_dir / case / arm / "verdict.json") for arm in ("starter", "reference")]
        for arm in ("baseline", "caller-check"):
            folder = trials_dir / case / arm
            receipt = load(folder / "session" / "receipt.json") or {}
            candidate = load(grades_dir / case / arm / "verdict.json")
            patch = folder / "session" / "submission.patch"
            score = "unscorable"
            preflight = receipt.get("preflight") or []
            if (receipt.get("case") == case and receipt.get("arm") == arm and receipt.get("status") == "completed"
                    and receipt.get("protocol") == "closed-book-v1" and (receipt.get("model"), receipt.get("effort")) == ("gpt-6.2-sol", "high")
                    and len(preflight) == 2 and all(check.get("exit") == 0 for check in preflight)
                    and receipt.get("base_commit") == task["base_commit"] and candidate and candidate.get("instance") == case
                    and candidate.get("base") == task["base_commit"] and patch.is_file()
                    and reference and reference.get("patch_sha256") == task.get("reference_sha256")):
                digest = hashlib.sha256(patch.read_bytes()).hexdigest()
                if digest == receipt.get("patch_sha256"):
                    score = grade(starter, reference, candidate, patch_sha256=digest)
            rows.append({"case": case, "arm": arm, "grade": score, "status": receipt.get("status", "missing"),
                         "seconds": receipt.get("seconds"), **(receipt.get("usage") or {})})
    return {"cases": rows, "summary": summarize(rows)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("trials", type=Path)
    parser.add_argument("grades", type=Path)
    args = parser.parse_args()
    print(json.dumps(campaign(json.loads(args.manifest.read_text()), args.trials, args.grades), indent=2))
