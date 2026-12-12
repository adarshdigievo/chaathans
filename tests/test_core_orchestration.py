import json
import sqlite3
from pathlib import Path

from test_core_api import Runtime, client, eventually, post, recommend_review, project


def done(http, run):
    return eventually(
        lambda: r if (r := http.get("/api/runs/" + run["id"]).json())["status"] == "completed" else None
    )


def test_readonly_reviewer_receives_frozen_patch_and_no_recursion(tmp_path):
    runtime = Runtime()
    runtime.recommend_review = True
    with client(tmp_path / "data", runtime) as http:
        p = project(http, tmp_path)
        example = Path(p["path"], "example.py")
        example.write_text("value = 1\n")
        Path(p["path"], "contract.md").write_text("Read the capability list.\n")
        Path(p["path"], "config.py").write_text("api_key = acquire_runtime_credential()\ncapability = True\n")
        Path(p["path"], "config-live.py").write_text("api_key = 'staged_literal_value_for_test'\n")
        Path(p["path"], ".env").write_text("PRIVATE=for test only\n")
        c = post(http, "/chats", {"project_id": p["id"]})
        http.patch("/api/preferences", json={"reviewer_provider": "test", "reviewer_model": "peer"})
        writer = done(http, post(http, f"/chats/{c['id']}/messages", {"content": "write example"})["run"])
        assert example.read_text() == "value = 3\n"
        review = eventually(
            lambda: next(
                (r for r in http.get("/api/state").json()["runs"] if r.get("review_of") == writer["id"]),
                None,
            )
        )
        done(http, review)
        assert runtime.calls[-1]["review"] and not runtime.calls[-1]["background"]
        assert (
            runtime.calls[-1]["session_key"] != runtime.calls[0]["session_key"]
            and runtime.calls[-1]["resume_id"] is None
        )
        assert review["model"] == "peer" and review["origin"] == "review"
        example.write_text("value = 99\n")
        work = Path(runtime.calls[-1]["cwd"])
        packet = json.loads((work / "review.json").read_bytes())
        assert "at turn completion" in packet["writer_source"]["scope"]
        assert (work / "source/example.py").read_text() == "value = 3\n"
        assert (work / "source/contract.md").read_text() == "Read the capability list.\n"
        assert (work / "source/config.py").read_text() == (Path(p["path"]) / "config.py").read_text()
        assert not (work / "source/.env").exists() and (work / "source/config-live.py").read_bytes() == (Path(p["path"]) / "config-live.py").read_bytes()
        assert packet["writer_run_id"] == writer["id"] and "+value = 3" in str(packet["evidence"])
        assert "99" not in packet["evidence"][0]["content"]
        assert len(http.get("/api/state").json()["runs"]) == 2
        assert http.post("/api/runs/" + review["id"] + "/review", json={}).status_code == 409


