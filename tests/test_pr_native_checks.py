import asyncio
import json
import os
from pathlib import Path
import sys
from xml.etree import ElementTree

import pytest

from chaathans import pr_native_checks as checks


def stage(tmp_path):
    source = tmp_path / "pinned repo"
    source.mkdir()
    (source / "value.txt").write_text("pinned text")
    return source


def test_no_native_runner_never_launches_repository_code(tmp_path, monkeypatch):
    source = stage(tmp_path)
    monkeypatch.setattr(checks.sys, "platform", "linux")
    monkeypatch.setattr(checks.experiment_shell, "supported", lambda: False)
    result = asyncio.run(checks.run(source, tmp_path / "scratch", ["touch", "ran"]))
    assert result["outcome"] == "incomplete" and "retryable" not in result
    assert not (source / "ran").exists()


@pytest.mark.parametrize("argv", [[], [""], [None], ["echo", "bad\0arg"], ["x" * 12001]])
def test_rejects_invalid_argv_before_setup(tmp_path, argv):
    scratch = tmp_path / "scratch"
    result = asyncio.run(checks.run(stage(tmp_path), scratch, argv))
    assert result["outcome"] == "incomplete" and not scratch.exists()


def test_unsafe_or_overlapping_source_is_refused(tmp_path):
    source = stage(tmp_path)
    assert asyncio.run(checks.run(source, source / "scratch", ["true"]))["outcome"] == "incomplete"
    outside = tmp_path / "outside"
    outside.write_text("private fixture")
    try:
        os.link(outside, source / "shared")
    except OSError:
        pytest.skip("hard links unavailable on test filesystem")
    result = asyncio.run(checks.run(source, tmp_path / "scratch", ["true"]))
    assert result["outcome"] == "incomplete" and "regular files" in result["content"]


def test_real_posix_runner_executes_tests_and_preserves_source(tmp_path, monkeypatch):
    if not os.environ.get("CHAATHANS_TEST_NATIVE_EXPERIMENT") or sys.platform not in {"linux", "darwin"} or not checks.experiment_shell.supported():
        pytest.skip("requires a usable OS sandbox")
    source = stage(tmp_path)
    (source / "value.txt").chmod(0o444)
    outside = tmp_path / "owner-data"
    outside.write_text("outside")
    monkeypatch.setenv("CHAATHANS_NATIVE_FIXTURE", "fake-local-value")
    literal = 'Argument with spaces; $HOME; "quoted"'
    script = '''import os, pathlib, sys
p = pathlib.Path('value.txt')
assert p.read_text() == 'pinned text'
p.write_text('local result')
assert not os.environ.get('CHAATHANS_NATIVE_FIXTURE')
try:
    pathlib.Path(sys.argv[1]).read_bytes()
except OSError:
    pass
else:
    raise AssertionError('Could read owner data')
print(sys.argv[2])
'''
    (source / "suite.py").write_text(script)
    passed = asyncio.run(checks.run(source, tmp_path / "pass", ["python3", "suite.py", str(outside), literal]))
    assert passed["outcome"] == "passed" and literal in passed["content"], passed
    failed = asyncio.run(checks.run(source, tmp_path / "fail", ["sh", "-c", "exit 4"]))
    assert failed["outcome"] == "failed" and "status 4" in failed["content"], failed
    missing = asyncio.run(checks.run(source, tmp_path / "missing", ["missing-qa-runtime-111"]))
    assert missing["outcome"] == "incomplete" and "retryable" not in missing, missing
    module = asyncio.run(checks.run(source, tmp_path / "module", ["python3", "-m", "missing_qa_check_module"]))
    assert module["outcome"] == "failed" and "No module named missing_qa_check_module" in module["content"], module
    assert (source / "value.txt").read_text() == "pinned text" and outside.read_text() == "outside"


@pytest.mark.parametrize(("boot", "code", "expected", "retry"), [(0, 75, "passed", False), (0, 76, "failed", False),
    (0, 77, "incomplete", False), (0, 0, "incomplete", False), (170, None, "incomplete", True), (1, None, "incomplete", False)])
