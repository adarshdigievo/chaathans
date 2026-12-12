import asyncio
import json

import pytest

from chaathans.agent_runtime import Session, prepare


@pytest.mark.parametrize(
    ("background", "review", "planning", "extensions", "enabled"),
    [
        (False, False, False, {"native_shell": True}, True),
        (False, False, False, {}, False),
        (False, False, False, {"native_shell": True, "review_edits": True}, False),
        (True, False, False, {"native_shell": True}, False),
        (False, True, False, {"native_shell": True}, False),
        (False, False, True, {"native_shell": True}, False),
    ],
)
def test_claude_bash_requires_an_interactive_native_project(
    tmp_path, background, review, planning, extensions, enabled
):
    root = tmp_path / "project"
    root.mkdir()
    session = tmp_path / "session"
    (session / "workspace-proposals").mkdir(parents=True)
    _, opts = prepare(
        "claude", session, "unused-fixture-cli", root, background, review, extensions, planning=planning
    )
    config = opts["_meta"]["claudeCode"]["options"]
    ask = config.get("settings", {}).get("permissions", {}).get("ask", [])
    assert ("Bash" in config["tools"]) is enabled
    assert ("Bash" in ask) is enabled
    assert "Bash" not in config["allowedTools"]
    assert config["permissionMode"] == "default" and config["allowDangerouslySkipPermissions"] is False
    assert "restricted" in config["extraArgs"]


def test_command_decision_uses_exact_input_and_only_replies_to_its_own_call(tmp_path):
    async def run():
        session = Session("claude", tmp_path, tmp_path, False, False, {"native_shell": True})
        session.id = "foreground"
        emitted = []
        questions = []
        response = "allow-once"

        async def emit(event):
            emitted.append(event)

        async def ask(form):
            questions.append(form)
            return {"option": response}

        session.emit, session.ask = emit, ask
        options = [
            {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
            {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "deny", "name": "Decline", "kind": "reject_once"},
        ]

        def params(**fields):
            return {
                "sessionId": session.id,
                "toolCall": {"toolCallId": "first", **fields},
                "options": options,
            }

        raw = {"command": "printf '  Ω  '", "description": "fixture " + "x" * 1400, "timeout": 6000}
        await session.notify(
            "session/update",
            {
                "sessionId": session.id,
                "update": {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "first",
                    "title": "Run checks",
                    "kind": "execute",
                    "_meta": {"claudeCode": {"toolName": "Bash"}},
                    "rawInput": raw,
                },
            },
        )
        result = await session.handle("session/request_permission", params())
        assert result["outcome"] == {"outcome": "selected", "optionId": "allow-once"}
        form = questions[-1]
        assert form["tool"]["title"] == "Run checks" and form["tool"]["kind"] == "execute"
        assert json.loads(form["tool"]["input"]) == raw
        assert form["requestedSchema"]["properties"]["option"]["enum"] == ["allow-once", "deny"]
        response = "deny"
        second = await session.handle(
            "session/request_permission",
            params(toolCallId="second", name="Bash", kind="execute", title="Second call", rawInput=raw),
        )
        assert second["outcome"] == {"outcome": "selected", "optionId": "deny"} and len(questions) == 2
        cancelled = {"outcome": {"outcome": "cancelled"}}
        for bad in [
            {"command": ""},
            {"command": "x" * 60005},
            {"command": "SAMPLE_API_KEY=fixtureOnly0123456789"},
            {"command": "echo ok", "dangerouslyDisableSandbox": True},
            {"command": "echo ok", "run_in_background": True},
        ]:
            assert await session.handle("session/request_permission", params(rawInput=bad)) == cancelled
        assert await session.handle("session/request_permission", params(toolCallId="missing")) == cancelled
        assert await session.handle("session/request_permission", params(name="PowerShell")) == cancelled
        session.extensions.clear()
        assert await session.handle("session/request_permission", params()) == cancelled
        session.extensions["native_shell"] = True
        session.background = True
        assert await session.handle("session/request_permission", params()) == cancelled
        assert len(questions) == 2

    asyncio.run(run())


def test_host_enables_shell_only_for_user_turns_in_native_projects(tmp_path):
    from test_core_api import Runtime, client, eventually, post, project

    class Claude(Runtime):
        def providers(self):
            return [{"id": "claude", "available": True}]

    runtime = Claude()
    with client(tmp_path / "data", runtime) as http:
        p = project(http, tmp_path)
        for edits, linked in (("native", True), ("review", True), ("native", False)):
            http.patch(f"/api/projects/{p['id']}", json={"file_edits": edits}).raise_for_status()
            c = post(http, "/chats", {"project_id": p["id"] if linked else None, "provider": "claude"})
            r = post(http, f"/chats/{c['id']}/messages", {"content": "Check the code"})["run"]
            eventually(lambda run_id=r["id"]: http.get(f"/api/runs/{run_id}").json()["status"] == "completed")
            assert bool(runtime.calls[-1]["extensions"].get("native_shell")) == (linked and edits == "native")

        c = post(http, "/chats", {"project_id": p["id"], "provider": "claude"})
        g = post(http, f"/chats/{c['id']}/goals", {"objective": "Check progress once", "max_turns": 1})
        eventually(
            lambda: (
                http.get("/api/state").json()["goals"]
                and any(
                    item["id"] == g["id"] and item.get("last_run_id")
                    for item in http.get("/api/state").json()["goals"]
                )
            )
        )
        goal_run = next(
            item["last_run_id"] for item in http.get("/api/state").json()["goals"] if item["id"] == g["id"]
        )
        eventually(lambda: http.get(f"/api/runs/{goal_run}").json()["status"] == "completed")
        assert not runtime.calls[-1]["extensions"].get("native_shell")
