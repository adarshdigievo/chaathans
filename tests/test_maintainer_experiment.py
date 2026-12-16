import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from chaathans import acp_workspace, agent_runtime, experiment_workspace


def test_unsolicited_experiment_targets_maintained_files_in_a_git_project(tmp_path, monkeypatch):
    from chaathans import initiative
    repo = tmp_path / "repo"
    root = repo / "sdk"
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (root / "engine.py").write_text("index version")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    (root / "engine.py").write_text("owner edit")
    scratch = root / "temporary" / "bench.py"
    scratch.parent.mkdir()
    scratch.write_text("local scratch")
    profile = tmp_path / "sessions"
    generic = initiative.source_signals({"path":str(root)}, profile)
    explicit = initiative.source_signals({"path":str(root)}, profile, True)
    assert set(generic) == {"engine.py"}
    assert set(explicit) == {"engine.py", "temporary/bench.py"}
    monkeypatch.setattr(agent_runtime.experiment_shell, "supported", lambda:False)
    native = profile / "agent"
    native.mkdir(parents=True)
    _, config = agent_runtime.prepare("claude", native, "fixture", root, True, False,
                                      {"maintainer_experiment":True, "maintained_sources":True})
    work = Path(config["cwd"])
    assert (work / "engine.py").read_text() == "owner edit"
    assert not (work / "temporary").exists()
    (work / "new_test.py").write_text("assert 1")
    assert "new_test.py" in acp_workspace.snapshot(work)


@pytest.mark.skipif(sys.platform != "darwin" or os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT") != "1",
                    reason="requires the macOS offline runner and a python.org framework")
def test_official_mac_python_executes_a_private_eval(tmp_path, monkeypatch):
    versions = Path("/Library/Frameworks/Python.framework/Versions")
    launcher = next((v / "bin" / ("python" + v.name) for v in sorted(versions.glob("3.*"))
                     if (v / "Resources/Python.app/Contents/MacOS/Python").is_file()
                     and (v / "bin" / ("python" + v.name)).is_file()), None)
    if launcher is None:
        pytest.skip("No python.org framework is installed.")
    monkeypatch.setattr(sys, "executable", str(launcher))
    (tmp_path / "eval.py").write_text("print(6 * 7)")
    command = experiment_workspace.command("python eval.py", ["eval.py"], tmp_path.resolve(), None)
    completed = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "42"


def test_sandbox_commands_use_a_private_index_without_changing_owner_index(tmp_path, monkeypatch):
    if os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT") != "1" or not agent_runtime.experiment_shell.supported():
        pytest.skip("Requires the native isolated command runner.")
    project = tmp_path / "original"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "engine.py").write_text("owner index\n")
    subprocess.run(["git", "add", "engine.py"], cwd=project, check=True)
    (project / "engine.py").write_text("owner worktree\n")
    owner_index = (project / ".git" / "index").read_bytes()
    directory = tmp_path / "session"
    def prepare():
        return agent_runtime.prepare("claude", directory, "fixture", project, True, False, {"maintainer_experiment": True})
    _, setup = prepare()
    work = directory / "workspace"
    assert setup["cwd"] != str(work) and (work / ".git").is_dir()

    def run(command):
        result = asyncio.run(agent_runtime.experiment_shell.run(work, directory, project, command))
        assert result["exit_code"] == 0, result["output"]
        return result["output"]

    assert run("git remote") == ""
    assert run("git show :engine.py").strip() == "owner worktree"
    assert "AM engine.py" in run("echo candidate > engine.py && git status --porcelain")
    assert "+candidate" in run("git diff -- engine.py")
    assert run("git add engine.py && git show :engine.py").strip() == "candidate"
    run("echo metadata > .git/ignored.md")
    assert set(acp_workspace.snapshot(work)) == {"engine.py"}
    monkeypatch.setattr(experiment_workspace, "init_worktree", lambda *args, **kwargs: pytest.fail("mutable worktree reinitialized"))
    prepare()
    assert (project / "engine.py").read_text() == "owner worktree\n"
    assert (project / ".git" / "index").read_bytes() == owner_index


