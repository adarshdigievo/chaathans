"""Persist two preferences from one owner message for the headless Undo test."""

import sys
from pathlib import Path

from chaathans.native_extensions import record_proposal

sys.path.insert(0, "tests")
from test_core_api import client, post


with client(Path(sys.argv[1]) / "state") as http:
    chat = post(http, "/chats", {"title": "Weekly work log"})
    original = post(http, "/memories", {"chat_id": chat["id"], "content": "Group entries by month."})
    weekly = "For this chat, group work log entries by week."
    writing = "For my public articles, include a runnable example near the introduction."
    store = http.app.state.host.store
    msg = store.add("message", chat_id=chat["id"], role="user", auto_save_eligible=True,
                    content=weekly + "\n\n" + writing)
    run = store.add("run", origin="user", project_id=None, chat_id=chat["id"], message_id=msg["id"],
                    title="Update my feedback", status="completed", provider="test")
    store.update("message", msg["id"], run_id=run["id"])
    for text, fields in [
        (weekly, {"scope": "chat", "operation": "revise", "feedback_basis": "conversation_convention",
                  "memory_id": original["id"], "expected_revision": 1}),
        (writing, {"scope": "global", "feedback_basis": "personal_preference"}),
    ]:
        result = record_proposal(store, run, {"tool": "propose_rule", "arguments": {
            **fields, "kind": "preference", "content": text, "owner_excerpt": text, "owner_message_ref": msg["id"],
        }})
        assert result.get("status") in ("updated", "saved"), result
    legacy = post(http, "/chats", {"title": "Historical save"})
    rule = post(http, "/memories", {"chat_id": legacy["id"], "content": "Show the raw counts."})
    store.add("message", role="user", chat_id=legacy["id"], content="Save my counts rule.",
              memory_id=rule["id"], memory_undo=True)