def test_proactive_dispatch_sleep_dedup_and_explicit_related_chat(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        p = project(http, tmp_path)
        file = Path(p["path"], "spec.json")
        file.write_text('{"type":"string"}')
        w = post(http, "/watches", {"project_id": p["id"], "path": "spec.json"})
        http.patch("/api/preferences", json={"availability": "sleeping"})
        file.write_text('{"type":"integer"}')
        evidence = post(http, f"/watches/{w['id']}/check")
        turn = done(http, evidence["agent_run"])
        assert (
            turn["origin"] == "watch"
            and not turn["started_on_desktop"]
            and runtime.calls[-1]["background"]
        )
        assert evidence["run"]["id"] in runtime.prompts[-1]
        assert all(
            m["role"] != "user" for m in http.get("/api/chats/" + turn["chat_id"]).json()["messages"]
        )
        assert (
            post(http, f"/watches/{w['id']}/check")["status"] == "unchanged" and len(runtime.calls) == 1
        )
        c = post(http, "/chats", {"project_id": p["id"]})
        user = done(
            http,
            post(
                http,
                f"/chats/{c['id']}/messages",
                {"content": "Compare findings", "context_chat_ids": [turn["chat_id"]]},
            )["run"],
        )
        assert user["context"][0]["chat_id"] == turn["chat_id"] and turn["chat_id"] in runtime.prompts[-1]
        solo = post(http, "/chats")
        cross = done(
            http,
            post(
                http,
                f"/chats/{c['id']}/messages",
                {"content": "Selected standalone context", "context_chat_ids": [solo["id"]]},
            )["run"],
        )
        assert cross["context"][0]["chat_id"] == solo["id"] and cross["context"][0]["project_id"] is None


def test_native_binding_restart_and_model_override(tmp_path):
    directory = tmp_path / "data"
    first = Runtime()
    with client(directory, first) as http:
        chat = post(http, "/chats")
        endpoint = "/chats/" + chat["id"] + "/messages"
        done(http, post(http, endpoint, {"content": "first private item"})["run"])
    second = Runtime()
    with client(directory, second) as http:
        done(http, post(http, endpoint, {"content": "second item"})["run"])
        assert (
            second.calls[-1]["cwd"] == first.calls[0]["cwd"] and second.calls[-1]["resume_id"] == "local"
        )
        assert "first private item" not in second.prompts[-1]
        done(http, post(http, endpoint, {"content": "new model", "model": "different"})["run"])
        assert (
            second.calls[-1]["resume_id"] is None
            and second.calls[-1]["session_dir"] != first.calls[0]["session_dir"]
        )


def test_update_drain_proof_backup_and_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "private-launch")
    headers = {"X-Chaathans-Desktop": "private-launch"}
    with client(tmp_path / "data") as http:
        assert http.post("/api/desktop/update-drain", json={"enabled": True}).status_code == 403
        assert http.post("/api/desktop/update-drain", json={"enabled": True}, headers=headers).json()[
            "draining"
        ]
        chat = post(http, "/chats")
        queued = post(http, "/chats/" + chat["id"] + "/messages", {"content": "deferred"})["run"]
        activity = http.get("/api/desktop/activity").json()
        assert activity["active_tasks"] == 1 and activity["drain_tasks"] == 0
        backup = http.post("/api/desktop/update-backup", json={}, headers=headers).json()["path"]
        with sqlite3.connect(backup) as conn:
            assert (
                conn.execute("SELECT COUNT(*) FROM objects WHERE id=?", (queued["id"],)).fetchone()[0]
                == 1
            )
        http.post("/api/desktop/update-drain", json={"enabled": False}, headers=headers)
        done(http, queued)


def test_native_permission_binds_exact_pending_request(tmp_path):
    class PermissionRuntime(Runtime):
        async def run_agent(self, *, ask, emit, **kwargs):
            await emit({"type": "session", "session_id": "native"})
            for label in ("first", "second"):
                await ask(
                    {
                        "kind": "permission",
                        "message": label,
                        "requestedSchema": {
                            "type": "object",
                            "properties": {"option": {"enum": ["allow", "deny"]}},
                            "required": ["option"],
                        },
                    }
                )
            return {"text": "Done", "session_id": "native"}

    with client(tmp_path / "host", PermissionRuntime()) as http:
        chat = post(http, "/chats")
        run = post(http, "/chats/" + chat["id"] + "/messages", {"content": "Two local edits"})["run"]
        url = "/api/runs/" + run["id"]

        def form(label):
            return eventually(
                lambda: (
                    candidate
                    if (candidate := http.get(url).json().get("question") or {}).get("message") == label
                    else None
                )
            )

        first = form("first")
        assert http.post(url + "/answer", json={"option": "allow"}).status_code == 409
        choice = {"question_id": first["id"], "values": {"option": "deny"}}
        assert http.post(url + "/answer", json=choice).is_success
        second = form("second")
        assert first["id"] != second["id"] and http.post(url + "/answer", json=choice).status_code == 409
        assert http.post(url + "/answer", json={**choice, "question_id": second["id"]}).is_success
        done(http, run)
        detail = http.get("/api/chats/" + chat["id"]).json()
        assert not any(m.get("mode") == "answer" for m in detail["messages"])
        receipts = detail["timeline"]
        assert [(r["mode"], r["content"], r["question"]) for r in receipts] == [
            ("permission", "deny", "first"), ("permission", "deny", "second")]
        assert receipts[0]["first_event_seq"] < receipts[1]["first_event_seq"]
        evidence = http.get(url).json()
        assert [event["decision"] for event in evidence["events"] if event["type"] == "permission"] == ["deny", "deny"]
        assert [item["answer"] for item in evidence["answers"]] == [{"option":"deny"}, {"option":"deny"}]


