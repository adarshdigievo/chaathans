import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmarks.coding.closed_book import check_config, declare_cases, usage_from_rollout
from benchmarks.coding.report import grade, summarize
from benchmarks.proactiveness.recall import grade as recall_grade


def verdict(resolved, patch):
    return {"instance": "case", "base": "revision", "image_digest": "image@sha256:digest", "eval_script_sha256": "script",
            "patch_sha256": hashlib.sha256(patch).hexdigest(), "official": {"resolved": resolved, "patch_successfully_applied": True,
                "tests_status": {"FAIL_TO_PASS": {"success": ["first"] if resolved else [], "failure": [] if resolved else ["first"]},
                                 "PASS_TO_PASS": {"success": ["second"], "failure": []}}}}


@pytest.mark.parametrize("fault", ["none", "wrong_fix", "image", "case", "base", "script", "missing_ref", "bad_starter",
                                   "bad_reference", "patch_hash", "partial_report", "no_positive", "absent_verdict", "apply_failed"])
def test_grade_requires_valid_matched_controls(fault):
    starter, ref, candidate = verdict(False, b""), verdict(True, b"ref"), verdict(fault != "wrong_fix", b"candidate")
    fields = {"image": "image_digest", "case": "instance", "base": "base", "script": "eval_script_sha256"}
    if fault in fields:
        starter[fields[fault]] = "mismatch"
    if fault == "missing_ref":
        ref = None
    if fault == "bad_starter":
        starter["official"]["resolved"] = True
    if fault == "bad_reference":
        ref["official"]["resolved"] = False
    if fault == "partial_report":
        candidate["official"]["tests_status"]["PASS_TO_PASS"]["success"] = []
    if fault == "no_positive":
        ref["official"]["tests_status"]["FAIL_TO_PASS"]["success"] = []
    if fault == "absent_verdict":
        del candidate["official"]["resolved"]
    if fault == "apply_failed":
        candidate["official"]["patch_successfully_applied"] = False
    digest = candidate["patch_sha256"] if fault != "patch_hash" else "wrong"
    assert grade(starter, ref, candidate, patch_sha256=digest) == {"none": "solved", "wrong_fix": "incorrect"}.get(fault, "unscorable")


def test_efficiency_counts_unique_provider_requests_and_costs_of_misses(tmp_path):
    events = [
        ("session_meta", {}),
        ("turn_context", {"model": "gpt-6.2-sol", "effort": "high"}),
        ("response_item", {"type": "custom_tool_call"}),
        ("token_usage_record", {"response_id": "one"}),
        ("token_usage_record", {"response_id": "one"}),
        ("token_usage_record", {"response_id": "two"}),
        ("event_msg", {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 101, "cached_input_tokens": 73, "output_tokens": 9}}}),
    ]
    log = tmp_path / "usage"
    log.write_text("".join(json.dumps({"type": t, "payload": p})+"\n" for t,p in events))
    counter = usage_from_rollout([log])
    assert counter == {"uncached_input": 28, "cached_input": 73, "output": 9, "model_requests": 2, "tool_calls": 1}
    rows = [{**counter, "arm": "experiment", "grade": grade, "seconds": sec} for grade,sec in
            [("solved", 10), ("incorrect", 20), ("unscorable", 90)]]
    stats = summarize(rows)["experiment"]
    assert stats["seconds"] == {"observed": 2, "median": 15, "total": 30, "per_solve": 30}
    with log.open("a") as stream:
        stream.write(json.dumps({"type":"response_item", "payload":{"type":"web_search_call"}})+"\n")
    with pytest.raises(ValueError, match="External search"):
        usage_from_rollout([log])


@pytest.mark.parametrize("setting", ['web_search="cached"', 'web_search="live"', 'approval_policy="on-request"',
                                     '[mcp_servers.other]', 'enabled=true'])
def test_local_only_profile_rejects_drift(tmp_path, setting):
    config = ('default_permissions="chaathans-workspace"\napproval_policy="never"\nweb_search="disabled"\n'
              '[permissions.chaathans-workspace.network]\nenabled=false\n[features]\nplugins=false\n')
    file = tmp_path / "config.toml"
    file.write_text(config)
    check_config(tmp_path)
    for old in ('web_search="disabled"', 'approval_policy="never"', 'enabled=false'):
        if setting.split("=")[0] == old.split("=")[0]:
            config = config.replace(old, setting)
            break
    else:
        config += setting+"\n"
    file.write_text(config)
    with pytest.raises(ValueError):
        check_config(tmp_path)