def test_windows_commands_use_only_readonly_shares_and_an_owned_guest(tmp_path, monkeypatch, boot, code, expected, retry):
    source = stage(tmp_path)
    control = tmp_path / "scratch & control"
    control.mkdir()
    calls = []
    async def wsb(exe, action, instance, *args, seconds):
        calls.append((action, instance, args))
        return {"start":boot, "exec":code, "stop":0}[action]
    monkeypatch.setattr(checks, "windows_executable", lambda: "fixture/wsb.exe")
    monkeypatch.setattr(checks, "_wsb", wsb)
    literal = 'echo "value" & more'
    result = asyncio.run(checks._windows(source, control, ["tool.exe", literal]))
    assert result["outcome"] == expected and bool(result.get("retryable")) == retry
    assert [c[0] for c in calls] == (["start", "exec", "stop"] if boot == 0 else ["start", "stop"])
    assert len({c[1] for c in calls}) == 1
    config = ElementTree.fromstring(calls[0][2][1])
    for tag in ("Networking", "ClipboardRedirection", "AudioInput", "VideoInput", "PrinterRedirection", "vGPU"):
        assert config.findtext(tag) == "Disable"
    folders = config.findall("MappedFolders/MappedFolder")
    assert {f.findtext("HostFolder") for f in folders} == {str(source), str(control)}
    assert all(f.findtext("ReadOnly") == "true" for f in folders)
    assert json.loads((control / "command.json").read_text())["file"] == "tool.exe"
    assert all(literal not in a for call in calls for a in call[2])


def test_cancel_stops_only_the_owned_windows_guest(tmp_path, monkeypatch):
    source = stage(tmp_path)
    control = tmp_path / "control"
    control.mkdir()
    async def scenario():
        entered = asyncio.Event()
        actions = []
        async def wsb(exe, action, instance, *args, seconds):
            actions.append((action, instance))
            if action == "exec":
                entered.set()
                await asyncio.Event().wait()
            return 0
        monkeypatch.setattr(checks, "windows_executable", lambda: "fixture/wsb.exe")
        monkeypatch.setattr(checks, "_wsb", wsb)
        task = asyncio.create_task(checks._windows(source, control, ["cmd.exe", "/c", "exit 0"]))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert actions == [(action, actions[0][1]) for action in ("start", "exec", "stop")]
    asyncio.run(scenario())


def test_real_windows_sandbox_checks_guest_files_and_status(tmp_path):
    if sys.platform != "win32" or not os.environ.get("CHAATHANS_TEST_WINDOWS_SANDBOX") or not checks.windows_executable():
        pytest.skip("requires Windows 11 24H2+, Windows Sandbox, and its wsb CLI")
    source = stage(tmp_path)
    (source / "check.ps1").write_text("if ((Get-Content value.txt) -ne 'pinned text') { exit 1 }; "
                                   "Set-Content value.txt 'guest only'; exit 0")
    passed = asyncio.run(checks.run(source, tmp_path / "pass", ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "check.ps1"]))
    assert passed["outcome"] == "passed", passed
    failed = asyncio.run(checks.run(source, tmp_path / "fail", ["cmd.exe", "/c", "exit 4"]))
    assert failed["outcome"] == "failed", failed
    assert (source / "value.txt").read_text() == "pinned text"


def test_real_native_node_test_runner_can_collect_and_spawn(tmp_path):
    if not os.environ.get("CHAATHANS_TEST_NATIVE_EXPERIMENT") or not checks.experiment_shell.supported():
        pytest.skip("requires a usable native sandbox with Node")
    source = stage(tmp_path)
    (source / "answer.test.js").write_text("const test = require('node:test');\n"
                                         "const assert = require('node:assert/strict');\n"
                                         "test('uses a test worker', () => assert.equal(6 * 7, 42));\n")
    result = asyncio.run(checks.run(source, tmp_path / "node", ["node", "--test", "answer.test.js"]))
    if result["outcome"] == "incomplete" and "requested executable" in result["content"]:
        pytest.skip("Node is unavailable to the sandbox")
    assert result["outcome"] == "passed" and "uses a test worker" in result["content"], result
