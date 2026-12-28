import json

import pytest

from chaathans import acp_workspace, artifacts, copilot_adapter, orchestration, review_sources
from chaathans.store import Problem, Store
from test_core_api import client, post
from test_core_orchestration import done
from test_project_auto_reviews import ReviewRuntime


def test_frozen_private_tree_and_full_packet_survive_live_edits(tmp_path):
    root, writer, reviewer = (tmp_path / name for name in ("project", "writer", "reviewer"))
    for path in (root, writer, reviewer):
        path.mkdir()
    private = writer / "workspace"
    private.mkdir()
    (root / "main.py").write_text("shared_checkout = True")
    (private / "main.py").write_text("reference = 'candidate'")
    (private / "config.py").write_text("api_key = obtain_service_key()\nworks = True\n")
    (private / "private.key").write_text("omit me")
    (private / "mask.py").write_text("api_key = obtain_service_key()\nsecret = 'private_fixture_value'\n")
    descriptor = review_sources.freeze(tmp_path, root, writer, acp_workspace.snapshot(root))
    (private / "main.py").write_text("reference = 'later'")
    answer = "large packet" * 22000
    key = artifacts.save(tmp_path, json.dumps({"writer_source": descriptor, "answer": answer}).encode())
    work = review_sources.prepare(tmp_path, reviewer, key)
    assert json.loads((work / "review.json").read_bytes())["answer"] == answer
    assert (work / "source/main.py").read_text() == "reference = 'candidate'"
    assert (work / "source/config.py").read_text() == (private / "config.py").read_text()
    assert not (work / "source/private.key").exists() and (work / "source/mask.py").read_bytes() == (private / "mask.py").read_bytes()
    assert review_sources.prepare(tmp_path, reviewer, key) == work
    second = tmp_path / "second-reviewer"
    second.mkdir()
    assert (review_sources.prepare(tmp_path, second, key) / "source/main.py").read_bytes() == (work / "source/main.py").read_bytes()


def test_legacy_packet_keeps_original_text_and_early_fetched_result(tmp_path):
    store = Store(tmp_path / "state")
    try:
        root = tmp_path / "project"
        root.mkdir()
        (root / "feature.py").write_text("current_reference = True")
        project = store.add("project", path=str(root), name="example")
        original = {"answer": "Historical work.", "request": "Assess the proposal.", "tool_trace": []}
        legacy = artifacts.save(store.directory, json.dumps(original).encode())
        writer = {"id":"writer", "review_digest":legacy, "project_id":project["id"]}
        def tool(identity, **fields):
            return store.event("writer", {"type": "tool", "id":identity, "session_id":"s", **fields})
        tool("doc", kind="fetch", input="the requested specification")
        for i in range(40):
            tool(str(i), status="completed")
        tool("doc", status="completed", result="Quoted requirement")
        command = "api_key = 'private_fixture_value'"
        tool("cmd", terminal={"command":command, "output_delta":"one"})
        tool("cmd", terminal={"exit_code":0, "output_delta":"two"})
        store.event("writer", {"type":"tool", "id":"doc", "session_id":"different", "status":"failed"})
        updated = orchestration.reviewer_digest(store, writer)
        packet = json.loads(artifacts.read(store.directory, updated))
        assert packet["answer"] == original["answer"]
        assert json.loads(artifacts.read(store.directory, legacy)) == original
        assert len(packet["tool_trace"]) == 43
        doc, cmd = packet["tool_trace"][0], packet["tool_trace"][-2]
        assert (doc["input"], doc["result"], doc["status"]) == ("the requested specification", "Quoted requirement", "completed")
        assert cmd["terminal"]["output"] == "onetwo" and cmd["terminal"]["exit_code"] == 0
        assert "private_fixture_value" not in str(cmd)
        assert "may have changed" in packet["writer_source"]["scope"]
        assert orchestration.reviewer_digest(store, {**writer, "review_digest":updated}) == updated
        for i in range(400):
            tool("more-" + str(i), status="completed")
        bounded = orchestration.tool_trace(store, writer)
        assert len(bounded) == 257 and bounded[0]["id"] == "doc" and bounded[-1]["id"] == "more-399"
        assert bounded[128]["type"] == "coverage"
    finally:
        store.close()


def test_copilot_file_tools_confined_to_prepared_review(tmp_path, monkeypatch):
    monkeypatch.setattr(copilot_adapter, "selected_account", lambda: {"host": "github.com", "login": "fixture"})
    project = tmp_path / "source"
    session = tmp_path / "session"
    project.mkdir()
    session.mkdir()
    (project / "evidence.md").write_text("visible evidence")
    (project / ".env").write_text("excluded file")
    argv, _, setup = copilot_adapter.launch(str(tmp_path / "copilot.exe"), session, project, read_only=True)
    work = session / "workspace"
    assert setup["cwd"] == str(work) and not setup["mcpServers"]
    assert argv[argv.index("--available-tools")+1:argv.index("--available-tools")+4] == ["view", "glob", "grep"]
    assert {"--deny-tool=write", "--deny-tool=shell", "--deny-tool=url", "--disable-builtin-mcps"} <= set(argv)
    assert (work / "evidence.md").read_text() == "visible evidence" and not (work / ".env").exists()
    assert copilot_adapter.review_read(work, "read", {"path":"evidence.md"})
    assert copilot_adapter.review_read(work, "search", {"path":".", "glob":"*.md", "pattern":"evidence"})
    for kind, args in (("read", {"path":"../source/evidence.md"}), ("read", {"path":str(project / "evidence.md")}),
                       ("search", {"glob":"../source/*"}), ("read", {"path":".env"}),
                       ("read", {"path":"evidence.md", "command":"unexpected"}), ("edit", {"path":"evidence.md"})):
        assert not copilot_adapter.review_read(work, kind, args)
    try:
        (work / "elsewhere.md").symlink_to(project / "evidence.md")
    except OSError:
        pytest.skip("symlink creation is unavailable")
    assert not copilot_adapter.review_read(work, "read", {"path":"elsewhere.md"})
    state = tmp_path / "redirected"
    state.mkdir()
    (state / "workspace").symlink_to(project, target_is_directory=True)
    with pytest.raises(Problem):
        review_sources.prepare(tmp_path, state, "0" * 64)


def test_manual_named_review_refreshes_historical_evidence_once(tmp_path):
    runtime = ReviewRuntime()
    with client(tmp_path / "state", runtime) as http:
        profile = {"name":"Second opinion", "provider":"claude", "model":"peer", "automatic":False}
        http.patch("/api/preferences", json={"provider":"codex", "reviewer_profiles":[profile]}).raise_for_status()
        chat = post(http, "/chats")
        writer = done(http, post(http, f"/chats/{chat['id']}/messages", {"content":"Review capabilities"})["run"])
        endpoint = f"/runs/{writer['id']}/review"
        request = {"profile":"Second opinion"}
        first = done(http, post(http, endpoint, request))
        store = http.app.state.host.store
        old = {"answer":"Original answer", "request":"Review capabilities", "tool_trace":[]}
        legacy = artifacts.save(store.directory, json.dumps(old).encode())
        store.update("run", writer["id"], review_digest=legacy)
        store.update("run", first["id"], review_digest=legacy, review_format=None)
        refreshed = done(http, post(http, endpoint, request))
        assert refreshed["id"] != first["id"] and refreshed["review_digest"] != legacy
        assert store.get("run", first["id"])["review_digest"] == legacy
        assert post(http, endpoint, request)["id"] == refreshed["id"]
        assert len(runtime.calls) == 3
