"""Replay Copilot's unlabelled retry frames through the session and the host."""

import asyncio
import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_core_api import Runtime, client, eventually, post, project

from chaathans import continuity, copilot_history, message_search, orchestration
from chaathans.acp_transport import AgentAuthenticationRequired, AgentConnectionFailed, AgentError, AgentResponseError, Connection
from chaathans.agent_runtime import Session
from chaathans.store import Store, now


NOTICE = "Info: Request failed due to a transient API error. Retrying..."
FAILURE = ("Error: Failed to get response from the AI model; retried 5 times "
           "(total retry wait time: 16.43 seconds) Last error: 502 Bad Gateway")
FRAMES = [NOTICE] * 5 + [FAILURE]


class CopilotRuntime(Runtime):
    failure_frames = FRAMES
    failure_stop = "end_turn"

    def providers(self):
        return [{"id": "copilot", "available": True}]

    async def run_agent(self, *, cwd, session_dir, emit, prompt, **kwargs):
        session = Session("copilot", Path(cwd), Path(session_dir), False, False, {})
        session.id, session.work, session.steering, session.hello = "fixture", Path(cwd), False, {}

        async def request(method, params, timeout):
            assert method == "session/prompt"
            self.prompts.append(prompt)
            first = len(self.prompts) == 1
            frames = self.failure_frames if first else [NOTICE, "Recovered."]
            for text in frames:
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text},
                }})
            if first and self.failure_stop == "rpc":
                raise AgentError("private-rpc-detail", code=-32603, rpc_rejection=True)
            return {"stopReason": self.failure_stop if first else "end_turn"}

        session.conn = SimpleNamespace(request=request, prompt_open=True)
        return await session.turn(prompt, None, None, emit, None, None, "new")


@pytest.mark.parametrize("code, expected", [
    (-32603, AgentResponseError), (None, AgentResponseError),
    (-32000, AgentAuthenticationRequired), (-32603, AgentConnectionFailed),
])
@pytest.mark.parametrize("frames", [
    (), ("Partial answer",),
    (NOTICE,), ("Info: Reconnecting · attempt 1",), ("Info: Response was interrupted due to a server error.",),
    (NOTICE, FAILURE), ("Error: Execution failed:",), ("Error: Execution failed: ",),
    (NOTICE, FAILURE.replace("502 Bad Gateway", "50")),
    ("Error: Execution failed: " + FAILURE.removeprefix("Error: ").replace("502 Bad Gateway", "5"),),
])
def test_copilot_rpc_rejection_keeps_diagnostics_private(tmp_path, code, expected, frames, monkeypatch):
    monkeypatch.setattr("chaathans.copilot_adapter.github_reachable", AsyncMock(return_value=True))

    async def run():
        session = Session("copilot", tmp_path, tmp_path, False, False, {})
        session.id, session.emit = "qa", AsyncMock()
        stream = asyncio.StreamReader()

        def write(data):
            for text in frames:
                update = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
                frame = {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "qa", "update": update}}
                stream.feed_data((json.dumps(frame) + "\n").encode())
            error = {"message": "private-rpc-detail", "code": code}
            if expected is AgentConnectionFailed:
                error["data"] = {"category": "connection"}
            response = {"jsonrpc": "2.0", "id": json.loads(data)["id"], "error": error}
            stream.feed_data((json.dumps(response) + "\n").encode())

        proc = SimpleNamespace(stdout=stream, stdin=SimpleNamespace(write=write, drain=AsyncMock()))
        session.conn = Connection(proc, session.notify, session.handle)
        try:
            with pytest.raises(expected) as raised:
                await asyncio.wait_for(session.request_prompt([]), timeout=3)
            assert "private" not in str(raised.value)
            if expected is AgentResponseError and FAILURE in frames:
                assert "HTTP 502" in str(raised.value)
            if expected is AgentResponseError and frames and "Last error:" in frames[-1]:
                assert "5 retries" in str(raised.value)
        finally:
            stream.feed_eof()
            await session.conn.reader

    asyncio.run(run())


