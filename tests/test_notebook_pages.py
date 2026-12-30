import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC
from uuid import uuid4

import pytest
from test_core_api import client, post, project

from chaathans import copilot_history, notebook_pages, schedules
from chaathans.native_extensions import record_proposal


def install(http, project_id=None, name="Lab notes", *, config=None):
    store = http.app.state.host.store
    run = {"id": uuid4().hex, "chat_id": "chat", "project_id": project_id}
    args = {
        "kind": "view",
        "name": name,
        "scope": "project" if project_id else "global",
        "config": config if config is not None else {"template": "notebook", "pages": True},
    }
    draft = record_proposal(store, run, {"tool": "customize_interface", "arguments": args})
    approval = store.get("approval", draft["approval_id"])
    if args["config"].get("pages"):
        assert "Markdown pages" in approval["description"]
    assert http.post(f"/api/approvals/{approval['id']}/approve", json={}).is_success
    return next(row["id"] for row in store.items("extension", project_id=project_id) if row["name"] == name)


def api(http, book, operation, **fields):
    return http.post(f"/api/extensions/{book}/pages", json={"operation": operation, **fields})


def test_approved_page_capability_and_private_markdown_persist(tmp_path):
    state = tmp_path / "state"
    private_text = "# Notes\n\n**private** & <em>raw</em>\n\n- [ ] type α and 😸\n"
    with client(state) as http:
        notes = install(http)
        old = install(http, name="Old tool", config={"html": "<b>Example</b>"})
        assert api(http, old, "list").status_code == 404
        response = http.get(f"/api/extensions/{notes}/document", headers={"sec-fetch-dest": "iframe"})
        assert (
            response.is_success and "MessageChannel" in response.text and "markdown-preview" in response.text
        )
        assert (
            "MessageChannel"
            not in http.get(f"/api/extensions/{old}/document", headers={"sec-fetch-dest": "iframe"}).text
        )
        assert "connect-src 'none'" in response.headers["content-security-policy"]
        main = api(http, notes, "create", title="Research", markdown=private_text).json()["page"]
        child = api(http, notes, "create", title="Research", parent_id=main["id"]).json()["page"]
        assert main["id"] != child["id"]
        assert main["revision"] == 1 and main["markdown"] == private_text
        assert (
            api(http, notes, "update", page_id=main["id"], revision=1, parent_id=child["id"]).status_code
            == 409
        )
        assert api(http, notes, "delete", page_id=main["id"], revision=1).status_code == 409
        assert api(http, old, "get", page_id=main["id"]).status_code == 404
        assert private_text not in http.get("/api/state").text
        assert api(http, notes, "list").json()["pages"][1]["id"] in {main["id"], child["id"]}
        http.patch(f"/api/extensions/{notes}", json={"enabled": False}).raise_for_status()
        assert api(http, notes, "get", page_id=main["id"]).status_code == 404
        http.patch(f"/api/extensions/{notes}", json={"enabled": True}).raise_for_status()
        # A downgraded binary knows how to remove a view, but cannot confirm deletion of its pages.
        with pytest.raises(sqlite3.IntegrityError, match="version that supports"):
            http.app.state.host.store.remove("extension", notes)
    with client(state) as http:
        assert api(http, notes, "get", page_id=main["id"]).json()["page"]["markdown"] == private_text
        assert api(http, notes, "get", page_id=child["id"]).json()["page"]["parent_id"] == main["id"]
        moved = api(
            http, notes, "update", page_id=child["id"], revision=1, parent_id=None, title="Moved"
        ).json()["page"]
        assert moved["revision"] == 2 and moved["parent_id"] is None
        assert api(http, notes, "delete", page_id=main["id"], revision=1).is_success
        assert api(http, notes, "get", page_id=main["id"]).status_code == 404
        http.delete(f"/api/extensions/{notes}").raise_for_status()
        assert not http.app.state.host.store.db.execute(
            "SELECT 1 FROM notebook_pages WHERE id=?", (moved["id"],)
        ).fetchone()