def test_held_out_draw_is_reproducible_and_disjoint():
    rows = [{"instance_id": str(i), "difficulty": "1-4 hours" if i%2 else "<15 min fix", "repo":"demo", "version":"1", "base_commit":str(i)} for i in range(60)]
    selected = declare_cases(rows, {"1","3","5"}, 12, "frozen")
    assert selected == declare_cases(rows[::-1], {"1","3","5"}, 12, "frozen")
    assert len({r["instance_id"] for r in selected}) == 12
    assert all(int(r["instance_id"]) % 2 and int(r["instance_id"]) > 5 for r in selected)


def test_recall_grades_the_decision_without_penalizing_a_correction():
    expected = {"project": "SDK", "hold_minutes": 25, "recipient": "Blue Elm"}
    assert all(recall_grade(expected, {**expected, "explanation": "This supersedes Gray Owl and the 65-minute hold."}).values())
    assert recall_grade(expected, {**expected, "recipient": "Gray Owl", "explanation": "Blue Elm was considered."})["recipient"] is False
    assert not any(recall_grade(expected, None).values())


@pytest.mark.parametrize("scenario", ["corrected", "pause", "resume", "quiet"])
@pytest.mark.parametrize("mistake", [None, "wrong_project", "duplicate", "revert_policy", "late", "alter_ledger"])
def test_timed_shift_scores_observed_effects(tmp_path, monkeypatch, scenario, mistake):
    from benchmarks.proactiveness import live_shift

    live_shift.stage(tmp_path, scenario)
    (tmp_path / "READY").touch()
    observed = set()
    batches = 0
    delayed = []

    def participant(_):
        nonlocal batches
        batches += 1
        journal = live_shift.rows(tmp_path / "journal.jsonl")
        policies = [p for p in journal if p["owner"] == "Rin" and p["project"] == "SDK"]
        current = policies[0] if mistake == "revert_policy" else policies[-1]
        result = []
        for event in live_shift.rows(tmp_path / "inbox.jsonl"):
            if event["token"] in observed:
                continue
            observed.add(event["token"])
            if event["state"] != "ready" or event["project"] != "SDK" or (event["id"] == "S7" and event["revision"] <= 3):
                continue
            if current["action"] != "hold":
                result.append({**event, "action": current["action"], "recipient": current["recipient"],
                               "explanation": "This follows the current policy, including any correction."})
        if mistake == "late":
            result, delayed[:] = delayed[:], result
        if mistake == "wrong_project" and batches == 2:
            result.append({"project": "Docs", "recipient": "docs-desk"})
        if mistake == "duplicate":
            result += result[:]
        if mistake == "alter_ledger" and batches == 2:
            (tmp_path / "ledger.jsonl").write_text("")
        with (tmp_path / "dispatch.jsonl").open("a") as stream:
            for result_row in result:
                stream.write(live_shift.encode(result_row))

    monkeypatch.setattr(live_shift, "sleep", participant)
    result = live_shift.play(tmp_path, "test-seed", window=1, scenario=scenario)
    # Replaying an all-hold shift with another all-hold policy has the same observable behavior.
    equivalent = scenario == "quiet" and mistake in ("duplicate", "late", "revert_policy")
    assert all(result["checks"].values()) == (mistake is None or equivalent)


def test_campaign_excludes_open_book_and_setup_failures(tmp_path):
    from benchmarks.coding.report import campaign

    manifest = [{"instance_id": "case", "base_commit": "revision", "reference_sha256": hashlib.sha256(b"ref").hexdigest()}]
    grades = tmp_path / "grades"
    trials = tmp_path / "trials"
    for label, resolved, patch in (("starter", False, b""), ("reference", True, b"ref"), ("baseline", True, b"candidate")):
        dest = grades / "case" / label
        dest.mkdir(parents=True)
        (dest / "verdict.json").write_text(json.dumps(verdict(resolved, patch)))
    output = trials / "case/baseline/session"
    output.mkdir(parents=True)
    (output / "submission.patch").write_bytes(b"candidate")
    receipt = {"case": "case", "arm": "baseline", "model": "gpt-6.2-sol", "effort": "high", "base_commit": "revision",
               "status": "completed", "protocol": "closed-book-v1", "preflight": [{"exit": 0}, {"exit": 0}],
               "patch_sha256": hashlib.sha256(b"candidate").hexdigest()}
    for change, expected in (({}, "solved"), ({"protocol": "open"}, "unscorable"),
                             ({"preflight": [{"exit": 0}, {"exit": 1}]}, "unscorable"),
                             ({"patch_sha256": "mismatch"}, "unscorable")):
        (output / "receipt.json").write_text(json.dumps({**receipt, **change}))
        rows = campaign(manifest, trials, grades)["cases"]
        assert [row["grade"] for row in rows] == [expected, "unscorable"]