@pytest.mark.parametrize("rpc_only", [False, True])
def test_copilot_retries_end_in_a_failed_turn_before_an_explicit_retry(tmp_path, rpc_only):
    runtime = CopilotRuntime()
    if rpc_only:
        runtime.failure_frames = ()
        runtime.failure_stop = "rpc"
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"provider": "copilot"})
        url = f"/chats/{chat['id']}/messages"

        def finished(run):
            def read():
                row = http.get("/api/runs/" + run["id"]).json()
                return row if row.get("finished_at") else None
            return eventually(read)

        failed = finished(post(http, url, {"content": "Check the report"})["run"])
        assert failed["status"] == "failed"
        assert failed.get("stop_reason") == "provider_error"
        if rpc_only:
            assert failed["summary"] == "Copilot could not complete the request. Retry this turn."
            assert "private-rpc-detail" not in json.dumps(failed)
        else:
            assert "HTTP 502" in failed["summary"] and "5 retries" in failed["summary"]
            assert any(e["type"] == "notice" for e in failed["events"])
        assert not failed.get("review_digest") and len(runtime.prompts) == 1
        assert not any(e["type"] == "delta" for e in failed["events"])
        assert http.get("/api/responses/recent").json() == []
        retried = finished(post(http, f"/runs/{failed['id']}/retry")["run"])
        assert retried["status"] == "completed" and retried["summary"] == "Recovered."
        messages = http.get("/api/chats/" + chat["id"]).json()["messages"]
        notice, answer = [m for m in messages if m["role"] == "assistant"]
        assert notice["mode"] == "run_failure" and notice["content"] == failed["summary"]
        assert not answer.get("mode") and answer["content"] == "Recovered."
        assert [m["preview"] for m in http.get("/api/responses/recent").json()] == ["Recovered."]


def test_watch_retry_drops_the_previous_copilot_failure_reason(tmp_path):
    class Watch(CopilotRuntime):
        async def run_agent(self, **kwargs):
            if self.prompts:
                raise AgentError("Second attempt stopped locally.")
            return await super().run_agent(**kwargs)

    with client(tmp_path / "data", Watch()) as http:
        workspace = project(http, tmp_path)
        spec = Path(workspace["path"], "spec.json")
        spec.write_text('{"type":"string"}')
        watch = post(http, "/watches", {"project_id": workspace["id"], "path": spec.name})
        spec.write_text('{"type":"integer"}')
        run = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        url = "/runs/" + run["id"]

        def finished():
            row = http.get("/api" + url).json()
            return row if row.get("finished_at") else None

        assert eventually(finished).get("stop_reason") == "provider_error"
        queued = post(http, url + "/retry")["run"]
        failed = eventually(finished)
        assert failed["status"] == "failed" and failed["summary"] == "Second attempt stopped locally."
        assert not failed.get("stop_reason")
        assert not queued.get("stop_reason")


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel", "thought", "tool", "late_thought", "late_tool"])
def test_delayed_tagged_reply_is_live_only_until_the_stream_is_classified(tmp_path, monkeypatch, outcome):
    from chaathans import agent_runtime

    monkeypatch.setattr(agent_runtime, "RETRY_ACTIVITY_DELAY", 0)
    boundary = outcome.endswith(("thought", "tool"))
    late = outcome.startswith("late_")

    class Delayed(CopilotRuntime):
        stage = 0

        async def run_agent(self, *, emit, cancel, **kwargs):
            session = Session("copilot", tmp_path, tmp_path, False, False, {})
            session.id, session.emit = "fixture", emit

            async def send(text, mid=None):
                await session.notify("session/update", {"sessionId": session.id, "update": {
                    "sessionUpdate": "agent_message_chunk", "messageId": mid, "content": {"type": "text", "text": text},
                }})

            async def request(*args, **kwargs):
                async def pause():
                    await session.retry_timer
                    self.stage += 1
                    while (self.release or 0) < self.stage and not cancel.is_set():
                        await asyncio.sleep(0.01)

                if late:
                    await send("First ", "answer")
                await send("I")
                for index, text in enumerate([" can", " help."], 1):
                    if boundary and index == (2 if late else 1):
                        await session.notify("session/update", {"sessionId": session.id, "update": {
                            "sessionUpdate": "tool_call" if outcome.endswith("tool") else "agent_thought_chunk",
                            "toolCallId": "read", "title": "Read", "kind": "read",
                            "content": {"type": "text", "text": "Thinking"},
                        }})
                        if late:
                            await pause()
                    await send(text, "answer")
                    await pause()
                if outcome == "failure":
                    await send(NOTICE[1:])
                    await send(FAILURE.replace("Bad Gateway", "private"))
                if outcome == "cancel":
                    raise asyncio.CancelledError()
                return {"stopReason": "end_turn"}

            session.conn = SimpleNamespace(request=request, prompt_open=True)
            await session.request_prompt([])
            return {"text": "".join(session.text), "session_id": session.id, "stop_reason": "end_turn"}

    runtime = Delayed()
    with client(tmp_path, runtime) as http:
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        other = post(http, "/chats", {"provider": "copilot"})["id"]
        run = post(http, f"/chats/{chat}/messages", {"content": "Check"})["run"]["id"]
        store = http.app.state.host.store
        headers = {"x-chaathans-view": "summary"}
        try:
            previews = [["First  can"], ["First "], ["First ", " help."]] if late else [[" can"], [" can help."]]
            for index, expected in enumerate(previews, 1):
                eventually(lambda: runtime.stage == index)
                view = http.get("/api/chats/" + chat, headers=headers)
                assert view.status_code == 200
                headers["if-none-match"] = view.headers["etag"]
                assert [m["content"] for m in view.json()["messages"] if m["role"] == "assistant"] == expected
                assert not http.get("/api/chats/" + other).json()["messages"]
                durable = ["First "] if late else []
                assert [m["content"] for m in store.items("message", run_id=run) if m["role"] == "assistant"] == durable
                assert [e["text"] for e in store.events(run) if e["type"] == "delta"] == durable
                runtime.release = index
        finally:
            runtime.release = len(previews)
        eventually(lambda: store.get("run", run).get("finished_at"))
        assert store.get("run", run)["status"] == {"failure": "failed", "cancel": "cancelled"}.get(outcome, "completed")
        saved = store.items("message", chat_id=chat)
        assert http.get("/api/chats/" + chat).json()["messages"] == saved
        replies = ["I can help." if outcome == "success" else " can help."]
        if boundary:
            replies = ["First I can", " help."] if late else ["I", " can help."]
        assert [m["content"] for m in saved if m["role"] == "assistant" and m.get("first_event_seq")] == replies
        assert not any(e.get("_retry_preview") for e in store.events(run))
        assert "private" not in str(saved)


