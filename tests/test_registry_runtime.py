import asyncio
import json
import sys
from pathlib import Path

import pytest

from chaathans import agent_runtime
from test_core_api import client, eventually, post


def test_registry_mode_drift_cancels_the_running_turn(tmp_path):
    selection = {"config_id":"opaque/id", "value":"manual-2"}
    session = agent_runtime.Session("registry-example", tmp_path, tmp_path, False, False,
                                    {"native_owner_tools":True, "registry_mode":selection})
    session.id = "fixture"
    session.expected_permission = session.reported_permission = "manual-2"
    pending = []
    class Transport:
        prompt_open = True
        async def send(self, payload):
            pending.append(payload)
    session.conn = Transport()
    control = {"id":"opaque/id", "category":"permissions", "type":"select", "currentValue":"manual-2",
               "options":[{"value":"manual-2","name":"Ask me"}, {"value":"other","name":"Decide"}]}
    other = {**control, "id":"mode", "category":"mode"}
    async def report(options):
        await session.notify("session/update", {"sessionId":session.id, "update":{
            "sessionUpdate":"config_option_update", "configOptions":options}})
    asyncio.run(report([control, other]))
    assert not pending and [o["id"] for o in session.options] == ["opaque/id"]
    asyncio.run(report([{**control, "currentValue":"other"}]))
    assert pending == [{"method":"session/cancel", "params":{"sessionId":"fixture"}}]
    with pytest.raises(agent_runtime.AgentError, match="changed its selected session mode"):
        asyncio.run(session.request_prompt([]))
    # A disappearing control must not leave the previous grant in force.
    asyncio.run(report([other]))
    assert session.permissions_widened and session.reported_permission == ""


@pytest.mark.parametrize("dialect,selector", [("modern", "native-controls"), ("legacy", "_legacy_mode")])
def test_native_registry_mode_is_advertised_scoped_and_confirmed(tmp_path, monkeypatch, dialect, selector):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "signed-in").touch()
    (profile / "test-modes").write_text(dialect)
    monkeypatch.setenv("XDG_DATA_HOME", str(profile))
    provider = "registry-example"
    chosen = {"config_id": selector, "value": "v/a"}
    grant = {"permission_provider": provider, "registry_mode": chosen}
    with client(tmp_path / "data") as http:
        store = http.app.state.host.store
        fixture = Path(__file__).parent / "fixtures" / "registry_acp.py"
        store.add("registry_agent", identifier=provider, registry_id="example", name="Example", version="1",
                  path=sys.executable, argv=["-u", str(fixture)], env={}, connection_id="test")
        options = http.get(f"/api/providers/{provider}/options").json()["options"]
        assert [o["id"] for o in options if o["category"] == "mode"] == [selector]
        assert [o["value"] for o in options[-1]["options"]] == ["plan", "v/a"]
        chat = post(http, "/chats", {"provider":provider, **grant})["id"]
        def send(identifier, **fields):
            run = post(http, f"/chats/{identifier}/messages", {"content":"Report your mode.", **fields})["run"]
            def finished():
                row = store.get("run", run["id"])
                return row if row["status"] in {"completed", "blocked", "failed"} else None
            return eventually(finished)
        assert send(chat)["summary"] == "Mode v/a."
        assert store.get("chat", chat)["registry_mode"] == chosen
        separate = post(http, "/chats", {"provider": provider})["id"]
        assert send(separate)["summary"] == "Mode plan."
        url = f"/api/chats/{chat}"
        assert http.patch(url, json={"registry_mode": None}).is_success
        stale = http.post(url + "/messages", json={"content":"Report mode", "registry_mode":chosen})
        assert stale.status_code == 409 and "session mode changed" in stale.json()["detail"]
        assert send(chat)["summary"] == "Mode plan."
        assert http.patch(url, json={**grant, "permission_provider": "other"}).status_code == 409
        assert http.patch(url, json={**grant, "registry_mode": {"config_id":selector,"value":"not-reported"}}).status_code == 409
        assert http.patch(url, json=grant).is_success
        assert http.post(url + "/messages", json={"content":"Report mode", "registry_mode":None}).status_code == 409
        before = (profile / "mode-prompts").read_text()
        if dialect == "modern":
            assert http.patch(url, json={**grant, "model":"large"}).status_code == 409
            assert "no longer offers" in send(chat, model="large")["summary"]
            # Start a fresh native conversation whose advertised setter silently leaves the original value.
            (profile / "refuse-mode").touch()
            assert http.patch(f"/api/chats/{separate}", json=grant).is_success
            assert "did not confirm" in send(separate)["summary"]
        assert (profile / "mode-prompts").read_text() == before
        project = post(http, "/projects", {"path":str(profile), "name":"Sample"})["id"]
        assert http.patch(url, json={"project_id":project}).json().get("registry_mode") is None
        assert http.patch(f"/api/chats/{separate}", json=grant).is_success
        assert http.patch(f"/api/chats/{separate}", json={"provider":"claude"}).json().get("registry_mode") is None
        third = post(http, "/chats", {"provider":provider, **grant})["id"]
        assert http.delete("/api/acp-registry/example/connection").is_success
        assert store.get("chat", third).get("registry_mode") is None