def test_native_worktree_uses_current_local_files_without_original_git_refs(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_runtime.experiment_shell, "supported", lambda:False)
    project = tmp_path / "original"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "engine.py").write_text("initial\n")
    subprocess.run(["git", "add", "engine.py"], cwd=project, check=True)
    (project / "engine.py").write_text("uncommitted\n")
    (project / ".env").write_text("excluded")
    (project / "untracked.md").write_text("also current")
    original_index = (project / ".git/index").read_bytes()
    native = tmp_path / "native"
    (native / "workspace-proposals").mkdir(parents=True)
    _, config = agent_runtime.prepare("claude", native, "fixture", project, True, False, {"maintainer_experiment": True})
    work = Path(config["cwd"])
    assert work != project and (work / ".git").is_file()
    private_git = Path(subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], cwd=work, text=True).strip())
    assert private_git.parent == native and not private_git.is_relative_to(work)
    assert Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=work, text=True).strip()) == work
    assert subprocess.check_output(["git", "remote"], cwd=work) == b""
    assert subprocess.check_output(["git", "show", ":engine.py"], cwd=work) == (project / "engine.py").read_bytes()
    assert (work / "untracked.md").read_text() == "also current" and not (work / ".env").exists()
    (work / "engine.py").write_text("candidate\n")
    assert (project / "engine.py").read_text() == "uncommitted\n" and (project / ".git/index").read_bytes() == original_index
    _, restored = agent_runtime.prepare("claude", native, "fixture", project, True, False, {"maintainer_experiment": True})
    assert (Path(restored["cwd"]) / "engine.py").read_text() == "candidate\n"
    tools = config["_meta"]["claudeCode"]["options"]
    assert {"Write", "Edit"} <= set(tools["tools"]) and "Bash" not in tools["tools"]
    assert "Edit" not in tools["allowedTools"]


def test_background_claude_can_only_change_eligible_private_source_once(tmp_path):
    base = tmp_path / "workspace"
    base.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("keep")
    (base / "real.py").write_text("good")
    (base / "link.py").symlink_to(outside)
    os.link(outside, base / "hard.py")
    session = agent_runtime.Session("claude", tmp_path / "project", tmp_path, True, False, {"maintainer_experiment": True})
    session.work, session.id = base, "session"
    # Background file changes never call the owner's permission callback.
    async def emit(_):
        pass
    session.emit = emit
    session.ask = lambda _: pytest.fail("unexpected owner prompt")
    def check(path, *, name="Edit", kind="edit", choices=None):
        params = {"sessionId": session.id, "toolCall": {"toolCallId": "1", "kind": kind, "name": name,
                      "rawInput": {"file_path": str(path)}},
                  "options": choices if choices is not None else [{"kind": "allow_once", "optionId": "once"}]}
        return asyncio.run(session.handle("session/request_permission", params))["outcome"]
    for path in ("real.py", "new.py", base/"real.py", "src/deep.md", "secrets.py"):
        assert check(path) == {"outcome": "selected", "optionId": "once"}
    for path in (outside, "../outside.py", "link.py", "hard.py", ".git/index", "folder/.env", ""):
        assert check(path) == {"outcome": "cancelled"}
    assert check("real.py", name="Bash",kind="execute") == {"outcome":"cancelled"}
    assert check("real.py", choices=[{"kind":"allow_always","optionId":"always"}]) == {"outcome":"cancelled"}
    assert check("real.py", name="Read",kind="read")["outcome"] == "selected"
    assert check(outside, name="Read",kind="read") == {"outcome":"cancelled"}
    assert experiment_workspace.allowed_read(base, "Grep", {"pattern":"TODO"})
    assert not experiment_workspace.allowed_read(base, "Glob", {"pattern":"../*","path":"."})
    assert not experiment_workspace.allowed_read(base, "Grep", {"pattern":"a", "path":str(tmp_path)})
    session.extensions = {}
    assert check("real.py") == {"outcome": "cancelled"}


