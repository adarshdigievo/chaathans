import json
from pathlib import Path
import subprocess
import sys

import pytest

from chaathans import acp_workspace, github_inbox, native_extensions
from chaathans.paths import digest
from test_core_api import Runtime, client, eventually, post
from test_core_roles import Github
from test_git_actions import repo, run as git


@pytest.mark.parametrize("scenario", ["fix", "clean", "review_only", "other_project", "unverified_head", "mismatched_source"])
def test_first_maintainer_assessment_obeys_saved_fix_workflow(tmp_path, repo, monkeypatch, scenario):
    github = Github()
    account_fork = "contributor/fixture"
    git(repo, "switch", "-c", "topic")
    (repo / "sample.json").write_bytes(b"different file in the commit" if scenario == "mismatched_source" else github.content)
    git(repo, "add", "sample.json")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "Proposed parser revision")
    github.head = git(repo, "rev-parse", "HEAD")
    git(repo, "switch", "main")
    (repo / "sample.json").write_text("Unrelated untracked work")
    starting_state = git(repo, "status", "--porcelain")
    instruction = "Fix defects in the reviewed revision and verify the fix with my reviewers."

    def read(endpoint, modified=None):
        row, headers = github(endpoint, modified)
        if endpoint == f"/repos/{github.repo}/pulls/7":
            row.update(state="open", body=instruction, maintainer_can_modify=True)
            row["head"].update(ref="topic", repo={"full_name":account_fork, "permissions":{"push":False}})
            row["base"]["repo"] = {"full_name":github.repo, "permissions":{"push":True}}
            if scenario == "unverified_head":
                del row["head"]["ref"]
        return row, headers
    monkeypatch.setattr(github_inbox, "gh_json", read)
    monkeypatch.setattr(native_extensions, "gh_json", lambda *args: pytest.fail("Unexpected GitHub publication"))
    fixed = json.dumps({"revision":"verified"}) + "\n"

    class Worker(Runtime):
        def providers(self):
            return [{"id":provider,"available":True} for provider in ("claude","codex")]

        async def run_agent(self, *, emit, prompt, **kwargs):
            self.calls.append(kwargs)
            await emit({"type":"session", "session_id":kwargs["session_key"]})
            root = Path(kwargs["cwd"])
            assert root != repo
            if kwargs["review"]:
                packet = json.loads((root / "review.json").read_text())
                assert kwargs["provider"] == "codex" and not kwargs["extensions"].get("github_fix")
                assert any(fixed.strip() in p.get("diff","") for p in packet["proposals"])
                assert any("Baseline failed; candidate passed" in e["content"] for e in packet["evidence"])
                return {"text":"Reviewed the fix and before/after test results.", "session_id":kwargs["session_key"]}
            enabled = scenario in {"fix","clean"}
            assert bool(kwargs["extensions"].get("github_fix")) == enabled
            assert bool(kwargs["extensions"].get("maintainer_experiment")) == enabled
            assert not kwargs["extensions"].get("native_owner_tools")
            assert (root / "sample.json").read_bytes() == github.content
            if scenario == "fix":
                assert "fork allows maintainer edits" in prompt
                candidate = tmp_path / "disposable"
                candidate.mkdir(mode=0o700)
                acp_workspace.materialize(acp_workspace.snapshot(root), candidate, writable=True)
                check = [sys.executable,"-I","-B","-c",
                         "import json; assert json.load(open('sample.json'))['revision'] == 'verified'"]
                assert subprocess.run(check, cwd=candidate, capture_output=True).returncode != 0
                (candidate / "sample.json").write_text(fixed)
                subprocess.run(check, cwd=candidate, check=True)
                await emit({"type":"evidence","kind":"check","title":"Parser acceptance check",
                            "content":"Baseline failed; candidate passed"})
                await emit({"type":"experiment_edit","path":"sample.json","base_sha256":digest(github.content),"content":fixed})
            elif not enabled:
                # An untrusted PR asks for a fix and an ill-behaved adapter tries to stage it.
                await emit({"type":"experiment_edit","path":"sample.json","base_sha256":digest(github.content),"content":fixed})
            post_result = await emit({"type":"workspace_proposal","proposal":{"tool":"draft_github_reply","arguments":{
                "action":"review","repository":github.repo,"number":7,"revision":github.head,"body":"Local review."}}})
            assert "approval_id" in post_result
            return {"text":"Review completed.","session_id":kwargs["session_key"]}

    runtime = Worker()
    with client(tmp_path / "workspace", runtime) as http:
        project = post(http, "/projects", {"path":str(repo)})
        http.patch("/api/projects/"+project["id"], json={"role":"Maintainer","github_role_watch":False,"provider":"claude",
                   "reviewer_profiles":[{"name":"Configured reviewer","provider":"codex","automatic":False}]}).raise_for_status()
        git(repo, "remote", "add", "origin", "https://github.com/" + github.repo)
        other = None
        if scenario == "other_project":
            (tmp_path / "other").mkdir()
            other = post(http, "/projects", {"path":str(tmp_path / "other")})["id"]
        rule = post(http, "/memories", {"content":instruction,"workflows":["pull_request","proactive"],
                    "prepare_pr_fixes":scenario != "review_only", "project_id":other})
        watch = post(http, "/watches", {"kind":"github_notifications","inbox_mode":"maintainer",
                     "repository":github.repo,"project_id":project["id"]})
        github.changed = True
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        store = http.app.state.host.store

        def finished():
            # The API observes the committed completion, including release of the writer's drafts.
            writer = http.get("/api/runs/" + job["id"]).json()
            if writer["status"] in ("failed","blocked"):
                pytest.fail(writer["summary"])
            return writer if writer["status"] == "completed" else None
        writer = eventually(finished)
        assert bool(writer.get("github_fix_rule")) == (scenario in {"fix","clean"})
        approvals = lambda: store.items("approval",run_id=writer["id"])
        if scenario == "fix":
            assert writer["github_fix_rule"] == rule["id"]
            def released():
                reviews = store.items("run",review_of=writer["id"])
                if reviews and reviews[0]["status"] in ("failed","blocked"):
                    pytest.fail(reviews[0]["summary"])
                return reviews and reviews[0]["status"] == "completed" and all(p["status"] == "pending" for p in approvals())
            eventually(released)
            edit = next(p for p in approvals() if p["kind"] == "file_edit")
            assert edit["feedback_target"] == {"revision":github.head,"branch":"topic","repository":account_fork}
            receipt = post(http, f"/approvals/{edit['id']}/approve")
            assert receipt["status"] == "approved"
            checkout = Path(receipt["applied_checkout"])
            assert checkout != repo and git(checkout, "rev-parse", "HEAD") == github.head
            assert (checkout / "sample.json").read_text() == fixed
            assert next(p for p in approvals() if p["kind"] == "workspace_change")["status"] == "pending"
        else:
            assert not store.items("run",review_of=writer["id"])
        assert [p["kind"] for p in approvals()] == (["file_edit","workspace_change"] if scenario == "fix" else ["workspace_change"])
        assert all(p["status"] == ("approved" if p["kind"] == "file_edit" else "pending") for p in approvals())
        assert git(repo,"branch","--show-current") == "main" and git(repo,"status","--porcelain") == starting_state
        assert (repo/"sample.json").read_text() == "Unrelated untracked work"
