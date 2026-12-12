import pytest

from chaathans import interface_extensions
from chaathans.native_extensions import record_proposal
from chaathans.store import Problem
from test_core_api import client


def draft(store, run, **args):
    return record_proposal(store, run, {"tool":"customize_interface", "arguments":args})["approval_id"]


def test_action_color_is_reviewed_and_existing_styles_are_scoped_without_rewriting_source(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "test", "project_id": None}
        guide = interface_extensions.describe(store, run, {"surface": "style"})
        config = {"button_accent": "#ff7744"}
        assert "button_accent" in guide["config"]
        pending = draft(store, run, name="Coral", kind="style", config=config)
        assert not store.items("extension")
        assert http.post(f"/api/approvals/{pending}/approve", json={}).is_success
        style, = store.items("extension")
        url = f"/api/extensions/{style['id']}/style.css"
        rendered = http.get(url).text
        assert style["config"] == config and "background:#ff7744;color:#000" in rendered
        activate_dark = draft(store, run, name="Coral", kind="style", config={"button_accent": "#000044"})
        assert http.post(f"/api/approvals/{activate_dark}/approve", json={}).is_success
        assert "background:#000044;color:#fff" in http.get(url).text
        assert http.post(f"/api/extensions/{style['id']}/restore").is_success
        assert http.get(url).text == rendered
        with pytest.raises(Problem):
            interface_extensions.style_config({"button_accent": "#ffaa44;background:red"})

        # Old saved styles must render safely on the first load and remain editable.
        css = """@media (min-width:1px) { .shell { :is(button, [role="button"]):not(:disabled) {
            border-radius: 9px; background: hotpink !important; }
            button[aria-label="Settings"] { color: tomato; }
            button[type=button] { &:hover { color: cyan; } }
        } }"""
        stored = store.add("extension", kind="style", name="Neon", enabled=True, config={"css": css})
        normalized = http.get(f"/api/extensions/{stored['id']}/style.css").text
        assert store.get("extension", stored["id"])["config"]["css"] == css
        assert 'button[aria-label="Settings"] { color: tomato; }' in normalized
        assert ':is(button, [role="button"]):not(:disabled)' in normalized
        assert 'button:where(.primary,.secondary)' in normalized
        assert 'button[type=button] { &:hover' not in normalized
        assert 'hotpink !important' in normalized


def test_sidebar_width_proposals_respect_manual_adjustments_and_restore_defaults(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "test", "project_id": None}
        assert http.patch("/api/preferences", json={"sidebar_width": 300}).is_success
        def propose_reset():
            return draft(store, run, name="Reset sidebar width", kind="settings", config={"sidebar_width": None})

        pending = propose_reset()
        assert http.patch("/api/preferences", json={"sidebar_width": 260}).is_success
        assert http.post(f"/api/approvals/{pending}/approve", json={}).status_code == 409
        assert http.get("/api/state").json()["preferences"]["sidebar_width"] == 260
        assert http.post(f"/api/approvals/{propose_reset()}/approve", json={}).is_success
        assert http.get("/api/state").json()["preferences"]["sidebar_width"] is None


