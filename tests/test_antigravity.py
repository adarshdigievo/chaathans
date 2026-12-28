import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chaathans import agent_runtime as runtime
from chaathans import antigravity, antigravity_quota
from chaathans.acp_transport import AgentError
from test_agent_runtime import ADAPTER
from test_core_api import client


@pytest.mark.parametrize("signed_in", [False, True])
def test_quota_probe_sends_no_input_and_keeps_only_quota_in_its_private_directory(monkeypatch, signed_in):
    node = runtime.node()
    if not node:
        pytest.skip("The native status-line callback uses Node.js")
    closed = []

    class Terminal:
        def __init__(self, directory, cols, rows, env, argv):
            self.directory = directory
            self.process = self
            assert list(directory.iterdir()) == []
            assert argv[:2] == ["fake-agy", "--settings"] and len(argv) == 3
            assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
            callback = json.loads(argv[2])["statusLine"]["command"]
            payload = {"email": "a@example.test" if signed_in else "", "conversation_title": "irrelevant",
                       "quota": {"gemini-5h": {"remaining_fraction": 0.25}}}
            subprocess.run(callback, shell=True, cwd=directory, env=env,
                           input=json.dumps(payload).encode(), check=True)
            result = directory.parent / "quota.json"
            if signed_in:
                assert json.loads(result.read_bytes()) == payload["quota"]
            else:
                assert not result.exists()

        def isalive(self):
            return False

        def close(self):
            closed.append(self.directory.parent)

    monkeypatch.setattr(antigravity_quota, "WindowsTerminal" if os.name == "nt" else "PosixTerminal", Terminal)
    result = antigravity_quota.read("fake-agy", node)
    assert bool(result) is signed_in
    if signed_in:
        assert result["windows"][0]["remaining_percent"] == 25
    assert len(closed) == 1 and not closed[0].exists()


def test_private_edits_allow_only_single_source_files_in_the_copy(tmp_path):
    work = tmp_path / "copy"
    work.mkdir()
    file = work / "version.txt"
    file.write_text("v1")
    edit = {"Path": str(file), "Target": "v1", "Replacement": "v2"}
    assert antigravity.review_file(work, "edit", "File version.txt", edit)
    assert antigravity.review_file(work, "read", "File version.txt", {"Path": str(file)})
    assert not antigravity.review_file(work, "edit", "File version.txt", {**edit, "Path": str(tmp_path / "original.txt")})
    assert not antigravity.review_file(work, "edit", "File version.txt", {**edit, "OtherFile": str(file)})
    assert not antigravity.review_file(work, "execute", "Run shell", edit)
    assert not antigravity.review_file(work, "edit", "File version.txt", {**edit, "Path": str(work / ".git" / "index.txt")})


def test_unattended_google_profile_ignores_global_grants_and_uses_a_private_copy(tmp_path, monkeypatch):
    cli = "/fixture/agy"
    monkeypatch.setattr(antigravity, "flags", lambda _: antigravity.PRIVATE_FLAGS)
    config = tmp_path / "session" / "profile"
    argv = antigravity.command(cli, {}, private_profile=config)
    assert argv == [cli, "acp", "--sandbox", "--include-default-customizations=false", "--gemini-dir", str(config)]
    assert json.loads((config / "antigravity-cli" / "settings.json").read_text())["toolPermission"] == "strict"
    repo = tmp_path / "original"
    repo.mkdir()
    (repo / "change.txt").write_text("original")
    _, setup = runtime.prepare("antigravity", config.parent, cli, repo, True, False, {"maintainer_experiment":True})
    private = config.parent / "workspace"
    if runtime.experiment_shell.supported():
        assert Path(setup["cwd"]) != private and not list(Path(setup["cwd"]).iterdir())
    assert private != repo
    (private / "change.txt").write_text("candidate")
    assert (repo / "change.txt").read_text() == "original"