def test_page_revisions_and_atomic_appends_across_connected_clients(tmp_path):
    with client(tmp_path) as http:
        notes = install(http)
        page = api(http, notes, "create", title="Run log").json()["page"]
        page_id = page["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(
                pool.map(
                    lambda value: (
                        api(http, notes, "update", page_id=page_id, revision=1, markdown=value).status_code
                    ),
                    ["A", "B"],
                )
            )
        assert sorted(outcomes) == [200, 409]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(
                pool.map(
                    lambda v: api(http, notes, "append", page_id=page_id, markdown=v).raise_for_status(),
                    ["one", "two", "three", "four"],
                )
            )
        latest = api(http, notes, "get", page_id=page_id).json()["page"]
        assert latest["revision"] == 6 and set(latest["markdown"].split("\n\n")[1:]) == {
            "one",
            "two",
            "three",
            "four",
        }
        assert api(http, notes, "update", page_id=page_id, revision=1, markdown="stale").status_code == 409


def test_agent_sees_only_its_notebooks_and_obeys_page_authority(tmp_path):
    with client(tmp_path) as http:
        a = install(http, "project-a")
        b = install(http, "project-b")
        shared = install(http)
        store = http.app.state.host.store
        writer = {"origin": "user", "id": "run-a", "project_id": "project-a"}

        def call(operation, **args):
            return notebook_pages.agent_action(store, writer, {"operation": operation, **args})

        assert {row["id"] for row in call("notebooks")["notebooks"]} == {a, shared}
        first = call("create", extension_id=a, title="Only A", markdown="π" * 17000)["page"]
        assert first["next_offset"] == 16000
        assert (
            call("get", extension_id=a, page_id=first["id"], offset=16000)["page"]["markdown"] == "π" * 1000
        )
        for i in range(50):
            call("create", extension_id=a, title=f"Meeting {i}")
        index = call("list", extension_id=a)
        tail = call("list", extension_id=a, offset=index["next_offset"])
        assert len({row["id"] for row in index["pages"] + tail["pages"]}) == 51
        assert "next_offset" not in tail
        assert "error" in call("get", extension_id=b, page_id=first["id"])
        assert "error" in call("create", extension_id=b, title="wrong")
        assert "error" in call("update", extension_id=shared, page_id=first["id"], revision=1, title="wrong")
        assert "error" in call("delete", extension_id=a, page_id=first["id"], revision=1)
        assert "error" in notebook_pages.agent_action(
            store, {**writer, "review_of": "parent"}, {"operation": "notebooks"}
        )
        goal_run = {**writer, "origin": "goal", "goal_id": "owner-goal"}
        assert {
            r["id"]
            for r in notebook_pages.agent_action(store, goal_run, {"operation": "notebooks"})["notebooks"]
        } == {a, shared}
        checkpoint = notebook_pages.agent_action(
            store,
            goal_run,
            {"operation": "create", "extension_id": a, "title": "Checkpoint", "markdown": "## Benchmarks"},
        )
        assert (
            api(http, a, "get", page_id=checkpoint["page"]["id"]).json()["page"]["markdown"]
            == "## Benchmarks"
        )
        assert "error" in notebook_pages.agent_action(
            store, goal_run, {"operation": "list", "extension_id": b}
        )
        http.patch(f"/api/extensions/{a}", json={"enabled": False}).raise_for_status()
        assert "error" in call("get", extension_id=a, page_id=first["id"])


