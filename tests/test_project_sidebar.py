import asyncio
import json
from pathlib import Path

import pytest

from chaathans import interface_extensions
from chaathans.agent_runtime import agents_dir, node
from chaathans.native_extensions import record_proposal, workspace_server
from chaathans.peers import handle_calls
from test_core_api import client


USER = {"origin": "user", "id": "writer", "chat_id": "sidebar-chat", "project_id": None}


def inventory(store, run=USER, **extra):
    return interface_extensions.describe(store, run, {"surface": "project_sidebar", **extra})


def draft(store, config, run=USER):
    return record_proposal(store, run, {"tool": "customize_interface", "arguments": {
        "kind": "project_sidebar", "scope": "global", "name": "Sidebar", "config": config,
    }})


def test_review_visibility_survives_restart_and_preserves_activity(tmp_path):
    workspace = tmp_path / "workspace"
    checkout = tmp_path / "private" / "sdk"
    checkout.mkdir(parents=True)
    readme = checkout / "README.md"
    readme.write_text("local checkout")
    with client(workspace) as http:
        store = http.app.state.host.store
        first = store.add("project", name="SDK", path=str(tmp_path / "main" / "sdk"))
        second = store.add("project", name="SDK", path=str(checkout), sidebar_pinned=True, top_pinned=True)
        chat = store.add("chat", title="Existing work", project_id=second["id"], sidebar_pinned=True)
        created = http.post("/api/watches", json={"project_id": second["id"], "path": "README.md"})
        created.raise_for_status()
        watch = created.json()
        store.add("project", name="Removed", path="removed", workspace_removed_at="previously")
        current = inventory(store)
        assert [p["folder"] for p in current["projects"]] == [first["path"], second["path"]]
        cfg = {"revision": current["revision"], "visible_project_ids": [first["id"]]}
        declined = draft(store, cfg)
        assert http.post(f"/api/approvals/{declined['approval_id']}/reject", json={}).is_success
        assert all(p["visible"] for p in inventory(store)["projects"])
        proposed = draft(store, cfg, {**USER, "id": "second"})
        assert proposed["status"] == "pending"
        approval = store.get("approval", proposed["approval_id"])
        assert [r["folder"] for r in approval["value"]["hidden"]] == [str(checkout)]
        assert http.post(f"/api/approvals/{approval['id']}/approve", json={}).is_success
        updated = http.get(f"/api/projects/{second['id']}").json()
        assert updated == {**second, "sidebar_hidden": True}
        assert store.get("chat", chat["id"]) == chat
        assert watch["enabled"] and store.get("watch", watch["id"])["enabled"]
        assert readme.read_text() == "local checkout"
    with client(workspace) as http:
        store = http.app.state.host.store
        assert [p["visible"] for p in inventory(store)["projects"]] == [True, False]
        added = store.add("project", name="New", path="new")
        assert next(p for p in inventory(store)["projects"] if p["id"] == added["id"])["visible"]
        response = http.patch(f"/api/projects/{second['id']}", json={"sidebar_hidden": False})
        assert response.is_success and response.json()["updated_at"] == second["updated_at"]
        assert all(p["visible"] for p in inventory(store)["projects"])


@pytest.mark.parametrize("change", ["visibility", "rename", "add", "remove"])
def test_stale_sidebar_proposal_is_atomic(tmp_path, change):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        projects = [store.add("project", name=n, path=n) for n in ("one", "two", "three")]
        config = {"visible_project_ids": [projects[0]["id"]], "revision": inventory(store)["revision"]}
        proposal = draft(store, config)
        last = projects[-1]["id"]
        if change == "visibility":
            http.patch(f"/api/projects/{last}", json={"sidebar_hidden": True}).raise_for_status()
        elif change == "rename":
            http.patch(f"/api/projects/{last}", json={"name": "different"}).raise_for_status()
        elif change == "add":
            store.add("project", name="New arrival", path="extra")
        else:
            http.delete(f"/api/projects/{last}").raise_for_status()
        previous = inventory(store)
        assert "error" in draft(store, config)
        assert http.post(f"/api/approvals/{proposal['approval_id']}/approve", json={}).status_code == 409
        assert inventory(store) == previous