def test_sleeping_unattended_question_releases_worker_and_requeues(tmp_path):
    class Pending(Runtime):
        async def run_agent(self, *, ask, emit, prompt, **kwargs):
            await emit({"type": "session", "session_id": "native"})
            if "source location" not in prompt:
                await ask({"message": "Which source location?", "requestedSchema": {"type": "object"}})
            return {"text": "Report complete", "session_id": "native"}

    with client(tmp_path / "host", Pending()) as http:
        p = project(http, tmp_path)
        source = Path(p["path"]) / "schema.json"
        source.write_text('{"type":"boolean"}')
        watch = post(http, "/watches", {"project_id": p["id"], "path": "schema.json"})
        http.patch("/api/preferences", json={"availability": "sleeping", "background_daily_limit": 1})
        source.write_text('{"type":"integer"}')
        run = post(http, "/watches/" + watch["id"] + "/check")["agent_run"]
        url = "/api/runs/" + run["id"]
        question = eventually(
            lambda: r if (r := http.get(url).json()).get("detached") and r.get("question") else None
        )
        assert http.get("/api/desktop/activity").json()["active_user_tasks"] == 0
        assert http.post(
            url + "/answer",
            json={"question_id": question["question"]["id"], "values": {"folder": "examples"}},
        ).json()["resumed"]
        done(http, run)


def test_allowance_polling_requires_opt_in_and_preserves_account_timestamp(tmp_path):
    import time

    class QuotaRuntime(Runtime):
        def __init__(self):
            super().__init__()
            self.checks = 0

        async def provider_allowance(self, provider):
            self.checks += 1
            return {
                "type": "allowance",
                "provider": provider,
                "source": "account",
                "observed_at": time.time(),
                "windows": [{"name": "short", "remaining_percent": 51, "resets_at": time.time() + 300}],
            }

    runtime = QuotaRuntime()
    with client(tmp_path / "host", runtime) as http:
        http.patch("/api/preferences", json={"provider": "codex"})
        project_path = tmp_path / "project"
        project_path.mkdir()
        http.patch("/api/preferences", json={"initiative": "high"}).raise_for_status()
        project = post(http, "/projects", {"path": str(project_path), "role": "Maintainer"})
        host = http.app.state.host
        assert not http.get("/api/state").json()["allowances"] and not runtime.checks
        http.patch("/api/preferences", json={"use_expiring_allowance": True})
        projects = {project["id"]: project}
        http.portal.call(host.refresh_allowances, projects)
        saved = eventually(lambda: http.get("/api/state").json()["allowances"].get("codex"))
        assert runtime.checks == 1 and saved["windows"][0]["remaining_percent"] == 51
        http.portal.call(
            host.record_allowance,
            {
                "type": "allowance",
                "provider": "codex",
                "source": "status",
                "observed_at": time.time() + 1,
                "windows": [{"name": "short", "status": "warning"}],
            },
        )
        later = http.get("/api/state").json()["allowances"]["codex"]
        assert later["observed_at"] == saved["observed_at"] and later["windows"] == saved["windows"]
        assert later["last_event"]["windows"][0]["status"] == "warning"
        http.portal.call(host.refresh_allowances, projects)
        assert runtime.checks == 1