@pytest.mark.parametrize(("failure", "detail"), [
    ("initialize:exit", "closed the connection"),
    ("initialize:null", "initialize"),
    ('initialize:{"protocolVersion":1,"agentCapabilities":[]}', "agentCapabilities"),
    ('session/new:{}', "session ID"),
    ("session/new:network", "Example reported a failed network request"),
])
def test_first_connection_failure_preserves_agent_and_workspace(tmp_path, monkeypatch, failure, detail):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "signed-in").touch()
    (profile / "fail-once").write_text(failure)
    monkeypatch.setenv("XDG_DATA_HOME", str(profile))
    fixture = Path(__file__).parent / "fixtures" / "registry_acp.py"
    provider = "registry-example"
    with client(tmp_path / "data") as http:
        host = http.app.state.host
        host.store.add("registry_agent", identifier=provider, registry_id="example", name="Example", version="1",
                       path=sys.executable, argv=["-u", str(fixture)], env={}, connection_id="test")
        endpoint = "/api/providers/" + provider + "/test-connection"
        response = http.post(endpoint)
        assert 400 <= response.status_code < 600
        assert detail in response.json()["detail"]
        assert http.get("/api/state").is_success
        assert any(p["id"] == provider and p["available"] for p in http.get("/api/providers").json())
        assert http.post(endpoint).json()["models"] == 2


@pytest.mark.parametrize("check_first", [True, False])
def test_registry_first_use_serializes_connection_and_model_startup(tmp_path, monkeypatch, check_first):
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "signed-in").touch()
    monkeypatch.setenv("XDG_DATA_HOME", str(profile))
    fixture = Path(__file__).parent / "fixtures" / "registry_acp.py"
    provider = "registry-example"
    with client(tmp_path / "data") as http:
        host = http.app.state.host
        host.store.add("registry_agent", identifier=provider, registry_id="example", name="Example", version="1",
                       path=sys.executable, argv=["-u", str(fixture)], env={}, connection_id="test")

        async def exercise():
            inventory = await host.providers()
            first_entered, finish_startup = asyncio.Event(), asyncio.Event()
            startups = []
            original = agent_runtime.Session.open

            async def providers():
                return inventory

            async def open_session(session, *args, **kwargs):
                startups.append(session)
                first_entered.set()
                await finish_startup.wait()
                return await original(session, *args, **kwargs)

            monkeypatch.setattr(host, "providers", providers)
            monkeypatch.setattr(agent_runtime.Session, "open", open_session)
            check = host.test_connection(provider)
            choices = host.provider_options(provider, "", False, False)
            first, second = (check, choices) if check_first else (choices, check)
            first = asyncio.create_task(first)
            await asyncio.wait_for(first_entered.wait(), 2)
            second = asyncio.create_task(second)
            try:
                await asyncio.sleep(0)  # Let the other request reach the same provider.
                assert len(startups) == 1
            finally:
                finish_startup.set()
            results = await asyncio.gather(first, second)
            checked, catalog = results if check_first else reversed(results)
            assert checked["models"] == 2 and catalog["source"] == "live"
            assert len(startups) == 2

        http.portal.call(exercise)


