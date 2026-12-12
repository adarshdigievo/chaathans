import asyncio
from datetime import datetime, timezone

from chaathans import initiative, role_watches
from chaathans.orchestration import watch_enabled
from chaathans.store import Store, now
from chaathans.watches import Watches
from test_core_api import client, mark_project_idle, post


def test_contributor_can_run_local_trials_without_changing_github_scope(tmp_path):
    folder = tmp_path / "checkout"
    folder.mkdir()
    (folder / "eval.py").write_text("assert 1\n")
    store = Store(tmp_path / "profile")
    try:
        prefs = {"initiative": "medium", "provider": "codex"}
        store.set_setting("preferences", prefs)
        project = store.add("project", name="Example", path=str(folder), role="Contributor")
        project_id = project["id"]
        role_watches.reconcile(store, project, {"origin": "me/widget", "upstream": "team/widget"})
        github, = store.items("watch")
        assert (github["inbox_mode"], github["repository"]) == ("contributor", "team/widget")
        assert not project["experiments_enabled"]
        initiative.discover(store, {project_id: project}, now())
        assert store.items("watch") == [github]

        project = store.update("project", project_id, local_experiments="on")
        assert project["role"] == "Contributor" and project["initiative"] == "low"
        initiative.discover(store, {project_id: project}, now())
        mark_project_idle(store, project_id)
        watch, = [w for w in store.items("watch") if w["kind"] == "initiative"]
        job = asyncio.run(Watches(store).check(watch["id"]))["agent_run"]
        assert job["experiment"] and job["project_id"] == project_id
        assert store.get("chat", job["chat_id"])["watch_kind"] == "initiative"
        clock = datetime.now(timezone.utc)
        assert initiative.reset_dispatch(store, job, prefs, clock) == "ready"
        project = store.update("project", project_id, local_experiments="off")
        assert initiative.reset_dispatch(store, job, prefs, clock) == "cancel"
        assert asyncio.run(Watches(store).check(watch["id"]))["status"] == "paused"
        assert watch_enabled(github, project, prefs) and not watch_enabled(watch, project, prefs)
        assert [w["inbox_mode"] for w in store.items("watch") if w["kind"] == "github_notifications"] == ["contributor"]
    finally:
        store.close()


def test_saved_project_override_survives_workspace_off_and_respects_manual_watch_removal(tmp_path):
    folder = tmp_path / "checkout"
    folder.mkdir()
    profile = tmp_path / "profile"
    with client(profile) as http:
        http.patch("/api/preferences", json={"initiative": "high"}).raise_for_status()
        project = post(http, "/projects", {"path": str(folder), "role": "Maintainer"})
        endpoint = "/api/projects/" + project["id"]
        assert project["local_experiments"] == "inherit" and project["experiments_enabled"]
        assert http.patch(endpoint, json={"local_experiments": None}).status_code == 422
        assert http.patch(endpoint, json={"local_experiments": "yes"}).status_code == 422
        assert http.patch(endpoint, json={"local_experiments": "off"}).json()["experiments_enabled"] is False
        assert http.patch(endpoint, json={"role": "Contributor"}).json()["local_experiments"] == "off"
        assert http.patch(endpoint, json={"local_experiments": "on"}).json()["experiments_enabled"]
        http.patch("/api/preferences", json={"initiative": "no"}).raise_for_status()
        assert http.get(endpoint).json()["experiments_enabled"] is False
        assert http.get(endpoint).json()["local_experiments"] == "on"
    with client(profile) as http:
        http.patch("/api/preferences", json={"initiative": "medium"}).raise_for_status()
        restored = http.get(endpoint).json()
        assert restored["role"] == "Contributor" and restored["experiments_enabled"]
        store = http.app.state.host.store
        http.portal.call(initiative.discover, store, {restored["id"]: restored}, now())
        watch, = [w for w in store.items("watch") if w["kind"] == "initiative"]
        http.delete("/api/watches/" + watch["id"]).raise_for_status()
        assert http.get(endpoint).json()["local_experiments"] == "off"
        restored = http.patch(endpoint, json={"local_experiments": "on"}).json()
        http.portal.call(initiative.discover, store, {restored["id"]: restored}, now())
        replacement, = [w for w in store.items("watch") if w["kind"] == "initiative"]
        assert replacement["enabled"] and replacement["id"] != watch["id"]


def test_legacy_watch_removal_migrates_once_without_changing_roles(tmp_path):
    store = Store(tmp_path)
    try:
        project = store.add("project", name="Checkout", path=str(tmp_path), role="Maintainer")
        store.set_setting("idle-dismissed:" + project["id"], True)
        store.set_setting("preferences", {"initiative": "high"})
    finally:
        store.close()
    store = Store(tmp_path)
    try:
        saved = store.get("project", project["id"])
        assert saved["role"] == "Maintainer" and saved["local_experiments"] == "off"
        assert not saved["experiments_enabled"]
        store.update("project", saved["id"], local_experiments="inherit")
    finally:
        store.close()
    store = Store(tmp_path)
    try:
        assert store.get("project", project["id"])["experiments_enabled"]
    finally:
        store.close()
