import asyncio

from test_core_api import Runtime, client, eventually, post, project


class PeerRuntime(Runtime):
    def providers(self):
        return [
            {"id": p, "available": True, "review": True} for p in ("writer", "reader")
        ]

    async def run_agent(self, *, provider, emit, prompt, review, **kwargs):
        await emit(
            {"type": "session", "session_id": provider + "-session", "steering": False}
        )
        if provider == "reader":
            assert review and "inspect docs" in prompt
            denied = await emit(
                {
                    "type": "helper_request",
                    "arguments": {"profile": "Docs", "question": "delegate again"},
                }
            )
            assert "error" in denied
            text = "Source evidence. " * 20 + "The example uses UTC."
        else:
            params = {
                "type": "helper_request",
                "arguments": {"profile": "Docs", "question": "inspect docs"},
            }
            results = await asyncio.gather(emit(params), emit(params))
            assert results[0]["run_id"] == results[1]["run_id"]
            assert all(result["status"] == "completed" for result in results)
            text = "Peer result: " + results[0]["result"]
        await emit({"type": "delta", "text": text})
        return {
            "text": text,
            "session_id": provider + "-session",
            "stop_reason": "end_turn",
        }


def test_writer_receives_live_helper_answer_in_its_turn(tmp_path):
    with client(tmp_path / "data", PeerRuntime()) as h:
        p = project(h, tmp_path)
        h.patch(
            "/api/preferences",
            json={
                "provider": "writer",
                "reviewer_profiles": [
                    {"name": "Docs", "provider": "reader", "automatic": False}
                ],
            },
        ).raise_for_status()
        chat = post(h, "/chats", {"project_id": p["id"]})
        parent = post(
            h,
            f"/chats/{chat['id']}/messages",
            {"content": "Read the documentation with a peer."},
        )["run"]
        eventually(
            lambda: h.get("/api/runs/" + parent["id"]).json()["status"] == "completed"
        )
        result = h.get("/api/chats/" + chat["id"]).json()["runs"]
        assert len(result) == 2
        assert (
            result[1]["origin"] == "helper" and result[1]["helper_of"] == parent["id"]
        )
        assert "The example uses UTC." in h.get("/api/chats/"+chat["id"]).json()["messages"][-1]["content"]


def test_writer_can_fan_out_to_two_peers_in_one_native_tool_call(tmp_path):
    class TwoReaders(PeerRuntime):
        async def run_agent(self, *, provider, emit, prompt, model=None, **kwargs):
            if provider == "writer":
                self.started = set()
                self.both_running = asyncio.Event()
                request = {"requests": [
                    {"profile": "A", "question": "inspect docs for scope"},
                    {"profile": "B", "question": "inspect docs for evidence"},
                ]}
                result = await emit({"type": "helper_request", "arguments": request})
                answers = result["results"]
                assert [item["profile"] for item in answers] == ["A", "B"]
                assert all(item["status"] == "completed" for item in answers)
                text = " / ".join(item["result"] for item in answers)
            else:
                self.started.add(model)
                if self.started == {"one", "two"}:
                    self.both_running.set()
                await asyncio.wait_for(self.both_running.wait(), 5)
                text = "Read by " + model
            await emit({"type": "delta", "text": text})
            return {"text": text, "session_id": model or "writer", "stop_reason": "end_turn"}

    with client(tmp_path / "data", TwoReaders()) as http:
        repo = project(http, tmp_path)
        http.patch("/api/preferences", json={
            "provider": "writer",
            "reviewer_profiles": [
                {"name": "A", "provider": "reader", "model": "one", "automatic": False},
                {"name": "B", "provider": "reader", "model": "two", "automatic": False},
            ],
        }).raise_for_status()
        chat = post(http, "/chats", {"project_id": repo["id"]})
        parent = post(http, f"/chats/{chat['id']}/messages", {"content": "Ask both peers."})["run"]
        eventually(lambda: http.get("/api/runs/" + parent["id"]).json()["status"] == "completed")
        detail = http.get("/api/chats/" + chat["id"]).json()
        assert len([r for r in detail["runs"] if r.get("helper_of") == parent["id"]]) == 2
        assert detail["messages"][-1]["content"] == "Read by one / Read by two"


