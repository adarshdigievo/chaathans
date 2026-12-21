import asyncio
from contextlib import closing
import json
from types import SimpleNamespace

from chaathans import orchestration, review_worker
from chaathans.store import Store


def test_worker_feedback_available_only_to_writer_with_its_own_packet():
    class Channel:
        def __init__(self, calls):
            self.calls = iter(calls)
            self.responses = []

        async def readline(self):
            call = next(self.calls, None)
            if not call:
                return b""
            return json.dumps({"id": "call", "call": call}).encode()

        def write(self, body):
            self.responses.append(json.loads(body)["result"])

        async def drain(self):
            pass

    async def unexpected(_):
        raise AssertionError("Reading feedback must not stage a workspace proposal")

    def send(rows, *, review=False):
        worker = review_worker.ReviewSession()
        worker.github_feedback = rows
        channel = Channel([{"id": 0, "method": "tools/list"}, *[
            {"id": i + 1, "method": "tools/call", "params": {"name": "read_github_feedback", "arguments": args}}
            for i, args in enumerate(({}, {"index": 1, "offset": 4000}, {"index": -1}, {"offset": True},
                                     {"index": 3}, {"path": "../file"}))
        ]])
        worker.proc = SimpleNamespace(stdin=channel, stdout=channel)
        asyncio.run(worker.serve(unexpected, review))
        return channel.responses

    rows = [{"source_id": 1, "content": "a" * 8000},
            {"source_id": 2, "content": "b" * 5000 + "tail", "url": "https://example.org/comment"}]
    listing, first, last, *invalid = send(rows)
    assert "read_github_feedback" in {tool["name"] for tool in listing["result"]["tools"]}
    first, last = [json.loads(r["result"]["content"][0]["text"]) for r in (first, last)]
    assert first["next"] == {"index": 1, "offset": 4000} and last["next"] is None
    assert first["items"][1]["content"] + last["items"][0]["content"] == rows[1]["content"]
    assert all(r["result"]["isError"] for r in invalid)
    for hidden in (send([]), send(rows, review=True)):
        assert "read_github_feedback" not in {t["name"] for t in hidden[0]["result"]["tools"]}
        assert hidden[1]["error"]["code"] == -32601


def test_feedback_reads_stay_on_the_verified_commit_without_maintainer_commands(tmp_path, monkeypatch):
    from chaathans import artifacts, pr_checks, pr_review_source
    from chaathans.host import Host

    revision = "a" * 40
    calls = []

    async def prepared(store, run, stop):
        return None  # The fixture below represents a verified, partial checkout.

    def read(source, arguments):
        calls.append((source["repository"], source["revision"], arguments["path"]))
        return {"text": "pinned text"}

    async def run_agent(*, emit, extensions, **kwargs):
        # A refresh during the turn must not redirect a read to a later commit.
        store.update("run", sensor["id"], revision="b" * 40)
        assert extensions["pr_files"] and not extensions.get("pr_tests")
        result = await emit({"type": "read_pr_file", "arguments": {"path": "missing.py"}})
        assert result["text"] == "pinned text"
        assert "error" in await emit({"type": "run_pr_tests", "arguments": {"runner": "configured"}})
        return {"text": "Checked the additional file.", "session_id": kwargs["session_key"]}

    async def exercise():
        runtime = SimpleNamespace(providers=lambda: [{"id": "copilot", "available": True}], run_agent=run_agent)
        host = Host(store, runtime)
        try:
            run = orchestration.queue_watch(store, watch, sensor)
            host.launch(run)
            await host.active[run["id"]]
            result = store.get("run", run["id"])
            assert result["status"] == "completed", result["summary"]
        finally:
            await host.stop()

    monkeypatch.setattr(pr_checks, "before_dispatch", prepared)
    monkeypatch.setattr(pr_checks, "read_pinned_file", read)
    root = tmp_path / "repo"
    root.mkdir()
    with closing(Store(tmp_path / "data")) as store:
        project = store.add("project", name="Lib", path=str(root), provider="copilot", role="contributor")
        watch = store.add("watch", enabled=True, account="owner", name="Feedback", repository="org/lib",
                          kind="github_notifications", inbox_mode="contributor", project_id=project["id"])
        chat = store.add("chat", title="Review", project_id=project["id"], origin="watch", archived=False)
        contents = {"app.py": pr_review_source.tree_record("app.py", b"pass\n")}
        sensor = store.add("run", title="Review", summary="", evidence=[], provider="github-inbox", origin="watch",
                           project_id=project["id"], chat_id=chat["id"], watch_id=watch["id"], status="completed",
                           repository="org/lib", remote_kind="pr", subject_number=7, github_work="feedback_fix",
                           revision=revision, verified_source_revision=revision, review_source_version=3,
                           source_fixture=artifacts.save(store.directory, json.dumps(contents).encode()))
        asyncio.run(exercise())
        assert calls == [("org/lib", revision, "missing.py")]


def test_long_pr_discussion_does_not_crowd_out_the_triggering_feedback():
    feedback = {"kind":"feedback", "title":"Contributor", "content":"I pushed a correction. Please check again."}
    history = [{"kind":"discussion", "content":"x" * 3000} for _ in range(10)]
    sensor = {"id":"source", "source_fixture":"snapshot", "github_work":"feedback_fix", "evidence":[feedback,*history]}
    items = orchestration.source_evidence(sensor)["items"]
    assert any(item["kind"] == "feedback" and item["content"] == feedback["content"] for item in items)
