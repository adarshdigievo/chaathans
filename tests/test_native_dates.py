import asyncio
import json
from datetime import datetime
from uuid import uuid4

import pytest

from chaathans.native_dates import copilot_last_message, native_timestamp
from chaathans.native_sessions import codex_history
from test_core_api import client
from test_native_history import HistoryRuntime
from test_native_provider_history import NativeCodex


@pytest.mark.parametrize("value", [False, "", "2025-07-01", "2025-07-01T20:40:00", "bad", 10**100, float("nan")])
def test_malformed_or_ambiguous_native_dates_are_unknown(value):
    assert native_timestamp(value) is None


@pytest.mark.parametrize("paginated", [True, False])
def test_codex_reads_recorded_item_times_from_both_history_formats(paginated):
    class TimedCodex(NativeCodex):
        async def request(self, method, params):
            result = await super().request(method, params)
            if method == "thread/items/list":
                result["data"][0]["startedAtMs"] = 1_700_000_000_001
                result["data"][0]["completedAtMs"] = 1_700_000_003_721
            elif method == "thread/read" and params.get("includeTurns"):
                turn = result["thread"]["turns"][0]
                turn["completedAt"] = 1_700_000_004
                for item in turn["items"]:
                    item["completedAtMs"] = 1_700_000_003_721
            return result

    replay = asyncio.run(codex_history(TimedCodex(paginated), None, "one", "/work"))
    assert [m["timestamp"] for m in replay["messages"]] == ["2023-11-14T22:13:23.721000Z"] * 2
    if not paginated:
        assert replay["updated_at"] == "2023-11-14T22:13:24Z"


@pytest.mark.parametrize(("last_message", "session_date", "expected_activity"), [
    ("2025-07-01T20:40:00+05:30", "2026-11-21T10:00:00Z", "2025-07-01T15:10:00Z"),
    (None, 1_751_385_000_000, "2025-07-01T15:50:00Z"),
    ("invalid", None, None),
])
def test_import_stores_native_activity_separately_from_import_time(tmp_path, last_message, session_date, expected_activity):
    runtime = HistoryRuntime(tmp_path)

    async def listing(provider, cursor):
        session_created_at = "2025-07-05T00:00:00Z" if expected_activity else None
        return {"sessions": [{"id": "session", "title": "History", "updated_at": session_date,
                              "created_at": session_created_at}]}

    async def replay(provider, session_id, cwd):
        return {"messages": [
            {"role": "user", "text": "Earlier", "timestamp": "2025-07-01T15:00:00Z" if expected_activity else None},
            {"role": "assistant", "text": "Finished", "timestamp": last_message},
        ]}

    runtime.list_native_sessions = listing
    runtime.load_native_session = replay
    with client(tmp_path / "data", runtime) as http:
        endpoint = "/api/providers/test/sessions"
        imported = http.post(endpoint + "/import", json={"session_id": "session"}).raise_for_status().json()
        chat = http.get("/api/chats/" + imported["chat_id"]).raise_for_status().json()
        source = chat["native_import"]
        imported_at = source["imported_at"]
        assert datetime.fromisoformat(imported_at).tzinfo
        assert source["last_activity_at"] == expected_activity
        assert chat["updated_at"] == (expected_activity or imported_at)
        assert chat["created_at"] == ("2025-07-01T15:00:00Z" if expected_activity else imported_at)
        last = chat["messages"][-1]
        if last_message and last_message != "invalid":
            assert last["created_at"] == expected_activity and not last.get("native_time_unknown")
        else:
            assert last["created_at"] == imported_at and last["native_time_unknown"]


@pytest.mark.parametrize("replay_time", [None, "2025-02-11T10:10:10Z"])
def test_copilot_import_uses_the_replay_time_or_recovers_it_from_local_events(tmp_path, monkeypatch, replay_time):
    sid, uid = str(uuid4()), str(uuid4())
    root, cwd = tmp_path / "copilot", str(tmp_path / "project")
    monkeypatch.setenv("COPILOT_HOME", str(root))
    session = root / "session-state" / sid
    session.mkdir(parents=True)
    stamp = "2025-02-12T10:10:10Z"
    source = [
        {"type": "session.start", "data": {"sessionId": sid, "context": {"cwd": cwd}}},
        {"type": "tool.output", "data": {"content": "x" * 1_100_000}},
        {"type": "assistant.message", "timestamp": stamp, "data": {"content": "Finished"}},
        {"type": "assistant.turn_end", "timestamp": "2025-02-15T00:00:00Z"},
        {"type": "assistant.message", "timestamp": "2200-01-01T00:00:00Z", "data": {"content": "Later"}},
    ]
    events = session / "events.jsonl"
    events.write_text("\n".join(json.dumps(event) for event in source))
    provider = HistoryRuntime(tmp_path)
    provider.providers = lambda: [{"id": "copilot", "available": True}]

    async def listing(*args):
        return {"sessions": [{"id": sid, "title": "History", "cwd": cwd, "updated_at": "2025-02-15T00:00:00Z"}]}

    async def replay(*args):
        return {"messages": [{"role": "assistant", "text": "Finished", "timestamp":replay_time}]}

    provider.list_native_sessions = listing
    provider.load_native_session = replay
    with client(tmp_path / "data", provider) as http:
        imported = http.post("/api/providers/copilot/sessions/import",
                             json={"session_id": sid, "project_id": None}).raise_for_status().json()
        chat = http.get("/api/chats/" + imported["chat_id"]).raise_for_status().json()
        assert chat["updated_at"] == chat["messages"][-1]["created_at"] == (replay_time or stamp)
        assert not chat["messages"][-1].get("native_time_unknown")

    cutoff = "2026-01-01T00:00:00Z"
    assert copilot_last_message(root, sid, cutoff, cwd=cwd, message={"role":"user", "text":"Finished"}) is None
    assert copilot_last_message(root, sid, cutoff, cwd=cwd, message={"role":"assistant", "text":"Different"}) is None
    assert copilot_last_message(root, sid, cutoff, cwd=str(tmp_path)) is None
    (root / "session-state" / uid).mkdir()
    (root / "session-state" / uid / "events.jsonl").symlink_to(events)
    assert copilot_last_message(root, uid, cutoff) is None


def test_undated_copilot_reply_needs_an_unambiguous_matching_turn(tmp_path):
    session_id = str(uuid4())
    directory = tmp_path / "session-state" / session_id
    directory.mkdir(parents=True)
    events = [{"type":"session.start", "data":{"sessionId":session_id}}]
    for day in (1, 2):
        for role, text, minute in (("user",f"Check batch {day}",0), ("assistant","Done",1)):
            events.append({"type":role+".message", "timestamp":f"2025-01-0{day}T09:0{minute}:00Z", "data":{"content":text}})
    (directory / "events.jsonl").write_text("\n".join(map(json.dumps,events)))
    def lookup(previous=None):
        return copilot_last_message(tmp_path, session_id, "2026-01-01T00:00:00Z",
                                    message={"role":"assistant", "text":"Done"}, previous=previous)
    assert lookup() is None
    assert lookup({"role":"user", "text":"Check batch 1"}) is None
    assert lookup({"role":"user", "text":"Check batch 2", "timestamp":"2025-01-02T09:00:00Z"}) == "2025-01-02T09:01:00Z"