def save_legacy_turn(store, frames=FRAMES, *, provider="copilot", named=False, imported=False, previous=False):
    # Simulate a workspace last opened by a host predating the repair.
    store.db.execute("DELETE FROM settings WHERE id=?", (copilot_history.RETRY_REPAIR,))
    chat = store.add("chat", title="Check the report")
    content = "".join(frames)
    run = store.add("run", chat_id=chat["id"], origin="watch", provider=provider, status="completed",
                    stop_reason="end_turn", summary=content[:200], finished_at=now(), review_digest="old")
    if previous:
        store.update("run", run["id"], watch_kind="schedule", source_run_id="source", schedule_owner_chat_id=chat["id"])
        store.event(run["id"], {"type": "delta", "text": "Earlier output"})
        store.event(run["id"], {"type": "status", "status": "failed", "text": "Earlier failure"})
        if previous != "no_queue":
            store.event(run["id"], {"type": "queued", "text": "Retry"})
        if previous == "partial":
            store.event(run["id"], {"type": "delta", "text": "Different output"})
    for i, text in enumerate(frames):
        store.event(run["id"], {"type": "usage", "used": 12})
        seq = store.event(run["id"], {"type": "delta", "text": text, **({"message_id": "quote"} if named else {})})
        if not i:
            first = seq
    message = store.add("message", chat_id=chat["id"], run_id=run["id"], role="assistant",
                        first_event_seq=first, content=content, imported=imported)
    store.event(run["id"], {"type": "status", "status": "completed", "text": run["summary"]})
    return store.update("run", run["id"], final_message_id=message["id"]), message


def test_retry_backfill_is_atomic_and_skips_completed_workspaces(tmp_path, monkeypatch):
    with closing(Store(tmp_path)) as store:
        run, _ = save_legacy_turn(store)
        with monkeypatch.context() as patch:
            def interrupted(*args):
                raise RuntimeError("Interrupted during repair")

            patch.setattr(copilot_history, "_remove_failed_context", interrupted)
            with pytest.raises(RuntimeError, match="Interrupted during repair"):
                copilot_history.repair_retry_failures(store)
        assert store.get("run", run["id"]) == run

    with closing(Store(tmp_path)) as store:
        assert store.get("run", run["id"])["status"] == "failed"
    with closing(Store(tmp_path)) as store:
        statements = []
        store.db.set_trace_callback(statements.append)
        copilot_history.repair_retry_failures(store)
        assert not any("BEGIN" in sql or "FROM objects" in sql for sql in statements)


