from test_core_api import Runtime, client, eventually, post


def test_conditional_recall_snapshot_edits_retirement_and_restart(tmp_path):
    data = tmp_path / "state"
    folder = tmp_path / "sdk"
    folder.mkdir()
    with client(data) as http:
        project = post(http, "/projects", {"path": str(folder)})
        note = post(http, "/memories", {"kind":"preference", "content":"Use the copy-editor skill.",
                    "skills":["copy-editor"], "condition":"For writing intended for publication.",
                    "keywords":["blog post","Public announcement"]})
        chat_id = post(http, "/chats", {"project_id":project["id"]})["id"]
        post(http, "/memories", {"project_id":project["id"],"content":"Measure baseline and candidate with a small live benchmark.",
                                  "condition":"When the change is major.", "workflows":["experiment","proactive"]})

    runtime = Runtime()
    with client(data, runtime) as http:
        def turn(prompt):
            run = post(http, f"/chats/{chat_id}/messages", {"content":prompt})["run"]["id"]
            eventually(lambda: http.get("/api/runs/"+run).json()["status"] == "completed")
            entries = http.get("/api/runs/"+run+"/memories").json()
            assert http.get("/api/runs/"+run).json()["memory_snapshot"] == entries
            return run, entries
        original_run, entries = turn("Draft a public-announcement about the SDK.")
        assert [x["id"] for x in entries] == [note["id"]]
        assert entries[0]["revision"] == 1 and entries[0]["condition"] in runtime.prompts[-1]
        assert entries[0]["skills"] == ["copy-editor"]
        assert "small live benchmark" not in runtime.prompts[-1]
        _, entries = turn("Repair a blogging_posts table.")
        assert entries == [] and '"rules": []' in runtime.prompts[-1]
        edit = {"expected_revision":1, "kind":"rule","content":"Run the editorial checklist and copy-editor skill."}
        response = http.patch("/api/memories/"+note["id"],json=edit)
        assert response.json()["revision"] == 2
        assert http.patch("/api/memories/"+note["id"],json=edit).status_code == 409
        updated_run, entries = turn("Write a blog post for tomorrow.")
        assert [(x["kind"], x["content"]) for x in entries] == [("rule", edit["content"])]
        assert http.patch("/api/memories/"+note["id"],json={"active":False,"expected_revision":2}).is_success
        _, entries = turn("Write a second blog post.")
        assert not entries

    with client(data) as http:
        original = http.get(f"/api/runs/{original_run}/memories").json()
        revised = http.get(f"/api/runs/{updated_run}/memories").json()
        assert original[0]["content"] == note["content"] and revised[0]["content"] == edit["content"]
        # Permanent erasure removes the copy of the text retained for old Inspector reports.
        assert http.delete("/api/memories/"+note["id"]).is_success
        erased = http.get(f"/api/runs/{original_run}/memories").json()[0]
        assert erased["deleted"] and note["content"] not in str(erased)


def test_background_writer_and_reviewer_receive_only_matching_scopes(tmp_path):
    from chaathans import artifacts, memory
    from chaathans.host import Host
    from chaathans.store import Store

    store = Store(tmp_path)
    try:
        host = Host(store, Runtime())
        p = store.add("project", name="Search SDK")
        other = store.add("project", name="Notes")
        chat = store.add("chat", project_id=p["id"])
        sensor = store.add("run", chat_id=chat["id"], project_id=p["id"], origin="watch", evidence=[])
        common = dict(chat_id=chat["id"], project_id=p["id"], origin="watch", title="Change the data path",
                      assignment="Assess this change.", source_run_id=sensor["id"])
        exp = store.add("run", **common, experiment=True)
        pr = store.add("run", **common, github_work="pr_review", web_research=False)
        watch = store.add("watch", kind="schedule", project_id=p["id"])
        scheduled = store.add("run", **common, watch_id=watch["id"])
        review = store.add("run", chat_id=chat["id"],project_id=p["id"],origin="review",review_of=pr["id"],
                           review_digest=artifacts.save(store.directory,b"Recorded review inputs"))
        benchmark = "Run a live benchmark and report both timings for major changes."
        repair = "Identify the local fix, test it and use the configured reviewers."
        rust = "Prefer integrations I can review in a familiar language."
        digest = "Include a short digest on scheduled tasks."
        audit = "Verify the writer's claims independently."
        memory.create_memory(store, {"content":benchmark,"workflows":["experiment"],"project_id":p["id"]})
        memory.create_memory(store, {"content":repair,"workflows":["proactive","pull_request"]})
        memory.create_memory(store, {"content":digest,"workflows":["scheduled"]})
        independent = memory.create_memory(store, {"content":audit,"workflows":["review"]})
        assert independent["workflows"] == ["independent_review"]
        store.update("memory", independent["id"], workflows=["review"])  # older persisted selector
        memory.create_memory(store, {"content":rust,"kind":"preference","workflows":["proactive"],
                                     "condition":"When choosing a language for a new integration."})
        memory.create_memory(store, {"content":"Only other repo", "project_id":other["id"]})
        unrelated = store.add("chat", project_id=p["id"])
        memory.create_memory(store, {"content":"Private chat instructions", "chat_id":unrelated["id"]})
        for run, expected in [(exp, {benchmark,rust}), (pr, {repair,rust}), (review, {repair,rust,audit}),
                              (scheduled, {rust,digest})]:
            prompt, _ = host.prompt(run, "new-session", None)
            entries = memory.recalled_memories(store, store.get("run", run["id"]))
            assert {x["content"] for x in entries} == expected
            assert all(x in prompt for x in expected)
        assert len(store.db.execute("SELECT * FROM memory_versions").fetchall()) == 5
        assert all("memory_refs" not in r for r in store.run_summaries())
    finally:
        store.close()


