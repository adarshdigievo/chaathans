import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chaathans.api import create_app
from chaathans.paths import digest


def recommend_review(prompt, answer):
    marker = re.search(r"<request-review-[0-9a-f]{12}/>", prompt)
    return f"{answer}\n{marker[0]}" if marker else answer


class Runtime:
    recommend_review = False

    def __init__(self):
        self.prompts = []
        self.calls = []
        self.form = None
        self.release = None
        self.steered = []

    def providers(self):
        return [{"id": "test", "available": True}]

    async def run_agent(self, *, prompt, emit, cancel, on_steer_ready, ask, **kwargs):
        self.prompts.append(prompt)
        self.calls.append(kwargs)

        async def steer(text):
            self.steered.append(text)
            return True

        await on_steer_ready(steer)
        await emit({"type": "session", "session_id": "local", "steering": True})
        if prompt.endswith("ask me"):
            self.form = await ask({"message": "Pick a color", "requestedSchema": {"type": "object"}})
        if prompt.endswith("wait here"):
            while self.release is None and not cancel.is_set():
                await asyncio.sleep(0.02)
        if prompt.endswith("write example"):
            Path(kwargs["cwd"], "example.py").write_text("value = 3\n")
            await emit(
                {"type": "tool", "title": "Edit example.py", "status": "completed", "id": "native-1"}
            )
        await emit({"type": "delta", "text": "hello"})
        text = recommend_review(prompt, "hello world") if self.recommend_review else "hello world"
        return {"text": text, "session_id": "local", "stop_reason": "end_turn"}


def client(root, runtime=None):
    return TestClient(
        create_app(root, token="local-test-token", runtime=runtime or Runtime()),
        base_url="http://127.0.0.1",
        headers={"authorization": "Bearer local-test-token"},
    )


def post(http, path, data=None):
    res = http.post("/api" + path, json=data or {})
    assert res.is_success, res.text
    return res.json()


def eventually(fn, timeout=10):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        value = fn()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("condition timed out")


def mark_project_idle(store, identifier):
    """Advance past the activity grace period without waiting on wall-clock time."""
    idle_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    store.update("project", identifier, touch=False, created_at=idle_at, updated_at=idle_at)
    for run in store.items("run", project_id=identifier):
        if run.get("origin") == "user" and run["status"] == "completed":
            store.update("run", run["id"], touch=False, finished_at=idle_at)
    for watch in store.items("watch", project_id=identifier):
        if watch.get("kind") == "initiative":
            store.update("watch", watch["id"], next_check_at=idle_at)


def project(http, tmp, **settings):
    path = tmp / "project"
    path.mkdir(exist_ok=True)
    return post(http, "/projects", {"path": str(path), **settings})