def test_schedule_page_binding_revocation_retry_and_restart(tmp_path, monkeypatch):
    with client(tmp_path / "state") as http:
        p = project(http, tmp_path)
        store, host = http.app.state.host.store, http.app.state.host
        # Drive finish callbacks explicitly to exercise retries and revocation at exact boundaries.
        monkeypatch.setattr(host, "launch", lambda run: None)
        notes = install(http, p["id"])
        other_book = install(http, "other-repo")
        first = api(http, notes, "create", title="Reports", markdown="# My reports").json()["page"]
        other = api(http, notes, "create", title="Reports").json()["page"]
        target = {"extension_id": notes, "page_id": first["id"]}
        schedule_args = {
            "name": "Nightly",
            "kind": "schedule",
            "cron": "0 5 * * *",
            "timezone": "UTC",
            "prompt": "Report on artifacts",
            "notebook_target": target,
        }
        writer = {"origin": "user", "project_id": p["id"], "id": "writer", "chat_id": "chat"}
        draft = record_proposal(store, writer, {"tool": "propose_watch", "arguments": schedule_args})
        approval = store.get("approval", draft["approval_id"])
        assert "Lab notes / Reports" in approval["description"]
        receipt = http.post(f"/api/approvals/{approval['id']}/approve", json={}).json()
        watch_id = receipt["watch_id"]
        invalid = api(http, other_book, "create", title="Wrong repo").json()["page"]
        assert (
            http.patch(
                f"/api/watches/{watch_id}",
                json={"notebook_target": {"extension_id": other_book, "page_id": invalid["id"]}},
            ).status_code
            == 404
        )
        assert api(http, notes, "delete", page_id=first["id"], revision=1).status_code == 409
        assert http.delete(f"/api/extensions/{notes}").status_code == 409
        job = post(http, f"/watches/{watch_id}/check")["agent_run"]
        http.patch(f"/api/watches/{watch_id}", json={"name":"Morning"}).raise_for_status()
        # Use this occurrence and its real run/target binding. Keep the host's background dispatch idle.
        assert job["notebook_target"] == target

        def tool(operation, **args):
            return notebook_pages.agent_action(store, job, {"operation": operation, **args})

        assert {row["id"] for row in tool("list", extension_id=notes)["pages"]} == {first["id"]}
        assert "error" in tool("get", extension_id=notes, page_id=other["id"])
        assert "error" in tool("update", **target, revision=1, title="Hijack")
        assert tool(
            "append", **target, markdown="## Actual checks\n\n| suite | result |\n| - | - |\n| core | pass |"
        )["staged"]
        assert api(http, notes, "get", page_id=first["id"]).json()["page"]["revision"] == 1
        more = "## Second result section"
        assert notebook_pages.agent_action(store, job, {"operation": "append", **target, "markdown": more})[
            "staged"
        ]
        host.finish(job, "failed", "Lost connection")
        assert api(http, notes, "get", page_id=first["id"]).json()["page"]["revision"] == 1
        host.finish(job, "completed", "Finished testing")
        host.finish(job, "completed", "Replayed delivery")
        page = api(http, notes, "get", page_id=first["id"]).json()["page"]
        assert page["revision"] == 2 and page["markdown"].count("Actual checks") == 1
        assert page["markdown"].endswith("\n\n" + more)
        assert page["markdown"].startswith("# My reports\n\n### Nightly · ")
        assert [(s["watch_id"], s["run_id"]) for s in page["sources"]] == [(watch_id, job["id"])]
        # Reassign during a later occurrence. The old run cannot read or write the new page.
        next_job = post(http, f"/watches/{watch_id}/check")["agent_run"]
        http.patch(
            f"/api/watches/{watch_id}", json={"notebook_target": {**target, "page_id": other["id"]}}
        ).raise_for_status()
        assert "error" in notebook_pages.agent_action(store, next_job, {"operation": "get", **target})
        host.finish(next_job, "completed", "Old destination")
        assert api(http, notes, "get", page_id=first["id"]).json()["page"]["revision"] == 2
        assert api(http, notes, "get", page_id=other["id"]).json()["page"]["revision"] == 1
        assert any("delivery skipped" in e.get("text", "") for e in store.events(next_job["id"]))
        # No explicit MCP write: the complete answer is appended rather than its 200-character preview.
        final_job = post(http, f"/watches/{watch_id}/check")["agent_run"]
        body = "A" * 340 + "\n\nReport end."
        message = store.add(
            "message", role="assistant", chat_id=final_job["chat_id"], run_id=final_job["id"], content=body
        )
        host.finish(final_job, "completed", body[:200], final_message_id=message["id"])
        assert api(http, notes, "get", page_id=other["id"]).json()["page"]["markdown"].endswith("Report end.")
        paused_job = post(http, f"/watches/{watch_id}/check")["agent_run"]
        http.patch(f"/api/watches/{watch_id}", json={"enabled": False}).raise_for_status()
        host.finish(paused_job, "completed", "Available in the run")
        paused = store.get("run", paused_job["id"])
        assert (
            "paused" in paused["notebook_delivery"]["reason"] and paused["summary"] == "Available in the run"
        )
        http.patch(f"/api/watches/{watch_id}", json={"notebook_target": None}).raise_for_status()
        assert not store.get("watch", watch_id).get("notebook_target")
    with client(tmp_path / "state") as http:
        assert api(http, notes, "get", page_id=first["id"]).json()["page"]["sources"] == page["sources"]