def test_watch_and_reviewer_permissions_are_bound_to_the_private_workspace(tmp_path):
    project = tmp_path / "original"
    project.mkdir()
    copy = tmp_path / "workspace"
    copy.mkdir()
    (copy / "source.txt").write_text("hello")
    session = runtime.Session("antigravity", project, tmp_path, True, False, {"maintainer_experiment": True})
    async def record(event):
        assert event["source"] == "background_policy"
    session.id, session.work, session.emit = "test", copy, record

    def permitted(kind, title, raw):
        response = asyncio.run(session.handle("session/request_permission", {
            "sessionId":"test", "toolCall":{"toolCallId":"t", "kind":kind, "title":title, "rawInput":raw},
            "options":[{"kind":"allow_once", "optionId":"yes"}],
        }))
        return response["outcome"].get("optionId") == "yes"

    assert permitted("read", "File source.txt", {"Path": str(copy / "source.txt")})
    assert permitted("edit", "File source.txt", {"Path": str(copy / "source.txt"), "Target":"hello", "Replacement":"hi"})
    assert permitted("other", "Run mcp_chaathans-workspace_request_independent_review", {"profile":"check"})
    assert not permitted("other", "Run mcp_external_request_independent_review", {"profile":"check"})
    assert not permitted("read", "File source.txt", {"Path": str(project / "source.txt")})
    assert not permitted("execute", "Shell", {"CommandLine":"ls"})
    reader = "Run mcp_chaathans-workspace_read_pr_file"
    assert not permitted("other", reader, {"path": "extra.txt"})
    session.extensions["pr_files"] = True
    assert not permitted("other", reader, {"path": "extra.txt"})
    session.extensions["verified_pr_source"] = True
    assert permitted("other", reader, {"path": "extra.txt"})
    assert not permitted("other", "Run mcp_chaathans-workspace_run_pr_tests", {"runner": "configured"})
    session.review = True
    assert not permitted("other", reader, {"path": "extra.txt"})
    assert permitted("read", "File source.txt", {"Path": str(copy / "source.txt")})
    assert not permitted("edit", "File source.txt", {"Path": str(copy / "source.txt"), "Content":"hi"})
    assert not permitted("other", "Run mcp_chaathans-workspace_request_independent_review", {"profile":"check"})


def test_scheduled_google_turn_dispatches_notebook_mcp_requests(tmp_path):
    async def run():
        original = tmp_path / "original"
        original.mkdir()
        private = tmp_path / "workspace"
        private.mkdir()
        inbox = tmp_path / "workspace-proposals"
        inbox.mkdir()
        (inbox / "notebook-capable").touch()
        session = runtime.Session("antigravity", original, tmp_path, True, False, {"notebook_target":True})
        session.id, session.work, session.hello, session.steering = "fixture", private, {}, False
        received = []

        async def emit(event):
            if event.get("type") == "notebook_pages":
                received.append(event["arguments"]["operation"])
                return {"staged": True}

        async def append(_blocks):
            (inbox / "one.pages").write_text(json.dumps({"operation":"append"}))
            async with asyncio.timeout(3):
                while not (inbox / "one.reply").is_file():
                    await asyncio.sleep(0.03)
            assert json.loads((inbox / "one.reply").read_text()) == {"staged":True}
            return {"stopReason":"end_turn"}

        session.request_prompt = append
        await session.turn("Append the scheduled result", None, None, emit, None, None, "new")
        assert received == ["append"]

    asyncio.run(run())


@pytest.mark.parametrize("completed_read", [False, True])
def test_failed_tools_without_an_answer_or_changes_fail_the_turn(tmp_path, completed_read):
    async def turn():
        session = runtime.Session("antigravity", tmp_path, tmp_path, False, False, {})
        session.work = tmp_path
        session.id = "fixture"
        session.hello = {}
        session.steering = False
        events = []

        async def emit(event):
            events.append(event)

        async def failed_tool(_blocks):
            if completed_read:
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "tool_call", "toolCallId": "first", "title": "File first.txt", "kind": "read", "status": "completed",
                }})
            for kind, status in (("tool_call", "pending"), ("tool_call_update", "failed")):
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": kind, "toolCallId": "file", "title": "File version.txt", "kind": "read", "status": status,
                }})
            return {"stopReason": "end_turn"}

        session.request_prompt = failed_tool
        with pytest.raises(AgentError, match="tools failed"):
            await session.turn("Read the version.", None, None, emit, None, None, "new")
        assert any(event.get("status") == "failed" for event in events)

    asyncio.run(turn())