def test_local_pr_policy_requires_pr_workflow_through_partial_edits_and_deduplication(tmp_path):
    with client(tmp_path) as http:
        rule = {"content":"Prepare local fixes after verifying findings.","prepare_pr_fixes":True}
        response = http.post("/api/memories",json=rule)
        assert response.status_code == 422
        rule["workflows"] = ["proactive","pull_request"]
        note = post(http, "/memories", rule)
        assert post(http,"/memories",rule)["id"] == note["id"]
        assert post(http,"/memories",{**rule,"prepare_pr_fixes":False})["id"] != note["id"]
        assert http.patch("/api/memories/"+note["id"],json={"workflows":["experiment"]}).status_code == 422
        assert http.patch("/api/memories/"+note["id"],json={
            "prepare_pr_fixes":False,"workflows":["experiment"],"expected_revision":1,
        }).json()["revision"] == 2


def test_explicit_rule_scope_controls_delivery_even_if_the_text_names_another_scope(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "host", runtime) as http:
        folder = tmp_path / "project"
        folder.mkdir()
        project = post(http, "/projects", {"path": str(folder)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        standalone = post(http, "/chats")
        project_rule = "Count all projects in the dashboard total."
        global_rule = "Capitalize the label 'This Chat' in headings."
        for scope, body in [("project", project_rule), ("global", global_rule)]:
            result = post(http, f"/chats/{chat['id']}/messages", {"content": f"Save this {scope} rule: {body}"})
            saved = http.app.state.host.store.get("memory", result["reply"]["memory_id"])
            assert saved["scope"] == scope
        owner = post(http, f"/chats/{standalone['id']}/messages", {"content": "Describe the dashboard."})["run"]
        eventually(lambda: http.get("/api/runs/" + owner["id"]).json()["status"] == "completed")
        assert global_rule in runtime.prompts[-1] and project_rule not in runtime.prompts[-1]


def test_moved_chat_keeps_rules_after_the_old_project_is_removed_and_reopened(tmp_path):
    data = tmp_path / "host"
    a, b = tmp_path / "alpha", tmp_path / "bravo"
    a.mkdir()
    b.mkdir()
    with client(data) as http:
        old = post(http, "/projects", {"path": str(a)})["id"]
        new = post(http, "/projects", {"path": str(b)})["id"]
        chat = post(http, "/chats", {"project_id": old})["id"]
        saved = post(http, f"/chats/{chat}/messages", {"content":"Save this chat rule: Cite signed files."})
        rule = saved["reply"]["memory_id"]
        http.patch(f"/api/chats/{chat}", json={"project_id":new}).raise_for_status()
        store = http.app.state.host.store
        assert store.get("memory", rule)["project_id"] == new
        repeat = post(http, f"/chats/{chat}/messages", {"content":"Save this chat rule: Cite signed files."})
        assert repeat["reply"]["memory_id"] == rule
        http.delete(f"/api/projects/{old}").raise_for_status()
        assert store.get("memory", rule)["active"]
        # A previous installation could already have hidden a moved chat's rule with its old project.
        store.update("memory", rule, project_id=old, workspace_removed_at="2026-01-01T00:00:00+00:00")

    runtime = Runtime()
    with client(data, runtime) as http:
        store = http.app.state.host.store
        restored = store.get("memory", rule)
        assert restored["project_id"] == new and restored["source_message_id"] == saved["message"]["id"]
        owner = post(http, f"/chats/{chat}/messages", {"content":"Continue the task."})["run"]
        eventually(lambda: http.get("/api/runs/" + owner["id"]).json()["status"] == "completed")
        assert "Cite signed files." in runtime.prompts[-1]


def test_all_active_rules_and_last_forget_reach_resumed_native_chat(tmp_path):
    runtime = Runtime()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats")
        def turn():
            r = post(http, f"/chats/{chat['id']}/messages", {"content":"Continue the task"})["run"]
            eventually(lambda: http.get("/api/runs/"+r["id"]).json()["status"] == "completed")
            return runtime.prompts[-1]
        lengthy = "first " + "example " * 310 + "keep tail"
        rules = [post(http, "/memories", {"chat_id":chat["id"],"content":lengthy})]
        for n in range(23):
            rules.append(post(http, "/memories", {"chat_id":chat["id"],"content":f"project note {n}."}))
        applied = turn()
        assert lengthy in applied and all(rule["content"] in applied for rule in rules)
        assert rules[0]["scope"] == "chat"
        for rule in rules:
            assert http.patch("/api/memories/"+rule["id"],json={"active":False}).is_success
        cleared = turn()
        assert '"rules": []' in cleared and "keep tail" not in cleared
    
def test_personality_inherits_and_overrides_and_updates_resumed_agent(tmp_path):
    runtime = Runtime()
    with client(tmp_path / "service", runtime) as http:
        folder = tmp_path / "project"
        folder.mkdir()
        p = post(http,"/projects",{"path":str(folder)})
        chat = post(http,"/chats",{"project_id":p["id"]})
        def turn():
            r = post(http,"/chats/"+chat["id"]+"/messages",{"content":"Continue the task"})["run"]
            eventually(lambda: http.get("/api/runs/"+r["id"]).json()["status"]=="completed")
            return runtime.prompts[-1]
        http.patch("/api/preferences",json={"personality":"Be concise."}).raise_for_status()
        assert '"personality": "Be concise."' in turn()
        http.patch("/api/projects/"+p["id"],json={"personality":"Explain tradeoffs."}).raise_for_status()
        assert '"personality": "Explain tradeoffs."' in turn()
        http.patch("/api/projects/"+p["id"],json={"personality":None}).raise_for_status()
        assert '"personality": "Be concise."' in turn()


def test_rule_shortcut_routes_scope_from_the_direction_rather_than_the_glossary_text(tmp_path):
    folder = tmp_path / "sdk"
    folder.mkdir()
    with client(tmp_path / "state") as http:
        project = post(http, "/projects", {"path": str(folder)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        examples = [
            ("Always write how to list all projects in this project.", "project"),
            ("Always use the label This Chat in this project.", "project"),
            ('Always use the label "in this chat" in this repository.', "project"),
            ("Remember in this chat to count cases in this project.", "chat"),
            ("Save a global rule: Spell the product name This Chat in this project.", "global"),
        ]
        for text, expected_scope in examples:
            reply = post(http, f"/chats/{chat['id']}/messages", {"content":text})["reply"]
            rule = http.get("/api/memories/"+reply["memory_id"]).json()
            assert rule["scope"] == expected_scope
            assert rule["project_id"] == (None if expected_scope == "global" else project["id"])
            assert rule["chat_id"] == (chat["id"] if expected_scope == "chat" else None)


def test_shortcut_receipts_are_revision_bound_and_implicit_credentials_are_ignored(tmp_path):
    folder = tmp_path / "repo"
    folder.mkdir()
    with client(tmp_path / "state") as http:
        project = post(http, "/projects", {"path": str(folder)})
        chat = post(http, "/chats", {"project_id": project["id"]})
        endpoint = f"/chats/{chat['id']}/messages"
        for text, source in [
            ("Always use  stable labels in this project.", "Learned from your feedback"),
            ("Save a project rule: Capture exits.", "Explicit instruction in chat"),
        ]:
            turn = post(http, endpoint, {"content": text})
            receipt = turn["reply"]
            path = "/api/memories/" + receipt["memory_id"]
            rule = http.get(path).json()
            assert rule["source"] == source and rule["source_message_id"] == turn["message"]["id"]
            assert receipt["memory_saved_revision"] == rule["revision"] == 1
            if source == "Learned from your feedback":
                assert rule["content"] == text
            http.patch(path,json={"content":"Later owner change."}).raise_for_status()
            stale = http.patch(path, json={"active":False, "expected_revision":receipt["memory_saved_revision"]})
            assert stale.status_code == 409 and http.get(path).json()["active"]
        # The fast path should let the task agent handle this message without storing its credential.
        synthetic = "sk-" + "x" * 32
        turn = post(http, endpoint, {"content":f"Always use {synthetic} in this project."})
        assert "memory_id" not in (turn.get("reply") or {})
        eventually(lambda: http.get("/api/runs/"+turn["run"]["id"]).json()["status"] == "completed")
        assert synthetic not in str(http.get("/api/memories").json())