def test_auth_host_csrf_and_cookie(tmp_path):
    with TestClient(
        create_app(tmp_path, token="first", runtime=Runtime()), base_url="http://127.0.0.1"
    ) as http:
        assert http.get("/api/state").status_code == 401
        assert http.get("/api/health").status_code == 200
        assert http.get("/auth/wrong").status_code == 401
        response = http.get("/auth/first", follow_redirects=False)
        assert response.status_code == 303
        assert "HttpOnly" in response.headers["set-cookie"]
        assert http.get("/api/state").status_code == 200
        for headers in (
            {"Origin": "https://untrusted.example"},
            {"Host": "bad.example"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            assert http.post("/api/chats", json={}, headers=headers).status_code == 403
        assert http.post("/api/chats", data={"title": "bad"}).status_code == 415


def test_run_event_views_page_only_matching_updates_and_advance_past_deltas(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = store.add("run", status="completed")["id"]
        url = "/api/runs/" + run + "/events"
        with store.transaction():
            for _ in range(1000):
                store.event(run, {"type": "delta", "text": "reply"})
            for i in range(501):
                store.event(run, {"type": "tool", "id": str(i)})
            store.event(run, {"type": "usage", "used": 42})
            store.event(run, {"type": "delta", "text": "done"})
        raw = http.get(url).json()
        assert len(raw) == 500 and all(item["type"] == "delta" for item in raw)
        first = http.get(url, params={"view": "tools"}).json()
        assert first["has_more"] and [item["id"] for item in first["events"]] == [str(i) for i in range(500)]
        rest = http.get(url, params={"view": "tools", "after": first["next"]}).json()
        assert not rest["has_more"] and [item["id"] for item in rest["events"]] == ["500"]
        activity = http.get(url, params={"view": "activity", "after": first["next"]}).json()
        assert [item["type"] for item in activity["events"]] == ["tool", "usage"]
        assert rest["next"] == activity["next"] > activity["events"][-1]["seq"]
        store.event(run, {"type": "delta", "text": "another reply"})
        quiet = http.get(url, params={"view": "tools", "after": rest["next"]}).json()
        assert not quiet["events"] and quiet["next"] > rest["next"]
        store.event(run, {"type": "tool", "id": "late"})
        late = http.get(url, params={"view": "tools", "after": quiet["next"]}).json()
        assert [item["id"] for item in late["events"]] == ["late"]


def test_disabling_agents_applies_to_saved_defaults_queued_turns_and_restart(tmp_path):
    class Agents(Runtime):
        def providers(self):
            return [{"id": key, "available": True} for key in ("test", "registry-cursor")]

    runtime = Agents()
    directory = tmp_path / "agents"
    with client(directory, runtime) as http:
        assert http.patch("/api/preferences", json={"provider":"test","model":"old-model"}).is_success
        chat = post(http, "/chats", {"provider":"test"})
        messages = "/chats/" + chat["id"] + "/messages"
        active = post(http, messages, {"content":"wait here"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + active).json().get("steering"))
        queued = post(http, messages, {"content":"next turn","mode":"queue"})["run"]["id"]
        assert http.put("/api/providers/test/enabled", json={"enabled":False}).is_success
        state = http.get("/api/state").json()
        assert [r["id"] for r in state["providers"]] == ["registry-cursor"]
        assert [r["id"] for r in state["disabled_providers"]] == ["test"]
        assert state["preferences"]["provider"] is None and state["preferences"]["model"] is None
        assert http.post("/api" + messages, json={"content":"another turn","mode":"queue"}).status_code == 409
        assert http.get("/api/runs/" + active).json()["status"] == "running"
        runtime.release = True
        eventually(lambda: http.get("/api/runs/" + queued).json()["status"] == "blocked")
        assert len(runtime.calls) == 1
        assert http.put("/api/providers/registry-cursor/enabled", json={"enabled":False}).is_success
        assert http.get("/api/providers").json() == []
    with client(directory, runtime) as http:
        assert http.get("/api/providers").json() == []
        fresh = post(http, "/chats")
        assert http.post("/api/chats/" + fresh["id"] + "/messages", json={"content":"new turn"}).status_code == 409
        assert http.put("/api/providers/test/enabled", json={"enabled":True}).is_success
        resumed = post(http, messages, {"content":"try again"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + resumed).json()["status"] == "completed")
        assert len(runtime.calls) == 2


def test_foreground_turns_steering_queue_memory_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAATHANS_DESKTOP_PROOF", "desktop-test-launch")
    runtime = Runtime()
    root = tmp_path / "data"
    with client(root, runtime) as http:
        p = project(http, tmp_path)
        c = post(http, "/chats", {"project_id": p["id"]})
        other = post(http, "/chats")
        post(http, "/memories", {"content": "Use current instructions", "project_id": p["id"]})
        post(http, "/memories", {"content": "Do not leak this", "chat_id": other["id"]})
        url = f"/chats/{c['id']}/messages"
        r = http.post(
            "/api" + url,
            headers={"X-Chaathans-Desktop": "desktop-test-launch"},
            json={"content": "wait here"},
        ).json()["run"]
        eventually(lambda: http.get("/api/runs/" + r["id"]).json().get("steering"))
        assert http.get("/api/desktop/activity").json()["active_user_tasks"] == 1
        steer = post(http, url, {"mode": "steer", "content": "new direction"})["message"]
        queued = post(http, url, {"mode": "queue", "content": "next turn"})["run"]
        assert (r["title"], queued["title"]) == ("wait here", "next turn")
        assert http.get("/api/chats/" + c["id"]).json()["title"] == "wait here"
        guide, direction = runtime.steered[0].split("\n\n")
        assert steer["id"] in guide and direction == steer["content"] == "new direction"
        assert queued["status"] == "queued"
        assert "next turn" not in runtime.prompts[0] and "Do not leak this" not in runtime.prompts[0]
        assert "Use current instructions" in runtime.prompts[0]
        runtime.release = True
        eventually(lambda: http.get("/api/runs/" + queued["id"]).json()["status"] == "completed")
        preamble, user_text = runtime.prompts[-1].rsplit("\n\n", 1)
        assert queued["message_id"] in preamble and "Use current instructions" not in preamble
        assert user_text == "next turn"
        assert runtime.calls[-1]["session_key"] == runtime.calls[0]["session_key"]
        assert runtime.calls[-1]["resume_id"] == "local"
        result = http.get("/api/chats/" + c["id"]).json()
        assert result["messages"][-1]["content"] == "hello world"
        events = http.get("/api/runs/" + r["id"]).json()["events"]
        assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    with client(root) as http:
        assert http.get("/api/chats/" + c["id"]).json() == result


def test_questions_cancellation_and_restart(tmp_path):
    runtime = Runtime()
    d = tmp_path / "db"
    with client(d, runtime) as http:
        c = post(http, "/chats")
        url = f"/chats/{c['id']}/messages"
        q = post(http, url, {"content": "ask me"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + q).json()["status"] == "waiting")
        post(http, f"/runs/{q}/answer", {"color": "red"})
        eventually(lambda: runtime.form == {"color": "red"})
        eventually(lambda: http.get("/api/runs/" + q).json()["status"] == "completed")
        history = http.get("/api/chats/" + c["id"]).json()["messages"]
        assert [m["content"] for m in history if m.get("mode") == "answer"] == ["red"]
        second = post(http, url, {"content": "wait here"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + second).json().get("steering"))
        post(http, f"/runs/{second}/cancel")
        eventually(lambda: http.get("/api/runs/" + second).json()["status"] == "cancelled")
        interrupted = post(http, url, {"content": "wait here"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + interrupted).json().get("steering"))
    with client(d) as http:
        assert http.get("/api/runs/" + interrupted).json()["status"] == "interrupted"


def test_sidebar_recent_chats_preserves_saved_list_order(tmp_path):
    order = {"projects_group": "role", "projects_sort": "name", "chats_group": "origin", "chats_sort": "oldest"}
    with client(tmp_path) as http:
        http.app.state.host.store.set_setting("preferences", order)
        assert http.get("/api/state").json()["preferences"]["sidebar_recent_chats"] is False
        saved = http.patch("/api/preferences", json={"sidebar_recent_chats": True}).json()
        assert saved["sidebar_recent_chats"] is True and order.items() <= saved.items()
        assert http.patch("/api/preferences", json={"theme": "dark"}).json()["sidebar_recent_chats"] is True
    with client(tmp_path) as http:
        assert http.get("/api/state").json()["preferences"]["sidebar_recent_chats"] is True
        restored = http.patch("/api/preferences", json={"sidebar_recent_chats": False}).json()
        assert restored["sidebar_recent_chats"] is False and order.items() <= restored.items()


def test_sidebar_widths_persist_validate_and_reset_independently(tmp_path):
    with client(tmp_path) as http:
        http.app.state.host.store.set_setting("preferences", {"theme": "dark"})
        old = http.get("/api/state").json()["preferences"]
        assert old["sidebar_width"] is None and old["inspector_width"] is None
        for values in ({"sidebar_width": 192, "inspector_width": 840}, {"sidebar_width": 480, "inspector_width": 320}):
            result = http.patch("/api/preferences", json=values)
            assert result.is_success and values.items() <= result.json().items()
        for field, bad_values in (("sidebar_width", (191, 481, 256.5)), ("inspector_width", (319, 841, "420"))):
            for value in bad_values:
                assert http.patch("/api/preferences", json={field: value}).status_code == 422
    with client(tmp_path) as http:
        saved = http.get("/api/state").json()["preferences"]
        assert (saved["sidebar_width"], saved["inspector_width"], saved["theme"]) == (480, 320, "dark")
        reset = http.patch("/api/preferences", json={"sidebar_width": None}).json()
        assert reset["sidebar_width"] is None and reset["inspector_width"] == 320


def test_typography_partial_updates_persist_across_restart(tmp_path):
    with client(tmp_path) as http:
        assert http.patch("/api/preferences", json={"typography": {"ui_font": "Georgia"}}).is_success
        prefs = http.patch("/api/preferences", json={"typography": {"code_size": 20}}).json()
        assert prefs["typography"] == {
            "ui_font": "Georgia", "ui_size": 13, "code_font": "", "code_size": 20,
            "chat_font": "", "chat_size": 14,
        }
        assert http.patch("/api/preferences", json={"typography": {"chat_size": 99}}).status_code == 422
    with client(tmp_path) as http:
        assert http.get("/api/state").json()["preferences"]["typography"] == prefs["typography"]


def test_local_theme_and_extension(tmp_path):
    with client(tmp_path) as http:
        chat = post(http, "/chats")
        response = post(
            http, f"/chats/{chat['id']}/messages", {"content": "Make a dark theme with a sage accent"}
        )
        prop = response["reply"]["proposal"]
        assert prop["kind"] == "theme" and response["run"] is None
        assert http.patch(
            "/api/preferences", json={"theme": "custom", "custom_theme": prop["value"]}
        ).is_success
        assert post(http, "/preferences/undo-theme")["theme"] == "system"
        new = post(http, "/extensions", {"kind": "kanban", "name": "Kanban"})
        assert post(http, "/extensions", {"kind": "kanban", "name": "Kanban"})["id"] == new["id"]
        assert not http.patch("/api/extensions/" + new["id"], json={"enabled": False}).json()["enabled"]


def test_watch_baseline_compare_validated_draft_and_idempotence(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    with client(root) as http:
        p = project(http, tmp_path)
        path = Path(p["path"])
        old = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
        (path / "spec.json").write_text(json.dumps(old))
        (path / "sample.json").write_text('{"name":"Test"}')
        w = post(
            http, "/watches", {"project_id": p["id"], "path": "spec.json", "sample_path": "sample.json"}
        )
        check = f"/watches/{w['id']}/check"
        assert post(http, check)["status"] == "unchanged"
        new = {
            **old,
            "required": ["name", "version"],
            "properties": {**old["properties"], "version": {"type": "integer", "default": 2}},
        }
        (path / "spec.json").write_text(json.dumps(new))
        http.patch("/api/preferences", json={"availability": "sleeping", "morning_digest_enabled": True})
        result = post(http, check)
        assert result["status"] == "failed" and result["chat"]["origin"] == "watch"
        assert result["run"]["outcome"] == "failed"
        assert any("passes the current" in row["content"] for row in result["run"]["evidence"])
        a = result["approval"]
        target = path / a["path"]
        assert not target.exists()
        assert post(http, check)["status"] == "unchanged"
        assert len(http.get("/api/state").json()["runs"]) == 2
    with client(root) as http:
        assert http.get("/api/state").json()["approvals"][0]["status"] == "pending"
        if os.name == "nt":
            def unavailable(*args, **kwargs):
                raise PermissionError("Hard links unavailable")

            monkeypatch.setattr(os, "link", unavailable)
        target.write_text("owner edit")
        assert http.post("/api/approvals/" + a["id"] + "/approve").status_code == 409
        assert target.read_text() == "owner edit"
        target.unlink()
        assert post(http, "/approvals/" + a["id"] + "/approve")["status"] == "approved"
        assert json.loads(target.read_text()) == {"name": "Test", "version": 2}
        assert post(http, "/approvals/" + a["id"] + "/approve")["status"] == "approved"
        assert (path / "sample.json").read_text() == '{"name":"Test"}'


def test_watch_scheduler_respects_initiative_and_catches_up(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path)
        path = Path(p["path"], "spec.json")
        path.write_text('{"openapi":"3.1.0","paths":{"/old":{"get":{}}}}')
        w = post(http, "/watches", {"project_id": p["id"], "path": str(path), "interval_seconds": 5})
        http.patch("/api/preferences", json={"initiative": "no"})
        path.write_text('{"openapi":"3.1.0","paths":{}}')
    from chaathans.store import Store

    s = Store(tmp_path / "data")
    s.update("watch", w["id"], next_check_at="2000-01-01")
    s.close()
    with client(tmp_path / "data") as http:
        assert http.get("/api/state").json()["runs"] == []
        http.patch("/api/preferences", json={"initiative": "medium"})
        eventually(lambda: http.get("/api/state").json()["approvals"])
        state = http.get("/api/state").json()
        assert "Removed GET /old" in str(
            next(r["evidence"] for r in state["runs"] if r["provider"] == "local-check")
        )
        path.write_text('{"openapi":"3.1.1","paths":{}}')
        assert http.post("/api/approvals/" + state["approvals"][0]["id"] + "/approve").status_code == 409
        assert http.get("/api/state").json()["approvals"][0]["status"] == "stale"


@pytest.mark.parametrize("stale", [False, True])
def test_project_drafts_use_exact_base(tmp_path, stale):
    with client(tmp_path / "host") as http:
        p = project(http, tmp_path)
        file = Path(p["path"], "example.py")
        file.write_text("value = 1\n")
        chat = post(http, "/chats", {"project_id": p["id"]})
        from chaathans.drafts import create_draft

        run = post(http, f"/chats/{chat['id']}/messages", {"content": "original task"})["run"]
        eventually(lambda: http.get("/api/runs/" + run["id"]).json()["status"] == "completed")
        approval = create_draft(
            http.app.state.host.store,
            run,
            {"path": "example.py", "content": "value = 3\n", "base_sha256": digest(file.read_bytes())},
        )
        assert approval["kind"] == "file_edit" and file.read_text() == "value = 1\n"
        if stale:
            file.write_text("new owner edit\n")
        res = http.post("/api/approvals/" + approval["id"] + "/approve")
        assert res.status_code == (409 if stale else 200)
        assert file.read_text() == ("new owner edit\n" if stale else "value = 3\n")


def test_open_init_clone_and_path_guard(tmp_path):
    with client(tmp_path / "data") as http:
        p = post(http, "/projects", {"mode": "init", "path": str(tmp_path / "empty")})
        assert p["is_git"]
        result = post(
            http, "/projects", {"mode": "clone", "source": p["path"], "path": str(tmp_path / "copy")}
        )
        assert Path(result["path"], ".git").is_dir()
        assert http.post("/api/projects", json={"path": str(tmp_path / "data")}).status_code == 422
        assert (
            http.post("/api/watches", json={"project_id": p["id"], "path": "../outside"}).status_code
            == 422
        )


def test_high_reuses_only_scoped_immutable_evidence(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path, role="Maintainer")
        root = Path(p["path"])
        spec, example = root / "spec.json", root / "sample.json"
        spec.write_text('{"type":"object"}')
        example.write_text('{"n":1}')
        w = post(
            http, "/watches", {"project_id": p["id"], "path": "spec.json", "sample_path": "sample.json"}
        )
        check = "/watches/" + w["id"] + "/check"
        spec.write_text('{"type":"object","properties":{"n":{"type":"integer"}}}')
        first = post(http, check)
        assert first["status"] == "passed" and first["run"]["history_example"] is None
        http.patch("/api/preferences", json={"initiative": "high"})
        example.write_text('{"n":2}')
        spec.write_text('{"type":"object","properties":{"n":{"const":2}}}')
        second = post(http, check)
        assert second["status"] == "failed"
        assert second["run"]["history_example"]["run_id"] == first["run"]["id"]
        example.unlink()
        spec.unlink()
        for result in (first, second):
            replay = post(http, "/runs/" + result["run"]["id"] + "/replay")
            assert replay["outcome"] == result["status"]
            assert replay["evidence"] == result["run"]["evidence"][1:]


def test_scoped_skill_discovery_and_availability(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "data", runtime) as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        solo = post(http, "/chats")
        skill = post(
            http,
            "/extensions",
            {
                "project_id": p["id"],
                "kind": "skill",
                "name": "Style review",
                "instructions": "Inspect line endings.",
            },
        )
        for c, text, uses in [
            (chat, "Use Style review", True),
            (solo, "Use Style review", False),
            (chat, "Unrelated task", False),
        ]:
            r = post(http, f"/chats/{c['id']}/messages", {"content": text})["run"]
            eventually(lambda: http.get("/api/runs/" + r["id"]).json()["status"] == "completed")
            assert "Inspect line endings." not in runtime.prompts[-1]
        http.patch("/api/extensions/" + skill["id"], json={"enabled": False})
        r = post(http, f"/chats/{chat['id']}/messages", {"content": "Style review"})["run"]
        eventually(lambda: http.get("/api/runs/" + r["id"]).json()["status"] == "completed")
        assert "Inspect line endings." not in runtime.prompts[-1]


def test_sleep_groups_questions_and_decisions_for_return(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path)
        path = Path(p["path"], "spec.json")
        path.write_text('{"type":"object"}')
        w = post(http, "/watches", {"project_id": p["id"], "path": "spec.json"})
        http.patch("/api/preferences", json={"availability": "sleeping", "morning_digest_enabled": True})
        path.write_text('{"type":"string"}')
        result = post(http, "/watches/" + w["id"] + "/check")
        assert http.get("/api/digest").json() is None
        eventually(
            lambda: http.get("/api/runs/" + result["agent_run"]["id"]).json()["status"] == "completed"
        )
        http.patch("/api/preferences", json={"availability": "available"})
        summary = http.get("/api/digest").json()
        assert summary["count"] == 2 and len(summary["projects"]) == 1
        assert {i["id"] for i in summary["projects"][0]["items"]} == {
            result["agent_run"]["id"],
            result["approval"]["id"],
        }
    with client(tmp_path / "data") as http:
        assert http.get("/api/state").json()["digest"] == summary
        assert http.delete("/api/digest").is_success and http.get("/api/digest").json() is None


def test_morning_digest_identifies_the_recorded_native_permission(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"title": "Review coverage", "project_id": p["id"]})
        http.patch("/api/preferences", json={"availability": "sleeping", "morning_digest_enabled": True})
        store = http.app.state.host.store
        run = store.add(
            "run", project_id=p["id"], chat_id=chat["id"], status="waiting", title="Coverage",
            question={"kind": "permission", "id": "read-first", "message": "Read coverage?"},
        )
        http.patch("/api/preferences", json={"availability": "available"})
        entry = http.get("/api/digest").json()["projects"][0]["items"][0]
        assert entry == {"kind": "question", "id": run["id"], "chat_id": chat["id"],
                         "title": "Read coverage?", "question_id": "read-first", "question_kind": "permission"}
        store.update("run", run["id"], question={"kind": "permission", "id": "read-second", "message": "Read coverage?"})
        assert http.get("/api/state").json()["digest"]["projects"][0]["items"] == [entry]


def test_kanban_is_global_from_project_chat_and_explicit_owner_is_required(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path)
        chats = [post(http, "/chats", {"project_id": p["id"]}), post(http, "/chats")]
        for chat in chats:
            reply = post(http, f"/chats/{chat['id']}/messages", {"content": "Add Kanban"})["reply"]
            v = reply["proposal"]["value"]
            assert v["scope"] == "global"
            board = post(http, "/extensions", {**v, "project_id": chat["project_id"]})
            assert board["project_id"] is None and board["scope"] == "global"
        scoped = post(
            http, f"/chats/{chats[0]['id']}/messages", {"content": "Add Kanban only for this project"}
        )["reply"]
        v = scoped["proposal"]["value"]
        assert v["scope"] == "project" and http.post("/api/extensions", json=v).status_code == 422
        board = post(http, "/extensions", {**v, "project_id": p["id"]})
        assert board["project_id"] == p["id"]
        ambiguous = post(
            http,
            f"/chats/{chats[1]['id']}/messages",
            {"content": "Add a Kanban board for the current repo"},
        )["reply"]
        assert "proposal" not in ambiguous and "Choose a project" in ambiguous["content"]
        duplicate = post(
            http, "/extensions", {"kind": "kanban", "name": "My other board", "project_id": p["id"]}
        )
        assert duplicate["id"] == board["id"]
        assert len(http.get("/api/state").json()["extensions"]) == 2


def test_explicit_rule_with_source_scope_and_undo(tmp_path):
    with client(tmp_path / "data") as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": p["id"]})
        url = "/chats/" + chat["id"] + "/messages"
        first = post(http, url, {"content": "Always use ISO dates in this repo"})
        rule_id = first["reply"]["memory_id"]
        stored = http.get("/api/state").json()["memories"][0]
        assert stored["active"] and stored["scope"] == "project" and stored["project_id"] == p["id"]
        assert stored["source_message_id"] == first["message"]["id"]
        assert post(http, url, {"content": "Always use ISO dates in this repo"})["reply"]["memory_id"] == rule_id
        global_id = post(http, url, {"content": "Remember to explain errors across all my projects"})[
            "reply"
        ]["memory_id"]
        assert len({rule_id, global_id}) == 2
        assert http.patch("/api/memories/" + rule_id, json={"active": False}).is_success
        assert not next(x for x in http.get("/api/state").json()["memories"] if x["id"] == rule_id)[
            "active"
        ]


def test_followup_waits_only_for_its_own_chat(tmp_path):
    with client(tmp_path) as http:
        def status(run_id):
            return http.get(f"/api/runs/{run_id}").json()["status"]

        chat = post(http, "/chats")
        url = f"/chats/{chat['id']}/messages"
        first = post(http, url, {"content": "ask me"})["run"]["id"]
        eventually(lambda: status(first) == "waiting")
        followup = post(http, url, {"mode": "queue", "content": "next turn"})["run"]["id"]

        others = []
        for _ in range(4):
            other = post(http, "/chats")
            run = post(http, f"/chats/{other['id']}/messages", {"content": "wait here"})["run"]
            others.append(run["id"])
        eventually(lambda: all(status(run) == "running" for run in others))
        assert status(followup) == "queued"

        post(http, f"/runs/{first}/answer", {"color": "gold"})
        eventually(lambda: status(followup) == "completed")
        assert status(first) == "completed"
        assert all(status(run) == "running" for run in others)


def test_unanswered_forms_survive_restart_and_hold_queued_followups(tmp_path):
    directory = tmp_path / "host"
    with client(directory) as http:
        chat = post(http, "/chats")
        url = f"/chats/{chat['id']}/messages"
        q = post(http, url, {"content": "ask me"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + q).json()["status"] == "waiting")
        next_id = post(http, url, {"content": "later", "mode": "queue"})["run"]["id"]
    runtime = Runtime()
    with client(directory, runtime) as http:
        checkpoint = http.get("/api/runs/" + q).json()
        assert checkpoint["status"] == "waiting" and checkpoint["detached"]
        assert checkpoint["question"]["message"] == "Pick a color"
        assert http.get("/api/runs/" + next_id).json()["status"] == "queued"
        assert post(http, "/runs/" + q + "/answer", {"color": "gold"})["resumed"]
        eventually(lambda: http.get("/api/runs/" + next_id).json()["status"] == "completed")
        assert "gold" in runtime.prompts[0] and "Pick a color" in runtime.prompts[0]
        assert http.get("/api/runs/" + q).json()["status"] == "completed"


def test_model_catalog_is_prompt_free_cached_and_project_settings_can_be_cleared(tmp_path):
    runtime = Runtime()
    calls = []
    async def discover(provider, model, review):
        calls.append((provider, model, review))
        return [{"id": "model", "category": "model", "options": [{"value": "native"}]}]
    runtime.discover_options = discover
    with client(tmp_path / "data", runtime) as http:
        for _ in range(2):
            result = http.get("/api/providers/test/options?model=native").json()
            assert result["source"] == "live" and result["options"][0]["options"] == [{"value": "native"}]
        assert calls == [("test", "native", False)] and not runtime.prompts
        assert http.get("/api/providers/unknown/options").status_code == 404
        path = "/api/projects/" + project(http, tmp_path)["id"]
        assert http.patch(path, json={"model": "old", "effort": "high"}).is_success
        result = http.patch(path, json={"model": None, "effort": None}).json()
        assert result["model"] is result["effort"] is None


def test_coding_and_mixed_memory_requests_reach_the_agent_intact(tmp_path):
    runtime = Runtime()
    coding = [
        "Add a dark mode toggle to the settings page and make the theme persist in localStorage.",
        "Fix the bug where we ignore the system color scheme: set data-theme from prefers-color-scheme.",
        "Make the theme switcher use the stored value; the button stays blue in dark mode.",
        "Change the theme buttons to coral.",
        "The light mode contrast is failing axe. Change the muted text token so it passes AA.",
        "Use the dark theme tokens from design.css in the new Badge component and add a test.",
        "Create a kanban board component for the tasks page with drag and drop.",
        "Add an editor toolbar with bold and italic buttons.",
        "Remember the flaky test in tests/test_retry.py? Fix it and run the suite.",
        "Remember to update CHANGELOG.md. Now refactor the transport retry loop to use exponential backoff.",
        "Remember that CI uses Python 3.11, so drop the match statement in parser.py and rerun the tests.",
        "Never mind the lint errors in this project for now, just fix the failing import in src/app.py.",
        "Always fails in this repo: `uv run pytest tests/test_core_api.py -k steer`. Find out why.",
        "Please remember: the release is tomorrow. Bump the version and draft the changelog entry.",
        "Remember to update CHANGELOG.md",
        "Save this global rule: Use the editorial checklist for public announcements.",
        "Save this project rule: Report baseline timings whenever a major change is proposed.",
    ]
    with client(tmp_path / "host", runtime) as http:
        p = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id":p["id"]})
        url = "/chats/" + chat["id"] + "/messages"
        for text in coding:
            sent = post(http, url, {"content":text})
            assert sent.get("run"), text
            eventually(lambda: http.get("/api/runs/" + sent["run"]["id"]).json()["status"] == "completed")
            assert text in runtime.prompts[-1]
        assert len(runtime.prompts) == len(coding)
        assert not http.get("/api/state").json()["memories"]
        assert not any(m.get("proposal") for m in http.get("/api/chats/" + chat["id"]).json()["messages"])
        for text in ("Give Chaathans a graphite theme with a mint accent.", "Use dark mode"):
            assert post(http, url, {"content":text})["reply"]["proposal"]
        assert post(http, url, {"content":"Remember to cite the tested filename in each result."})["reply"]["memory_id"]
        assert len(runtime.prompts) == len(coding)


def test_edit_and_remove_queued_followup_preserve_attachments_and_active_run(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "state", runtime) as http:
        chat = post(http, "/chats")
        endpoint = f"/chats/{chat['id']}/messages"
        first = post(http, endpoint, {"content": "wait here"})["run"]["id"]
        eventually(lambda: http.get("/api/runs/" + first).json().get("steering"))
        uploaded = http.post(f"/api/chats/{chat['id']}/files?name=notes.txt", content=b"sample",
                             headers={"Content-Type": "application/octet-stream"}).json()
        queued = post(http, endpoint, {"content": "first version", "mode": "queue", "attachment_ids": [uploaded["id"]]})
        queue = "/api/runs/" + queued["run"]["id"] + "/queue"
        edit = http.patch(queue, json={"previous": "first version", "content": "revised follow-up"})
        assert edit.status_code == 200
        detail = http.get("/api/chats/" + chat["id"]).json()
        message = next(m for m in detail["messages"] if m["id"] == queued["message"]["id"])
        assert message["content"] == edit.json()["title"] == "revised follow-up"
        assert [f["id"] for f in message["attachments"]] == [uploaded["id"]]
        assert http.patch(queue, json={"previous": "first version", "content": "stale edit"}).status_code == 409
        assert http.delete(queue).json()["status"] == "cancelled"
        assert http.delete("/api/runs/" + first + "/queue").status_code == 409
        assert http.get("/api/runs/" + first).json()["status"] == "running"
        runtime.release = True


def test_slow_model_probe_does_not_block_other_providers_or_cached_models(tmp_path):
    with client(tmp_path / "data") as http:
        host = http.app.state.host

        async def check():
            started, release = asyncio.Event(), asyncio.Event()
            calls = []
            async def probe(provider, model, review):
                calls.append((provider, model))
                if model == "slow":
                    started.set()
                    await release.wait()
                return [model]

            async def get(provider, model):
                return await host.native_options(probe, provider, model, False)

            await get("one", "cached")
            queued = [asyncio.create_task(get("one", "slow")) for _ in range(2)]
            await started.wait()
            try:
                assert (await asyncio.wait_for(get("two", "fast"), 1))["options"] == ["fast"]
                assert (await asyncio.wait_for(get("one", "cached"), 1))["options"] == ["cached"]
            finally:
                release.set()
                await asyncio.gather(*queued)
            assert calls == [("one", "cached"), ("one", "slow"), ("two", "fast")]

        http.portal.call(check)


def test_model_previews_survive_restart_and_keep_account_adapter_role_and_effort_boundaries(tmp_path):
    runtime = Runtime()
    profile = ["first-account-adapter-v1"]
    available = [True]
    runtime.providers = lambda: [{"id":"test","available":available[0],"_catalog_profile":profile[0]}]
    calls = []
    async def probe(provider, model, review):
        calls.append((model, review))
        return [{"id":"model","category":"model","currentValue":model or "one","options":[
                    {"value":"one","name":"One"},{"value":"two","name":"Two"}]},
                {"id":"effort","category":"thought_level","options":[
                    {"value": "review" if review else model or "default", "name":"Native effort"}]}]
    runtime.discover_options = probe
    with client(tmp_path/"state", runtime) as http:
        for query in ("", "?model=two", "?review=true"):
            assert http.get("/api/providers/test/options"+query).json()["source"] == "live"
        assert not http.get("/api/state").json()["runs"]
    with client(tmp_path/"state", runtime) as http:
        row = http.get("/api/state").json()["providers"][0]
        assert "_catalog_profile" not in row and row["catalog_revision"] == profile[0]
        catalog = row["model_catalogs"]
        assert catalog["writer"]["default_model"] == "one"
        assert [m["name"] for m in catalog["writer"]["models"]] == ["One","Two"]
        assert catalog["writer"]["efforts"]["two"][0]["value"] == "two"
        assert catalog["writer"]["efforts"]["one"][0]["value"] == "default"
        assert "two" not in catalog["review"]["efforts"]
        assert len(calls) == 3
        profile[0] = "other-account-or-adapter"
        assert "model_catalogs" not in http.get("/api/state").json()["providers"][0]
        profile[0] = "first-account-adapter-v1"
        available[0] = False
        assert "model_catalogs" not in http.get("/api/state").json()["providers"][0]


@pytest.mark.parametrize(("initial", "at_save", "status"), [
    ("review", "auto", "pending"),
    ("auto", "review", "pending"),
    ("auto", "off", "disabled"),
    ("auto", "auto", "saved"),
])
def test_automatic_learning_rechecks_consent_from_submission_to_tool_call(tmp_path, initial, at_save, status):
    class DeferredMemory(Runtime):
        reference = None
        receipt = None

        async def run_agent(self, *, prompt, emit, **kwargs):
            self.prompts.append(prompt)
            while self.reference is None:
                await asyncio.sleep(0.01)
            self.receipt = await emit({"type": "workspace_proposal", "proposal": {
                "tool": "propose_rule",
                "arguments": {"scope": "global", "content": "Use metric dimensions.",
                              "owner_message_ref": self.reference},
            }})
            return {"text": "Acknowledged.", "session_id": "fixture", "stop_reason": "end_turn"}

    def mode(http, selected):
        response = http.patch("/api/preferences", json={
            "suggest_rules": selected != "off", "auto_save_preferences": selected == "auto",
        })
        assert response.is_success

    runtime = DeferredMemory()
    with client(tmp_path, runtime) as http:
        mode(http, initial)
        chat = post(http, "/chats", {"title": "Project discussion"})
        statement = "Across my projects, I prefer metric dimensions in drawings."
        turn = post(http, "/chats/" + chat["id"] + "/messages", {"content": statement})
        message_id = turn["message"]["id"]
        prompt = eventually(lambda: runtime.prompts and runtime.prompts[0])
        assert ("owner_message_ref is " + message_id in prompt) == (initial == "auto")
        mode(http, at_save)
        runtime.reference = message_id  # Includes a caller that obtained it without the opt-in prompt.
        receipt = eventually(lambda: runtime.receipt)
        memories = http.get("/api/memories").json()
        if status == "disabled":
            assert "turned off" in receipt["error"] and not memories
        elif status == "pending":
            assert receipt["status"] == "pending" and not memories
        else:
            assert receipt["status"] == "saved" and len(memories) == 1
            assert memories[0]["content"] == statement and memories[0]["source_message_id"] == message_id