@pytest.mark.skipif(os.name != "posix", reason="Uses a temporary executable script")
def test_newly_installed_native_cli_refreshes_and_resumes_through_acp(tmp_path, monkeypatch):
    binary = tmp_path / "agy"
    original = runtime.executable
    monkeypatch.setattr(runtime, "executable", lambda name: (
        str(binary) if binary.is_file() else None
    ) if name == "agy" else original(name))
    monkeypatch.setattr(runtime, "ADAPTERS", {"antigravity": runtime.ADAPTERS["antigravity"]})
    monkeypatch.setattr(runtime, "STATUS_CACHE", {})
    monkeypatch.setenv("CHAATHANS_AGENT_UPDATE_CHECKS", "0")
    project, history = tmp_path / "project", tmp_path / "history"
    project.mkdir()
    history.mkdir()
    state = tmp_path / "profile"
    with client(state, runtime) as http:
        assert http.get("/api/providers").json() == []
        binary.write_text(f"#!{sys.executable}\nprint('agy version without ACP')\n")
        binary.chmod(0o700)
        older, = http.post("/api/providers/refresh").json()
        assert older["status"] == "unsupported" and not older["available"]
        binary.write_text(
            f"#!{sys.executable}\nimport os,sys\n"
            "if sys.argv[1:]==['acp','--help']: print('agy acp --sandbox --disable-telemetry');sys.exit(0)\n"
            "assert sys.argv[1:]==['acp','--sandbox','--disable-telemetry']\n"
            f"os.environ['SESSION_STORE']={str(history)!r}\n"
            "os.environ['INITIAL_AGENT_MODE']='default'\n" + ADAPTER
        )
        binary.chmod(0o700)
        rows = http.post("/api/providers/refresh").json()
        assert [(row["id"], row["available"], row["background"]) for row in rows] == [("antigravity", True, False)]
        assert rows[0]["connection_test"]
        connection = http.post("/api/providers/antigravity/test-connection").json()
        assert (connection["protocol"], connection["models"], connection["load_session"]) == (1, 1, True)
        assert all(path.read_text() == "" for path in history.glob("history-*"))
        assert http.get("/api/state").json()["runs"] == []
        result = http.get("/api/providers/antigravity/options").json()
        assert result["source"] == "live" and result["options"][0]["options"][0]["value"] == "fixture"
        assert not http.app.state.host.catalogs.preview(rows[0]["catalog_revision"])
        # A replaced binary or changed login can expose a different model list.
        assert http.post("/api/providers/refresh").json()[0]["catalog_revision"] != rows[0]["catalog_revision"]

    async def turns():
        events = []

        async def emit(_event):
            events.append(_event)

        # This adapter advertises only stdio. An unused remote credential
        # must not stop the chat or leak into an ACP request.
        unsupported = {"name": "example", "type": "sse", "url": "https://example.invalid",
                       "bearer_env": "MISSING_ANTIGRAVITY_TEST_CREDENTIAL"}
        kwargs = dict(provider="antigravity", cwd=project, emit=emit, session_dir=tmp_path / "sessions",
                      session_key="main", model="fixture", extensions={"native_owner_tools": True, "mcp_servers": [unsupported]})
        try:
            first = await runtime.run_agent(**kwargs, prompt="remember this")
            assert any(e.get("type") == "notice" and "example" in e["text"] for e in events)
            await runtime.close_sessions()
            second = await runtime.run_agent(**kwargs, prompt="recall", resume_id=first["session_id"])
            assert first["session_id"] == second["session_id"]
            assert second["text"] == "remember this"
            (history / "refuse-mode").touch()
            await runtime.close_sessions()
            with pytest.raises(AgentError, match="permission mode"):
                await runtime.run_agent(**kwargs, prompt="never sent")
            with pytest.raises(AgentError, match="private permissions profile"):
                await runtime.run_agent(**kwargs, prompt="never sent", background=True)
        finally:
            await runtime.close_sessions()

    asyncio.run(turns())
    with client(state, runtime) as http:
        assert http.get("/api/providers").json()[0]["id"] == "antigravity"
        binary.unlink()
        assert http.post("/api/providers/refresh").json() == []
