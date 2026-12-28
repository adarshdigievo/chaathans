import asyncio
import json

import pytest

from chaathans import agent_runtime, github_inbox, orchestration, peers, pr_checks, pr_native_checks, pr_review
from chaathans.store import Store


@pytest.mark.parametrize("scenario", ["current", "legacy-pytest", "account-changed", "new-head", "disabled", "paused-during-staging"])
@pytest.mark.parametrize("feedback", [False, True])
def test_focused_run_stays_with_its_active_watch_and_revision(tmp_path, monkeypatch, scenario, feedback):
    revision = "a" * 40
    repository = "org/pkg"
    receipt = {"kind": "check", "title": "Project tests", "outcome": "passed", "content": "2 passed"}
    store = Store(tmp_path / "state")
    try:
        project = store.add("project", path=str(tmp_path))
        watch = store.add("watch", project_id=project["id"], inbox_mode="maintainer", account="owner",
                          enabled=scenario != "disabled")
        kind = "github_feedback_source" if feedback else "run"
        sensor = store.add(kind, repository=repository, revision=revision, subject_number=9, remote_kind="pr", watch_id=watch["id"],
                           verified_source_revision=revision)
        run = store.add("run", source_run_id=sensor["id"], status="running", watch_id=watch["id"], origin="watch",
                        github_work="pr_review", project_id=project["id"], pr_review_revision=revision, evidence=[])
        if feedback:
            run = store.update("run", run["id"], origin="user", github_work="feedback_fix", watch_id=None,
                               github_feedback_approval_id="proposal", pr_test_watch_id=watch["id"])
        def read(endpoint):
            assert scenario != "legacy-pytest"
            if endpoint == "/user":
                return {"login": "OTHER" if scenario == "account-changed" else "OWNER"}, {}
            assert endpoint == "/repos/org/pkg/pulls/9"
            return {"number": 9, "state": "open", "html_url": "https://github.com/org/pkg/pull/9",
                    "head": {"sha": "b" * 40 if scenario == "new-head" else revision}}, {}

        async def stage(project_row, repo, pull, sha, destination):
            assert scenario in {"current", "paused-during-staging"}
            assert project_row["id"] == project["id"] and repo == repository and pull["head"]["sha"] == sha == revision
            destination.mkdir()
            (destination / "demo_test.go").touch()
            if scenario == "paused-during-staging":
                store.update("watch", watch["id"], enabled=False)
            return {"files": 1, "omitted": 2}

        async def native(source, scratch, argv):
            assert scenario == "current" and (source / "demo_test.go").is_file()
            assert argv == ["go", "test", "./..."] and not scratch.exists()
            return receipt
        monkeypatch.setattr(pr_native_checks, "run", native)
        monkeypatch.setattr(github_inbox, "gh_json", read)
        monkeypatch.setattr(pr_checks, "stage_review_tree", stage)
        selection = {"targets": ["test_demo.py::test_one"]} if scenario == "legacy-pytest" else {"argv": ["go", "test", "./..."]}
        reply = asyncio.run(pr_review.execute_selected_check(store, run, selection))
        evidence = store.get("run", run["id"])["evidence"]
        if scenario == "current":
            assert evidence == [reply] and reply["revision"] == revision and reply["content"].endswith("2 passed")
            assert "2 files omitted" in reply["content"]
            assert store.get(kind, sensor["id"])["evidence"] == [reply]
        elif scenario == "legacy-pytest":
            assert "argv" in reply["error"] and not evidence
        else:
            assert "error" in reply and not evidence
    finally:
        store.close()


def test_python_check_summary_survives_long_output():
    lines = "diagnostic output\n" * 300
    check = {"kind": "check", "source": "pr_python_checks", "outcome": "failed",
             "content": f"run at verified commit\n{lines}2 failed, 298 passed"}
    item, = orchestration.source_evidence({"id": "review", "evidence": [check]})["items"]
    assert item["content"].startswith("run at verified commit")
    assert item["truncated"] and item["outcome"] == "failed"
    assert len(item["content"]) == 3000 and item["content"].endswith("2 failed, 298 passed")


@pytest.mark.parametrize("selection", [{"argv": ["go", "test", "./..."]}, {"runner": "configured"}])
def test_workspace_mcp_limits_test_tool_to_an_active_maintainer_turn(tmp_path, selection):
    if not agent_runtime.node() or not (agent_runtime.agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install the bundled adapters for the native MCP test.")
    async def run():
        fail_next = False

        async def receive(event):
            nonlocal fail_next
            assert event == {"type": "run_pr_tests", "arguments": selection}
            if fail_next:
                fail_next = False
                raise LookupError("callback failed")
            return {"outcome": "passed", "content": "1 passed"}

        server = agent_runtime.session_servers(tmp_path, {"pr_tests": True}, True, False, False)[0][0]
        child = await asyncio.create_subprocess_exec(
            server["command"], *server["args"], stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        async def rpc(i, method, params, *, expect_error=False):
            child.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}).encode() + b"\n")
            await child.stdin.drain()
            reply = json.loads(await asyncio.wait_for(child.stdout.readline(), 10))
            return reply["error" if expect_error else "result"]

        try:
            await rpc(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                         "clientInfo": {"name": "review-test", "version": "1"}})
            tools = {t["name"]: t for t in (await rpc(2, "tools/list", {}))["tools"]}
            assert set(tools["run_pr_tests"]["inputSchema"]["properties"]) == {"argv", "runner"}
            assert tools.keys().isdisjoint({"workspace_terminal", "ask_peer", "notebook_pages"})
            call = {"name": "run_pr_tests", "arguments": selection}
            assert (await rpc(3, "tools/call", call))["isError"]
            async with peers.handle_calls(tmp_path, receive, enabled=False, pr_tests=True):
                fail_next = True
                assert (await rpc(7, "tools/call", call))["isError"]
                result = await rpc(4, "tools/call", call)
                assert json.loads(result["content"][0]["text"])["outcome"] == "passed"
            assert (await rpc(5, "tools/call", call))["isError"]

            async def read(event):
                assert event == {"type": "read_pr_file", "arguments": {"path": "missing.py"}}
                return {"text": "pinned file"}

            agent_runtime.session_servers(tmp_path, {"pr_files": True}, True, False, False)
            tools = {t["name"] for t in (await rpc(8, "tools/list", {}))["tools"]}
            assert "read_pr_file" in tools and "run_pr_tests" not in tools
            async with peers.handle_calls(tmp_path, read, enabled=False, pr_files=True):
                assert "code" in await rpc(9, "tools/call", call, expect_error=True)
                page = await rpc(10, "tools/call", {"name": "read_pr_file", "arguments": {"path": "missing.py"}})
                assert json.loads(page["content"][0]["text"]) == {"text": "pinned file"}
            agent_runtime.session_servers(tmp_path, {}, True, False, False)
            tools = {t["name"] for t in (await rpc(11, "tools/list", {}))["tools"]}
            assert tools.isdisjoint({"read_pr_file", "run_pr_tests"})
        finally:
            child.stdin.close()
            await child.wait()
    asyncio.run(run())
