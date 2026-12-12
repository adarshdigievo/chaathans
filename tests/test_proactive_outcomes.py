import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from chaathans import initiative
from chaathans.store import Store, now
from chaathans.watches import Watches
from test_core_api import mark_project_idle, Runtime, client, eventually, post, project


def test_first_example_verdict_and_corrected_fixture_without_model_turn(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        owner = project(http, tmp_path)
        schema = Path(owner["path"], "schema.json")
        sample = Path(owner["path"], "example.json")
        schema.write_text('{"type":"object","required":["requestId"]}')
        sample.write_text("{}")
        watch = post(
            http, "/watches", {"project_id": owner["id"], "path": schema.name, "sample_path": sample.name}
        )
        baseline = watch["example_check"]
        assert baseline["outcome"] == "failed" and "requestId" in baseline["detail"]
        sample.write_text('{"requestId":"review"}')
        receipt = post(http, f"/watches/{watch['id']}/check")["watch"]["example_check"]
        assert receipt["outcome"] == "passed" and receipt["sample_hash"] != baseline["sample_hash"]
        assert not runtime.calls and not http.get("/api/state").json()["approvals"]
        schema.write_text('{"openapi":"3.0.0","paths":{}}')
        changed = post(http, f"/watches/{watch['id']}/check")
        assert changed["watch"]["example_check"]["outcome"] == "untested"


def test_owner_can_run_a_paused_instruction_without_enabling_automation(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        owner = project(http, tmp_path)
        http.patch("/api/preferences", json={"initiative": "no"})
        watch = post(
            http,
            "/watches",
            {
                "kind": "schedule",
                "project_id": owner["id"],
                "cron": "0 8 * * *",
                "prompt": "Inspect synthetic dates.",
            },
        )
        http.patch("/api/watches/" + watch["id"], json={"enabled": False})
        result = post(http, f"/watches/{watch['id']}/check")
        run = eventually(
            lambda: (
                r
                if (r := http.get("/api/runs/" + result["agent_run"]["id"]).json())["status"] == "completed"
                else None
            )
        )
        assert run["requested_schedule"] and run["origin"] == "watch" and not run["started_on_desktop"]
        assert runtime.calls[-1]["background"] and "Inspect synthetic dates." in runtime.prompts[-1]
        assert (
            result["chat_id"] == run["chat_id"] and result["watch"]["next_check_at"] == watch["next_check_at"]
        )
        assert not result["watch"]["enabled"]


def test_catch_up_and_digest_keep_the_failed_check_when_agent_cannot_run(tmp_path):
    class MissingAgent(Runtime):
        async def run_agent(self, **kwargs):
            raise RuntimeError("Synthetic offline adapter")

    data = tmp_path / "data"
    with client(data, MissingAgent()) as http:
        owner = project(http, tmp_path)
        schema = Path(owner["path"], "schema.json")
        example = Path(owner["path"], "example.json")
        schema.write_text('{"type":"object"}')
        example.write_text("{}")
        watch = post(
            http, "/watches", {"project_id": owner["id"], "path": schema.name, "sample_path": example.name}
        )
        http.patch("/api/preferences", json={"availability": "sleeping", "morning_digest_enabled": True})
    schema.write_text('{"type":"object", "required":["id"]}')
    store = Store(data)
    store.update("watch", watch["id"], next_check_at="2020-01-01T08:00:00.000+00:00")
    store.close()
    with client(data, MissingAgent()) as http:
        state = lambda: http.get("/api/state").json()
        eventually(lambda: any(r["status"] == "failed" for r in state()["runs"]))
        assert len(state()["runs"]) == 2 and not state()["digest"]
        (approval,) = state()["approvals"]
        assert approval["status"] == "pending" and not Path(owner["path"], approval["path"]).exists()
        http.patch("/api/preferences", json={"availability": "available"})
        receipt = http.get("/api/digest").json()
        (result,) = [r for r in receipt["projects"][0]["items"] if r["kind"] == "result"]
        assert result["status"] == "failed" and "offline adapter" in result["summary"]
        assert result["source"]["outcome"] == "failed"
        assert any(
            c["title"] == "Project example" and "required" in c["content"] for c in result["source"]["checks"]
        )
        sensor = http.get("/api/runs/" + result["source"]["id"]).json()
        assert any(c["title"] == "Watch catch-up" for c in sensor["evidence"])
        assert len(state()["chats"]) == 1 and state()["watches"][0]["next_check_at"] > now()


def test_high_does_not_repeat_unchanged_history_on_another_day_or_spend_exhausted_allowance(tmp_path):
    store = Store(tmp_path)
    try:
        store.set_setting("preferences", {"initiative": "high", "availability": "sleeping", "provider": "codex"})
        p = store.add("project", name="Research", path=str(tmp_path), role="Maintainer")

        def request(title):
            return store.add(
                "run",
                project_id=p["id"],
                origin="user",
                title=title,
                summary=title,
                status="completed",
                finished_at=now(),
            )

        request("Evaluate case A")
        mark_project_idle(store, p["id"])
        initiative.discover(store, {p["id"]: p}, now())
        watch = store.items("watch")[0]

        async def check():
            return await Watches(store).check(watch["id"])

        first = asyncio.run(check())
        store.update(
            "run", first["agent_run"]["id"], status="completed", summary="Verified case A", finished_at=now()
        )
        # A fresh daily slot with identical owner history must not start the same assignment again.
        day = datetime.now(timezone.utc).date().isoformat()
        store.set_setting(f"last-initiative:{watch['id']}:day:{day}", False)
        assert asyncio.run(check())["status"] == "waiting for new project work"
        request("Evaluate case B")
        mark_project_idle(store, p["id"])
        t = datetime.now(timezone.utc)
        store.set_setting(
            "allowances",
            {
                "codex": {
                    "observed_at": t.timestamp(),
                    "windows": [
                        {
                            "name": "weekly",
                            "remaining_percent": 0,
                            "resets_at": (t + timedelta(hours=1)).timestamp(),
                        }
                    ],
                }
            },
        )
        assert asyncio.run(check())["status"] == "waiting for provider allowance"
        store.set_setting("allowances", {})
        result = asyncio.run(check())
        evidence = store.get("run", result["agent_run"]["source_run_id"])["evidence"]
        assert any("Verified case A" in c["content"] for c in evidence)
        assert any("Evaluate case B" in c["title"] for c in evidence)
    finally:
        store.close()


def test_digest_follows_only_the_check_due_at_return_and_its_late_assessment(tmp_path):
    class Delayed(Runtime):
        async def run_agent(self, *, prompt, **kwargs):
            if kwargs.get("background"):
                while self.release is None:
                    await asyncio.sleep(0.01)
            return {"text": "Confirmed fixture check", "session_id": "synthetic"}

    runtime = Delayed()
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        schema = Path(p["path"], "schema.json")
        schema.write_text('{"type":"object"}')
        w = post(http, "/watches", {"project_id": p["id"], "path": schema.name})
        http.patch("/api/preferences", json={"availability": "sleeping", "morning_digest_enabled": True})
        schema.write_text('{"type":"string"}')

        async def wake_before_check():
            host = http.app.state.host
            host.store.update("watch", w["id"], next_check_at="2001-01-01T00:00:00+00:00")
            host.preferences_update({"availability": "available"})
            return host.morning_digest()

        first = http.portal.call(wake_before_check)
        assert first["projects"][0]["items"][0]["kind"] == "catchup_pending"

        def read():
            return http.get("/api/digest").json()

        def running():
            d = read()
            return d if any(i.get("status") == "running" for g in d["projects"] for i in g["items"]) else None

        during = eventually(running)
        assert during["until"] == first["until"]
        unrelated = post(http, "/chats")
        unrelated_run = post(
            http, "/chats/" + unrelated["id"] + "/messages", {"content": "unrelated user turn"}
        )["run"]
        eventually(lambda: http.get("/api/runs/" + unrelated_run["id"]).json()["status"] == "completed")
        runtime.release = True

        def complete():
            d = read()
            return (
                d
                if any(
                    i.get("status") == "completed" and i.get("source")
                    for g in d["projects"]
                    for i in g["items"]
                )
                else None
            )

        final = eventually(complete)
        assert final["until"] == first["until"] and final["count"] == 2
        items = final["projects"][0]["items"]
        assert {i["kind"] for i in items} == {"approval", "result"} and all(
            i.get("chat_id") != unrelated["id"] for i in items
        )
        assert first["revision"] != final["revision"]
        assert http.delete("/api/digest", params={"revision": first["revision"]}).json() == {"dismissed": False}
        assert read() == final
        assert http.delete("/api/digest", params={"revision": final["revision"]}).json() == {"dismissed": True}
        assert read() is None