def test_styles_require_approval_support_recovery_and_reject_stale_updates(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id":"writer","chat_id":"test","project_id":None}
        def edit(css):
            return draft(store, run, name="Compact chat", kind="style", description="Style for " + css, config={"css":css})
        def accept(identifier):
            return http.post(f"/api/approvals/{identifier}/approve",json={})
        original = ".message { padding: 4px }"
        declined = edit(".sidebar { width: 2px }")
        assert http.post(f"/api/approvals/{declined}/reject",json={}).is_success
        assert not store.items("extension")
        assert accept(edit(original)).is_success
        row, = store.items("extension")
        url = f"/api/extensions/{row['id']}/style.css"
        assert http.get(url).text == original
        a, b = edit(".composer {padding: 8px}"), edit(".workbar {gap: 10px}")
        assert accept(b).is_success and accept(a).status_code == 409
        assert http.post(f"/api/extensions/{row['id']}/restore").is_success
        assert http.get(url).text == original
        assert store.get("extension", row["id"])["description"] == "Style for " + original
        assert http.patch(f"/api/extensions/{row['id']}",json={"enabled":False}).is_success
        assert http.get(url).status_code == 404
        assert accept(draft(store,run,name="Remove tab strip",kind="settings",config={"show_top_tabs":False,"typography":{"chat_size":16}})).is_success
        assert http.get("/api/state").json()["preferences"]["show_top_tabs"] is False
        assert "error" in record_proposal(store,run,{"tool":"customize_interface","arguments":{"name":"test","kind":"settings","config":{"file_edits":"native"}}})


@pytest.mark.parametrize("css", ["@import 'other.css';", ".x{background:url(logo.png)}", ".x{background:image-set('one.png' 1x)}"])
def test_styles_use_local_css(css):
    with pytest.raises(Problem):
        interface_extensions.style_config({"css":css})


def test_sandboxed_document_exposes_only_declared_scope_and_current_reply(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        project = store.add("project", path=str(tmp_path), name="Test")
        chat = store.add("chat", project_id=project["id"])
        other = store.add("chat", project_id=None)
        writer = store.add("run", project_id=project["id"], chat_id=chat["id"], title="Targeted example", status="completed")
        store.add("run", project_id=None, chat_id=other["id"], title="Unrelated example", status="completed")
        reply = store.add("message", chat_id=chat["id"], role="assistant", content="Use <output>.")
        offscope = store.add("message", chat_id=other["id"], role="assistant", content="Private")
        identifier = draft(store,writer,name="Response tool",kind="view",scope="project",
                           config={"html":"<output>tool</output>","placements":["response"],"reads":["response","runs"]})
        assert http.post(f"/api/approvals/{identifier}/approve",json={}).is_success
        row, = store.items("extension")
        url = f"/api/extensions/{row['id']}/document"
        assert http.get(url).status_code == 404
        headers = {"Sec-Fetch-Dest":"iframe"}
        document = http.get(url+"?message="+reply["id"], headers=headers)
        assert document.is_success and "sandbox allow-scripts;" in document.headers["content-security-policy"]
        assert "connect-src 'none'" in document.headers["content-security-policy"]
        assert "allow-same-origin" not in document.headers["content-security-policy"]
        assert document.headers["x-frame-options"] == "SAMEORIGIN"
        assert "Targeted example" in document.text and "Unrelated example" not in document.text
        assert "Use \\u003coutput>." in document.text
        assert http.get(url+"?message="+offscope["id"], headers=headers).status_code == 404
        summary = http.get("/api/state").json()
        assert "html" not in summary["extensions"][0]["config"]


def test_portable_feature_draft_includes_only_selected_docs(tmp_path):
    with client(tmp_path/"state") as http:
        root=tmp_path/"source"; root.mkdir()
        (root/"README.md").write_text("Count release notes.")
        (root/"LICENSE").write_text("MIT License")
        (root/"private.js").write_text("private implementation")
        r=http.post("/api/portable-migration",json={"path":str(root)}).json()
        v=http.post("/api/portable-migration/draft",json={"path":str(root),"revision":r["revision"],"feature":"Build the counter"})
        assert v.is_success and "MIT License" in v.json()["draft"] and "Count release notes." in v.json()["draft"]
        assert "private implementation" not in v.json()["draft"] and not http.app.state.host.store.items("run")
        body = {"path":str(root), "revision":r["revision"], "feature":"Build the counter"}
        assert "private implementation" in http.post("/api/portable-migration/draft",json={**body, "source_file":"private.js"}).json()["draft"]
        assert http.post("/api/portable-migration/draft",json={**body, "source_file":"../private.js"}).status_code == 422


def test_settings_proposal_preserves_a_later_owner_edit_after_restart(tmp_path):
    run = {"id": "writer", "chat_id": "fixture", "project_id": None}
    with client(tmp_path) as http:
        store = http.app.state.host.store
        approval = draft(store, run, name="Readable chat", kind="settings",
                         config={"show_top_tabs": False, "typography": {"chat_size": 20}})
        assert http.patch("/api/preferences", json={"typography": {"chat_size": 24}}).is_success

    with client(tmp_path) as http:
        response = http.post(f"/api/approvals/{approval}/approve", json={})
        assert response.status_code == 409
        assert "typography.chat_size" in response.json()["detail"]
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["typography"]["chat_size"] == 24 and prefs["show_top_tabs"]
        replacement = draft(http.app.state.host.store, run, name="Readable chat", kind="settings",
                            config={"show_top_tabs": False, "typography": {"chat_size": 20}})
        assert replacement != approval
        assert http.post(f"/api/approvals/{replacement}/approve", json={}).is_success
        assert http.post(f"/api/approvals/{approval}/approve", json={}).json()["status"] == "approved"


def test_settings_proposal_merges_independent_and_already_satisfied_fields(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "fixture", "project_id": None}
        approval = draft(store, run, name="Readable chat", kind="settings",
                         config={"typography": {"chat_size": 20, "ui_size": 16}})
        assert http.patch("/api/preferences", json={"typography": {"chat_size": 20, "code_size": 18}}).is_success
        assert http.post(f"/api/approvals/{approval}/approve", json={}).json()["status"] == "approved"
        typography = http.get("/api/state").json()["preferences"]["typography"]
        assert [typography[k] for k in ("chat_size", "ui_size", "code_size")] == [20, 16, 18]


def test_legacy_settings_proposal_can_confirm_only_existing_values(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        legacy = store.add("approval", kind="workspace_change", tool="customize_interface", status="pending",
                           value={"kind":"settings", "scope":"global", "config":{"theme":"light"}})
        url = "/api/approvals/" + legacy["id"] + "/approve"
        assert http.post(url, json={}).status_code == 409
        assert http.get("/api/state").json()["preferences"]["theme"] == "system"
        assert http.patch("/api/preferences", json={"theme":"light"}).is_success
        assert http.post(url, json={}).json()["status"] == "approved"


def test_native_palette_alias_checks_each_color_and_preserves_theme_history(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "test", "project_id": None}
        initial = {"name": "Ocean", "mode": "dark", "background": "#111827", "accent": "#60a5fa"}
        def palette(value):
            return record_proposal(store, run, {"tool": "propose_theme", "arguments": value})["approval_id"]
        def approve(identifier):
            return http.post(f"/api/approvals/{identifier}/approve", json={})

        first = palette(initial)
        assert store.get("approval", first)["value"]["based_on"]["custom_theme.accent"] is None
        assert approve(first).is_success
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["custom_theme"] == initial and prefs["previous_theme"]["theme"] == "system"
        assert approve(first).is_success

        proposed = {**initial, "accent": "#00a1b0", "background": "#101010"}
        second = palette(proposed)
        manual = {**initial, "accent": "#ab20bb"}
        assert http.patch("/api/preferences", json={"custom_theme": manual}).is_success
        rejected = approve(second)
        assert rejected.status_code == 409 and "custom_theme.accent" in rejected.json()["detail"]
        assert http.get("/api/state").json()["preferences"]["custom_theme"] == manual
        assert approve(palette(proposed)).is_success
        assert approve(second).is_success
        assert http.get("/api/state").json()["preferences"]["previous_theme"]["custom_theme"] == manual


def test_native_ide_alias_checks_preferred_editor_and_unpin_only_changes_pin(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "test", "project_id": None}
        def shortcut(enabled, editor):
            return record_proposal(store, run, {"tool": "propose_ide_shortcut",
                                   "arguments": {"enabled": enabled, "editor": editor}})["approval_id"]
        def approve(identifier):
            return http.post(f"/api/approvals/{identifier}/approve", json={})

        pin = shortcut(True, "pycharm")
        assert store.get("approval", pin)["value"]["based_on"] == {"ide_pinned": False, "editor": "code"}
        assert http.patch("/api/preferences", json={"editor": "cursor"}).is_success
        assert approve(pin).status_code == 409
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["editor"] == "cursor" and not prefs["ide_pinned"]
        assert approve(shortcut(True, "pycharm")).is_success
        unpin = shortcut(False, "pycharm")
        assert http.patch("/api/preferences", json={"editor": "zed"}).is_success
        assert approve(unpin).is_success
        prefs = http.get("/api/state").json()["preferences"]
        assert prefs["editor"] == "zed" and not prefs["ide_pinned"]


def test_native_view_alias_revisions_survive_duplicate_and_restore(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        run = {"id": "writer", "chat_id": "test", "project_id": None}
        def view(description, layout="board"):
            return record_proposal(store, run, {"tool": "propose_view", "arguments": {
                "name": "Release tasks", "layout": layout, "description": description}})["approval_id"]
        def approve(identifier):
            return http.post(f"/api/approvals/{identifier}/approve", json={})

        assert approve(view("Initial board")).is_success
        old = view("Change columns", "table")
        assert approve(view("Owner's update")).is_success
        assert approve(old).status_code == 409
        assert approve(view("Owner's update")).is_success
        row, = store.items("extension")
        assert row["description"] == "Owner's update" and row["previous_description"] == "Initial board"
        restore = draft(store, run, kind="view", scope="global", name=row["name"], operation="restore")
        assert approve(restore).is_success
        assert store.get("extension", row["id"])["description"] == "Initial board"


@pytest.mark.parametrize(("tool", "legacy", "change"), [
    ("propose_theme", {"name": "Ink", "mode": "dark", "background": "#101010", "accent": "#44aaff"},
     {"theme": "custom", "custom_theme": {"name": "Ink", "mode": "dark", "background": "#101010", "accent": "#44aaff"}}),
    ("propose_ide_shortcut", {"enabled": True, "editor": "pycharm"}, {"ide_pinned": True, "editor": "pycharm"}),
])
def test_flat_legacy_alias_approval_preserves_current_owner_choice(tmp_path, tool, legacy, change):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        row = store.add("approval", kind="workspace_change", tool=tool, value=legacy, status="pending")
        url = f"/api/approvals/{row['id']}/approve"
        assert http.post(url, json={}).status_code == 409
        assert http.patch("/api/preferences", json=change).is_success
        assert http.post(url, json={}).json()["status"] == "approved"


def test_project_action_catalog_preview_scope_and_revocation(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        project = store.add("project", path=str(tmp_path), name="Preview")
        other = store.add("project", path=str(tmp_path / "elsewhere"), name="Other")
        chat = store.add("chat", project_id=project["id"])
        run = store.add("run", project_id=project["id"], chat_id=chat["id"], title="Private title", status="completed")
        reply = store.add("message", chat_id=chat["id"], role="assistant", content="Private reply")
        cfg = {"template":"notebook", "pages":True, "placements":["response"], "reads":["runs","response"],
               "actions":["open_project_diff", "draft_project_review"]}
        catalog = interface_extensions.describe(store, run, {"surface":"actions"})["catalog"]
        assert all(action in catalog for action in cfg["actions"])
        with pytest.raises(Problem):
            interface_extensions.document_config({**cfg, "actions":["run_shell"]})
        identifier = draft(store, run, name="Notes", kind="view", scope="project", config=cfg)
        url = f"/api/approvals/{identifier}/interface-preview"
        assert http.get(url).status_code == 404
        headers = {"sec-fetch-dest":"iframe"}
        preview = http.get(url, headers=headers)
        assert preview.is_success and "sandbox allow-scripts;" in preview.headers["content-security-policy"]
        assert "Review project changes" in preview.text and "draft_project_review" in preview.text
        assert "Private title" not in preview.text and "Private reply" not in preview.text
        assert not store.items("extension")
        assert http.post(f"/api/approvals/{identifier}/approve", json={}).is_success
        assert http.get(url, headers=headers).status_code == 404
        row, = store.items("extension")
        actions = f"/api/extensions/{row['id']}/actions/"
        assert http.get(actions + "open_project_diff", params={"message":reply["id"]}).json() == {"project_id":project["id"]}
        assert http.get(actions + "open_project_diff", params={"project":other["id"]}).status_code == 409
        assert http.get(actions + "open_project_files").status_code == 404
        page_url = f"/api/extensions/{row['id']}/pages"
        saved = http.post(page_url, json={"operation":"create", "title":"Real notes", "markdown":"Keep these."}).json()["page"]
        edit = draft(store, run, name="Notes", kind="view", scope="project", config={**cfg, "actions":["open_project_files"]})
        assert http.post(f"/api/approvals/{edit}/approve", json={}).is_success
        assert http.get(actions + "open_project_diff").status_code == 404
        assert http.post(f"/api/extensions/{row['id']}/restore").is_success
        assert http.get(actions + "open_project_diff").is_success
        assert http.post(page_url, json={"operation":"get", "page_id":saved["id"]}).json()["page"]["markdown"] == "Keep these."
        assert http.patch(f"/api/extensions/{row['id']}", json={"enabled":False}).is_success
        assert http.get(actions + "open_project_diff").status_code == 404


def test_global_view_review_uses_original_reply_project(tmp_path):
    with client(tmp_path) as http:
        store = http.app.state.host.store
        project = store.add("project", path=str(tmp_path), name="Origin")
        chat = store.add("chat", project_id=project["id"])
        reply = store.add("message", chat_id=chat["id"], role="assistant", content="Done")
        row = store.add("extension", enabled=True, project_id=None, kind="view", name="Review",
                        config=interface_extensions.document_config({"html":"<p>Review</p>", "placements":["response"],
                                                                     "actions":["draft_project_review"]}))
        url = f"/api/extensions/{row['id']}/actions/draft_project_review"
        assert http.get(url).json() == {"project_id":None}
        assert http.get(url, params={"message":reply["id"]}).json() == {"project_id":project["id"]}
        assert http.get(url, params={"message":reply["id"], "project":"other"}).status_code == 409
        assert http.get(url, params={"project":"removed"}).status_code == 404