def test_unattended_reply_targets_observed_thread_and_revision():
    from chaathans.orchestration import watch_reply_matches

    sha = "a" * 40
    sensor = {
        "evidence": [
            {"kind": "source", "content": "https://github.com/org/repo/pull/3"},
            {"kind": "revision", "content": f"Head: {sha}\nState: open"},
        ]
    }
    draft = {"action": "review", "repository": "Org/Repo", "number": 3, "revision": sha}
    assert watch_reply_matches(sensor, draft)
    assert not watch_reply_matches(sensor, {**draft, "revision": "b" * 40})
    assert not watch_reply_matches(sensor, {**draft, "number": 5})
    assert not watch_reply_matches(sensor, {**draft, "repository": "org/elsewhere"})


def test_profiles_inherit_overrides_dedup_and_writer_requests(tmp_path):
    class ProfileRuntime(Runtime):
        async def run_agent(self, *, emit, **kwargs):
            self.calls.append(kwargs)
            await emit({"type": "session", "session_id": kwargs["session_key"]})
            if not kwargs["review"]:
                for profile in ("Peer B", "peer b", "Unknown"):
                    result = await emit(
                        {
                            "type": "workspace_proposal",
                            "proposal": {
                                "tool": "request_independent_review",
                                "arguments": {"profile": profile, "reason": "Check the example."},
                            },
                        }
                    )
                    assert ("error" in result) == (profile == "Unknown")
            else:
                result = await emit(
                    {
                        "type": "workspace_proposal",
                        "proposal": {
                            "tool": "request_independent_review",
                            "arguments": {"profile": "Peer B"},
                        },
                    }
                )
                assert "error" in result
            return {"text": recommend_review(kwargs["prompt"], "Verified"), "session_id": kwargs["session_key"]}

    profiles = [
        {"name": "Peer A", "provider": "test", "model": "same", "automatic": True},
        {"name": "Peer B", "provider": "test", "model": "same", "automatic": False},
    ]
    runtime = ProfileRuntime()
    with client(tmp_path / "state", runtime) as http:
        assert http.patch("/api/preferences", json={"reviewer_profiles": profiles}).is_success
        assert (
            http.patch(
                "/api/preferences", json={"reviewer_profiles": [profiles[0], profiles[0]]}
            ).status_code
            == 422
        )
        project_id = project(http, tmp_path)["id"]
        chat = post(http, "/chats", {"project_id": project_id})
        writer = done(
            http,
            post(http, "/chats/" + chat["id"] + "/messages", {"content": "Review the example"})["run"],
        )
        assert writer["requested_reviewers"] == {"Peer B": "Check the example."}
        rows = [r for r in http.get("/api/state").json()["runs"] if r.get("review_of") == writer["id"]]
        assert len(rows) == 2
        for r in rows:
            done(http, r)
        assert {r["review_requester"] for r in rows} == {"writer", "configuration"}
        assert (
            len({r["review_digest"] for r in rows}) == 1 and len({r["reviewer_key"] for r in rows}) == 2
        )
        again = post(http, "/runs/" + writer["id"] + "/review", {"profile": "PEER B"})
        assert again["id"] == next(r["id"] for r in rows if r["reviewer_name"] == "Peer B")
        assert (
            http.post("/api/runs/" + writer["id"] + "/review", json={"profile": "unknown"}).status_code
            == 422
        )
        path = "/api/projects/" + project_id
        assert http.patch(path, json={"reviewer_profiles": []}).json()["reviewer_profiles"] == []
        assert (
            http.post("/api/runs/" + writer["id"] + "/review", json={"profile": "Peer A"}).status_code
            == 422
        )
        assert http.patch(path, json={"reviewer_profiles": None}).json()["reviewer_profiles"] is None
        assert (
            post(http, "/runs/" + writer["id"] + "/review", {"profile": "Peer A"})["status"]
            == "completed"
        )