def test_inventory_pages_ids_and_recovery(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        projects = [store.add("project", name=f"Project {i}", path=str(i), sidebar_hidden=True) for i in range(82)]
        for p, slug in zip(projects, ("owner/first", "https://user:password@example.com/test")):
            store.add("watch", project_id=p["id"], checkout_repository=slug, follows_project_role=True)
        first = inventory(store)
        assert first["total"] == 82 and first["next_offset"] == 80
        assert first["projects"][0]["repository"] == "owner/first"
        assert "repository" not in first["projects"][1]
        cfg = {"revision": first["revision"]}
        more = inventory(store, offset=first["next_offset"], **cfg)
        assert more["next_offset"] is None
        assert [r["id"] for r in first["projects"] + more["projects"]] == [p["id"] for p in projects]
        assert "error" in inventory(store, offset=5, revision="outdated")
        for ids in ("all", [projects[0]["name"]], [projects[0]["id"]] * 2, ["unknown"]):
            assert "error" in draft(store, {**cfg, "visible_project_ids": ids})
        for role in ({"origin": "goal"}, {"review_of": "writer"}, {"helper_of": "writer"}, {"source_run_id": "watch"}):
            assert "error" in inventory(store, {**USER, **role})
            assert "error" in draft(store, {**cfg, "show_all": True}, {**USER, **role})
        assert not store.items("approval")
        restore = draft(store, {**cfg, "show_all": True})
        assert http.post(f"/api/approvals/{restore['approval_id']}/approve", json={}).is_success
        assert not any(p["sidebar_hidden"] for p in store.items("project"))


def test_native_tool_can_correct_invalid_sidebar_ids_in_the_same_turn(tmp_path):
    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install the bundled adapters to run the MCP handshake.")
    directory = tmp_path / "session"
    server = workspace_server(directory)
    Path(server["args"][-1], "peer-capable").touch()
    js = """
const fs = require("node:fs"), path = require("node:path");
const server = JSON.parse(fs.readFileSync(0, "utf8"));
const dep = require("node:module").createRequire(path.join(server.args[1], "package.json"));
const {Client} = dep("@modelcontextprotocol/sdk/client/index.js");
const {StdioClientTransport} = dep("@modelcontextprotocol/sdk/client/stdio.js");
(async () => {
  const client = new Client({name:"sidebar-test",version:"1"});
  await client.connect(new StdioClientTransport({command:server.command,args:server.args}));
  try {
    const read = async (name,args) => {
      const result = await client.callTool({name,arguments:args});
      return {value:JSON.parse(result.content[0].text),failed:!!result.isError};
    };
    const {value} = await read("describe_interface",{surface:"project_sidebar"});
    const propose = (ids) => read("customize_interface",{kind:"project_sidebar",name:"Sidebar",scope:"global",
      config:{visible_project_ids:ids,revision:value.revision}});
    const invalid = await propose(["misspelled-id"]);
    const corrected = await propose([value.projects[0].id]);
    console.log(JSON.stringify({invalid,corrected}));
  } finally { await client.close(); }
})().catch(err => {console.error(err); process.exitCode=1;});
"""
    with client(tmp_path / "owner") as http:
        store = http.app.state.host.store
        main = store.add("project", name="Library", path="main/library")
        extra = store.add("project", name="Library", path="fork/library")

        async def emit(event):
            if event["type"] == "describe_interface":
                return interface_extensions.describe(store, USER, event["arguments"])
            assert event["type"] == "workspace_proposal"
            return record_proposal(store, USER, event["proposal"])

        async def native_turn():
            async with handle_calls(directory, emit, True):
                process = await asyncio.create_subprocess_exec(
                    node(), "-e", js, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE)
                stdout, stderr = await asyncio.wait_for(process.communicate(json.dumps(server).encode()), 20)
                assert process.returncode == 0, stderr.decode()
                return json.loads(stdout)

        result = asyncio.run(native_turn())
        assert result["invalid"]["failed"] and result["invalid"]["value"]["error"]
        corrected = result["corrected"]
        assert not corrected["failed"] and corrected["value"]["status"] == "pending"
        saved, = store.items("approval")
        assert saved["id"] == corrected["value"]["approval_id"]
        assert [r["id"] for r in saved["value"]["visible"]] == [main["id"]]
        assert not store.get("project", extra["id"]).get("sidebar_hidden")
