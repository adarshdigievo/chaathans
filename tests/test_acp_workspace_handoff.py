import asyncio
import base64
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from chaathans import agent_runtime, artifacts, custom_adapters, pr_checks, pr_review_source, review_sources


def test_writer_edits_survive_the_handoff_with_their_base(tmp_path):
    project, writer, reviewer = [tmp_path / p for p in ("project", "writer", "reviewer")]
    for path in (project, writer, reviewer):
        path.mkdir()
    contents = {".codex/config.toml": b"[profiles]", "assets/icon.bin": b"\x00\xff",
                "gone.txt": b"gone", "tools/check": b"echo v1"}
    records = {name: pr_review_source.tree_record(name, body) for name, body in contents.items()}
    fixture = artifacts.save(tmp_path, json.dumps(records).encode())
    launch = review_sources.install_inputs(writer, records, writable=True, repository=True)
    source = review_sources.source_root(writer)
    assert source == launch / "source" and not (launch / ".codex").exists()
    (source / "gone.txt").unlink()
    (source / "tools/check").write_bytes(b"echo v2")
    (source / "tools/check").chmod(0o755)
    (source / "assets/icon.bin").rename(source / "assets/changed.bin")
    frozen = review_sources.freeze(tmp_path, project, writer, pr_fixture=fixture)
    packet = artifacts.save(tmp_path, json.dumps({"writer_source": frozen}).encode())
    peer = review_sources.prepare(tmp_path, reviewer, packet)
    assert (peer / "base/gone.txt").read_bytes() == b"gone"
    assert not (peer / "source/gone.txt").exists()
    assert (peer / "base/assets/icon.bin").read_bytes() == (peer / "source/assets/changed.bin").read_bytes()
    assert (peer / "source/tools/check").read_bytes() == b"echo v2"
    if os.name != "nt":  # Windows chmod only changes the read-only flag.
        assert (peer / "source/tools/check").stat().st_mode & 0o100
        assert not (peer / "base/tools/check").stat().st_mode & 0o100


def test_large_pinned_source_pages_validate_object_identity(monkeypatch):
    revision = "a" * 40
    content = b"# source\n" * 4000
    obj = hashlib.sha1(f"blob {len(content)}\0".encode() + content).hexdigest()
    meta = {"type": "file", "path": "tests/test_server.py", "size": len(content), "sha": obj, "encoding": "none"}
    reply = {"content": base64.b64encode(content).decode()}
    def github(path):
        if "/contents/" in path:
            assert path.endswith("?ref=" + revision)
            return meta, {}
        assert path.endswith("/git/blobs/" + obj)
        return reply, {}
    monkeypatch.setattr(pr_checks.github_inbox, "gh_json", github)
    sensor = {"repository": "example/project", "revision": revision}
    args = {"path": meta["path"]}
    text = ""
    while True:
        page = pr_checks.read_pinned_file(sensor, args)
        assert page["blob"] == obj and page["revision"] == revision
        text += page["text"]
        if page["next"] is None:
            break
        args["offset"] = page["next"]
    assert text == content.decode()
    reply["content"] = base64.b64encode(b"X" + content[1:]).decode()
    assert "disagrees" in pr_checks.read_pinned_file(sensor, args)["error"]
    assert "error" in pr_checks.read_pinned_file(sensor, {"path": "../outside"}) 


def test_new_registry_adapter_runs_an_unattended_acp_turn_in_its_own_tree(tmp_path):
    if not custom_adapters.platform_runner() or not shutil.which("cc"):
        pytest.skip("Requires an installed process sandbox and compiler")
    install = tmp_path / "adapter-install"
    install.mkdir()
    binary = install / "adapter"
    subprocess.run(["cc", str(Path(__file__).parent / "fixtures/registered_acp.c"), "-o", str(binary)], check=True)
    project = tmp_path / "project"
    project.mkdir()
    marker = project / "marker.txt"
    marker.write_text("scoped-workspace")
    agent = {"id": "registry-sample", "registry_id": "sample", "install_dir": str(install), "path": str(binary), "argv": []}
    async def run():
        async def emit(_event):
            pass
        return await agent_runtime.run_agent(provider=agent["id"], registry_agent=agent, cwd=project,
                                             background=True, prompt="Check the marker.", emit=emit)
    result = asyncio.run(run())
    assert "scoped-workspace write=0 outside=0 network=0 allowed=1" in result["text"]
    assert marker.read_text() == "scoped-workspace"


def test_structured_review_decision_runs_all_automatic_profiles_once(tmp_path):
    from test_core_api import Runtime, client, eventually, post, project
    class Writer(Runtime):
        async def run_agent(self, *, review, emit, **kwargs):
            if not review:
                for _ in range(2):
                    receipt = await emit({"type": "workspace_proposal", "proposal": {
                        "tool": "request_independent_review", "arguments": {"reason": "Check the migration and rollback."}}})
                    assert receipt["selection"] == "automatic"
            return {"text": "Completed the migration." if not review else '{"assessment":"Reviewed","findings":[]}',
                    "session_id": kwargs["session_key"]}
    profiles = [{"name": f"Reader {i}", "provider": "test", "model": f"reader-{i}", "automatic": i < 3}
                for i in range(4)]
    with client(tmp_path / "state", Writer()) as http:
        http.patch("/api/preferences", json={"reviewer_profiles": profiles}).raise_for_status()
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        writer = post(http, f"/chats/{chat['id']}/messages", {"content": "Implement a migration."})["run"]
        def finished():
            rows = http.get("/api/state").json()["runs"]
            return [r for r in rows if r.get("review_of") == writer["id"] and r["status"] == "completed"]
        eventually(lambda: len(finished()) == 3)
        assert {r["reviewer_name"] for r in finished()} == {"Reader 0", "Reader 1", "Reader 2"}


def test_owner_attached_file_fallback_only_grants_that_file(tmp_path):
    source = tmp_path / "project"
    directory = tmp_path / "session"
    work = directory / "workspace"
    source.mkdir()
    work.mkdir(parents=True)
    session = agent_runtime.Session("copilot", source, directory, True, False, {})
    session.id = "s"
    session.emit = lambda _event: None
    session.work = work
    session.hello = {"agentCapabilities": {"promptCapabilities": {}}}
    pdf = {"kind": "pdf", "name": "manual.pdf", "mime": "application/pdf", "id": "doc", "data": b"%PDF-1.7\n%%EOF"}
    blocks = session.input_blocks("Read this file", [], [pdf])
    target, = session.attachment_paths
    assert str(target) in blocks[-1]["text"] and target.read_bytes() == pdf["data"]
    def authorized(path):
        params = {"sessionId": "s", "options": [{"kind": "allow_once", "optionId": "once"}],
                  "toolCall": {"toolCallId": "read", "kind": "read", "rawInput": {"path": str(path)}}}
        return asyncio.run(session.handle_request("session/request_permission", params))["outcome"]["outcome"]
    assert authorized(target) == "selected"
    assert authorized(directory / "outside.pdf") == "cancelled"
    session.clear_attachments()
    assert not target.exists() and not session.attachment_paths
    assert not list(work.glob(".attached-*"))
