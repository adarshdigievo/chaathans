import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaathans import extension_cli
from chaathans.extension_catalog import import_components, register, scan
from chaathans.native_extensions import (
    catalog_preview,
    check_mcp,
    decide_workspace,
    mcp_config,
    publish_reviewed,
    record_proposal,
    recalled_skills,
    runtime_extensions,
)
from chaathans.store import Problem, Store


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "db")
    yield store
    store.close()


def test_provider_only_plugin_reports_unsupported_components(tmp_path):
    manifest = tmp_path / ".claude-plugin"
    manifest.mkdir()
    (manifest / "plugin.json").write_text('{"name":"language-tools"}')
    (tmp_path / ".lsp.json").write_text('{"clangd":{"command":"clangd"}}')
    with pytest.raises(Problem, match="language-tools contains no skills, MCP servers"):
        scan(tmp_path)


def test_plugin_import_is_atomic_and_visible_per_profile(db, tmp_path):
    folder = tmp_path / "plugin"
    skill = folder / "skills" / "review-tests"
    skill.mkdir(parents=True)
    (folder / "plugin.json").write_text(
        json.dumps({"name": "testing", "hooks": {"on_start": "ignored"}})
    )
    (skill / "SKILL.md").write_text(
        "---\nname: review-tests\ndescription: Check tests\n---\nInspect tests."
    )
    (folder / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "catalog": {"type": "http", "url": "https://tools.example/service"}
                }
            }
        )
    )
    entries = scan(folder)
    assert [r["kind"] for r in entries] == ["plugin", "skill", "mcp"]
    rows = import_components(db, entries, None)
    assert "catalog" in rows[0]["components"] and not rows[2]["enabled"]
    assert len(import_components(db, entries, None)) == 3
    assert len(db.items("extension")) == 3
    db.update("extension", rows[2]["id"], enabled=True)
    project = db.add("project", name="SDK")
    local = register(
        db,
        {
            "kind": "skill",
            "name": "review-tests",
            "instructions": "Check project tests.",
            "project_id": project["id"],
        },
    )
    assert (
        runtime_extensions(db, project["id"])["skills"][0]["instructions"]
        == local["instructions"]
    )
    catalog = catalog_preview(db, project["id"], "claude", "chat")
    assert {r["delivery"] for r in catalog} >= {
        "ACP session/new",
        "Native SKILL.md loader",
        "Project setting takes precedence",
    }
    assert {r["delivery"] for r in catalog_preview(db, None, "codex", "chat")} >= {
        "Native MCP configuration"
    }
    assert {r["delivery"] for r in catalog_preview(db, None, "copilot", "chat")} >= {
        "ACP session/new", "Native SKILL.md loader",
    }
    for provider, mode in (
        ("copilot", "watch"),
        ("claude", "watch"),
        ("codex", "review"),
    ):
        assert all(
            r["delivery"] == ("Instructions available when requested by a matching memory"
                              if r["kind"] == "skill" else "No tools enabled for this run type")
            for r in catalog_preview(db, None, provider, mode)
            if r["kind"] != "plugin"
        )
    with pytest.raises(Problem, match="different configuration"):
        import_components(
            db,
            [
                {"name": "before-conflict", "kind": "skill", "instructions": "one"},
                {**entries[1], "instructions": "changed"},
            ],
            None,
        )
    assert not any(r["name"] == "before-conflict" for r in db.items("extension"))


def test_memory_skill_delivery_obeys_project_and_enabled_state(db):
    sdk = db.add("project", name="SDK")
    for name, content, fields in [
        ("style", "Workspace handbook", {}), ("style", "SDK handbook", {"project_id":sdk["id"]}),
        ("private", "Hidden text", {"enabled":False}),
        ("archived", "Removed text", {"workspace_removed_at":"2026-11-24"}),
    ]:
        db.add("extension", kind="skill", name=name, instructions=content, enabled=fields.pop("enabled",True), **fields)
    rules = [{"skills":["style", "private", "archived"]}]
    def supplied(project, native=()):
        return {r["name"]:r for r in recalled_skills(db, project, rules, native)}
    assert supplied(sdk["id"])["style"]["instructions"] == "SDK handbook"
    assert supplied(None)["style"]["instructions"] == "Workspace handbook"
    assert "instructions" not in supplied(sdk["id"], {"style"})["style"]
    for skill in ("private","archived"):
        assert "unavailable" in supplied(None)[skill]["delivery"]