def test_registry_agent_login_models_chat_permissions_and_usage(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(profile))
    fixture = Path(__file__).parent / "fixtures" / "registry_acp.py"
    provider = "registry-example"
    with client(tmp_path / "data") as http:
        host = http.app.state.host
        host.store.add("registry_agent", identifier=provider, registry_id="example", name="Example", version="1.2",
                       path=sys.executable, argv=["-u", str(fixture)], env={}, connection_id="installation")
        def inventory():
            return next(p for p in http.get("/api/providers").json() if p["id"] == provider)

        initial = inventory()
        assert initial["connection_test"] and initial["permission_modes"] == ["auto"]
        assert not initial.get("allowance_supported") and not initial["background"] and not initial["review"]
        assert http.get("/api/allowances/" + provider).json()["status"] == "unsupported"
        endpoint = "/providers/" + provider
        probe = post(http, endpoint + "/test-connection")
        assert probe["requires_auth"] and probe["protocol"] == 1
        assert [m["type"] for m in probe["auth_methods"]] == ["agent", "terminal"]
        assert not (profile / "signed-in").exists()
        assert http.post("/api" + endpoint + "/authenticate", json={"method_id": "native"}).status_code == 409
        assert not (profile / "signed-in").exists()
        signed = post(http, endpoint + "/authenticate", {"method_id": "browser"})
        assert signed["requires_auth"] is False and signed["models"] == 2
        assert signed["prompt"]["image"] and signed["load_session"]
        assert inventory()["catalog_revision"] != initial["catalog_revision"]
        choices = http.get("/api" + endpoint + "/options").json()["options"][0]
        assert [model["value"] for model in choices["options"]] == ["small", "large"]
        assert not any(json.loads(line)["servers"] for line in (profile / "sessions.jsonl").read_text().splitlines())

        project_dir = tmp_path / "project"
        project_dir.mkdir()
        project = post(http, "/projects", {"path": str(project_dir)})
        assert http.patch("/api/projects/" + project["id"], json={"file_edits": "review"}).is_success
        project_chat = post(http, "/chats", {"project_id": project["id"]})
        rejected = http.post(f"/api/chats/{project_chat['id']}/messages", json={"provider": provider, "content": "Inspect files."})
        assert rejected.is_success
        identifier = rejected.json()["run"]["id"]
        blocked = eventually(lambda: r if (r := http.get("/api/runs/"+identifier).json())["status"] in {"failed","blocked"} else None)
        assert "installation directory" in blocked["summary"]

        chat = post(http, "/chats")["id"]
        for turn, decision in enumerate(["no", "yes"], start=1):
            run = post(http, f"/chats/{chat}/messages", {"provider": provider, "model": "large", "content": "Inspect sample."})["run"]
            def state(status):
                latest = http.get("/api/runs/" + run["id"]).json()
                assert latest["status"] not in {"failed", "blocked", "interrupted"}, latest["summary"]
                return latest if latest["status"] == status else None
            waiting = eventually(lambda: state("waiting"))
            assert waiting["question"]["tool"]["title"] == "Read sample"
            assert waiting["question"]["tool"]["kind"] == "execute"
            assert json.loads(waiting["question"]["tool"]["input"]) == {"command": "cat sample.txt"}
            assert http.delete("/api/acp-registry/example/connection").status_code == 409
            post(http, f"/runs/{run['id']}/answer", {"values": {"option": decision}, "question_id": waiting["question"]["id"]})
            done = eventually(lambda: state("completed"))
            assert done["summary"] == f"Decision {decision} in turn {turn}."
            assert done["usage"] == {"used": 7, "size": 64000, "totalTokens": 7}
        actual = json.loads((profile / "sessions.jsonl").read_text().splitlines()[-1])
        assert Path(actual["cwd"]).name == chat and "chaathans-workspace" in actual["servers"]
        assert http.delete("/api/acp-registry/example/connection").is_success
        assert all(p["id"] != provider for p in http.get("/api/providers").json())


def test_registry_chat_uses_live_commands_without_launching_a_discovery_process(tmp_path, monkeypatch):
    profile = tmp_path / "profile"
    profile.mkdir()
    for name in ("signed-in", "test-command-updates"):
        (profile / name).touch()
    monkeypatch.setenv("XDG_DATA_HOME", str(profile))
    provider = "registry-new-agent"
    fixture = Path(__file__).parent / "fixtures" / "registry_acp.py"
    with client(tmp_path / "data") as http:
        http.app.state.host.store.add("registry_agent", identifier=provider, registry_id="new-agent",
                                      name="New agent", version="1", path=sys.executable,
                                      argv=["-u", str(fixture)], env={}, connection_id="test")
        chat = post(http, "/chats", {"provider": provider})["id"]
        other = post(http, "/chats", {"provider": provider})["id"]
        messages = f"/chats/{chat}/messages"

        def commands(chat_id, **selection):
            return http.get(f"/api/providers/{provider}/commands", params={"chat_id": chat_id, **selection}).json()["commands"]

        def finished(run):
            return eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")

        assert commands(chat) == []
        assert not (profile / "sessions.jsonl").exists()
        finished(post(http, messages, {"content": "Open this chat."})["run"])
        rows = commands(chat)
        assert [row["invocation"] for row in rows] == ["/status", "/logout"]
        assert rows[1]["disabled_reason"]
        assert commands(other) == commands(chat, model="large") == []
        assert http.post("/api" + messages, json={"native_command": "/logout", "content": "/logout"}).status_code == 409

        (profile / "change-commands").touch()
        eventually(lambda: [r["invocation"] for r in commands(chat)] == ["/usage"])
        assert http.post("/api" + messages, json={"native_command": "/status", "content": "/status"}).status_code == 409
        run = post(http, messages, {"native_command": "/usage", "content": "/usage this chat"})["run"]
        finished(run)
        assert http.get("/api/runs/" + run["id"]).json()["summary"] == "/usage this chat"
        assert len((profile / "sessions.jsonl").read_text().splitlines()) == 1