@pytest.mark.parametrize("portable", [False, True])
def test_reopen_corrects_only_verified_copilot_retry_failures(tmp_path, monkeypatch, portable):
    if portable:
        monkeypatch.setattr(message_search, "has_fts5", lambda db: False)
    with closing(Store(tmp_path)) as store:
        run, message = save_legacy_turn(store)
        store.event(run["id"], {"type": "notice", "text": "The repository checks finished."})
        original = store.events(run["id"])
        assert store.recent_responses()[0]["id"] == message["id"]
        assert message_search.search(store, "transient")

    with closing(Store(tmp_path)) as store:
        corrected = store.get("run", run["id"])
        reply = store.get("message", message["id"])
        assert corrected["status"] == "failed" and corrected["stop_reason"] == "provider_error"
        assert corrected["finished_at"] == run["finished_at"] and corrected["updated_at"] == run["updated_at"]
        assert not corrected.get("review_digest")
        assert reply["updated_at"] == message["updated_at"] and reply["content"] == corrected["summary"]
        assert reply["mode"] == "run_failure"
        assert "HTTP 502" in reply["content"] and "5 retries" in reply["content"] and "Bad Gateway" not in reply["content"]
        assert not store.recent_responses() and not message_search.search(store, "transient")
        events = store.events(run["id"])
        for event in original:
            if event.get("text") in {FAILURE, run["summary"]}:
                event["text"] = corrected["summary"]
        assert events[:-1] == original
        assert events[-1]["status"] == "failed"

    with closing(Store(tmp_path)) as store:
        assert store.events(run["id"]) == events
        assert store.get("run", run["id"]) == corrected
        assert store.get("message", message["id"]) == reply


@pytest.mark.parametrize("case", ["named", "imported", "other", "recovered", "edited", "missing", "mixed",
                                  "extra_line", "wrong_count", "later_reply"])
def test_reopen_leaves_unconfirmed_diagnostics_alone(tmp_path, case):
    with closing(Store(tmp_path)) as store:
        frames = {
            "recovered": FRAMES + ["Actual answer."],
            "mixed": [NOTICE, "An example", FAILURE],
            "extra_line": [NOTICE] * 5 + [FAILURE + "\nExplanation."],
            "wrong_count": [NOTICE, FAILURE],
        }.get(case, FRAMES)
        run, message = save_legacy_turn(store, frames, provider="codex" if case == "other" else "copilot",
                                        named=case == "named", imported=case == "imported")
        if case == "edited":
            message = store.update("message", message["id"], content=message["content"] + " Edited.")
        if case == "missing":
            store.db.execute("DELETE FROM events WHERE seq=?", (message["first_event_seq"],))
        if case == "later_reply":
            with store.transaction():
                for _ in range(500):
                    store.event(run["id"], {"type": "usage", "used": 24})
                store.event(run["id"], {"type": "delta", "text": "A later reply."})
        events = store.events(run["id"])

    with closing(Store(tmp_path)) as store:
        assert store.events(run["id"]) == events
        assert store.get("run", run["id"]) == run
        assert store.get("message", message["id"]) == message


@pytest.mark.parametrize("retries, expected", [(5, "failed"), (498, "failed"), (499, "completed")])
def test_repair_bounds_answer_evidence_without_counting_unrelated_activity(tmp_path, retries, expected):
    with closing(Store(tmp_path)) as store, store.transaction():
        frames = [NOTICE] * retries + [FAILURE.replace("5 times", f"{retries} times")]
        run, message = save_legacy_turn(store, frames)
        for i in range(501):
            store.event(run["id"], {"type": "usage", "used": i})
    with closing(Store(tmp_path)) as store:
        assert store.get("run", run["id"])["status"] == expected
        reply = store.get("message", message["id"])
        assert ("Bad Gateway" in reply["content"]) == (expected == "completed")
        assert any(e.get("used") == 500 for e in store.events(run["id"], limit=2000))


def test_repair_removes_only_failed_answers_from_saved_context(tmp_path):
    from chaathans.continuity import schedule_context

    with closing(Store(tmp_path)) as store:
        original, answer = save_legacy_turn(store)
        chat = original["chat_id"]
        store.add("message", chat_id=chat, role="user", content="Keep this instruction.")
        other, _ = save_legacy_turn(store, named=True)
        context = [
            {"chat_id": chat, "title": "Daily", "messages": schedule_context(store, chat, None)},
            {"chat_id": other["chat_id"], "messages": schedule_context(store, other["chat_id"], None)},
        ]
        assert context[0]["messages"][0]["message_id"] == answer["id"]
        assert FAILURE in context[0]["messages"][0]["content"]
        snapshots = [
            store.add("run", origin="watch", status=status, watch_kind="schedule", chat_id=chat,
                      schedule_owner_chat_id=chat, source_run_id="source", context=context)
            for status in ("queued", "completed")
        ]
        snapshots.append(store.add("run", origin="user", status="waiting", context=context, chat_id="elsewhere"))
        expected = [{**context[0], "messages": context[0]["messages"][1:]}, context[1]]

    for _ in range(2):
        with closing(Store(tmp_path)) as store:
            assert store.get("run", original["id"])["status"] == "failed"
            for run in snapshots:
                assert store.get("run", run["id"]) == {**run, "context": expected}