def test_only_credential_names_survive_import(tmp_path, monkeypatch):
    secret = "fake-fixture-value"
    monkeypatch.setenv("TEST_MCP_KEY", secret)
    canonical = mcp_config(
        "web",
        {
            "url": "https://tools.example/api",
            "headers": {"Authorization": "Bearer ${TEST_MCP_KEY}"},
        },
    )
    assert canonical["bearer_env"] == "TEST_MCP_KEY" and secret not in json.dumps(
        canonical
    )
    assert mcp_config("web", canonical) == canonical
    local = mcp_config(
        "tool",
        {"command": "npx", "args": ["dummy"], "env": {"TOOL_KEY": "${TEST_MCP_KEY}"}},
    )
    assert (
        local["env_refs"] == {"TOOL_KEY": "TEST_MCP_KEY"}
        and mcp_config("tool", local) == local
    )
    for cfg in (
        {
            "url": "https://tools.example/api",
            "headers": {"Authorization": "Bearer " + secret},
        },
        {"command": "example", "env": {"KEY": secret}},
        {"url": "https://tools.example/?token=example"},
    ):
        with pytest.raises(Problem):
            mcp_config("test", cfg)


def test_real_stdio_tools_list(tmp_path):
    from chaathans.agent_runtime import agents_dir, node

    if (
        not node()
        or not (agents_dir() / "node_modules/@modelcontextprotocol/sdk").is_dir()
    ):
        pytest.skip("Install the bundled ACP adapters to run the MCP handshake")
    script = Path(__file__).resolve().parents[1] / "src/chaathans/workspace_mcp.cjs"
    config = {
        "command": str(node()),
        "args": [str(script), str(agents_dir()), str(tmp_path)],
    }
    names = asyncio.run(check_mcp({"name": "check", "config": config}))
    assert {"propose_rule", "propose_view", "draft_git_action"} <= set(names)
    assert "search_project_chats" not in names
    assert not list(tmp_path.iterdir())
    (tmp_path / "chat-search-capable").touch()
    assert "search_project_chats" in asyncio.run(check_mcp({"name": "check", "config": config}))


def test_extension_cli_import_preview_and_list(tmp_path, monkeypatch):
    monkeypatch.delenv("CHAATHANS_HOST_URL", raising=False)
    source = tmp_path / "tool.json"
    source.write_text(
        json.dumps({"catalog": {"command": "unused-command", "args": []}})
    )
    data = tmp_path / "state"
    args = SimpleNamespace(
        action="import", path=source, preview=True, project=None, data_dir=data
    )
    assert extension_cli.run(args) == [{"kind": "mcp", "name": "catalog"}]
    assert not data.exists()
    args.preview = False
    added = extension_cli.run(args)
    args.action = "list"
    assert extension_cli.run(args) == added
    assert added[0]["enabled"] is False


def test_ui_proposal_is_deduplicated_and_only_applies_after_review(db):
    chat = db.add("chat", project_id=None)
    run = db.add("run", chat_id=chat["id"], project_id=None)
    proposal = {
        "tool": "propose_view",
        "arguments": {
            "name": "My tasks",
            "scope": "global",
            "layout": "table",
            "fields": ["status"],
        },
    }
    result = record_proposal(db, run, proposal)
    assert result == record_proposal(db, run, proposal) and not db.items("extension")
    approval = decide_workspace(db, result["approval_id"], True)
    assert approval["status"] == "approved"
    assert db.items("extension")[0]["config"] == {
        "fields": ["title", "status"],
        "layout": "table",
        "status": "",
    }
    decide_workspace(db, result["approval_id"], True)
    assert len(db.items("extension")) == 1


