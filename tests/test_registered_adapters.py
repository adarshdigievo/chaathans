import json
import hashlib
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from chaathans import custom_adapters
from test_core_api import client, eventually, post


def test_linux_namespace_denial_marks_registered_adapter_unavailable(tmp_path, monkeypatch):
    from types import SimpleNamespace

    binary = tmp_path / "bwrap"
    binary.touch()
    attempts = []

    def probe(argv, **kwargs):
        attempts.append(argv)
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(custom_adapters, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(custom_adapters, "time", SimpleNamespace(monotonic=lambda: 60))
    monkeypatch.setattr(custom_adapters, "Path", lambda _: binary)
    monkeypatch.setattr(subprocess, "run", probe)
    custom_adapters._bubblewrap_available.cache_clear()
    try:
        with client(tmp_path / "state") as http:
            http.app.state.host.store.add("adapter", name="Private tool")
            assert not http.get("/api/registered-adapters").json()["supported"]
            row, = custom_adapters.provider_rows(http.app.state.host.store)
            assert not row["available"] and row["status"] == "unsupported"
            assert "private namespaces" in row["detail"]
            assert len(attempts) == 1 and "--unshare-all" in attempts[0]
    finally:
        custom_adapters._bubblewrap_available.cache_clear()


def test_foreground_sandbox_and_native_permission(tmp_path):
    if not custom_adapters.platform_runner() or not shutil.which("cc"):
        pytest.skip("This host needs the native sandbox and a C compiler.")
    binary = tmp_path / "fixture"
    subprocess.run(
        [
            "cc",
            str(Path(__file__).parent / "fixtures/registered_acp.c"),
            "-o",
            str(binary),
        ],
        check=True,
    )
    project = tmp_path / "repo"
    project.mkdir()
    (project / "marker.txt").write_text("specific-scope-193")
    outside = tmp_path / "outside"
    outside.write_text("private")
    with socket.socket() as listener, client(tmp_path / "store") as http:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        pid = post(http, "/projects", {"path": str(project)})["id"]
        body = {
            "name": "Portable local agent",
            "executable": str(binary),
            "argv": [str(listener.getsockname()[1]), str(outside).lstrip("/")],
            "scope": "project",
            "project_id": pid,
            "trusted": True,
        }
        assert (
            http.post(
                "/api/registered-adapters", json={**body, "trusted": False}
            ).status_code
            == 422
        )
        config = post(http, "/registered-adapters", body)
        assert config["sha256"] == hashlib.sha256(binary.read_bytes()).hexdigest()
        provider = config["id"]
        assert "reported" not in config
        status = next(
            p for p in http.get("/api/state").json()["providers"] if p["id"] == provider
        )
        assert status["custom"] and status["review"] and status["background"]
        assert http.get(f"/api/providers/{provider}/options").json()["options"] == []
        other = post(http, "/chats")["id"]
        assert (
            http.post(
                f"/api/chats/{other}/messages",
                json={"content": "run", "provider": provider},
            ).status_code
            == 403
        )
        chat = post(http, "/chats", {"project_id": pid})["id"]

        def start():
            run = post(
                http,
                f"/chats/{chat}/messages",
                {"content": "Inspect marker.", "provider": provider},
            )["run"]["id"]
            return run

        def state(run):
            return http.get("/api/runs/" + run).json()

        def waits(run, stage):
            def check():
                r = state(run)
                assert r["status"] not in ["failed", "blocked", "interrupted"], r[
                    "summary"
                ]
                return r if r["status"] == stage else None

            return eventually(check)

        def answer(run, field, value):
            r = waits(run, "waiting")
            post(
                http,
                f"/runs/{run}/answer",
                {"values": {field: value}, "question_id": r["question"]["id"]},
            )

        first = start()
        answer(first, "launch", "deny")
        eventually(lambda: state(first)["status"] == "failed")
        assert (
            "reported" not in http.get("/api/registered-adapters").json()["adapters"][0]
        )
        probe = f"/api/providers/{provider}/test-connection"
        for query in ("", "?sha256=" + "0" * 64):
            assert http.post(probe + query).status_code == 409
        report = http.post(probe, params={"sha256": config["sha256"]}).json()
        assert (report["protocol"], report["agent"]["name"], report["models"]) == (1, "fixture", 1)
        assert http.get("/api/registered-adapters").json()["adapters"][0]["reported"] == report
        second = start()
        answer(second, "launch", "once")
        r = waits(second, "waiting")
        assert r["question"]["tool"]["title"] == "Inspect marker"
        answer(second, "option", "yes")
        done = waits(second, "completed")
        assert (
            done["summary"]
            == "specific-scope-193 write=0 outside=0 network=0 allowed=1"
        )
        item = http.get("/api/registered-adapters").json()["adapters"][0]
        assert (
            item["reported"]["prompt"]["image"]
            and item["reported"]["agent"]["version"] == "1.4"
        )
        assert (
            http.get(f"/api/providers/{provider}/options").json()["options"][0][
                "category"
            ]
            == "model"
        )
        # Registration doesn't trust changed executable bytes or grant future turns.
        with binary.open("ab") as stream:
            stream.write(b"changed")
        refused = http.post(probe, params={"sha256": config["sha256"]})
        assert refused.status_code == 409 and "changed" in refused.json()["detail"]
        third = start()
        answer(third, "launch", "once")
        eventually(lambda: state(third)["status"] == "failed")
        assert "changed" in state(third)["summary"]
        assert http.delete("/api/registered-adapters/" + provider).is_success


def test_migrate_only_portable_entries_after_stable_review(tmp_path):
    root = tmp_path / "portable"
    skill = root / "skills" / "fmt"
    skill.mkdir(parents=True)
    path = skill / "SKILL.md"
    path.write_text(
        "---\nname: fmt\ndescription: Formats tables\nhooks: {onLoad: do-foreign-stuff}\n---\nSort the columns."
    )
    (skill / "install.sh").write_text("echo never-run")
    (root / "openclaw.plugin.json").write_text('{"hooks":["startup","shutdown"]}')
    (root / "plugin.py").write_text('raise RuntimeError("executed plugin")')
    (root / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "reference": {"command": "does-not-exist"},
                    "unsafe": {"command": "abc", "env": {"TOKEN": "literal"}},
                }
            }
        )
    )
    # One regular definition, one rejected definition, one portable skill,
    # one skipped hooks declaration and two skipped top-level files.
    with client(tmp_path / "db") as http:
        url = "/api/portable-migration"
        preview = http.post(url, json={"path": str(root)}).json()
        assert (preview["portable"], preview["inspected"]) == (2, 6)
        assert not http.get("/api/state").json()["extensions"]
        path.write_text(path.read_text() + "\nMore instructions.")
        assert (
            http.post(
                url, json={"path": str(root), "revision": preview["revision"]}
            ).status_code
            == 409
        )
        preview = http.post(url, json={"path": str(root)}).json()
        assert http.post(
            url, json={"path": str(root), "revision": preview["revision"]}
        ).is_success
        ext = http.get("/api/state").json()["extensions"]
        assert len(ext) == 2
        imported = next(row for row in ext if row["kind"] == "skill")
        assert (
            "More instructions." in imported["instructions"]
            and "hooks" not in imported["instructions"]
        )
        assert not imported.get("source") and not imported["enabled"]
        assert not next(row for row in ext if row["kind"] == "mcp")["enabled"]