@pytest.mark.parametrize("case", ["latest", "superseded", "revision", "tonight", "checking"])
def test_repair_updates_only_the_matching_completed_schedule(tmp_path, case):
    with closing(Store(tmp_path)) as store:
        run, _ = save_legacy_turn(store)
        watch = store.add("watch", last_run_id="later" if case == "superseded" else "source",
                          last_status="checking" if case == "checking" else "completed")
        store.update("run", run["id"], watch_id=watch["id"], schedule_owner_chat_id=run["chat_id"],
                     source_run_id="source", revision_of="original" if case == "revision" else None,
                     tonight_id="tonight" if case == "tonight" else None)

    with closing(Store(tmp_path)) as store:
        assert store.get("run", run["id"])["status"] == "failed"
        expected = {**watch, "last_status": "failed"} if case == "latest" else watch
        assert store.get("watch", watch["id"]) == expected


@pytest.mark.parametrize("case", ["latest", "newer", "other_chat", "failed", "missing"])
def test_legacy_revision_restores_only_its_completed_original(tmp_path, case):
    with closing(Store(tmp_path)) as store:
        run, _ = save_legacy_turn(store)
        chat_id = run["chat_id"]
        original = store.add("run", chat_id="other" if case == "other_chat" else chat_id,
                             status="failed" if case == "failed" else "completed", source_run_id="source")
        store.update("run", run["id"], revision_of="deleted" if case == "missing" else original["id"],
                     source_run_id="source", schedule_owner_chat_id=chat_id)
        chat = store.update("chat", chat_id, latest_result_id="later" if case == "newer" else run["id"])
        notice = {"kind": "finding", "target": chat_id, "run": run["id"]}
        store.set_setting("proactive-notices", [notice, {"run": "other"}])

    with closing(Store(tmp_path)) as store:
        assert store.get("run", run["id"])["status"] == "failed"
        assert store.get("chat", chat_id) == ({**chat, "latest_result_id": original["id"]} if case == "latest" else chat)
        expected = {**notice, "run": original["id"]} if case == "latest" else notice
        assert store.setting("proactive-notices", []) == [expected, {"run": "other"}]


@pytest.mark.parametrize("evidence", ["receipt", "saved", "both"])
def test_repair_corrects_chat_without_changing_delivered_notebook(tmp_path, evidence):
    with closing(Store(tmp_path)) as store:
        run, message = save_legacy_turn(store)
        # Earlier builds left delivered runs out of the first repair.
        store.set_setting("migration:copilot-retry-failures-v1", True)
        run = store.update("run", run["id"], notebook_target={"page_id": "page", "extension_id": "ext"},
                           notebook_delivery={"status": "saved"} if evidence != "receipt" else None)
        store.db.execute("INSERT INTO notebook_pages VALUES ('page','ext',NULL,'Notes','Owner edits',2,'a','b')")
        if evidence != "saved":
            store.db.execute("INSERT INTO notebook_deliveries VALUES ('watch','slot','page',?,'a','slot')", (run["id"],))
        receipts = store.db.execute("SELECT * FROM notebook_deliveries").fetchall()

    with closing(Store(tmp_path)) as store:
        repaired = store.get("run", run["id"])
        reply = store.get("message", message["id"])
        assert repaired["status"] == "failed" and repaired["stop_reason"] == "provider_error"
        assert repaired["notebook_delivery"] == run["notebook_delivery"]
        assert reply["mode"] == "run_failure" and reply["content"] == repaired["summary"]
        assert "Bad Gateway" not in str([reply, repaired, store.events(run["id"])])
        assert store.db.execute("SELECT * FROM notebook_deliveries").fetchall() == receipts
        assert store.db.execute("SELECT markdown FROM notebook_pages WHERE id='page'").fetchone() == ("Owner edits",)


def test_failed_revision_does_not_hide_original_from_recent_responses(tmp_path):
    with closing(Store(tmp_path)) as store:
        revision, _ = save_legacy_turn(store)
        chat = revision["chat_id"]
        original = store.add("run", chat_id=chat, origin="watch", source_run_id="source",
                             status="completed", schedule_owner_chat_id=chat, finished_at=now())
        msg = store.add("message", chat_id=chat, role="assistant", run_id=original["id"], content="Original report")
        store.update("run", original["id"], final_message_id=msg["id"])
        store.update("run", revision["id"], revision_of=original["id"], source_run_id="source", schedule_owner_chat_id=chat)
        store.update("chat", chat, latest_result_id=revision["id"])
        assert not any(m["id"] == msg["id"] for m in store.recent_responses())

    with closing(Store(tmp_path)) as store:
        assert store.get("run", revision["id"])["status"] == "failed"
        assert any(m["id"] == msg["id"] for m in store.recent_responses())