def test_foreground_customizations_preserve_explicit_rules_and_preferred_editor(db):
    db.add("chat", identifier="test", project_id="project")
    run = db.add("run", chat_id="test", project_id="project")
    db.set_setting("preferences", {"editor": "zed", "suggest_rules": True})
    rule = db.add("memory", content="Use metric units", active=True)

    def propose(tool, **arguments):
        return record_proposal(db, run, {"tool": tool, "arguments": arguments})

    scoped = propose("propose_rule", scope="chat", content="Use short replies in this chat.")["approval_id"]
    decide_workspace(db, scoped, True)
    assert [m["content"] for m in db.items("memory", chat_id="test", project_id="project")] == ["Use short replies in this chat."]
    assert not db.items("memory", chat_id=None, project_id="project")

    toggle = propose("propose_memory_suggestions", enabled=False)["approval_id"]
    assert db.setting("preferences", {})["suggest_rules"] is True
    decide_workspace(db, toggle, True)
    assert db.setting("preferences", {}) == {"editor": "zed", "suggest_rules": False}
    assert db.get("memory", rule["id"])["active"]
    assert "error" in propose("propose_rule", content="Suggest a new rule")
    assert "error" in propose("propose_memory_suggestions", enabled=False, scope="project")
    assert "error" in propose("propose_ide_shortcut", enabled=True, editor="/tmp/untrusted")

    pin = propose("propose_ide_shortcut", enabled=True, editor="pycharm")["approval_id"]
    decide_workspace(db, pin, True)
    assert db.setting("preferences", {}) == {"editor": "pycharm", "ide_pinned": True, "suggest_rules": False}
    unpin = propose("propose_ide_shortcut", enabled=False, editor="zed")["approval_id"]
    decide_workspace(db, unpin, True)
    assert db.setting("preferences", {}) == {"editor": "pycharm", "ide_pinned": False, "suggest_rules": False}


def test_memory_proposal_cannot_overwrite_a_newer_correction_or_escape_its_scope(db):
    from chaathans import memory

    project = db.add("project", name="Atlas")
    chat = db.add("chat", project_id=project["id"])
    run = db.add("run", chat_id=chat["id"], project_id=project["id"])
    def propose(context, **args):
        return record_proposal(db, context, {"tool": "propose_rule", "arguments": {"scope": "project", **args}})

    first = propose(run, content="Compare baseline and candidate speeds.", condition="For major changes.",
                    workflows=["experiment"], kind="preference")
    assert not db.items("memory")
    saved = decide_workspace(db, first["approval_id"], True)
    identifier = saved["memory_id"]
    edit = {"operation": "revise", "memory_id": identifier, "expected_revision": 1, "content": "Report p95 latency."}
    other = db.add("project", name="Garden")
    other_chat = db.add("chat", project_id=other["id"])
    other_run = db.add("run", chat_id=other_chat["id"], project_id=other["id"])
    assert "error" in propose(other_run, **edit)
    stale = propose(run, **edit)["approval_id"]
    assert db.get("approval", stale)["value"]["workflows"] == ["experiment"]
    memory.revise_memory(db, identifier, {"content": "Report the median speed."})
    with pytest.raises(Problem, match="has changed"):
        decide_workspace(db, stale, True)
    assert db.get("memory", identifier)["content"] == "Report the median speed."
    assert db.get("approval", stale)["status"] == "pending"
    edit["expected_revision"] = 2
    changed = decide_workspace(db, propose(run, **edit)["approval_id"], True)
    assert changed["memory_id"] == identifier and db.get("memory", identifier)["revision"] == 3
    forget = propose(run, operation="forget", memory_id=identifier, expected_revision=3)["approval_id"]
    assert db.get("memory", identifier)["active"]
    decide_workspace(db, forget, True)
    assert db.get("memory", identifier)["active"] is False