@pytest.mark.parametrize("case", ["current", "newer", "edited", "original"])
def test_notebook_skips_only_superseded_owner_retries(tmp_path, monkeypatch, case):
    with client(tmp_path / "state") as http:
        owner = project(http, tmp_path)
        host = http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        notes = install(http, owner["id"])
        page = api(http, notes, "create", title="Report log").json()["page"]
        watch = post(http, "/watches", {"kind": "schedule", "project_id": owner["id"],
                                        "cron": "0 5 * * *", "prompt": "Report",
                                        "notebook_target": {"extension_id": notes, "page_id": page["id"]}})
        path = f"/watches/{watch['id']}/check"
        job = post(http, path)["agent_run"]
        if case != "original":
            host.finish(job, "failed", "Try again")
            post(http, f"/runs/{job['id']}/retry")
        active = host.store.update("run", job["id"], status="running")
        if case == "edited":
            assert http.patch("/api/watches/" + watch["id"], json={"prompt": "New report"}).status_code == 200
        elif case != "current":
            current = host.store.get("watch", watch["id"])
            monkeypatch.setattr(schedules, "now", lambda: current["next_check_at"])
            http.portal.call(schedules.check, host.watches, current, owner)
            assert host.store.get("watch", watch["id"])["last_run_id"] != job["source_run_id"]
        host.finish(active, "completed", "Earlier report")
        delivered = host.store.get("run", job["id"])["notebook_delivery"]
        saved = api(http, notes, "get", page_id=page["id"]).json()["page"]
        if case in {"newer", "edited"}:
            assert delivered["status"] == "skipped" and delivered["reason"]
            assert not saved["sources"] and "Earlier report" not in saved["markdown"]
        else:
            assert delivered["status"] == "saved" and "Earlier report" in saved["markdown"]


