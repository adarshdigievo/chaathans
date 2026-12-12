import asyncio

import pytest

from chaathans import acp_workspace, experiment_comparisons as comparisons, experiment_results
from chaathans.github_source import SourceError


def test_measurement_uses_identical_harness_and_loses_verdict_after_further_edits(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "program.c").write_text("original")
    before = acp_workspace.snapshot(source)
    (source / "program.c").write_text("candidate")
    (source / "verify.sh").write_text("new test")
    after = acp_workspace.snapshot(source)
    cmd = {"command":"sh verify.sh", "compare":{"inputs":["verify.sh"], "changes":["program.c"]}}
    observations = []
    async def execute(work, *_, **kwargs):
        observations.append(((work / "verify.sh").read_text(), (work / "program.c").read_text()))
        return {"exit_code":0, "timed_out":False, "truncated":False,
                "output":'{"correct":' + str(len(observations)) + '}'}
    monkeypatch.setattr(comparisons.experiment_shell, "run", execute)
    _, events = asyncio.run(comparisons.measure(before, after, cmd, tmp_path, source, 1, lambda: None))
    assert observations == [("new test","original"), ("new test","candidate")]
    assert experiment_results.measured_verdict(events) == "improved"
    emitted = []
    async def emit(event):
        emitted.append(event)
    (source / "program.c").write_text("edited again")
    asyncio.run(comparisons.record({1:(comparisons.revision(after), events)}, before, acp_workspace.snapshot(source), source, emit))
    assert emitted[0]["inputs"]["all_files"] and emitted[0]["inputs"]["entries"] == ["program.c"]
    assert experiment_results.measured_verdict(emitted[1:]) == "incomplete"
    assert "exit_code" not in emitted[-1] and "metrics" not in emitted[-1]


def test_paired_command_rejects_ambiguous_or_unavailable_inputs(tmp_path):
    new = {"text":"a", "sha256":"1"}
    old = {"text":"b", "sha256":"2"}
    before = {"check.sh":new, "lib.c":old, "untouched.c":old}
    after = {**before, "lib.c":new}
    async def check(inputs, changes, candidate=after):
        cmd = {"command":"sh check.sh", "compare":{"inputs":inputs, "changes":changes}}
        return await comparisons.measure(before, candidate, cmd, tmp_path, tmp_path, 1, lambda: None)
    assert not comparisons.valid_selection({"inputs":["check.sh"], "changes":["check.sh"]})
    assert not comparisons.valid_selection({"inputs":["../outside.sh"], "changes":["lib.c"]})
    with pytest.raises(SourceError, match="go.mod"):
        asyncio.run(check(["go.mod"], ["lib.c"]))
    with pytest.raises(SourceError, match="No named implementation file changed"):
        asyncio.run(check(["check.sh", "lib.c"], ["untouched.c"]))
    with pytest.raises(SourceError, match="unlisted.c"):
        asyncio.run(check(["check.sh"], ["lib.c"], {**after, "unlisted.c":new}))
    with pytest.raises(SourceError, match="executable bit"):
        asyncio.run(check(["check.sh"], ["lib.c"], {**after, "lib.c":{**new,"executable":True}}))


def test_filtered_replacement_cannot_be_measured_as_a_deletion(tmp_path):
    source = tmp_path / "project.c"
    source.write_text("old")
    original = acp_workspace.snapshot(tmp_path)
    source.write_bytes(b"\0new")
    assert comparisons.unconfirmed_removals(tmp_path, original, acp_workspace.snapshot(tmp_path)) == ["project.c"]
    source.unlink()
    assert comparisons.unconfirmed_removals(tmp_path, original, acp_workspace.snapshot(tmp_path)) == []
