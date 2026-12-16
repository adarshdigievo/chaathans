import asyncio
import os
import subprocess
from threading import Event

import pytest

from chaathans import acp_workspace, experiment_results, experiment_workspace
from chaathans.drafts import decide_draft, experiment_draft
from chaathans.orchestration import observed_edits
from chaathans.paths import digest
from chaathans.store import Problem, Store
from test_core_api import mark_project_idle, Runtime, client, eventually, post


def test_idle_multifile_experiment_preserves_owner_edits_and_learns_only_real_decisions(tmp_path):
    root = tmp_path / "ledger"
    root.mkdir()
    paths = ("before.py", "after.py", "accepted.py", "declined.py")
    before = {path: {"text": "value = 1\n", "sha256": digest(b"value = 1\n")} for path in paths}
    candidate = {path: {"text": "value = 2\n", "sha256": digest(b"value = 2\n")} for path in paths}
    for path in paths:
        (root / path).write_bytes(before[path]["text"].encode())
    (root / "eval.py").write_text("print(1)\n")

    started, capture, captured, finish = (Event() for _ in range(4))

    class Trial(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            assert kwargs["background"]
            started.set()
            assert await asyncio.to_thread(capture.wait, 5)
            for change in observed_edits(before, candidate):
                await emit(change)
                await emit({"type": "experiment_edit", "path": change["path"],
                            "content": candidate[change["path"]]["text"], "base_sha256": change["base_sha256"],
                            "diff": change["content"]})
            await emit({"type": "workspace_proposal", "proposal": {"tool": "propose_rule", "arguments":
                        {"scope": "project", "content": "Use the ledger eval when changing values."}}})
            captured.set()
            assert await asyncio.to_thread(finish.wait, 5)
            return {"text": "The candidate changes four files.", "stop_reason": "end_turn"}

    profile = tmp_path / "host"
    with client(profile, Trial()) as http:
        http.patch("/api/preferences", json={"initiative": "high", "availability": "sleeping", "provider": "test",
                   "background_daily_limit": 1, "auto_suggestions": False, "research_releases": False}).raise_for_status()
        p = post(http, "/projects", {"path": str(root), "role": "Maintainer"})
        http.portal.call(mark_project_idle, http.app.state.host.store, p["id"])
        assert started.wait(5)
        (root / "before.py").write_text("owner = 3\n")
        capture.set()
        assert captured.wait(5)

        def proposals():
            rows = http.get("/api/state").json()["approvals"]
            return {row.get("path") or row.get("tool"): row for row in rows}

        def decide(row, verb):
            return http.post(f"/api/approvals/{row['id']}/{verb}", json={})

        rows = proposals()
        assert rows["before.py"]["status"] == "stale"
        assert "-value = 1" in rows["before.py"]["diff"] and "owner = 3" not in rows["before.py"]["diff"]
        for name in ("after.py", "accepted.py", "declined.py", "propose_rule"):
            assert rows[name]["status"] == "preparing"
            assert decide(rows[name], "approve").status_code == 409
            assert decide(rows[name], "reject").status_code == 409
        finish.set()
        eventually(lambda: proposals()["after.py"]["status"] == "pending")
        rows = proposals()
        run_id = rows["before.py"]["run_id"]
        detail = http.get("/api/runs/" + run_id).json()
        assert sorted(detail["experiment_result"]["changed_files"]) == sorted(paths)
        assert detail["status"] == "completed"
        (root / "after.py").write_text("owner = 4\n")
        assert decide(rows["after.py"], "approve").status_code == 409
        assert decide(rows["before.py"], "reject").status_code == decide(rows["after.py"], "reject").status_code == 409
        assert decide(rows["accepted.py"], "approve").json()["status"] == "approved"
        assert decide(rows["accepted.py"], "approve").json()["status"] == "approved"
        assert decide(rows["declined.py"], "reject").json()["status"] == "rejected"
        assert decide(rows["declined.py"], "approve").status_code == 409
        assert decide(rows["propose_rule"], "reject").json()["status"] == "rejected"

    with client(profile) as http:
        rows = http.get("/api/state").json()["approvals"]
        assert sorted(row["status"] for row in rows) == ["approved", "rejected", "rejected", "stale", "stale"]
        store = http.app.state.host.store
        history = http.portal.call(experiment_results.owner_decisions, store, p["id"])
        assert {d["approval_id"] for d in history} == {a["id"] for a in rows if a["status"] in {"approved", "rejected"}}
        assert [(root / path).read_text() for path in paths] == ["owner = 3\n", "owner = 4\n", "value = 2\n", "value = 1\n"]


def test_superseded_or_unavailable_drafts_cannot_be_learned_as_rejections(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    store = Store(tmp_path / "profile")
    try:
        project = store.add("project", name="Demo", path=str(root))
        chat = store.add("chat", project_id=project["id"])
        run = store.add("run", project_id=project["id"], chat_id=chat["id"], status="completed",
                        experiment=True, session_key="private")
        edit = {"path": "price.py", "base_sha256": None, "content": "old draft"}
        first = experiment_draft(store, run, edit)
        revised = experiment_draft(store, run, {**edit, "base_sha256": digest(b"old draft"), "content": "new draft"})
        assert store.get("approval", first["id"])["status"] == "superseded"
        with pytest.raises(Problem, match="no longer pending"):
            decide_draft(store, first["id"], approve=False)
        (root / "price.py").mkdir()
        with pytest.raises(Problem, match="destination changed"):
            decide_draft(store, revised["id"], approve=False)
        assert store.get("approval", revised["id"])["status"] == "stale" and (root / "price.py").is_dir()
        assert experiment_results.owner_decisions(store, project["id"]) == []

        # An explicit earlier approval can outlive the process that applied it.
        recovering = experiment_draft(store, run, {**edit, "path": "ledger.py"})
        store.update("approval", recovering["id"], applying=True)
        (root / "ledger.py").write_text("old draft")
        with pytest.raises(Problem, match="already applied"):
            decide_draft(store, recovering["id"], approve=False)
        assert store.get("approval", recovering["id"])["status"] == "approved"
        assert [r["status"] for r in experiment_results.owner_decisions(store, project["id"])] == ["approved"]

        # A final-newline-only change must have a visible diff in its approval.
        newline = experiment_draft(store, run, {"path": "ledger.py", "base_sha256": digest(b"old draft"),
                                                 "content": "old draft\n"})
        assert "-old draft\n\\ No newline at end of file\n+old draft\n" in newline["diff"]
        assert decide_draft(store, newline["id"], approve=True)["status"] == "approved"
        assert (root / "ledger.py").read_bytes() == b"old draft\n"
    finally:
        store.close()


@pytest.mark.parametrize(("change", "decision", "status"), [
    ("changed eval", "approve", "stale"), ("deleted eval", "approve", "stale"),
    ("changed fixture", "approve", "stale"), ("added fixture", "approve", "stale"),
    ("unrelated edit", "approve", "approved"), ("restored eval", "approve", "approved"),
    ("changed fixture", "reject", "rejected"),
])
def test_owner_decision_checks_measured_suite_after_restart(tmp_path, monkeypatch, change, decision, status):
    # Exercise a manual decision before the separate periodic stale-draft sweep.
    from chaathans import proactive_freshness
    async def between_sweeps(store, stamp):
        pass
    monkeypatch.setattr(proactive_freshness, "refresh", between_sweeps)
    root = tmp_path / "checkout"
    root.mkdir()
    eval_file = root / "eval.py"
    eval_file.write_text("print(3)\n")
    fixtures = root / "fixtures"
    fixtures.mkdir()
    sample = fixtures / "cases.json"
    sample.write_text("[3]")
    source = root / "answer.py"
    source.write_text("n = 1\n")

    class Trial(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            before = acp_workspace.snapshot(root)
            inputs = experiment_workspace.evaluation_inputs(before)
            await emit({"type": "experiment_inputs", "inputs": inputs})
            await emit({"type": "evidence", "kind": "check", "source": "experiment_eval",
                        "phase": "baseline", "title": "Baseline eval", "exit_code": 0})
            await emit({"type": "experiment_edit", "path": "answer.py", "base_sha256": before["answer.py"]["sha256"],
                        "content": "n = 3\n"})
            return {"text": "Ran eval.py.", "stop_reason": "end_turn"}

    profile = tmp_path / "profile"
    with client(profile, Trial()) as http:
        http.patch("/api/preferences", json={"initiative": "high", "availability": "sleeping",
                   "provider": "test", "auto_suggestions": False, "research_releases": False}).raise_for_status()
        p = post(http, "/projects", {"path": str(root), "role": "Maintainer"})
        http.portal.call(mark_project_idle, http.app.state.host.store, p["id"])
        row = eventually(lambda: next((a for a in http.get("/api/state").json()["approvals"]
                                       if a["status"] == "pending"), None))
    if change == "deleted eval":
        eval_file.unlink()
    elif change in {"changed eval", "restored eval"}:
        eval_file.write_text("print(8)\n")
        if change == "restored eval":
            eval_file.write_text("print(3)\n")
    elif change == "changed fixture":
        sample.write_text("[4]")
    elif change == "added fixture":
        (fixtures / "extra.json").write_text("[5]")
    else:
        (root / "README.md").write_text("Unrelated owner edits")
    with client(profile) as http:
        response = http.post("/api/approvals/" + row["id"] + "/" + decision, json={})
        assert response.status_code == (409 if status == "stale" else 200), response.text
        approval = next(a for a in http.get("/api/state").json()["approvals"] if a["id"] == row["id"])
        assert approval["status"] == status
        if status == "stale":
            assert "fresh experiment" in approval["description"]
    assert source.read_text() == ("n = 3\n" if status == "approved" else "n = 1\n")


def test_approving_a_measured_fixture_allows_its_sibling_until_that_fixture_changes(tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "eval.py").write_text("print(1)\n")
    before = acp_workspace.snapshot(root)
    store = Store(tmp_path / "profile")
    try:
        project = store.add("project", name="Example", path=str(root))
        chat = store.add("chat", project_id=project["id"])
        run = store.add("run", project_id=project["id"], chat_id=chat["id"], status="completed", experiment=True)
        inputs = experiment_workspace.evaluation_inputs(before)
        store.set_setting("experiment-inputs:" + run["id"], inputs)

        def draft(path):
            return experiment_draft(store, run, {"path": path, "base_sha256": None, "content": "1"})

        fixture, first, second = (draft(path) for path in ("fixtures/new.json", "first.py", "second.py"))
        assert decide_draft(store, fixture["id"], approve=True)["status"] == "approved"
        assert decide_draft(store, first["id"], approve=True)["status"] == "approved"
        (root / "fixtures/new.json").unlink()
        with pytest.raises(Problem, match="fresh experiment"):
            decide_draft(store, second["id"], approve=True)
        assert not (root / "second.py").exists()
    finally:
        store.close()


@pytest.mark.parametrize("maintained", [True, False])
def test_paired_check_manifest_tracks_checkout_and_prior_sibling_approvals(tmp_path, maintained):
    from chaathans import experiment_comparisons

    root = tmp_path / "checkout"
    root.mkdir()
    (root / "Makefile").write_text("verify: input.c\n")
    (root / "input.c").write_text("old")
    if maintained:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    original = acp_workspace.snapshot(root)
    with client(tmp_path / "profile") as http:
        project = post(http, "/projects", {"path": str(root)})
        store = http.app.state.host.store
        chat = post(http, "/chats", {"project_id": project["id"]})
        run = store.add("run", project_id=project["id"], chat_id=chat["id"], status="completed", experiment=True)
        async def write_manifest(event):
            store.set_setting("experiment-inputs:" + run["id"], {**event["inputs"], "maintained_sources":maintained})
        asyncio.run(experiment_comparisons.record({1:(experiment_comparisons.revision(original), [])},
                                                  original, original, root, write_manifest))
        def draft(name):
            return experiment_draft(store, run, {"path":name, "base_sha256":None, "content":"new"})
        first, second, third = [draft(name) for name in ("first.c","second.c","third.c")]
        assert decide_draft(store, first["id"], approve=True)["status"] == "approved"
        assert decide_draft(store, second["id"], approve=True)["status"] == "approved"
        (root / "new-config.json").write_text("{}")
        if maintained:
            assert decide_draft(store, third["id"], approve=True)["status"] == "approved"
            third = draft("fourth.c")
            subprocess.run(["git", "-C", str(root), "add", "new-config.json"], check=True)
        with pytest.raises(Problem, match="fresh experiment"):
            decide_draft(store, third["id"], approve=True)


@pytest.mark.parametrize("stale", [False, True])
def test_private_moves_and_deletions_stay_in_candidate_until_owner_applies_batch(tmp_path, stale):
    from chaathans.paths import digest

    root = tmp_path / "project"
    private = tmp_path / "trial"
    root.mkdir()
    private.mkdir()
    (root / "old.sh").write_text("#!/bin/sh\nexit 0\n")
    (root / "old.sh").chmod(0o755)
    (root / "obsolete.txt").write_text("obsolete\n")
    (root / "existing.txt").write_text("first\n")
    acp_workspace.materialize(acp_workspace.snapshot(root), private, writable=True)
    if os.name != "nt":
        assert os.access(private / "old.sh", os.X_OK)
    before = acp_workspace.snapshot(private)
    (private / "old.sh").rename(private / "renamed.sh")
    (private / "obsolete.txt").unlink()
    (private / "existing.txt").write_text("second\n")
    (private / "new.txt").write_text("added\n")
    after = acp_workspace.snapshot(private)
    with client(tmp_path / "profile") as http:
        project = post(http, "/projects", {"path": str(root)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        host = http.app.state.host
        def capture():
            run = host.store.add("run", project_id=project["id"], chat_id=chat["id"], experiment=True,
                                 origin="watch", status="running", title="Refactor scripts", evidence=[])
            rows = []
            for item in observed_edits(before, after):
                path = item["path"]
                candidate = after.get(path, {})
                rows.append(experiment_draft(host.store, run, {
                    "path":path,"base_sha256":item["base_sha256"],"delete":path not in after,
                    "content":candidate.get("text", ""), "diff":item["content"], "executable":candidate.get("executable", False)}))
            # No diff slots left in the recorded evidence. The persisted proposals remain available.
            finished = host.finish(run, "completed", "Tried a script move.")
            return finished, rows
        run, approvals = http.portal.call(capture)
        changes = run["experiment_result"]["file_changes"]
        assert changes == [
            {"operation":"modified", "path":"existing.txt"}, {"operation":"added", "path":"new.txt"},
            {"operation":"deleted", "path":"obsolete.txt"}, {"operation":"renamed", "path":"renamed.sh", "from_path":"old.sh"}]
        assert set(run["experiment_result"]["changed_files"]) == set(before) | set(after)
        assert (root / "old.sh").is_file() and (root / "obsolete.txt").is_file()
        assert not (root / "renamed.sh").exists() and not (root / "new.txt").exists()
        if stale:
            (root / "renamed.sh").write_text("owner edit")
        ids = [row["id"] for row in approvals]
        response = http.post(f"/api/runs/{run['id']}/experiment-files", json={"decision":"approve","approval_ids":ids})
        if stale:
            assert response.status_code == 409
            assert (root / "old.sh").is_file() and (root / "obsolete.txt").is_file()
            assert (root / "renamed.sh").read_text() == "owner edit"
            assert (root / "existing.txt").read_text() == "first\n"
        else:
            assert response.status_code == 200
            assert not (root / "old.sh").exists() and not (root / "obsolete.txt").exists()
            assert digest((root / "renamed.sh").read_bytes()) == before["old.sh"]["sha256"]
            assert (root / "new.txt").read_text() == "added\n" and (root / "existing.txt").read_text() == "second\n"
            if os.name != "nt":
                assert os.access(root / "renamed.sh", os.X_OK)


def test_private_diff_keeps_ambiguous_moves_separate_and_ignores_linked_or_filtered_entries(tmp_path):
    fingerprints = {"a.txt": ("same", None), "b.txt": ("same", None), "c.txt": (None, "same")}
    assert [item["operation"] for item in experiment_results.file_changes(fingerprints)] == ["deleted", "deleted", "added"]
    external = tmp_path / "elsewhere"
    external.mkdir()
    (tmp_path / "dir").symlink_to(external, target_is_directory=True)
    (tmp_path / "binary.txt").write_bytes(b"\0")
    assert not acp_workspace.confirmed_removal(tmp_path, "dir/old.txt")
    assert not acp_workspace.confirmed_removal(tmp_path, "binary.txt")
    assert acp_workspace.confirmed_removal(tmp_path, "removed/old.txt")