@pytest.mark.parametrize("evidence", ["receipt", "saved", "both"])
def test_repaired_notebook_retry_delivers_only_to_chat(tmp_path, monkeypatch, evidence):
    with client(tmp_path / "state") as http:
        owner = project(http, tmp_path)
        host = http.app.state.host
        store = host.store
        monkeypatch.setattr(host, "launch", lambda run: None)
        notes = install(http, owner["id"])
        page = api(http, notes, "create", title="Report log", markdown="Owner edits").json()["page"]
        target = {"extension_id": notes, "page_id": page["id"]}
        watch = post(http, "/watches", {"kind": "schedule", "project_id": owner["id"],
                                        "cron": "0 5 * * *", "prompt": "Report", "notebook_target": target})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        key = job["id"]
        notice = copilot_history.RETRY_NOTICE
        error = "Error: Failed to get response from the AI model; retried 1 time Last error: 502 private"
        first = store.event(key, {"type": "delta", "text": notice})
        store.event(key, {"type": "delta", "text": error})
        store.event(key, {"type": "status", "status": "completed", "text": notice + error})
        old = store.add("message", chat_id=job["chat_id"], run_id=key, role="assistant",
                        first_event_seq=first, content=notice + error)
        store.update("run", key, status="completed", provider="copilot", stop_reason="end_turn",
                     summary=notice + error, final_message_id=old["id"],
                     notebook_delivery={"status": "saved", **target} if evidence != "receipt" else None)
        if evidence != "saved":
            store.db.execute("INSERT INTO notebook_deliveries VALUES (?,?,?,?,?,?)",
                             (watch["id"], job["source_run_id"], page["id"], key, "a", "slot"))
        before = api(http, notes, "get", page_id=page["id"]).json()
        receipts = store.db.execute("SELECT * FROM notebook_deliveries").fetchall()
        store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
        copilot_history.repair_retry_failures(store)
        assert store.get("run", key)["status"] == "failed"
        assert post(http, f"/runs/{key}/retry")["run"]["id"] == key
        active = store.update("run", key, status="running")
        prompt, _ = host.prompt(active, "retry", None)
        assert "in chat only" in prompt and "Chaathans will append" not in prompt
        assert "page" in notebook_pages.agent_action(store, active, {"operation": "get", **target})
        assert "error" in notebook_pages.agent_action(store, active, {"operation": "append", **target,
                                                                     "markdown": "Duplicate"})
        result = store.add("message", chat_id=job["chat_id"], run_id=key, role="assistant", content="Recovered")
        host.finish(active, "completed", "Recovered", final_message_id=result["id"])
        assert store.get("run", key)["final_message_id"] == result["id"]
        assert api(http, notes, "get", page_id=page["id"]).json() == before
        assert store.db.execute("SELECT * FROM notebook_deliveries").fetchall() == receipts
        events = store.events(key)
        queued = max(e["seq"] for e in events if e["type"] == "queued")
        assert any(e["seq"] > queued and "notebook entry is unchanged" in e.get("text", "") for e in events)


def test_manual_checks_and_cron_at_the_same_instant_keep_distinct_results(tmp_path, monkeypatch):
    with client(tmp_path / "state") as http:
        owner = project(http, tmp_path)
        store, host = http.app.state.host.store, http.app.state.host
        monkeypatch.setattr(host, "launch", lambda run: None)
        notes = install(http, owner["id"])
        page = api(http, notes, "create", title="Log").json()["page"]
        watch = post(
            http,
            "/watches",
            {
                "kind": "schedule",
                "project_id": owner["id"],
                "cron": "0 5 * * *",
                "prompt": "Report",
                "notebook_target": {"extension_id": notes, "page_id": page["id"]},
            },
        )
        slot = watch["next_check_at"]
        monkeypatch.setattr(schedules, "now", lambda: slot)
        ids = []
        for label in ("First manual result", "Second manual result", "Automatic result"):
            if label == "Automatic result":
                item = http.portal.call(schedules.check, host.watches, store.get("watch", watch["id"]), owner)
            else:
                item = post(http, f"/watches/{watch['id']}/check")
            job = item["agent_run"]
            ids.append(job["id"])
            host.finish(job, "completed", label)
            host.finish(job, "completed", "Replayed callback")
        saved = api(http, notes, "get", page_id=page["id"]).json()["page"]
        assert {s["run_id"] for s in saved["sources"]} == set(ids)
        assert {s["occurrence"] for s in saved["sources"]} == {slot}
        assert saved["revision"] == 4 and "Replayed" not in saved["markdown"]


