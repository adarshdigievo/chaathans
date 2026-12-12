"""Host a pending PR review with a local agent and an in-process GitHub recorder."""
import json
import subprocess
import sys
from functools import partial
from pathlib import Path

from chaathans import acp_workspace, api, artifacts, cli, github_inbox, native_extensions
from chaathans.paths import digest
from chaathans.reviewers import finish_github_proposals

sys.path.insert(0, "tests")
from test_core_api import Runtime, client, post


state = Path(sys.argv[-1])
directory = state.parent
repository = "example/atlas-sdk"
revision = "a1" * 20
original_test = "def missing_date(params):\n    return not params.get('date')\n"
body = (
    "## Coverage gap\n\n"
    "Add a test for `property_token` before merging.\n\n"
    "- Check the missing date.\n"
    "- See the [test case](https://github.com/example/atlas-sdk/blob/main/test.py#L14).\n\n"
    "![Test run chart](https://charts.example.test/review.png)"
)
log = directory / "github-writes.json"
log.write_text("[]")


def github(endpoint, data=None):
    if endpoint == f"repos/{repository}/pulls/83" and data is None:
        return {"state": "open", "number": 83, "html_url": f"https://github.com/{repository}/pull/83",
                "head": {"sha": revision, "ref": "test-dates",
                         "repo": {"full_name": "a-contributor/atlas-sdk", "permissions": {"push": False}}},
                "base": {"repo": {"full_name": repository, "permissions": {"push": True}}},
                "maintainer_can_modify": True}
    if endpoint == f"repos/{repository}/pulls/83/files?per_page=12" and data is None:
        return []
    if endpoint == f"repos/{repository}/pulls/83/reviews" and data is not None:
        writes = json.loads(log.read_text())
        log.write_text(json.dumps([*writes, {"endpoint": endpoint, "data": data}]))
        return {"html_url": f"https://github.com/{repository}/pull/83#pullrequestreview-17"}
    raise AssertionError(f"Unexpected GitHub request to {endpoint}")


class LocalReviewAgent(Runtime):
    def providers(self):
        return [{"id": "claude", "available": True}]

    async def run_agent(self, *, prompt, emit, **kwargs):
        assert "fix the test locally" in prompt
        assert kwargs["extensions"]["github_fix"]
        evidence = Path(kwargs["cwd"])
        work = Path(kwargs["session_dir"]) / "workspace"
        work.mkdir(parents=True)
        acp_workspace.materialize(acp_workspace.snapshot(evidence), work, writable=True)
        source = work / "test.py"
        assert source.parent not in {evidence, directory / "atlas-sdk"}
        original = source.read_bytes()
        changed = original.decode() + "\n\nassert missing_date({'property_token': 'hotel'})\n"
        source.write_text(changed)
        subprocess.run([sys.executable, "-I", "-B", str(source)], cwd=source.parent, check=True, timeout=5)
        assert (evidence / "test.py").read_bytes() == original
        await emit({"type": "experiment_edit", "path": "test.py", "base_sha256": digest(original),
                    "content": changed})
        return await super().run_agent(prompt=prompt, emit=emit, **kwargs)


with client(state, LocalReviewAgent()) as http:
    folder = directory / "atlas-sdk"
    folder.mkdir()
    (folder / "test.py").write_text(original_test)
    http.patch("/api/preferences", json={"initiative": "no", "research_releases": False}).raise_for_status()
    project = post(http, "/projects", {"path": str(folder)})
    http.patch("/api/projects/" + project["id"], json={"github_role_watch": False}).raise_for_status()
    subprocess.run(["git", "init", "--quiet", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", f"https://github.com/{repository}"], check=True)
    chat = post(http, "/chats", {"project_id": project["id"], "title": "Atlas PR review", "provider": "claude"})
    store = http.app.state.host.store
    files = {"test.py": {"text": original_test, "sha256": digest(original_test.encode())}}
    sensor = store.add("run", title="Captured pull request", chat_id=chat["id"], project_id=project["id"],
                       origin="watch", provider="github-inbox", status="completed", repository=repository,
                       remote_kind="pr", subject_number=83, revision=revision, evidence=[],
                       source_fixture=artifacts.save(store.directory,json.dumps(files).encode()))
    run = store.add("run", title="Assess the pull request", chat_id=chat["id"], project_id=project["id"],
                    origin="watch", provider="claude", status="completed", github_work="pr_review",
                    source_run_id=sensor["id"], repository=repository, subject_number=83, evidence=[])
    result = native_extensions.record_proposal(store, run, {
        "tool": "draft_github_reply",
        "arguments": {"repository": repository, "number": 83, "action": "review", "revision": revision, "body": body},
    })
    finish_github_proposals(store, run)
    assert store.get("approval", result["approval_id"])["status"] == "pending"

native_extensions.gh_json = github
github_inbox.gh_json = lambda endpoint: (github(endpoint.lstrip("/")), {})
api.create_app = partial(api.create_app, runtime=LocalReviewAgent())
sys.exit(cli.main())
