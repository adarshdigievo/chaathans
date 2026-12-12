import json
from pathlib import Path

import pytest

from chaathans import artifacts, experiment_results
from chaathans.drafts import create_draft
from chaathans.store import now
from test_core_api import Runtime, mark_project_idle, client, eventually, post, project


def test_experiment_feedback_is_revisable_and_scoped_to_completed_project_reports(tmp_path):
    data = tmp_path / "data"
    with client(data) as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        store = http.app.state.host.store
        def setup():
            run = store.add("run", project_id=p["id"], chat_id=chat["id"], experiment=True, origin="watch",
                            status="completed", title="Measure latency", summary="No change in the sample.")
            draft = store.add("approval", project_id=p["id"], run_id=run["id"], status="superseded")
            return run, draft
        run, draft = http.portal.call(setup)
        path = "/runs/" + run["id"] + "/experiment-feedback"
        assert http.post("/api"+path, json={"decision":"approve"}).status_code == 422
        first = post(http, path, {"decision": "useful"})["experiment_feedback"]
        assert post(http, path, {"decision": "useful"})["experiment_feedback"] == first
        store.update("approval", draft["id"], status="pending")
        assert http.post("/api"+path, json={"decision":"skip"}).status_code == 409
        store.update("approval", draft["id"], status="stale")
        post(http, path, {"decision":"skip"})
    with client(data) as http:
        store = http.app.state.host.store
        decisions = http.portal.call(experiment_results.owner_decisions, store, p["id"])
        assert [d["status"] for d in decisions] == ["skip"]
        assert decisions[0]["run_id"] == run["id"] and not http.portal.call(experiment_results.owner_decisions, store, "other")
        def add_foreground():
            return store.add("run", project_id=p["id"], chat_id=chat["id"], origin="user", status="completed")
        foreground = http.portal.call(add_foreground)
        assert http.post("/api/runs/"+foreground["id"]+"/experiment-feedback",json={"decision":"useful"}).status_code==409


def test_unfinished_experiment_cannot_apply_and_a_failed_attempt_retries_in_a_fresh_session(tmp_path):
    with client(tmp_path/"data") as http:
        p = project(http, tmp_path, role="Maintainer")
        http.patch("/api/preferences", json={"initiative":"high", "provider":"test", "auto_suggestions":False})
        repo = Path(p["path"])
        host = http.app.state.host
        def setup():
            store = host.store
            chat = store.add("chat", project_id=p["id"], origin="watch", watch_kind="initiative", title="Experiment")
            watch = store.add("watch", project_id=p["id"], name="Improve", kind="initiative", prompt="Check the project.",
                              enabled=True, next_check_at="2099-01-01", watch_chat_id=chat["id"])
            sensor = store.add("run", project_id=p["id"], chat_id=chat["id"], watch_id=watch["id"], origin="watch",
                               title="Check", revision="day:2026-11-23", status="completed", evidence=[], finished_at=now())
            run = store.add("run", project_id=p["id"], chat_id=chat["id"], watch_id=watch["id"], source_run_id=sensor["id"],
                            experiment=True, title="Experiment", origin="watch", provider="test", model=None, effort=None,
                            status="running", assigned=False, evidence=[], started_at=now(), session_key="old")
            store.update("chat", chat["id"], experiment_run_id=run["id"])
            draft = create_draft(store, run, {"path":"candidate.py","content":"0","base_sha256":None})
            return run, draft
        run, draft = http.portal.call(setup)
        assert http.post("/api/approvals/"+draft["id"]+"/approve",json={}).status_code == 409
        http.portal.call(host.finish, run, "failed", "Test worker stopped.")
        assert not (repo/"candidate.py").exists()
        assert http.get("/api/state").json()["approvals"][0]["status"] == "superseded"
        assert http.get("/api/chats/"+run["chat_id"]).json()["latest_result_id"] == run["id"]
        retry = post(http, "/runs/"+run["id"]+"/retry")["run"]
        assert retry["id"] != run["id"] and retry["retry_of"] == run["id"] and not retry["evidence"]
        eventually(lambda: http.get("/api/runs/"+retry["id"]).json()["status"]=="completed")
        detail = http.get("/api/chats/"+run["chat_id"]).json()
        assert detail["experiment_run_id"] == detail["latest_result_id"] == retry["id"]
        assert http.get("/api/runs/"+run["id"]).json()["status"] == "failed"
        assert not (repo/"candidate.py").exists()


