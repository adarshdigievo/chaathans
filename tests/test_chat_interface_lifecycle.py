import json
import subprocess
from pathlib import Path

import pytest

from chaathans.agent_runtime import agents_dir, node
from chaathans.interface_extensions import describe
from chaathans.native_extensions import drain_proposals, record_proposal, workspace_server
from test_core_api import client


def propose(store, run, **args):
    return record_proposal(store, run, {"tool": "customize_interface", "arguments": args})


def decide(http, proposal, action="approve"):
    return http.post(f"/api/approvals/{proposal['approval_id']}/{action}", json={})


def test_disable_and_enable_only_the_selected_view_after_approval(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "chat", "project_id": "project-a"}
        args = {"name": "Reply counter", "kind": "view", "scope": "project"}
        config = {"html": "<output>Count</output>", "reads": ["response"], "placements": ["response"]}
        for scope in ("project", "global"):
            assert decide(http, propose(store, run, **{**args, "scope": scope}, config=config)).is_success
        local, = store.items("extension", project_id="project-a")
        shared, = store.items("extension", project_id=None)
        def enabled(row):
            return store.get("extension", row["id"])["enabled"]
        def draft(operation, **kwargs):
            return propose(store, {**run, **kwargs}, **args, operation=operation)

        rejected = draft("disable")
        assert enabled(local)
        assert decide(http, rejected, "reject").is_success
        assert enabled(local)
        assert decide(http, draft("disable", id="retry")).is_success
        assert not enabled(local) and enabled(shared)
        url = f"/api/extensions/{local['id']}/document"
        headers = {"sec-fetch-dest": "iframe"}
        assert http.get(url, headers=headers).status_code == 404
        summary = describe(store, run, {"name": args["name"]})
        assert {(r["scope"], r["enabled"]) for r in summary["matches"]} == {("global", True), ("project", False)}
        enable = draft("enable")
        assert not enabled(local)
        assert decide(http, enable).is_success
        assert http.get(url, headers=headers).is_success
        assert store.get("extension", local["id"])["config"] == local["config"]


def test_restore_uses_the_reviewed_source_and_preserves_disabled_state(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "chat", "project_id": None}
        args = {"name": "Small sidebar", "kind": "style", "scope": "global"}
        v1 = {"css": ".sidebar {font-size: 12px}"}
        v2 = {"css": ".sidebar {font-size: 14px}"}
        assert decide(http, propose(store, run, **args, config=v1, description="Original")).is_success
        assert "error" in propose(store, run, **args, operation="restore")
        assert decide(http, propose(store, run, **args, config=v2, description="Revised")).is_success
        pending = propose(store, run, **args, operation="restore")
        pending_value = store.get("approval", pending["approval_id"])["value"]
        assert pending_value["config"] == v1 and pending_value["description"] == "Original"
        assert decide(http, propose(store, run, **args, operation="disable")).is_success
        assert decide(http, pending).status_code == 409
        assert decide(http, propose(store, run, **args, operation="restore")).is_success
        row, = store.items("extension")
        assert (row["config"], row["description"], row["enabled"]) == (v1, "Original", False)
        assert row["previous_config"] == v2
        restore = propose(store, run, **args, operation="restore")
        store.update("extension", row["id"], previous_config={"css": ".sidebar {font-size:10px}"})
        assert decide(http, restore).status_code == 409
        assert store.get("extension", row["id"])["config"] == v1


def test_lifecycle_rejects_wrong_kind_scope_replacement_and_source_edits(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "chat", "project_id": "project-a"}
        args = {"name": "Reader", "kind": "style", "scope": "project"}
        config = {"css": ".message {padding:1em}"}
        assert decide(http, propose(store, run, **args, config=config)).is_success
        for invalid in ({"scope": "global"}, {"scope": None}, {"kind": "mcp"}, {"kind": "view"},
                        {"operation": "delete"}, {"config": config}):
            assert "error" in propose(store, run, **{**args, "operation": "disable", **invalid})
        for unavailable in ({"project_id": "project-b"}, {"review_of": "original"}, {"source_run_id": "watch"}):
            assert "error" in propose(store, {**run, **unavailable}, **args, operation="disable")
        obsolete = propose(store, run, **args, operation="disable")
        old, = store.items("extension")
        store.remove("extension", old["id"])
        assert decide(http, propose(store, {**run, "id": "another"}, **args, config=config)).is_success
        replacement, = store.items("extension")
        assert old["id"] != replacement["id"]
        assert decide(http, obsolete).status_code == 409
        assert store.get("extension", replacement["id"])["enabled"]


def test_native_workspace_mcp_call_to_owner_approval(tmp_path):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install the bundled adapters to run the MCP handshake.")
    session_dir = tmp_path / "session"
    server = workspace_server(session_dir)
    inbox = Path(server["args"][-1])
    args = {"name": "Word count", "kind": "view", "scope": "global"}
    js = """
const fs = require("node:fs");
const {createRequire} = require("node:module");
const path = require("node:path");
const {server, args} = JSON.parse(fs.readFileSync(0, "utf8"));
const dep = createRequire(path.join(server.args[1], "package.json"));
const {Client} = dep("@modelcontextprotocol/sdk/client/index.js");
const {StdioClientTransport} = dep("@modelcontextprotocol/sdk/client/stdio.js");
(async () => {
  const client = new Client({name:"ui-lifecycle-test",version:"1"});
  await client.connect(new StdioClientTransport({command:server.command,args:server.args}));
  try {
    const {tools} = await client.listTools();
    const tool = tools.find(t => t.name === "customize_interface");
    const reply = await client.callTool({name:"customize_interface",arguments:{...args,operation:"disable"}})
      .catch(err => {
        if (tool || !err.message.includes("interactive chat")) throw err;
        return {isError:true};
      });
    console.log(JSON.stringify({schema:tool?.inputSchema, error:!!reply.isError}));
  } finally { await client.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
"""
    def call_tool():
        result = subprocess.run([node(), "-e", js], input=json.dumps({"server": server, "args": args}),
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    with client(tmp_path / "state") as http:
        store = http.app.state.host.store
        run = {"id": "native", "chat_id": "chat", "project_id": None}
        assert decide(http, propose(store, run, **args, config={"html": "<output>0</output>"})).is_success
        assert call_tool() == {"error": True}
        assert not list(drain_proposals(session_dir))
        (inbox / "peer-capable").touch()
        response = call_tool()
        assert not response["error"]
        assert "disable" in response["schema"]["properties"]["operation"]["enum"]
        document, = drain_proposals(session_dir)
        proposal = record_proposal(store, run, document)
        row, = store.items("extension")
        assert row["enabled"] and store.get("approval", proposal["approval_id"])["status"] == "pending"
        assert decide(http, proposal).is_success
        assert not store.get("extension", row["id"])["enabled"]