@pytest.mark.parametrize("requester", ["configuration", "user"])
def test_repair_cancels_only_queued_reviews_of_the_failed_writer(tmp_path, requester):
    with closing(Store(tmp_path)) as store:
        writer, _ = save_legacy_turn(store)
        def review(parent, status):
            return store.add("run", chat_id=writer["chat_id"], origin="review", review_of=parent,
                             status=status, review_digest="original", review_requester=requester)
        queued = review(writer["id"], "queued")
        done = review(writer["id"], "completed")
        other = review("another", "queued")
        helper = store.add("run", chat_id=writer["chat_id"], origin="helper", helper_of=writer["id"],
                           review_of=writer["id"], status="queued")

    with closing(Store(tmp_path)) as store:
        cancelled = store.get("run", queued["id"])
        assert cancelled["status"] == "cancelled" and cancelled["finished_at"]
        assert not cancelled["review_digest"] and cancelled["updated_at"] == queued["updated_at"]
        assert store.events(queued["id"])[-1]["status"] == "cancelled"
        assert store.get("run", done["id"]) == done
        assert store.get("run", other["id"]) == other
        assert store.get("run", helper["id"]) == helper


@pytest.mark.parametrize("origin", ["user", "watch"])
@pytest.mark.parametrize("status", ["queued", "waiting"])
def test_repair_stops_pending_revision_of_failed_writer(tmp_path, origin, status):
    with closing(Store(tmp_path)) as store:
        writer, _ = save_legacy_turn(store)
        link = "review_parent_id" if origin == "user" else "revision_of"
        revision = store.add("run", chat_id=writer["chat_id"], origin=origin, status=status,
                             question={"message": "Continue?"} if status == "waiting" else None,
                             detached=status == "waiting", **{link: writer["id"]})
        other = store.add("run", chat_id=writer["chat_id"], origin=origin, status="queued",
                          **{link: "another"})
        store.update("run", writer["id"], origin=origin, revision_run_id=revision["id"] if origin == "watch" else None)

    with closing(Store(tmp_path)) as store:
        cancelled = store.get("run", revision["id"])
        assert cancelled["status"] == "cancelled" and cancelled["finished_at"]
        assert not cancelled.get("question") and not cancelled.get("detached")
        assert store.events(revision["id"])[-1]["status"] == "cancelled"
        assert not store.get("run", writer["id"]).get("revision_run_id")
        assert store.get("run", other["id"]) == other


def test_legacy_failure_is_private_in_run_and_paged_events(tmp_path):
    with closing(Store(tmp_path)) as store:
        run, _ = save_legacy_turn(store, [NOTICE, "Error: Failed to get response from the AI model; "
                                                  "retried 1 time Last error: 502 PRIVATE_DETAIL"])
        offset = store.events(run["id"])[1]["seq"]
    with client(tmp_path) as http:
        for suffix in ("", "/events", f"/events?after={offset}", "/events?view=activity"):
            row = http.get("/api/runs/" + run["id"] + suffix)
            row.raise_for_status()
            assert "PRIVATE_DETAIL" not in row.text
            assert "HTTP 502" in row.text


@pytest.mark.parametrize("case", ["first", "previous", "newer", "queued", "paused", "removed"])
def test_repair_goal_only_replaces_invalid_checkpoint(tmp_path, case):
    with closing(Store(tmp_path)) as store:
        prior = store.add("run", status="completed", summary="Earlier", goal_id="g")
        run, message = save_legacy_turn(store)
        if case == "previous":
            store.update("run", prior["id"], chat_id=run["chat_id"])
        store.update("run", run["id"], goal_id="g")
        current = case not in {"newer", "queued"}
        bad = message["content"]
        goal = store.add("goal", identifier="g", chat_id=run["chat_id"], status="paused" if case == "paused" else "active",
                         last_progress_run_id="next" if case == "newer" else run["id"],
                         progress="Next" if case == "newer" else bad, summary="Next" if case == "newer" else bad,
                         last_run_id=run["id"] if current else "next", next_run_at=now())
        if case == "removed":
            store.update("goal", "g", workspace_removed_at=now(), status="paused")
    with closing(Store(tmp_path)) as store:
        if case == "removed":
            updated = json.loads(store.db.execute("SELECT data FROM objects WHERE kind='goal' AND id='g'").fetchone()[0])
            assert updated["workspace_removed_at"]
        else:
            updated = store.get("goal", "g")
        if case == "newer":
            assert updated == goal
            return
        assert "Bad Gateway" not in updated["summary"]
        assert updated["progress"] == ("Earlier" if case == "previous" else "")
        assert updated.get("last_progress_run_id") == (prior["id"] if case == "previous" else None)
        assert updated["status"] == ("active" if case == "queued" else "paused")
        if case in {"first", "previous"}:
            assert updated["next_run_at"] is None