def test_stdio_mcp_page_discovery_and_write_share_the_same_store(tmp_path):
    """Exercise the native MCP → turn inbox → host → durable page round-trip."""
    import asyncio
    import json
    import subprocess

    from chaathans import peers
    from chaathans.agent_runtime import node
    from chaathans.native_extensions import workspace_server

    directory = tmp_path / "session"
    server = workspace_server(directory)
    inbox = directory / "workspace-proposals"
    run = {"origin": "user", "id": "writer", "project_id": None}
    js = """
const {createRequire}=require('node:module');
const {server, extension_id}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const dep=createRequire(require('node:path').join(server.args[1], 'package.json'));
const {Client}=dep('@modelcontextprotocol/sdk/client/index.js');
const {StdioClientTransport}=dep('@modelcontextprotocol/sdk/client/stdio.js');
(async()=>{
 const client=new Client({name:'notebook-test',version:'1'});
 await client.connect(new StdioClientTransport({command:server.command,args:server.args}));
 try {
   const tools=(await client.listTools()).tools;
   if (!tools.some(t=>t.name==='notebook_pages')) {console.log(JSON.stringify({listed:false})); return;}
   async function call(args) {
     const r=await client.callTool({name:'notebook_pages',arguments:args});
     if(r.isError) throw Error(r.content[0].text);
     return JSON.parse(r.content[0].text);
   }
   const {notebooks}=await call({operation:'notebooks'});
   if (!notebooks.some(n=>n.id===extension_id)) throw Error('missing notebook');
   const {page}=await call({operation:'create',extension_id,title:'Monthly report',markdown:'# Verified through stdio'});
   console.log(JSON.stringify({listed:true,id:page.id,revision:page.revision}));
 } finally {await client.close();}
})().catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    with client(tmp_path / "state") as http:
        notes = install(http)

        def call():
            result = subprocess.run(
                [node(), "-e", js],
                input=json.dumps({"server": server, "extension_id": notes}),
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)

        assert call() == {"listed": False}

        async def dispatch(event):
            assert event["type"] == "notebook_pages"
            return notebook_pages.agent_action(http.app.state.host.store, run, event["arguments"])

        async def native():
            (inbox / "notebook-capable").touch()
            async with peers.handle_calls(directory, dispatch, enabled=True):
                return await asyncio.to_thread(call)

        saved = asyncio.run(native())
        assert saved["listed"] and saved["revision"] == 1
        assert (
            api(http, notes, "get", page_id=saved["id"]).json()["page"]["markdown"]
            == "# Verified through stdio"
        )


def test_due_cron_delivers_native_result_through_host_loop(tmp_path):
    from datetime import datetime, timedelta

    from test_core_api import Runtime, eventually

    class CronRuntime(Runtime):
        async def run_agent(self, *, prompt, emit, **kwargs):
            assert "Chaathans will append" in prompt
            assert kwargs["background"] and kwargs["extensions"].get("notebook_target")
            received = await emit({"type": "notebook_pages", "arguments": {"operation": "notebooks"}})
            (target,) = received["notebooks"]
            page = await emit(
                {
                    "type": "notebook_pages",
                    "arguments": {
                        "operation": "get",
                        "extension_id": target["id"],
                        "page_id": target["page_id"],
                    },
                }
            )
            assert page["page"]["markdown"] == "# Results"
            text = "## Evaluation\n\n- Model agreement: 3/3\n- All samples matched."
            await emit({"type": "delta", "text": text})
            return {"text": text, "stop_reason": "end_turn"}

    with client(tmp_path / "state", CronRuntime()) as http:
        p = project(http, tmp_path, role="Maintainer")
        http.patch("/api/preferences", json={"initiative": "medium", "provider": "test"}).raise_for_status()
        notes = install(http, p["id"])
        page = api(http, notes, "create", title="QA", markdown="# Results").json()["page"]
        watch = post(
            http,
            "/watches",
            {
                "project_id": p["id"],
                "kind": "schedule",
                "name": "QA run",
                "prompt": "Measure quality",
                "cron": "0 6 * * *",
                "notebook_target": {"extension_id": notes, "page_id": page["id"]},
            },
        )
        # Make the first actual scheduler tick overdue; every later tick follows the real daily cron.
        host = http.app.state.host
        due = datetime.now(UTC) - timedelta(days=2)
        host.store.update("watch", watch["id"], next_check_at=due.isoformat(timespec="milliseconds"))
        http.portal.call(host.wake.set)
        latest = eventually(
            lambda: (
                p if (p := api(http, notes, "get", page_id=page["id"]).json()["page"])["sources"] else None
            ),
            timeout=12,
        )
        assert latest["revision"] == 2 and latest["markdown"].endswith("- All samples matched.")
        result = host.store.get("run", latest["sources"][0]["run_id"])
        assert result["status"] == "completed" and result["watch_id"] == watch["id"]
        assert result.get("requested_schedule") is False
