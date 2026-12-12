"""Exercise Claude's pinned SDK against a disposable local transcript."""

import json
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4


def test_claude_history_lists_visible_text_and_forks_independently(tmp_path):
    root = Path(__file__).resolve().parents[1]
    project = tmp_path / "sample"
    project.mkdir()
    config = tmp_path / "claude"
    sessions = config / "projects" / re.sub(r"[^a-zA-Z0-9]", "-", str(project))
    sessions.mkdir(parents=True)
    session_id = str(uuid4())
    original = sessions / f"{session_id}.jsonl"
    timestamp = "2026-11-15T03:04:05.000Z"
    rows = []

    def message(role, content, **metadata):
        rows.append({
            "type": role, "uuid": str(uuid4()), "parentUuid": rows[-1]["uuid"] if rows else None,
            "sessionId": session_id, "cwd": str(project), "timestamp": timestamp, "isSidechain": False,
            "message": {"role": role, "content": content}, **metadata,
        })

    message("user", "Inspect the sample")
    message("assistant", [{"type": "thinking", "thinking": "hidden"},
                          {"type": "tool_use", "id": "call", "name": "Read", "input": {"path": "hidden"}}])
    message("user", [{"type": "tool_result", "tool_use_id": "call", "content": "tool data"}])
    message("user", "internal", isMeta=True)
    message("assistant", [{"type": "text", "text": "It works."}])
    rows[-1]["message"]["model"] = "recorded-model"
    original.write_text("".join(json.dumps(row) + "\n" for row in rows))
    initial = original.read_bytes()

    def invoke(action, **fields):
        return subprocess.run(
            ["node", str(root / "src/chaathans/claude_history.cjs"), str(root / "agents")],
            input=json.dumps({"action": action, **fields}), capture_output=True, text=True, timeout=20,
            env={**os.environ, "CLAUDE_CONFIG_DIR": str(config)},
        )

    listing = json.loads(invoke("list").stdout)
    assert [item["id"] for item in listing["sessions"]] == [session_id]
    assert listing["sessions"][0]["cwd"] == str(project) and listing["next_cursor"] is None
    source = {"id": session_id, "cwd": str(project)}
    replay = json.loads(invoke("load", **source).stdout)
    assert json.loads(invoke("load", id=session_id).stdout)["cwd"] == str(project)
    assert replay["can_resume"] and [(m["role"], m["text"]) for m in replay["messages"]] == [
        ("user", "Inspect the sample"), ("assistant", "It works."),
    ]
    assert replay["messages"][0]["timestamp"] == timestamp
    assert replay["messages"][1]["model"] == "recorded-model"
    assert invoke("fork", id=session_id, cwd=str(tmp_path)).returncode != 0
    assert list(sessions.glob("*.jsonl")) == [original] and original.read_bytes() == initial
    branch = json.loads(invoke("fork", **source).stdout)["id"]
    assert branch != session_id and original.read_bytes() == initial
    copy = json.loads(invoke("load", id=branch, cwd=str(project)).stdout)
    assert [(m["role"], m["text"]) for m in copy["messages"]] == [
        (m["role"], m["text"]) for m in replay["messages"]
    ]
