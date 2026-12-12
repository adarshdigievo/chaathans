import json
from pathlib import Path

import pytest

from chaathans import followup_watches, github_source
from chaathans.store import Store
from test_core_api import Runtime, client, eventually, mark_project_idle, post, project
from test_core_upstream import release


WATCH = {"name": "Envelope compatibility", "kind": "github_release", "repository": "Example/Envelopes",
         "source_path": "README.md", "path": "schema.json", "sample_path": "sample.json",
         "research_focus": "Check the saved envelope against the published schema.", "interval_seconds": 86400}


def seed_files(root):
    (root / "README.md").write_text("# Format\nSee [the upstream](https://github.com/example/envelopes).\n")
    (root / "eval.py").write_text("assert 'id' in {'id': 1}\n")
    (root / "sample.json").write_text('{"id":1}')
    (root / "schema.json").write_text('{"type":"object"}')


def test_completed_idle_trial_offers_watch_that_persists_and_checks_next_release(tmp_path, monkeypatch):
    class Trial(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            assert "propose_watch" in kwargs["prompt"]
            await emit({"type":"evidence", "kind":"check", "source":"experiment_eval", "suite":"eval.py",
                        "phase":"baseline", "title":"Envelope fixture", "exit_code":0, "content":"1 case passed"})
            response = await emit({"type":"workspace_proposal", "proposal":{"tool":"propose_watch","arguments":{**WATCH, "evidence_check":"eval.py"}}})
            assert response["status"] == "staged"
            return {"text":"Check this envelope when the upstream changes.", "stop_reason":"end_turn"}

    calls = []
    row = release("1")
    schema = b'{"type":"object","required":["version"]}'
    def read_github(endpoint, accept, conditional=None):
        calls.append(endpoint)
        if endpoint.endswith("assets/18"):
            return schema, {}
        return json.dumps(row).encode(), {"ETag":row["tag_name"]}

    monkeypatch.setattr(github_source, "get", read_github)
    profile = tmp_path / "profile"
    with client(profile, Trial()) as http:
        p = project(http, tmp_path, role="Maintainer")
        seed_files(Path(p["path"]))
        http.patch("/api/preferences", json={"initiative":"high","provider":"test","auto_suggestions":False,
                                              "research_releases":False}).raise_for_status()
        http.portal.call(mark_project_idle, http.app.state.host.store, p["id"])
        card = eventually(lambda: next((a for a in http.get("/api/state").json()["approvals"] if a.get("followup_watch")), None))
        ref = card["followup_watch"]["source"]
        assert card["status"] == "pending" and (ref["path"], ref["line"]) == ("README.md", 2)
        assert card["followup_watch"]["check"] == "Envelope fixture"
        assert card["followup_watch"]["outcome"] == "passed" and card["value"]["interval_seconds"] == 86400
        assert not calls and not [w for w in http.get("/api/state").json()["watches"] if w["kind"] == "github_release"]
    with client(profile) as http:
        action = "/approvals/" + card["id"] + "/approve"
        adopted = post(http, action)
        assert adopted["status"] == "approved" and post(http, action)["watch_id"] == adopted["watch_id"]
        wid = adopted["watch_id"]
        def registered():
            return [w for w in http.get("/api/state").json()["watches"] if w["kind"] == "github_release"]
        eventually(lambda: registered()[0]["last_status"] == "baseline")
        watch, = registered()
        assert (watch["source_run_id"],watch["source_approval_id"],watch["project_id"]) == (card["run_id"],card["id"],p["id"])
        assert watch["enabled"] and watch["repository"] == "example/envelopes"
        row.update(release("2"), assets=[{"id":18,"state":"uploaded","name":"schema.json","size":len(schema)}])
        result = post(http, "/watches/" + wid + "/check")
        assert result["status"] == "failed" and result["run"]["project_id"] == p["id"], result
        assert result["agent_run"]["source_run_id"] == result["run"]["id"]
        assert WATCH["research_focus"] in result["agent_run"]["assignment"]
        assert any(e["kind"] == "source" and "/v2" in e["content"] for e in result["run"]["evidence"])


@pytest.mark.parametrize("decision", ["dismiss", "defer", "source changed", "link retained in edited file", "paused duplicate"])
def test_owner_decision_never_starts_an_unreviewed_or_stale_watch(tmp_path, decision):
    db = Store(tmp_path / "state")
    try:
        root = tmp_path / "repo"
        root.mkdir()
        seed_files(root)
        p = db.add("project", path=str(root), name="SDK")
        chat = db.add("chat", project_id=p["id"])
        run = db.add("run", project_id=p["id"], chat_id=chat["id"], source_run_id="sensor", experiment=True,
                     status="completed", evidence=[{"kind":"check","source":"experiment_eval","title":"Fixture",
                                                   "phase":"candidate","exit_code":1,"content":"Schema difference"}])
        assert "error" in followup_watches.stage(db, run, {**WATCH, "project_id":"another"})
        assert "error" in followup_watches.stage(db, run, {**WATCH, "repository":"example/envelope"})
        assert "error" in followup_watches.stage(db, run, {**WATCH, "source_path":"../README.md"})
        assert followup_watches.stage(db, run, WATCH)["status"] == "staged"
        run = db.get("run", run["id"])
        followup_watches.finish(db, {**run,"status":"interrupted"})
        followup_watches.finish(db, {**run, "evidence":[{"title":"Model said it passed","exit_code":0}]})
        followup_watches.finish(db, {**run, "followup_candidate":{**run["followup_candidate"],"check":"Unrelated test"}})
        assert not db.items("approval")
        followup_watches.finish(db, run)
        followup_watches.finish(db, run)
        card, = db.items("approval")
        if decision == "source changed":
            (root / "README.md").write_text("This project no longer uses Envelopes.\n")
        if decision == "link retained in edited file":
            (root / "README.md").write_text("Retired dependency: https://github.com/example/envelopes")
        if decision == "paused duplicate":
            db.add("watch", project_id=p["id"], kind="github_release", repository="example/envelopes", enabled=False)
        if decision == "defer":
            answer = followup_watches.decide(db, card, False, defer=True)
            assert answer["status"] == "deferred"
            from datetime import datetime, timedelta
            period = datetime.fromisoformat(answer["defer_until"]) - datetime.fromisoformat(answer["decided_at"])
            assert abs(period - timedelta(days=7)) < timedelta(seconds=1)
            assert followup_watches.stage(db, run, WATCH)["status"] == "deferred"
            assert followup_watches.decide(db, card, True)["status"] == "deferred"
            db.update("approval", card["id"], defer_until="2000-01-01T00:00:00+00:00")
            followup_watches.finish(db, run)
            assert len(db.items("approval")) == 1
            new_run = db.add("run", **{k:v for k,v in run.items() if k not in {"id","created_at","updated_at","followup_candidate"}})
            assert followup_watches.stage(db, new_run, WATCH)["status"] == "staged"
            followup_watches.finish(db, db.get("run",new_run["id"]))
            assert sorted(a["status"] for a in db.items("approval")) == ["deferred","pending"]
            assert not db.items("watch")
            return
        answer = followup_watches.decide(db, card, decision != "dismiss")
        assert answer["status"] == ("rejected" if decision == "dismiss" else "stale")
        if decision == "dismiss":
            assert followup_watches.stage(db, run, {**WATCH,"name":"Renamed watch"})["status"] == "rejected"
            assert followup_watches.decide(db, answer, True)["status"] == "rejected"
        assert not [w for w in db.items("watch") if w["enabled"]]
    finally:
        db.close()


@pytest.mark.parametrize("link", [
    "example.com/https://github.com/example/envelopes",
    "https://example.com/https://github.com/example/envelopes",
    "https://other.invalid/r?return=https://github.com/example/envelopes",
    "https://github.com/example/envelopes/%2e%2e/other",
    "https://github.com@example.com/example/envelopes",
])
def test_only_actual_project_links_can_identify_a_release_source(tmp_path, link):
    from chaathans.store import Problem

    project = {"path":str(tmp_path)}
    doc = tmp_path / "references.md"
    doc.write_text(link)
    with pytest.raises(Problem, match="exact GitHub repository"):
        followup_watches.source_reference(project, doc.name, "example/envelopes")
    for path in (r"\\server\share\README.md", "//server/share/README.md", "C:/docs/README.md"):
        with pytest.raises(Problem, match="shareable file"):
            followup_watches.source_reference(project, path, "example/envelopes")


def test_workspace_tool_transports_experiment_release_proposal(tmp_path):
    import subprocess

    from chaathans.agent_runtime import agents_dir, node, session_servers
    from chaathans.native_extensions import drain_proposals

    if not node() or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir():
        pytest.skip("Install bundled adapters for the native MCP handshake.")
    session = tmp_path / "agent"
    servers, _ = session_servers(session, {"maintainer_experiment":True}, background=True, review=False, planning=False)
    script = """
const {server, args} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const dep = require('node:module').createRequire(require('node:path').join(server.args[1], 'package.json'));
const {Client} = dep('@modelcontextprotocol/sdk/client/index.js');
const {StdioClientTransport} = dep('@modelcontextprotocol/sdk/client/stdio.js');
(async () => {
  const client = new Client({name:'experiment', version:'1'});
  await client.connect(new StdioClientTransport({command:server.command, args:server.args}));
  try {
    const tool = (await client.listTools()).tools.find(tool => tool.name === 'propose_watch');
    if (!Object.keys(args).every(key => key in tool.inputSchema.properties)) throw Error('Missing proposal field');
    const response = await client.callTool({name:tool.name, arguments:args});
    if (response.isError) throw Error('Proposal failed');
  } finally { await client.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    args = {**WATCH, "evidence_check":"Baseline · Python eval"}
    response = subprocess.run([node(), "-e", script], input=json.dumps({"server":servers[0], "args":args}),
                              text=True, capture_output=True, timeout=15)
    assert response.returncode == 0, response.stderr
    assert list(drain_proposals(session)) == [{"tool":"propose_watch", "arguments":args}]