def test_registered_origin_and_authority_limits(tmp_path):
    from chaathans.store import Store, Problem

    store = Store(tmp_path / "db")
    try:
        cfg = store.add("adapter", identifier="custom-test", project_id="trusted")
        run = {"provider": cfg["id"], "origin": "user", "project_id": "trusted"}
        assert custom_adapters.check_scope(store, run)["id"] == cfg["id"]
        for delta in (
            {"origin": "watch"},
            {"source_run_id": "e"},
            {"review_of": "turn"},
            {"helper_of": "turn"},
        ):
            assert custom_adapters.check_scope(store, {**run, **delta})["id"] == cfg["id"]
        with pytest.raises(Problem):
            custom_adapters.check_scope(store, {**run, "project_id":"elsewhere"})
    finally:
        store.close()


def test_history_launch_is_explicit_and_pinned_to_its_registered_project(tmp_path):
    if not custom_adapters.platform_runner() or not shutil.which("cc"):
        pytest.skip("This host needs the native sandbox and a C compiler.")
    binary = tmp_path / "fixture"
    subprocess.run(["cc",str(Path(__file__).parent / "fixtures/registered_acp.c"),"-o",str(binary)],check=True)
    root = tmp_path / "project"
    root.mkdir()
    with client(tmp_path/"data") as http:
        project=post(http,"/projects",{"path":str(root)})
        cfg=post(http,"/registered-adapters",{"scope":"project","name":"History adapter","executable":str(binary),
                                              "trusted":True,"project_id":project["id"]})
        base="/api/providers/"+cfg["id"]+"/sessions"
        before=http.get(base).json()
        assert before["requires_launch_confirmation"] and not before["sessions"]
        assert not http.post(base+"/list",json={"confirm_launch":False}).json()["sessions"]
        page=http.post(base+"/list",json={"confirm_launch":True}).json()
        assert [item["id"] for item in page["sessions"]] == ["prior"]
        assert page["sessions"][0]["cwd"] == project["path"]
        assert http.post(base+"/import",json={"session_id":"another","project_id":project["id"],"confirm_launch":True}).status_code==409
        assert http.post(base+"/import",json={"session_id":"prior","project_id":None,"confirm_launch":True}).status_code==403
        assert http.post(base+"/import",json={"session_id":"prior","project_id":project["id"]}).status_code==403
        saved=http.post(base+"/import",json={"session_id":"prior","use_session_folder":True,"confirm_launch":True}).json()
        chat=http.get("/api/chats/"+saved["chat_id"]).json()
        assert chat["project_id"]==project["id"] and [m["content"] for m in chat["messages"]] == ["Previous question","Previous answer"]
        assert http.patch("/api/chats/"+saved["chat_id"],json={"project_id":None}).status_code==403
        binary.write_bytes(b"changed binary")
        assert http.post(base+"/list",json={"confirm_launch":True}).status_code==502