@pytest.mark.parametrize("fields", [{"experiment": True}, {"github_work": "issue_fix"}, {"github_work": "feedback_fix"}])
def test_repair_supersedes_only_undecided_proposals(tmp_path, fields):
    with closing(Store(tmp_path)) as store:
        run, _ = save_legacy_turn(store)
        store.update("run", run["id"], **fields)
        rows = [store.add("approval", run_id=run["id"], status=status)
                for status in ("preparing", "pending", "approved", "rejected", "deferred")]
        interrupted = store.add("approval", run_id=run["id"], status="pending", kind="file_edit", applying=True)
        unrelated = store.add("approval", run_id="other", status="pending")
    with closing(Store(tmp_path)) as store:
        assert [store.get("approval", row["id"])["status"] for row in rows] == [
            "superseded", "superseded", "approved", "rejected", "deferred"]
        assert store.get("approval", interrupted["id"]) == interrupted
        assert store.get("approval", unrelated["id"]) == unrelated


@pytest.mark.parametrize("previous", ["retry", "no_queue", "partial", "long", "newer", "different_watch"])
def test_repair_requires_exact_frames_within_last_scheduled_attempt(tmp_path, previous):
    with closing(Store(tmp_path)) as store:
        run, message = save_legacy_turn(store, previous=previous)
        if previous == "newer":
            store.event(run["id"], {"type": "queued", "text": "Newer attempt"})
        if previous == "different_watch":
            store.update("run", run["id"], watch_kind="pull_request")
        if previous == "long":
            # Previous activity must not exhaust the latest attempt's limit.
            for _ in range(502):
                store.event(run["id"], {"type": "usage", "used": 1})
            store.event(run["id"], {"type": "queued", "text": "Retry"})
            seqs = [store.event(run["id"], {"type": "delta", "text": text}) for text in FRAMES]
            store.update("message", message["id"], first_event_seq=seqs[0])
            store.event(run["id"], {"type": "status", "status": "completed", "text": run["summary"]})
        before = store.events(run["id"])[:2]
    with closing(Store(tmp_path)) as store:
        assert store.events(run["id"])[:2] == before
        expected = "failed" if previous in ("retry", "long") else "completed"
        assert store.get("run", run["id"])["status"] == expected


@pytest.mark.parametrize("status", ["completed", "failed", "blocked", "interrupted"])
@pytest.mark.parametrize("stale", [True, False])
def test_only_current_schedule_revision_replaces_original_in_recent_responses(tmp_path, status, stale):
    with client(tmp_path, Runtime()) as http:
        host = http.app.state.host
        store = host.store
        chat = post(http, "/chats")["id"]
        watch = store.add("watch", chat_id=chat, kind="schedule", enabled=False, last_run_id="earlier")
        fields = dict(chat_id=chat, watch_id=watch["id"], watch_kind="schedule", origin="watch",
                      source_run_id="earlier", schedule_owner_chat_id=chat, provider="copilot")
        original = store.add("run", **fields, status="completed", finished_at=now())
        first = store.add("message", chat_id=chat, role="assistant", run_id=original["id"], content="Original")
        revision = store.add("run", **fields, status="running", revision_of=original["id"])
        store.update("run", original["id"], final_message_id=first["id"], revision_run_id=revision["id"])
        store.update("chat", chat, latest_result_id=original["id"])
        if stale:
            store.update("watch", watch["id"], last_run_id="newer")
        details = {}
        if status == "completed":
            reply = store.add("message", chat_id=chat, role="assistant", run_id=revision["id"], content="Revision")
            details["final_message_id"] = reply["id"]
        host.finish(revision, status, "Revision", **details)
        saved = store.get("run", revision["id"])
        assert saved["status"] == status
        assert store.get("message", saved["final_message_id"])["content"] == "Revision"
        latest = revision if not stale and status == "completed" else original
        assert store.get("chat", chat)["latest_result_id"] == latest["id"]
        assert [row["result_run_id"] for row in store.recent_responses()] == [
            original["id"] if stale else revision["id"]]
        assert bool(saved.get("proactive_outdated")) == stale