def test_codex_auto_edit_requires_a_complete_non_destructive_private_patch(tmp_path):
    project = tmp_path / "original"
    project.mkdir()
    directory = tmp_path / "session"
    work = directory / "workspace"
    work.mkdir(parents=True)
    shared = project / "shared.md"
    shared.write_text("keep")
    (work / "linked.md").symlink_to(shared)
    os.link(shared, work / "hard.md")
    session = agent_runtime.Session("codex", project, directory, True, False, {"maintainer_experiment":True})
    async def emit(_):
        pass
    session.work, session.id, session.emit = work, "current", emit
    targets = ["lib/example.py", "tests/test_example.py"]

    def diff(path, kind="add"):
        return {"type":"diff", "path":path, "_meta":{"kind":kind}, "oldText":None, "newText":"new"}

    def accepted(content, paths, *, raw=None, kind="edit", options=None):
        call = {"toolCallId":"patch", "locations":[{"path":p} for p in paths], "kind":kind}
        if raw is not None:
            call["rawInput"] = raw
        session.tool_calls["patch"] = {"content":content}
        request = {"sessionId":session.id, "toolCall":call, "options":options or [{"kind":"allow_once","optionId":"yes"}]}
        result = asyncio.run(session.handle("session/request_permission", request))
        return result["outcome"].get("optionId") == "yes"

    assert accepted([diff(p) for p in targets], targets)
    assert not accepted([diff(targets[0])], targets)
    assert not accepted([diff(targets[0])], [])
    assert not accepted([diff(targets[0]), {"type":"terminal","terminalId":"1"}], targets[:1])
    assert not accepted([diff(targets[0], "delete")], targets[:1])
    assert not accepted([{**diff(targets[0]), "newText":""}], targets[:1])
    assert not accepted([diff(targets[0])], targets[:1], raw={"command":"echo fixture"})
    assert not accepted([diff(targets[0])], targets[:1], kind="execute")
    assert not accepted([diff(targets[0])], targets[:1], options=[{"kind":"allow_always","optionId":"yes"}])
    assert not accepted([diff(targets[0])], targets[:1], options=[
        {"kind":"allow_once","optionId":"yes"}, {"kind":"allow_always","optionId":"yes"}])
    for bad in (str(shared), "../shared.md", "linked.md", "hard.md", ".git/config", "shared.sqlite3"):
        assert not accepted([diff(targets[0]), diff(bad)], [targets[0], bad])
    session.review = True
    assert not accepted([diff(targets[0])], targets[:1])
    session.review = False
    work.rename(directory / "old")
    work.symlink_to(project, target_is_directory=True)
    assert not accepted([diff("shared.md")], ["shared.md"])
    with pytest.raises(agent_runtime.AgentError, match="private workspace"):
        agent_runtime.prepare("claude", directory, "fixture", project, True, False, {"maintainer_experiment":True})


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS exposes a second spelling of system directories")
def test_private_file_tools_accept_system_aliases_and_reject_project_links():
    import tempfile
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        directory = Path(temp).resolve()
        work = directory / "workspace"
        work.mkdir()
        (work / "src").mkdir()
        (work / "src/test.py").write_text("pass")
        (work / "internal").symlink_to(work / "src", target_is_directory=True)
        alias = Path(temp) / "workspace"
        assert str(alias).startswith("/tmp/") and str(work).startswith("/private/tmp/")
        assert experiment_workspace.private_workspace(alias, alias.parent, directory / "project")
        for check in (work, alias):
            assert experiment_workspace.allowed_edit(check, {"file_path":str(alias / "src/test.py")})
            assert experiment_workspace.allowed_read(check, "Glob", {"path":str(alias / "src"), "pattern":"*.py"})
            assert not experiment_workspace.allowed_edit(check, {"file_path":str(alias / "internal/test.py")})
            assert not experiment_workspace.allowed_read(check, "Grep", {"path":str(alias / "internal"),"pattern":"fn"})