def test_busy_peer_can_start_later_and_fourth_assignment_can_still_be_polled(tmp_path):
    from types import SimpleNamespace
    from chaathans import peers
    from chaathans.store import Store

    store = Store(tmp_path)
    try:
        writer = store.add("run", origin="user", chat_id="chat", status="running")
        profile = {"name": "Docs", "provider": "reader"}
        host = SimpleNamespace(
            store=store, draining=False,
            active={writer["id"]: True, "other": True, "another": True},
            cancel_events={writer["id"]: asyncio.Event()}, wake=asyncio.Event(),
            helper_has_capacity=lambda: len(host.active) < 3,
            reviewer_profiles=lambda _: [profile],
            launch=lambda run: store.update("run", run["id"], status="completed", summary="Checked."),
        )

        def ask(question):
            return asyncio.run(peers.ask(host, writer, {"profile": "Docs", "question": question}))

        first = ask("Inspect A")
        assert first["status"] == "queued" and host.wake.is_set()
        assert ask("Inspect A")["run_id"] == first["run_id"]
        del host.active["another"]
        host.launch(store.get("run", first["run_id"]))
        for suffix in "ABCDE":
            answer = ask("Inspect " + suffix)
            assert answer["status"] == "completed"
        assert ask("Inspect E")["run_id"] == answer["run_id"]
        assert len(store.items("run", helper_of=writer["id"])) == 5
    finally:
        store.close()


def test_slow_peer_returns_a_handle_and_resumes_the_same_work(tmp_path, monkeypatch):
    from chaathans import peers

    monkeypatch.setattr(peers, "PEER_POLL_SECONDS", 0.03)

    class SlowReader(PeerRuntime):
        async def run_agent(self, *, provider, emit, **kwargs):
            if provider == "writer":
                self.finish_reader = asyncio.Event()
                request = {"type": "helper_request", "arguments": {"profile": "Docs", "question": "Trace the ordering bug"}}
                pending = await emit(request)
                assert pending["status"] in {"queued", "running"} and pending["run_id"]
                self.finish_reader.set()
                async with asyncio.timeout(5):
                    while True:
                        done = await emit(request)
                        assert done["run_id"] == pending["run_id"]
                        if done["status"] == "completed":
                            break
                        assert done["status"] in {"queued", "running"}
                text = done["result"]
            else:
                await self.finish_reader.wait()
                text = "Verified the event order"
            await emit({"type": "delta", "text": text})
            return {"text": text, "session_id": provider, "stop_reason": "end_turn"}

    with client(tmp_path / "data", SlowReader()) as http:
        repo = project(http, tmp_path)
        http.patch("/api/preferences", json={"provider":"writer", "reviewer_profiles":[
            {"name":"Docs", "provider":"reader", "automatic":False}
        ]}).raise_for_status()
        chat = post(http, "/chats", {"project_id":repo["id"]})
        parent = post(http, f"/chats/{chat['id']}/messages", {"content":"Check event order."})["run"]
        eventually(lambda: http.get("/api/runs/" + parent["id"]).json()["status"] == "completed")
        detail = http.get("/api/chats/" + chat["id"]).json()
        assert len(detail["runs"]) == 2
        assert detail["messages"][-1]["content"] == "Verified the event order"