def test_experiment_only_compares_same_suite_with_two_measured_successes():
    def measurement(suite, phase, code, value):
        return {"kind":"check","source":"experiment_eval","title":suite,"suite":suite,"phase":phase,
                "content":"A sample","exit_code":code,"metrics":{"correct":value}}
    evidence = [measurement("eval", "baseline", 0, 1),measurement("eval", "candidate", 0, 4),
                measurement("bench", "baseline", 1, 9),measurement("bench", "candidate", 0, 10),
                measurement("different", "baseline", 0, 22), {"kind":"check","title":"Unverified","content":"I passed."}]
    report = experiment_results.result({"evidence":evidence})
    assert report["metrics"] == [{"name":"correct","suite":"eval","baseline":1,"candidate":4}]
    assert report["checks"][-1]["outcome"]=="unknown"
    assert report["verdict"] == "incomplete"


@pytest.mark.parametrize("baseline,candidate,expected", [
    ((1, {}), (1, {}), "still_fails"),
    ((1, {}), (0, {}), "improved"),
    ((0, {}), (1, {}), "regressed"),
    ((0, {}), (0, {}), "passing"),
    ((0, {"accuracy": 0.7}), (0, {"accuracy": 0.7}), "unchanged"),
    ((0, {"accuracy": 0.7}), (0, {"accuracy": 0.6}), "regressed"),
    ((0, {"accuracy": 0.7, "latency_ms": 10}), (0, {"accuracy": 0.8, "latency_ms": 20}), "mixed"),
    ((0, {"widgets": 6}), (0, {"widgets": 5}), "changed"),
    ((0, {"correct": 3, "cases": 4}), (0, {"correct": 7, "cases": 8}), "incomplete"),
    ((0, {"Correct (out of 4)": 3}), (0, {"Correct (out of 5)": 3}), "incomplete"),
    ((0, {"unchanged": 3}), (0, {"unchanged": 3, "new": 0}), "incomplete"),
    ((0, {"cases": 4}), (0, {"cases": 4}), "passing"),
    ((0, {}), (None, {}), "incomplete"),
])
def test_verdict_compares_recorded_outcomes_and_comparable_metrics(baseline, candidate, expected):
    evidence = [{"kind":"check", "source":"experiment_eval", "suite":"python eval.py", "title":phase,
                 "phase":phase, "exit_code":code, "metrics":values}
                for phase, (code,values) in [("baseline", baseline), ("candidate", candidate)]]
    assert experiment_results.result({"evidence":evidence})["verdict"] == expected
    evidence.append({**evidence[-1], "suite":"python eval.py (proposed)"})
    assert experiment_results.result({"evidence":evidence})["verdict"] == "incomplete"
    assert experiment_results.result({"evidence":[{**e, "source":"native_tool"} for e in evidence]})["verdict"] == "incomplete"


def test_older_experiment_reports_gain_a_verdict_without_touching_activity(tmp_path):
    from chaathans.store import Store

    store = Store(tmp_path)
    try:
        checks = [{"title":phase.capitalize()+" · python eval.py", "outcome":"failed", "exit_code":1, "phase":phase}
                  for phase in ["baseline", "candidate"]]
        run = store.add("run", experiment=True, origin="watch", status="completed", experiment_result={"checks":checks})
        malformed = store.add("run", experiment=True, evidence="[truncated", experiment_result={
            "checks":[None, {"phase": "candidate", "exit_code": 0}]})
        bad_metrics = store.add("run", experiment=True, experiment_result={}, evidence=[
            {"kind":"check", "source":"experiment_eval", "suite":"eval.py", "phase":phase, "exit_code":0,
             "metrics": ["accuracy"]} for phase in ("baseline", "candidate")])
    finally:
        store.close()
    store = Store(tmp_path)
    try:
        restored = store.get("run",run["id"])
        assert restored["experiment_result"]["verdict"] == "still_fails"
        assert restored["updated_at"] == run["updated_at"]
        for legacy in (malformed, bad_metrics):
            assert store.get("run", legacy["id"])["experiment_result"]["verdict"] == "incomplete"
    finally:
        store.close()


def test_original_suite_and_replayed_new_check_cannot_share_a_baseline():
    def check(phase, suite, code):
        return {"source":"experiment_eval", "kind":"check", "phase":phase, "suite":suite, "exit_code":code}
    original = [check("baseline","eval.py",0), check("candidate","eval.py",1)]
    replay = [check("baseline","eval.py (new check)",1), check("candidate","eval.py (new check)",0)]
    assert experiment_results.measured_verdict(original + replay) == "mixed"
    assert experiment_results.measured_verdict(original[:1] + replay[1:]) == "incomplete"
    assert experiment_results.measured_verdict(original + original[:1]) == "incomplete"