@pytest.mark.parametrize("stop", ["end_turn", "refusal", "max_tokens", "rpc"])
def test_live_failed_scheduled_revision_keeps_draft_until_successful_retry(tmp_path, monkeypatch, stop):
    runtime = CopilotRuntime()
    runtime.failure_stop = stop
    if stop != "end_turn":
        runtime.failure_frames = ["Error: Execution failed: private"]
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        launch = host.launch
        monkeypatch.setattr(host, "launch", lambda run: None)
        store = host.store
        chat = post(http, "/chats", {"provider": "copilot"})["id"]
        watch = post(http, "/watches", {"chat_id": chat, "kind": "schedule", "prompt": "Daily report",
                                        "cron": "0 9 * * 1", "timezone": "UTC"})
        job = post(http, f"/watches/{watch['id']}/check")["agent_run"]
        writer = store.add("run", chat_id=chat, watch_id=watch["id"], source_run_id=job["source_run_id"],
                           schedule_owner_chat_id=chat, assignment=job["assignment"], origin="watch",
                           status="completed", finished_at=now(), revision_run_id=job["id"])
        draft = store.add("message", chat_id=chat, run_id=writer["id"], role="assistant", content="Original report")
        store.update("run", writer["id"], final_message_id=draft["id"])
        store.update("chat", chat, latest_result_id=writer["id"])
        revision = store.update("run", job["id"], revision_of=writer["id"], revision_reviews=[], manual_trigger=False)
        async def finish(run):
            # finished_at is written before the chat in the same transaction.
            launch(run)
            await host.active[run["id"]]

        http.portal.call(finish, revision)
        failed = store.get("run", job["id"])
        assert failed["status"] == "failed" and failed.get("stop_reason") == "provider_error", failed["summary"]
        assert "private" not in failed["summary"]
        assert any(row["id"] == draft["id"] for row in store.recent_responses())
        store.update("run", job["id"], review_digest="previous")
        retry = post(http, f"/runs/{job['id']}/retry")["run"]
        assert retry["id"] == job["id"] and not retry.get("stop_reason")
        assert not retry.get("final_message_id") and not retry.get("review_digest")
        assert store.get("message", failed["final_message_id"])["mode"] == "run_failure"
        http.portal.call(finish, retry)
        assert store.get("run", job["id"])["status"] == "completed"
        assert store.get("chat", chat)["latest_result_id"] == job["id"]
        assert [row["preview"] for row in store.recent_responses()] == ["Recovered."]


@pytest.mark.parametrize("notice, sequenced", [("run_failure", True), (None, True), (None, False)])
def test_recovered_schedule_context_omits_failure_notices_but_keeps_transcript(tmp_path, notice, sequenced):
    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Daily report")["id"]
        report = store.add("run", origin="watch", chat_id=chat, schedule_owner_chat_id=chat,
                           watch_kind="schedule", owner_retried=True, status="completed", assignment="Daily report")
        old = store.event(report["id"], {"type": "delta", "text": "Old partial"})
        partial = store.add("message", chat_id=chat, run_id=report["id"], role="assistant",
                            first_event_seq=old, content="Old partial")
        failure = store.add("message", chat_id=chat, run_id=report["id"], role="assistant",
                            **({"mode": notice} if notice else {}), content="Retry this turn.")
        store.event(report["id"], {"type": "queued"})
        fresh = store.event(report["id"], {"type": "delta", "text": "Recovered."})
        result = store.add("message", chat_id=chat, run_id=report["id"], role="assistant",
                           **({"first_event_seq": fresh} if sequenced else {}), content="Recovered.")
        store.update("run", report["id"], final_message_id=result["id"])
        followup = store.add("run", origin="user", chat_id=chat, message_id="question")
        context = continuity.schedule_context(store, chat, None)
        turns = continuity.excerpts(store, followup, None, None)
        assert ([m["content"] for m in context], [m["text"] for m in turns[0]["messages"]]) == (
            ["Recovered."], ["Recovered."])
        assert store.get("message", failure["id"]) == failure
        assert store.get("message", partial["id"]) == partial
        attached, = orchestration.selected_chats(store, {"id": "other"}, [chat])
        assert [m["content"] for m in attached["messages"]] == ["Recovered."]


def test_attached_chat_keeps_context_before_repeated_failures(tmp_path):
    with closing(Store(tmp_path)) as store:
        chat = store.add("chat", title="Previous")["id"]
        store.add("message", chat_id=chat, role="assistant", content="Useful context")
        for _ in range(4):
            store.add("message", chat_id=chat, role="assistant", mode="run_failure", content="Retry this turn.")
        attached, = orchestration.selected_chats(store, {"id": "other"}, [chat])
        assert [m["content"] for m in attached["messages"]] == ["Useful context"]
        assert len(store.items("message", chat_id=chat)) == 5