def test_poll_deadline_returns_the_finished_answer_while_helper_task_cleans_up(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chaathans import peers
    from chaathans.store import Store

    monkeypatch.setattr(peers, "PEER_POLL_SECONDS", 0)
    store = Store(tmp_path)
    writer = {"id":"writer", "chat_id":"chat", "origin":"user"}
    profile = {"name":"Docs", "provider":"reader"}
    run = store.add("run", chat_id="chat", helper_of="writer", helper_question="Check the schema",
                    reviewer_name="Docs", status="completed", summary="Short summary")
    store.add("message", run_id=run["id"], role="assistant", content="Full schema analysis")

    async def at_deadline():
        cleanup = asyncio.get_running_loop().create_future()
        host = SimpleNamespace(store=store, draining=False, active={run["id"]: cleanup}, reviewer_profiles=lambda _: [profile])
        try:
            result = await peers.ask(host, writer, {"profile":"Docs", "question":"Check the schema"})
            assert result["status"] == "completed" and result["result"] == "Full schema analysis"
        finally:
            cleanup.cancel()

    try:
        asyncio.run(at_deadline())
    finally:
        store.close()


def test_saved_peer_result_survives_profile_removal_and_cannot_replace_a_full_review(tmp_path):
    from chaathans import peers
    with client(tmp_path / "data", PeerRuntime()) as http:
        host = http.app.state.host
        repo = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id": repo["id"]})
        writer = host.store.add("run", chat_id=chat["id"], project_id=repo["id"], origin="user",
                                status="completed", title="Release review", session_id="saved", provider="writer", summary="Done", evidence=[])
        child = host.store.add("run", chat_id=chat["id"], project_id=repo["id"], origin="helper", status="completed",
                               helper_of=writer["id"], review_of=writer["id"], helper_question="Inspect order", helper_paths=[],
                               reviewer_name="Earlier reviewer", provider="reader", model="one", effort="high", summary="Original result")
        answer = asyncio.run(peers.ask(host, writer, {"profile":"earlier reviewer", "question":"Inspect order"}))
        assert (answer["run_id"], answer["result"]) == (child["id"], "Original result")
        host.store.update("run", child["id"], status="waiting", detached=True)
        full = host.request_review(writer, {"provider":"reader", "model":"one", "effort":"high"})
        assert full["id"] != child["id"] and not full.get("helper_of")


def test_a_later_checkpoint_can_read_its_goal_helper_or_request_a_fresh_assignment(tmp_path):
    from types import SimpleNamespace
    from chaathans import peers
    from chaathans.store import Store

    store = Store(tmp_path)
    try:
        profile = {"name": "Docs", "provider": "reader"}
        host = SimpleNamespace(
            store=store, draining=False, active={}, cancel_events={}, reviewer_profiles=lambda _: [profile],
            helper_has_capacity=lambda: True,
            launch=lambda run: store.update("run", run["id"], status="completed", summary="Fresh result"),
        )
        def checkpoint(chat, goal):
            writer = store.add("run", origin="goal", project_id="project", chat_id=chat,
                               goal_id=goal["id"], status="running")
            store.update("goal", goal["id"], last_run_id=writer["id"])
            host.cancel_events[writer["id"]] = asyncio.Event()
            return writer

        def request(writer, args):
            return asyncio.run(peers.ask(host, writer, args))

        same_goal = store.add("goal", status="active", chat_id="chat")
        first = checkpoint("chat", same_goal)
        assignment = {"profile":"Docs", "question":"Check the chosen revision."}
        child = request(first, assignment)["run_id"]
        poll = {"run_id":child}
        store.update("run", child, status="running", summary="")
        assert request(first, poll)["status"] == "running"
        store.add("message", run_id=child, role="assistant", content="Original revision confirmed.")
        store.update("run", child, status="completed")
        second = checkpoint("chat", same_goal)
        assert request(second, poll)["result"] == "Original revision confirmed."
        assert not store.items("run", helper_of=second["id"])
        assert request(second, assignment)["run_id"] != child

        another_goal = store.add("goal", status="active", chat_id="chat")
        assert "error" in request(checkpoint("chat", another_goal), poll)
        another_chat = store.add("goal", status="active", chat_id="other")
        assert "error" in request(checkpoint("other", another_chat), poll)
        owner_turn = store.add("run", origin="user", project_id="project", chat_id="chat", status="running")
        assert "error" in request(owner_turn, poll)
        assert "error" in request(first, poll)
        assert "error" in request(second, {"run_id": first["id"]})
        assert "error" in request(second, {"run_id": "unknown"})
        store.update("goal", same_goal["id"], status="paused")
        assert "error" in request(second, poll)
    finally:
        store.close()


def test_stopping_detached_writer_clears_waiting_child_and_skips_completed_child(tmp_path):
    with client(tmp_path / "data", PeerRuntime()) as http:
        host = http.app.state.host
        chat = post(http, "/chats", {})
        fields = {"chat_id":chat["id"], "project_id":None, "provider":"writer", "title":"Inspect", "detached":True, "evidence":[]}
        writer = host.store.add("run", **fields, origin="user", status="waiting")
        waiting = host.store.add("run", **fields, origin="helper", status="waiting", helper_of=writer["id"], review_of=writer["id"])
        finished = host.store.add("run", **fields, origin="helper", status="completed", helper_of=writer["id"], review_of=writer["id"])
        assert host.cancel(writer["id"])["status"] == "cancelled"
        assert host.store.get("run", waiting["id"])["status"] == "cancelled"
        assert host.store.get("run", finished["id"])["status"] == "completed"


def test_peer_batch_checks_stop_between_submission_and_dispatch(tmp_path):
    from chaathans import peers
    with client(tmp_path / "data", PeerRuntime()) as http:
        host = http.app.state.host
        chat = post(http, "/chats", {})
        writer = host.store.add("run", chat_id=chat["id"], project_id=None, origin="user", status="running")
        async def submit_then_stop():
            stop = asyncio.Event()
            host.cancel_events[writer["id"]] = stop
            asyncio.get_running_loop().call_soon(stop.set)
            return await peers.ask(host, writer, {"requests":[{"profile":"A","question":"Read A"},{"profile":"B","question":"Read B"}]})
        answer = asyncio.run(submit_then_stop())
        assert all("no longer running" in item["error"] for item in answer["results"])
        assert not host.store.items("run", helper_of=writer["id"])


def test_send_cannot_reopen_removed_project_during_model_lookup(tmp_path, monkeypatch):
    import pytest
    from chaathans import project_lifecycle
    from chaathans.models import MessageCreate
    from chaathans.store import Problem

    with client(tmp_path / "data", PeerRuntime()) as http:
        host = http.app.state.host
        repo = project(http, tmp_path)
        chat = post(http, "/chats", {"project_id":repo["id"]})
        async def remove_at_lookup():
            project_lifecycle.remove(host, repo["id"])
            return {"provider":"writer"}
        monkeypatch.setattr(host, "model_defaults", remove_at_lookup)
        with pytest.raises(Problem, match="moved or was archived"):
            asyncio.run(host.message(chat["id"], MessageCreate(content="Check the project"), False))
        assert not host.store.items("run", chat_id=chat["id"])
        assert not host.store.items("message", chat_id=chat["id"])


def test_model_named_delegation_uses_the_chosen_connectors_review_catalog(tmp_path, monkeypatch):
    from chaathans import peers

    class ReviewCatalog(PeerRuntime):
        def providers(self):
            return [{"id": p, "available": True, "review": p != "unsupported"}
                    for p in ("writer", "copilot", "claude", "unsupported")]

        async def discover_options(self, provider, model=None, review=False):
            assert review
            options = ([{"value": "gemini-4-neon", "name": "Gemini 4 Neon"},
                        {"value": "claude-opus-5.5", "name": "Claude Opus 5.5"}]
                       if provider == "copilot" else [{"value": "opus", "name": "Opus 5.5"}])
            return [{"id": "model", "category": "model", "type": "select", "options": options}]

    from chaathans.store import now
    with client(tmp_path / "data", ReviewCatalog()) as http:
        host = http.app.state.host
        chat = post(http, "/chats", {})
        writer = host.store.add("run", chat_id=chat["id"], project_id=None, origin="user", status="running")
        rendezvous = asyncio.Event()
        tasks = []
        received = []
        def launch(run):
            async def handle():
                received.append(run)
                if len(received) == 2:
                    rendezvous.set()
                await asyncio.wait_for(rendezvous.wait(), 2)
                host.store.update("run", run["id"], status="completed", finished_at=now(), summary=run["model"])
            task = asyncio.create_task(handle())
            host.active[run["id"]] = task
            tasks.append(task)
            return task
        monkeypatch.setattr(host, "launch", launch)
        async def run():
            host.cancel_events[writer["id"]] = asyncio.Event()
            async def ask(**args):
                return await peers.ask(host, writer, args)
            connectors = await ask(list_models=True)
            assert "unsupported" not in [row["id"] for row in connectors["connectors"]]
            available = await ask(list_models=True, provider="copilot")
            assert [m["id"] for m in available["models"]] == ["gemini-4-neon", "claude-opus-5.5"]
            assert "error" in await ask(provider="copilot", model="opus", question="Verify the change")
            assert "error" in await ask(provider="copilot", model="gemini-6-neon", question="Verify the change")
            assert "error" in await ask(profile="Ops", provider="copilot", model="gemini-4-neon", question="Check")
            assert not received
            args = [{"provider":"copilot", "model":label, "question":"Check the change"} for label in
                    ("Gemini 4 Neon", "claude-opus-5.5")]
            result = (await ask(requests=args))["results"]
            assert [(r["provider"], r["model"], r["status"]) for r in result] == [
                ("copilot", "gemini-4-neon", "completed"), ("copilot", "claude-opus-5.5", "completed")]
            assert len(received) == 2
            for arg, answer in zip(args, result):
                assert (await ask(**arg))["run_id"] == answer["run_id"]
                assert (await ask(run_id=answer["run_id"]))["result"] == answer["model"]
            await asyncio.gather(*tasks)
            host.active.clear()
        asyncio.run(run())


def test_retry_helper_uses_original_assignment_and_model_without_profile(tmp_path):
    with client(tmp_path / "data", PeerRuntime()) as http:
        store = http.app.state.host.store
        chat = post(http, "/chats", {})
        writer = store.add("run", chat_id=chat["id"], project_id=None, origin="user", status="completed")
        child = store.add("run", chat_id=chat["id"], project_id=None, origin="helper", status="failed",
                          title="Inspect package", helper_of=writer["id"], review_of=writer["id"],
                          helper_question="inspect docs in the package", helper_paths=["README.md"],
                          helper_requested_model="reader-small", reviewer_name="Small", provider="reader", model="reader-small")
        retry = post(http, f"/runs/{child['id']}/retry")
        assert post(http, f"/runs/{child['id']}/retry")["id"] == retry["id"]
        assert retry["origin"] == "helper" and retry["helper_of"] == writer["id"]
        assert retry["helper_question"] == child["helper_question"] and retry["helper_paths"] == child["helper_paths"]
        assert retry["provider"] == "reader" and retry["model"] == "reader-small"
        eventually(lambda: store.get("run", retry["id"])["status"] == "completed")