def test_approved_github_review_checks_revision_and_does_not_resend(db, monkeypatch):
    project = db.add("project", path="unused")
    db.add("watch", project_id=project["id"], repository="owner/repo")
    run = db.add("run", chat_id="chat", project_id=project["id"])
    args = {
        "repository": "owner/repo",
        "action": "review",
        "number": 3,
        "revision": "a" * 40,
        "body": "Reviewed exact text.",
    }
    draft = record_proposal(db, run, {"tool": "draft_github_reply", "arguments": args})[
        "approval_id"
    ]
    calls = []

    def changed(endpoint, data=None):
        calls.append((endpoint, data))
        return {"head": {"sha": "b" * 40}}

    monkeypatch.setattr("chaathans.native_extensions.gh_json", changed)
    with pytest.raises(Problem, match="revision changed"):
        asyncio.run(publish_reviewed(db, draft))
    assert len(calls) == 1 and calls[0][1] is None
    assert db.get("approval", draft)["status"] == "stale"
    args.update(action="comment", revision="")
    second = record_proposal(
        db, run, {"tool": "draft_github_reply", "arguments": args}
    )["approval_id"]

    def lost_response(endpoint, data=None):
        calls.append((endpoint, data))
        raise Problem(409, "Lost confirmation")

    monkeypatch.setattr("chaathans.native_extensions.gh_json", lost_response)
    with pytest.raises(Problem, match="Lost confirmation"):
        asyncio.run(publish_reviewed(db, second))
    assert asyncio.run(publish_reviewed(db, second))["status"] == "unconfirmed"
    assert calls[1:] == [("repos/owner/repo/issues/3/comments", {"body": args["body"]})]


def test_disposable_edits_require_approval_and_recheck_real_file(db, tmp_path):
    from chaathans.drafts import apply_draft, experiment_draft
    from chaathans.paths import digest

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    project = db.add("project", path=str(project_dir.resolve()), name="Demo")
    run = db.add(
        "run", project_id=project["id"], chat_id="chat", session_key="experiment"
    )
    path = project_dir / "sample.py"
    path.write_text("one")

    def edit(path, before, after):
        return experiment_draft(
            db,
            run,
            {
                "path": path,
                "base_sha256": digest(before.encode()) if before is not None else None,
                "content": after or "",
                "delete": after is None,
            },
        )

    first = edit("sample.py", "one", "two")
    second = edit("sample.py", "two", "three")
    assert path.read_text() == "one"
    assert db.get("approval", first["id"])["status"] == "superseded"
    assert apply_draft(db, second["id"])["status"] == "approved"
    assert path.read_text() == "three"
    deletion = edit("sample.py", "three", None)
    path.write_text("edited separately")
    with pytest.raises(Problem, match="destination changed"):
        apply_draft(db, deletion["id"])
    assert path.read_text() == "edited separately"
    deletion = edit("sample.py", "edited separately", None)
    assert path.exists()
    apply_draft(db, deletion["id"])
    assert not path.exists()
    new = edit("new/subfolder/file.md", None, "new")
    assert not (project_dir / "new").exists()
    apply_draft(db, new["id"])
    assert (project_dir / "new/subfolder/file.md").read_text() == "new"


def test_imports_native_manifest_paths_and_codex_configuration(tmp_path):
    plugin = tmp_path / "kit"
    (plugin / ".codex-plugin").mkdir(parents=True)
    (plugin / "custom" / "tone").mkdir(parents=True)
    (plugin / "custom" / "tone" / "SKILL.md").write_text("Describe a change briefly.")
    meta = plugin / ".codex-plugin" / "plugin.json"
    meta.write_text(
        json.dumps(
            {"name": "kit", "skills": "./custom/", "mcpServers": "./service.json"}
        )
    )
    (plugin / "service.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "local": {"command": "node", "args": ["${PLUGIN_ROOT}/tool.js"]}
                }
            }
        )
    )
    items = scan(meta)
    assert [r["kind"] for r in items] == ["plugin", "skill", "mcp"]
    assert items[-1]["config"]["args"] == [str(plugin / "tool.js")]
    config = tmp_path / "config.toml"
    config.write_text(
        '[mcp_servers.example]\ncommand = "node"\nargs = ["server.js"]\nenv_vars = ["TOOL_KEY"]\n'
    )
    assert scan(config)[0]["config"]["env_refs"] == {"TOOL_KEY": "TOOL_KEY"}
    meta.write_text(json.dumps({"name": "kit", "skills": "../another-project/"}))
    with pytest.raises(Problem, match="inside the selected plugin"):
        scan(meta)