def test_tool_only_experiment_delivers_measured_results_to_chat_and_reviewer(tmp_path):
    class ToolOnly(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            for i in range(32):
                await emit({"type":"evidence","kind":"artifact","title":f"Step {i}","content":"test output"})
            for i in range(19):
                await emit({"type":"evidence", "kind":"check", "source":"experiment_command",
                            "title":f"Command {i}", "content":"local result", "exit_code":int(i == 0)})
            for _ in range(2):
                await emit({"type":"evidence","kind":"permission","source":"background_policy",
                            "title":"Command","content":"Command was outside the permissions granted to this background run."})
            for phase, value in [("baseline", 6), ("candidate", 9)]:
                await emit({"type":"evidence", "kind":"check", "source":"experiment_eval",
                            "suite":"eval.py", "title":phase, "phase":phase,
                            "exit_code":0, "metrics":{"correct":value}, "content":f"Correct: {value}/9"})
            return {"text":"", "session_id":"fixture", "stop_reason":"end_turn"}

    with client(tmp_path / "state", ToolOnly()) as http:
        p = project(http, tmp_path, role="Maintainer")
        Path(p["path"], "eval.py").write_text("print(1)\n")
        http.patch("/api/preferences", json={"initiative":"high","provider":"test","auto_suggestions":False})
        host = http.app.state.host
        http.portal.call(mark_project_idle, host.store, p["id"])
        run = eventually(lambda: next((r for r in http.get("/api/state").json()["runs"]
                                       if r.get("experiment") and r["status"] == "completed"), None))
        chat = http.get("/api/chats/" + run["chat_id"]).json()
        answer = next(m["content"] for m in chat["messages"] if m["id"] == run["final_message_id"])
        assert "6 before and 9 after" in answer and "without a written recommendation" in answer
        check = json.loads(artifacts.read(host.store.directory, run["review_digest"]))
        assert check["answer"] == answer and check["answer_source"] == "recorded_checks"
        commands = [row for row in check["experiment_result"]["checks"] if row["title"].startswith("Command ")]
        assert len(commands) == 16 and commands[0]["exit_code"] == 1
        assert commands[-1]["title"] == "Command 18" and commands[-1]["exit_code"] == 0
        assert check["experiment_result"]["metrics"][0]["candidate"] == 9
        assert check["experiment_result"]["restrictions"] == ["Command was outside the permissions granted to this background run."]
        assert answer.count("Command was outside") == 1
        assert run["experiment_result"]["verdict"] == "improved"
        assert "after the writer replies" in check["evaluation_context"]["timing"]


def test_next_idle_agent_sees_distinct_owner_decisions_after_a_large_patch(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path, role="Maintainer")
        Path(p["path"], "eval.py").write_text("print(1)\n")
        host = http.app.state.host
        def previous_work():
            store = host.store
            for day, decision, title, project_id in [
                (1, "skip", "Try generated fixtures", p["id"]),
                (2, "useful", "Compare parser scores", p["id"]),
                (3, "skip", "Unrelated project note", "other"),
            ]:
                store.add("run", project_id=project_id, origin="watch", status="completed", title=title,
                          summary=title, experiment=True, experiment_feedback={
                              "decision": decision, "at": f"2026-01-0{day}T12:00:00Z"})
            run = store.add("run", project_id=p["id"], origin="watch", status="completed",
                            title="Improve coverage", summary="Reviewed a multi-file change.", experiment=True)
            for minute in range(13):
                store.add("approval", project_id=p["id"], run_id=run["id"],
                          title=f"Change file-{minute}.py", status="approved" if minute else "rejected",
                          decided_at=f"2026-01-04T12:{minute:02}:00Z")
        http.portal.call(previous_work)
        http.portal.call(mark_project_idle, host.store, p["id"])
        http.patch("/api/preferences", json={"initiative": "high", "availability": "sleeping",
                                             "provider": "test", "auto_suggestions": False}).raise_for_status()
        prompt = eventually(lambda: next(iter(host.runtime.prompts), None))
        packet, _ = json.JSONDecoder().raw_decode(prompt.split("Recorded evidence:\n", 1)[1])
        feedback = [item for item in packet["items"] if item["kind"] == "feedback"]
        assert len(feedback) == 8 and all(not item["truncated"] for item in feedback)
        details = [item["content"] for item in feedback]
        assert any(text.startswith("skip: Try generated fixtures") for text in details)
        assert any(text.startswith("useful: Compare parser scores") for text in details)
        assert any(text.startswith("rejected: Change file-0.py") for text in details)
        assert any(text.startswith("approved: Change file-12.py") for text in details)
        assert "Unrelated project note" not in prompt