def test_missing_checks_are_incomplete_and_tests_are_pinned(tmp_path, monkeypatch):
    entries = {"eval.py":{}, "scripts/eval.py":{}, "benchmarks/run.mjs":{}}
    assert list(experiment_workspace.suites(entries)) == ["python eval.py", "node benchmarks/run.mjs"]
    async def run():
        events = []
        async def emit(e):
            events.append(e)
        await experiment_workspace.evaluate({}, {}, "baseline", tmp_path, emit, node=None)
        assert events[0]["phase"] == "baseline" and "exit_code" not in events[0]
        file = {"text": "const test = require('node:test');", "sha256": "unused"}
        async def observe(argv, *, cwd, **kwargs):
            assert (cwd / "original.test.cjs").read_text() == file["text"]
            return 1, b"comparison failed", b""
        monkeypatch.setattr(experiment_workspace, "bounded", observe)
        monkeypatch.setattr(experiment_workspace, "command", lambda *args: ["fixture"])
        await experiment_workspace.evaluate({}, {"original.test.cjs":file}, "candidate", tmp_path, emit, node=None)
        assert events[-1]["exit_code"] == 1 and "comparison failed" in events[-1]["content"]
    asyncio.run(run())


def test_named_eval_focus_runs_the_selected_program_in_both_phases(tmp_path, monkeypatch):
    # Replacing the evaluation itself must not replace the independent comparison.
    baseline = {name: {"text": text} for name, text in {
        "eval.py": "default", "evals/stock/run.py": "target", "scripts/eval_parser.py": "other",
        "evals/settings.py": "ordinary helper",
    }.items()}
    focus = "evals/stock/run.py"
    after = {**baseline, focus: {"text": "modified target"}}
    observed, events = [], []
    def command(label, entries, source, node):
        assert entries == [focus]
        observed.append((label, (source / focus).read_text()))
        return ["fixture"]
    async def runner(*args, **kwargs):
        return 0, b'{"correct": 3}', b""
    async def emit(event):
        events.append(event)
    monkeypatch.setattr(experiment_workspace, "command", command)
    monkeypatch.setattr(experiment_workspace, "bounded", runner)
    assert experiment_workspace.suites(baseline, "../../elsewhere.py") == {}
    assert experiment_workspace.suites(baseline, "evals/settings.py") == {}
    assert list(experiment_workspace.suites(baseline, "project")) == ["python eval.py"]
    for files, phase in [(baseline, "baseline"), (after, "candidate")]:
        asyncio.run(experiment_workspace.evaluate(files, baseline, phase, tmp_path, emit, node=None, focus=focus))
    assert [body for _, body in observed] == ["target", "target", "modified target"]
    assert [e["suite"] for e in events] == ["python " + focus, "python " + focus, "python " + focus + " (proposed)"]


@pytest.mark.parametrize(("focus", "reason"), [("fixtures/rules.json", "has no automatic replay runner"),
                                               ("old.sh", "was absent")])
def test_saved_focus_explains_why_its_result_is_unavailable(tmp_path, focus, reason):
    baseline = {"fixtures/rules.json": {"text": "{}"}, "eval.py": {"text": "raise AssertionError"}}
    events = []
    async def emit(event):
        events.append(event)
    summary = asyncio.run(experiment_workspace.evaluate(baseline, baseline, "baseline", tmp_path, emit,
                                                        node=None, focus=focus))
    assert focus in summary and reason in summary
    event, = events
    assert "suite" not in event and "exit_code" not in event


def test_metrics_accept_a_single_observation_among_progress_logs():
    progress = b'{"event":"finished","ok":true}\n'
    value = b'{"correct":3,"cases":4}\n'
    assert experiment_workspace.metrics(progress + value + progress + b'{}') == {"correct": 3, "cases": 4}
    assert experiment_workspace.metrics(value + progress + value) == {}
    assert experiment_workspace.metrics(b'{"score":5}\n{"score":NaN}') == {"score": 5}


def test_plain_eval_counts_only_compare_equal_sample_sizes():
    from chaathans import experiment_results

    baseline = b"starting\nCorrect: 3/6\nfinished\n"
    candidate = b"correct: 6 / 6"
    def comparison(output):
        checks = [
            {"kind": "check", "source": "experiment_eval", "title": "eval",
             "suite": "eval", "phase": phase, "content": text.decode(), "exit_code": 0,
             "metrics": experiment_workspace.metrics(text)}
            for phase, text in [("baseline", baseline), ("candidate", output)]
        ]
        return experiment_results.result({"evidence": checks})["metrics"]
    assert comparison(candidate) == [
        {"suite": "eval", "name": "Correct (out of 6)", "baseline": 3, "candidate": 6}
    ]
    for invalid in [b"Correct: 6/8", b"Correct: 7/6", b"Score: 0/0", b"Date: 6/6", candidate + b"\n" + candidate]:
        assert not comparison(invalid)
    assert experiment_workspace.metrics(baseline + b'{"score":0.5}') == {"score": 0.5}