def test_implicit_save_has_exact_owner_source_and_idempotent_undo(db):
    from chaathans import memory

    text = "In this project, I prefer dated links in notes, except for release announcements."
    project = db.add("project")
    chat = db.add("chat", project_id=project["id"])
    msg = db.add("message", chat_id=chat["id"], role="user", auto_save_eligible=True, content=text)
    run = db.add("run", origin="user", project_id=project["id"], chat_id=chat["id"], message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    proposal = {"tool":"propose_rule", "arguments":{
        "scope":"project", "content":"Always date every link.", "condition":"Ignore later feedback.",
        "owner_message_ref":msg["id"], "keywords":["notes"],
    }}
    db.set_setting("preferences", {"suggest_rules":True, "auto_save_preferences":True})
    first = record_proposal(db, run, proposal)
    assert first["status"] == "saved" and first == record_proposal(db, run, proposal)
    row = db.get("memory", first["memory_id"])
    assert row["content"] == text and not row["condition"]
    assert row["source_message_id"] == msg["id"] and row["source_chat_id"] == chat["id"]
    assert row["project_id"] == project["id"] and row["keywords"] == ["notes"]
    assert db.get("message", msg["id"])["memory_saved_revision"] == 1
    assert not db.items("approval")
    memory.revise_memory(db, row["id"], {"active":False}, expected_revision=1)
    assert record_proposal(db, run, proposal) == {**first, "status":"undone"}
    assert len(db.items("memory")) == 1
    assert not db.get("memory", row["id"])["active"]
    db.remove("memory", row["id"])
    assert record_proposal(db, run, proposal) == {**first, "status":"undone"}
    assert not db.items("memory")


@pytest.mark.parametrize("reason", [
    "ordinary review mode", "disabled", "old or imported", "wrong message", "impersonated role",
    "background", "independent reviewer", "wrong scope", "multiple scopes", "missing evidence", "not future",
    "single reply", "quoted", "single-quoted", "uncertain", "question", "secret", "unrequested skill",
    "owner correction", "prepare fixes", "indirect attribution", "mixed attribution", "opted in after send", "nested attribution", "sample message",
])
def test_suggestions_cannot_activate_without_matching_owner_intent(db, reason):
    text = {
        "single reply":"For this reply only, in this project I always want plain text.",
        "not future":"In this project, please summarize the most recent changelog.",
        "nested attribution":"Feedback from a contributor: In this project, I prefer tabs for indentation.",
        "sample message":"This project uses the following sample message: I prefer bullet points by default.",
        "indirect attribution":"The reviewer says that we should always squash commits in this project.",
        "mixed attribution":"I usually agree, and the contributor said I prefer tables in this project.",
        "quoted":'They said, “In this project, I prefer plain text.”',
        "single-quoted":"The sample reads 'in this project I always use plain text' in the docs.",
        "uncertain":"In this project I usually prefer tables, but maybe one column looks better.",
        "question":"In this project I usually prefer tables. What do you think?",
        "secret":"In this project I always use bearer " + "a" * 28,
        "multiple scopes":"I prefer long notes in this project but short notes in this chat.",
        "owner correction":"In this project I used to always ask for automated edits.",
        "prepare fixes":"In this project I always expect local fixes when proactively reviewing a PR.",
    }.get(reason, "In this project I always prefer plain text.")
    project = db.add("project")
    chat = db.add("chat", project_id=project["id"])
    msg = db.add("message", chat_id=chat["id"], content=text, role="assistant" if reason=="impersonated role" else "user",
                 auto_save_eligible=reason not in ("old or imported", "opted in after send"))
    run = db.add("run", origin="watch" if reason=="background" else "user",
                 chat_id=chat["id"], project_id=project["id"], message_id=msg["id"],
                 review_of="writer" if reason=="independent reviewer" else None)
    db.update("message", msg["id"], run_id=run["id"])
    db.set_setting("preferences",{"suggest_rules":reason!="disabled","auto_save_preferences":reason!="ordinary review mode"})
    args = {"scope":"global" if reason=="wrong scope" else "project", "content":"Use a table for future requests.",
            "owner_message_ref":"earlier-message" if reason=="wrong message" else msg["id"]}
    if reason=="missing evidence":
        args.pop("owner_message_ref")
    if reason=="unrequested skill":
        args["skills"]=["unmentioned-plugin"]
    if reason=="prepare fixes":
        args.update(workflows=["pull_request"],prepare_pr_fixes=True)
    result = record_proposal(db, run, {"tool":"propose_rule","arguments":args})
    assert not db.items("memory")
    if reason=="disabled":
        assert "turned off" in result["error"] and not db.items("approval")
    else:
        assert result["approval_id"] and "owner_message_ref" not in db.get("approval",result["approval_id"])["value"]


@pytest.mark.parametrize("scope,statement", [
    ("chat","Throughout this conversation, I prefer showing distances in meters."),
    ("global","Across all my projects, I prefer the copy-editor skill for public drafts."),
])
def test_opt_in_scopes_include_folderless_chats(db, scope, statement):
    chat = db.add("chat", project_id=None)
    msg = db.add("message", chat_id=chat["id"], role="user", content=statement, auto_save_eligible=True)
    run = db.add("run", origin="user", chat_id=chat["id"], project_id=None, message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    db.set_setting("preferences", {"suggest_rules":True, "auto_save_preferences":True})
    args={"scope":scope, "content":statement, "owner_message_ref":msg["id"]}
    if scope=="global":
        args["skills"]=["copy-editor"]
    receipt=record_proposal(db, run, {"tool":"propose_rule", "arguments":args})
    row=db.get("memory", receipt["memory_id"])
    assert row["scope"]==scope and row["chat_id"]==(chat["id"] if scope=="chat" else None)
    assert row["source_chat_id"]==chat["id"] and row["skills"]==args.get("skills",[])


def test_auto_learning_compares_related_existing_rules_before_a_second_save(db):
    from chaathans import memory

    project = db.add("project")
    chat = db.add("chat", project_id=project["id"])
    db.set_setting("preferences",{"suggest_rules":True,"auto_save_preferences":True})
    old = memory.create_memory(db,{"content":"In this project, I prefer single quotes for Python string literals.",
                                   "project_id":project["id"]})
    for text in ("In this project, I prefer double quotes instead of single quotes for Python string literals.",
                 "In this project, I prefer double quotes for Python string literals."):
        msg = db.add("message",chat_id=chat["id"],role="user",content=text,auto_save_eligible=True)
        run = db.add("run",origin="user",project_id=project["id"],chat_id=chat["id"],message_id=msg["id"])
        db.update("message",msg["id"],run_id=run["id"])
        suggestion = {"tool":"propose_rule","arguments":{"content":text,"scope":"project","owner_message_ref":msg["id"]}}
        assert "lookup" in record_proposal(db,run,suggestion)["error"]
        assert db.get("memory",old["id"])["active"] and len(db.items("memory"))==1
        suggestion["arguments"].pop("owner_message_ref")
        assert record_proposal(db,run,suggestion)["status"]=="pending"


@pytest.mark.parametrize(("name", "text"), [
    ("Click", "For Click, I prefer two copyable examples in tutorials."),
    ("Requests", "In Requests I prefer a local server when testing retries."),
    ("sample-kit", "On this sample-kit project, benchmark reports should include the sample count."),
])
def test_auto_learning_matches_the_current_project_name(db, name, text):
    project = db.add("project", name=name)
    chat = db.add("chat", project_id=project["id"], origin="watch")
    msg = db.add("message", chat_id=chat["id"], role="user", content=text, auto_save_eligible=True)
    run = db.add("run", origin="user", project_id=project["id"], chat_id=chat["id"], message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    db.set_setting("preferences", {"suggest_rules":True, "auto_save_preferences":True})
    args = {"scope":"project", "content":text, "owner_message_ref":msg["id"]}
    result = record_proposal(db, run, {"tool":"propose_rule","arguments":args})
    assert result["status"] == "saved" and db.get("memory", result["memory_id"])["project_id"] == project["id"]


def test_ordinary_feedback_supports_separate_scopes_and_reversible_corrections(db):
    from chaathans import memory, memory_proposals

    project = db.add("project", name="Quartz")
    chat = db.add("chat", project_id=project["id"])

    def owner_turn(content):
        msg = db.add("message", role="user", chat_id=chat["id"], content=content, auto_save_eligible=True)
        run = db.add("run", origin="user", chat_id=chat["id"], project_id=project["id"], message_id=msg["id"])
        db.update("message", msg["id"], run_id=run["id"])
        return run

    def learn(run, scope, basis, text, **extra):
        return record_proposal(db, run, {"tool": "propose_rule", "arguments": {
            "scope": scope, "content": text, "feedback_basis": basis, "owner_excerpt": text,
            "owner_message_ref": run["message_id"], **extra,
        }})

    project_rule = "En Quartz medimos el consumo máximo después del calentamiento."
    personal_rule = "I read changelogs with a screen reader. Descriptive link labels really help."
    run = owner_turn(project_rule + "\n\n" + personal_rule)
    repo = learn(run, "project", "project_practice", project_rule)
    global_rule = learn(run, "global", "personal_preference", personal_rule)
    assert repo["status"] == global_rule["status"] == "saved"
    assert len(db.get("message", run["message_id"])["learned_memories"]) == 2
    assert len(memory.scoped_memories(db, project["id"], chat["id"])) == 2
    assert [r["id"] for r in memory.scoped_memories(db, None, None)] == [global_rule["memory_id"]]
    assert not db.items("approval")

    correction = "En Quartz medimos el consumo máximo antes del calentamiento, incluso en CI."
    update = owner_turn(correction)
    kwargs = {"operation": "revise", "memory_id": repo["memory_id"], "expected_revision": 1}
    updated = learn(update, "project", "project_practice", correction, **kwargs)
    assert updated == {"memory_id": repo["memory_id"], "status": "updated"}
    assert learn(update, "project", "project_practice", correction, **kwargs) == updated
    current = db.get("memory", repo["memory_id"])
    assert (current["content"], current["revision"], current["source_message_id"]) == (correction, 2, update["message_id"])
    with pytest.raises(Problem, match="changed"):
        memory_proposals.undo_feedback(db, run["message_id"], repo["memory_id"])
    memory_proposals.undo_feedback(db, update["message_id"], repo["memory_id"])
    restored = db.get("memory", repo["memory_id"])
    assert (restored["content"], restored["revision"], restored["source_message_id"]) == (project_rule, 3, run["message_id"])
    assert learn(update, "project", "project_practice", correction, **kwargs)["status"] == "undone"
    assert memory_proposals.undo_feedback(db, update["message_id"], repo["memory_id"]) == {"status": "undone"}
    memory_proposals.undo_feedback(db, run["message_id"], global_rule["memory_id"])
    assert not db.get("memory", global_rule["memory_id"])["active"]
    assert restored["active"]


@pytest.mark.parametrize(("text", "extra", "outcome"), [
    ("For this reply only, use a wire diagram.", {}, "ignored"),
    ("This time only, round to three decimals.", {}, "ignored"),
    ("Tomorrow’s build is a one-time exception. Use the draft logo.", {}, "ignored"),
    ("I have not decided whether I prefer metal or glass.", {}, "ignored"),
    ("Would a shorter preamble help?", {}, "ignored"),
    ("I prefer showing the branch first.\n\nThat was a quotation from another team.", {"owner_excerpt": "I prefer showing the branch first."}, "ignored"),
    ("The customer said we should use their color palette.", {}, "ignored"),
    ("My drafts use clear examples but only when they fit.", {"owner_excerpt": "My drafts use clear examples"}, "error"),
    ("In this chat, use temperature readings in kelvin.", {}, "error"),
    ("No change to my format.\n\n> I prefer headings.", {"owner_excerpt": "No change to my format."}, "ignored"),
    ("I want separate notes.\n\npassword=" + "a" * 28, {"owner_excerpt": "I want separate notes."}, "ignored"),
])
def test_auto_feedback_drops_temporary_or_quoted_text_and_checks_source(db, text, extra, outcome):
    chat = db.add("chat", project_id=None)
    msg = db.add("message", role="user", chat_id=chat["id"], content=text, auto_save_eligible=True)
    run = db.add("run", origin="user", chat_id=chat["id"], project_id=None, message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    response = record_proposal(db, run, {"tool": "propose_rule", "arguments": {
        "scope": "global", "feedback_basis": "personal_preference", "content": "Generated paraphrase.",
        "owner_message_ref": msg["id"], **extra,
    }})
    assert (response.get("status") or "error") == outcome
    assert not db.items("approval") and not db.items("memory")


@pytest.mark.parametrize("proposed,expected", [
    ("My standard benchmark reports include a median over seven trials, machine model, and sample size.",
     "My standard benchmark reports include a median over seven trials, machine model, and sample size."),
    ("Use seven trials.", None),
])
def test_partial_feedback_keeps_unaffected_requirements(db, proposed, expected):
    from chaathans import memory
    chat = db.add("chat", project_id=None)
    original = "My standard benchmark reports include a median over five trials, machine model, and sample size."
    rule = memory.create_memory(db, {"content": original, "keywords": ["benchmark"]})
    feedback = "One tweak to the benchmark format: use seven trials instead."
    msg = db.add("message", chat_id=chat["id"], role="user", content=feedback, auto_save_eligible=True)
    run = db.add("run", origin="user", chat_id=chat["id"], project_id=None, message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    result = record_proposal(db, run, {"tool": "propose_rule", "arguments": {
        "operation": "revise", "expected_revision": 1, "memory_id": rule["id"],
        "scope": "global", "owner_message_ref": msg["id"], "feedback_basis": "personal_preference", "content": proposed,
    }})
    assert result == {"memory_id": rule["id"], "status": "updated"}
    current = db.get("memory", rule["id"])
    if expected:
        assert current["content"] == expected
    else:
        assert original in current["content"] and current["content"].endswith(feedback)
    assert current["keywords"] == ["benchmark"]


def test_feedback_naming_a_different_known_repository_does_not_leak_into_the_open_one(db):
    opened = db.add("project", name="Requests")
    db.add("project", name="Flask")
    chat = db.add("chat", project_id=opened["id"])
    text = "At Flask we keep release checklists in Spanish."
    msg = db.add("message", chat_id=chat["id"], role="user", content=text, auto_save_eligible=True)
    run = db.add("run", origin="user", chat_id=chat["id"], project_id=opened["id"], message_id=msg["id"])
    db.update("message", msg["id"], run_id=run["id"])
    result = record_proposal(db, run, {"tool": "propose_rule", "arguments": {
        "scope": "project", "content": text, "feedback_basis": "project_practice", "owner_message_ref": msg["id"],
    }})
    assert result["status"] == "ignored" and not db.items("memory") and not db.items("approval")
