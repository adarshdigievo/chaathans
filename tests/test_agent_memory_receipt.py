import asyncio
import json

import pytest

from chaathans import agent_runtime, memory, memory_proposals, native_extensions, peers
from chaathans.store import Store


def test_lookup_pages_active_guidance_in_requested_scope(tmp_path):
    s = Store(tmp_path)
    try:
        project = s.add("project")
        elsewhere = s.add("project")
        chat = s.add("chat", project_id=project["id"])
        run = s.add("run", project_id=project["id"], chat_id=chat["id"])
        visible = [memory.create_memory(s, {"project_id": project["id"], "content": f"Policy {i}",
                                         "keywords": ["rare_subsystem"]}) for i in range(13)]
        for fields in ({}, {"chat_id": chat["id"]}, {"project_id": elsewhere["id"]}):
            memory.create_memory(s, {**fields, "content": "Different scope."})
        retired = memory.create_memory(s, {"project_id":project["id"], "content":"Old policy."})
        memory.revise_memory(s, retired["id"], {"active":False})
        page = memory_proposals.lookup(s, run, {"operation":"lookup", "scope":"project"})
        last = memory_proposals.lookup(s, run, {"operation":"lookup", "scope":"project", "offset":page["next_offset"]})
        assert last["next_offset"] is None
        assert [m["memory_id"] for m in page["memories"] + last["memories"]] == [r["id"] for r in visible]
        assert all(m["expected_revision"] == 1 and m["keywords"] == ["rare_subsystem"] for m in page["memories"])
        long_text = "detailed " * 1200 + "unique tail"
        long_rule = memory.create_memory(s, {"project_id":project["id"], "content":long_text})
        full = memory_proposals.lookup(s, run, {"operation":"lookup", "scope":"project", "offset":13})
        assert full["memories"][0]["memory_id"] == long_rule["id"]
        assert full["memories"][0]["content"].endswith("unique tail")
        assert "error" in memory_proposals.lookup(s, run, {"operation":"lookup","scope":"project","offset":-1})
    finally:
        s.close()


@pytest.mark.parametrize("tool,invalid,valid,error_fragment", [
    ("propose_rule", {"operation":"forget","scope":"global"}, {"content":"Use a small benchmark.","scope":"global"}, "lookup"),
    ("propose_watch", {"kind":"local_file"}, {"name":"Morning review","kind":"schedule","cron":"0 9 * * *",
     "timezone":"UTC","prompt":"Summarize release notes in this chat."}, "scheduled instruction"),
    ("customize_interface", {"kind":"settings","name":"Sidebar","config":{"sidebar_position":"top"}},
     {"kind":"settings","name":"Sidebar","config":{"sidebar_chats_first":True,"sidebar_chat_page_size":5}}, "supported workspace appearance"),
])
def test_workspace_tool_confirms_actual_approval_and_surfaces_rejection(tmp_path, tool, invalid, valid, error_fragment):
    if not agent_runtime.node() or not (agent_runtime.agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install the bundled adapters for the native workspace tool test.")
    s = Store(tmp_path/"state")
    chat = s.add("chat")
    run = s.add("run", chat_id=chat["id"])
    directory = tmp_path/"session"
    servers, _ = agent_runtime.session_servers(directory, {}, background=False, review=False, planning=False)
    server = servers[0]
    async def receive(event):
        return native_extensions.record_proposal(s, run, event["proposal"])
    async def exercise():
        child = await asyncio.create_subprocess_exec(server["command"], *server["args"],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        async def rpc(i, method, params):
            child.stdin.write(json.dumps({"jsonrpc":"2.0","id":i,"method":method,"params":params}).encode()+b"\n")
            await child.stdin.drain()
            return json.loads(await asyncio.wait_for(child.stdout.readline(),10))["result"]
        try:
            await rpc(1,"initialize",{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"memory-test","version":"1"}})
            async with peers.handle_calls(directory, receive, enabled=tool == "customize_interface", proposal_requests=True):
                rejected = await rpc(2,"tools/call",{"name":tool,"arguments":invalid})
                assert rejected["isError"] and error_fragment in rejected["content"][0]["text"]
                assert not s.items("approval", run_id=run["id"])
                saved = await rpc(3,"tools/call",{"name":tool,"arguments":valid})
                row, = s.items("approval",run_id=run["id"])
                assert not saved["isError"]
                assert json.loads(saved["content"][0]["text"]) == {"approval_id":row["id"],"status":"pending"}
                repeated = await rpc(4,"tools/call",{"name":tool,"arguments":valid})
                assert repeated == saved
                assert len(s.items("approval",run_id=run["id"])) == 1
                assert not s.items("watch")
            assert (await rpc(5,"tools/call",{"name":tool,"arguments":valid}))["isError"]
            assert not list(native_extensions.drain_proposals(directory))
        finally:
            child.stdin.close()
            await child.wait()
    try:
        asyncio.run(exercise())
    finally:
        s.close()


def test_agent_without_workspace_mcp_can_complete_its_turn(tmp_path):
    async def run():
        async with peers.handle_calls(tmp_path, None, enabled=False, proposal_requests=True):
            assert not (tmp_path / "workspace-proposals").exists()
    asyncio.run(run())