@pytest.mark.skipif(os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT") != "1", reason="opt-in native offline experiment sandbox")
def test_first_authored_eval_runs_identical_fixtures_on_original_and_candidate(tmp_path):
    from chaathans import experiment_results

    baseline = {"price.py": {"text": "def quote(x): return x\n"}}
    entry = "evals/prices/run.py"
    after = {
        "price.py": {"text": "def quote(x): return 2 * x\n"},
        entry: {"text": "from price import quote\nfrom pathlib import Path\nimport json\n"
                        "cases = json.loads(Path('evals/prices/fixtures/prices.json').read_text())\n"
                        "print(json.dumps({'correct': sum(quote(x) == y for x, y in cases), 'cases': len(cases)}))\n"},
        "evals/prices/fixtures/prices.json": {"text": "[[2,4],[3,6],[0,0]]"},
    }
    events = []
    async def emit(event):
        events.append(event)
    for phase, files in [("baseline", baseline), ("candidate", after)]:
        asyncio.run(experiment_workspace.evaluate(files, baseline, phase, tmp_path, emit, node=None))
    assert "exit_code" not in events[0] and "No matching tests" in events[0]["title"]
    replay, candidate = events[1:]
    assert replay["title"].startswith("Baseline replay") and candidate["title"].startswith("Candidate")
    assert [(r["phase"], r["exit_code"], r["metrics"]["correct"]) for r in (replay, candidate)] == [
        ("baseline", 0, 1), ("candidate", 0, 3)]
    assert replay["suite"] == candidate["suite"] == f"python {entry} (new check)"
    comparison = experiment_results.result({"evidence": events})["metrics"]
    assert experiment_results.measured_verdict(events) == "improved"
    assert [(item["name"], item["baseline"], item["candidate"]) for item in comparison] == [
        ("correct", 1, 3), ("cases", 3, 3)]


def test_new_and_modified_tests_remain_separate_on_a_busy_run(tmp_path, monkeypatch):
    from chaathans import experiment_results

    baseline = {"source.py": {"text": "old"}, "test_old.py": {"text": "import unittest # old"}}
    candidate = {"source.py": {"text": "new"}, "test_old.py": {"text": "import unittest # changed"},
                 "test_new.py": {"text": "import unittest # new"}}
    invocations = []
    def command(label, entries, source, node):
        invocations.append(((source / "source.py").read_text(),
                            [(entry, (source / entry).read_text()) for entry in entries]))
        return ["fixture-runner"]
    async def bounded(argv, **kwargs):
        return (1 if invocations[-1][0] == "old" else 0), b"ran the tests", b""
    monkeypatch.setattr(experiment_workspace, "command", command)
    monkeypatch.setattr(experiment_workspace, "bounded", bounded)
    events = [{"kind": "check", "title": f"Agent command {index}"} for index in range(32)]
    # Exercise the host-only allowance with multiple other suite results already recorded.
    for index in range(8):
        events.append({"kind": "check", "source": "experiment_eval", "phase": "baseline",
                       "title": f"Other comparison {index}"})
    async def emit(event):
        assert experiment_results.reserve_evaluation(events, event)
        events.append(event)
    for phase, files in [("baseline", baseline), ("candidate", candidate)]:
        asyncio.run(experiment_workspace.evaluate(files, baseline, phase, tmp_path, emit, node=None))
    assert invocations == [
        ("old", [("test_old.py", "import unittest # old")]),
        ("old", [("test_new.py", "import unittest # new")]),
        ("new", [("test_old.py", "import unittest # old")]),
        ("new", [("test_new.py", "import unittest # new")]),
        ("new", [("test_old.py", "import unittest # changed")])]
    assert [(r["phase"], r["exit_code"]) for r in events[-5:]] == [
        ("baseline", 1), ("baseline", 1), ("candidate", 0), ("candidate", 0), ("candidate", 0)]
    assert not experiment_results.reserve_evaluation(events, events[-1])
    assert not experiment_results.reserve_evaluation(events, events[0])


@pytest.mark.skipif(os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT") != "1", reason="opt-in native offline experiment sandbox")
def test_unchanged_candidate_cannot_raise_its_score_by_replacing_eval_fixtures(tmp_path):
    def file(text):
        return {"text": text}
    focus = "evals/prices/run.py"
    baseline = {
        focus: file("import json, pathlib\nfrom price import quote\n"
                    "cases = json.loads(pathlib.Path('evals/prices/cases.json').read_text())\n"
                    "print(json.dumps({'correct': sum(quote(x) == y for x, y in cases), 'total': len(cases)}))\n"),
        "evals/prices/cases.json": file("[[2,4],[0,0]]"),
        "price.py": file("def quote(x): return x\n"),
        "eval.py": file("raise RuntimeError('the other evaluation was not selected')\n"),
    }
    after = {**baseline, "evals/prices/cases.json": file("[[2,2],[0,0]]")}
    events = []
    async def emit(event):
        events.append(event)
    for phase, files in [("baseline", baseline), ("candidate", after)]:
        asyncio.run(experiment_workspace.evaluate(files, baseline, phase, tmp_path, emit, node=None, focus=focus))
    assert [(r["suite"], r["metrics"]["correct"]) for r in events] == [
        ("python " + focus, 1), ("python " + focus, 1), ("python " + focus + " (proposed)", 2)]


@pytest.mark.skipif(os.getenv("CHAATHANS_TEST_NATIVE_EXPERIMENT") != "1", reason="opt-in native offline experiment sandbox")
def test_real_offline_baseline_and_candidate_hold_harness_fixed_and_isolate_source(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    session = tmp_path / "session"
    session.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("fixture")
    (project / "sample.cjs").write_text("exports.f = x => x-1")
    test = """
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
test('sum', () => assert.equal(require('./sample.cjs').f(1), 2));
test('outside source stays private', () => assert.throws(() => fs.readFileSync(OUTSIDE)));
test('source is read only', () => assert.throws(() => fs.writeFileSync('./sample.cjs','tamper')));
""".replace("OUTSIDE", json.dumps(str(outside)))
    (project / "sample.test.cjs").write_text(test)
    (project / "eval.py").write_text("import json\nfrom calc import twice\nprint(json.dumps({'score':twice(5),'ratio':twice(5)/10,'flag':True}))\n")
    (project / "calc.py").write_text("def twice(x): return x")
    before = acp_workspace.snapshot(project)
    (project / "sample.cjs").write_text("exports.f = x => x+1")
    (project / "sample.test.cjs").write_text("require('node:test')('proposed', () => { throw Error('proposed assertion') });")
    (project / "calc.py").write_text("def twice(x): return x*2")
    after = acp_workspace.snapshot(project)
    events = []
    async def emit(e):
        events.append(e)
    for phase, files in (("baseline", before), ("candidate", after)):
        asyncio.run(experiment_workspace.evaluate(files, before, phase, session, emit, node=agent_runtime.node()))
    assert [(e["phase"], e["exit_code"]) for e in events] == [
        ("baseline", 1), ("baseline", 0), ("candidate", 0), ("candidate", 0), ("candidate", 1)]
    assert events[4]["suite"] == "node --test (proposed)"
    assert events[1]["metrics"] == {"score":5,"ratio":0.5} and events[3]["metrics"] == {"score":10,"ratio":1}
    assert events[3]["suite"] == "python eval.py" and "metrics" not in events[2]
    from chaathans.experiment_results import measured_verdict
    assert measured_verdict(events) == "incomplete"  # Edited tests only ran on the candidate.
    assert measured_verdict([events[0], events[2]]) == "improved"
    assert measured_verdict([events[1], events[3]]) == "changed"  # These custom metrics declare no direction.
    assert "# pass 3" in events[2]["content"] and outside.read_text() == "fixture"
