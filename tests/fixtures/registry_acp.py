"""ACP subprocess for testing generic login, tool approval, models and usage."""

import json
import os
import sys
import time
from pathlib import Path


def send(**fields):
    print(json.dumps({"jsonrpc": "2.0", **fields}), flush=True)


def update(kind, **fields):
    send(method="session/update", params={"sessionId": "conversation", "update": {"sessionUpdate": kind, **fields}})


state = Path(os.environ["XDG_DATA_HOME"])
logged_in = state / "signed-in"
count = 0
mode = "plan"
model = "small"


def config():
    selector = {"id": "native-controls", "category": "mode", "type": "select", "name": "Workflow",
                "currentValue": mode, "options": [{"value": "plan", "name": "Plan"},
                    *([] if model == "large" else [{"value": "v/a", "name": "Agent decides"}])]}
    return [{"id": "model", "category": "model", "type": "select", "currentValue": model,
             "options": [{"value": s, "name": s.title()} for s in ("small", "large")]}, selector]


for line in sys.stdin:
    request = json.loads(line)
    mid, method, params = request["id"], request["method"], request["params"]
    fault = state / "fail-once"
    if fault.exists():
        at, reply = fault.read_text().split(":", 1)
        if method == at:
            fault.unlink()
            if reply == "exit":
                sys.exit(1)
            if reply == "network":
                send(id=mid, error={"code": -32603, "message": "Failed to fetch"})
                continue
            send(id=mid, result=json.loads(reply))
            continue
    if method == "initialize":
        result = {"protocolVersion": 1, "agentInfo": {"name": "registry-fixture"},
                  "agentCapabilities": {"loadSession": True, "promptCapabilities": {"image": True}},
                  "authMethods": [{"id": "browser", "name": "Local browser"},
                                  {"id": "native", "name": "Terminal login", "type": "terminal"}]}
    elif method == "authenticate":
        if params["methodId"] != "browser":
            raise ValueError("Invalid auth method")
        logged_in.touch()
        result = {}
    elif method in {"session/new", "session/load"}:
        if not logged_in.exists():
            send(id=mid, error={"code": -32000, "message": "Authentication required"})
            continue
        with (state / "sessions.jsonl").open("a", encoding="utf-8") as log:
            print(json.dumps({"cwd": params["cwd"], "servers": [s["name"] for s in params["mcpServers"]]}), file=log)
        update("available_commands_update", availableCommands=[{"name": "status"}, {"name": "logout"}])
        result = {"sessionId": "conversation", "models": {"currentModelId": "small",
                  "availableModels": [{"modelId": "small", "name": "Small"}, {"modelId": "large", "name": "Large"}]}}
        if (state / "test-modes").exists():
            dialect = (state / "test-modes").read_text()
            result["modes"] = {"currentModeId": mode, "availableModes": [
                {"id": c["value"], "name": c["name"]} for c in config()[1]["options"]]}
            if dialect != "legacy":
                result["configOptions"] = config()
    elif method == "session/set_config_option":
        if params["configId"] == "model":
            model = params["value"]
        elif params["configId"] == "native-controls":
            assert params["value"] in {o["value"] for o in config()[1]["options"]}
            if not (state / "refuse-mode").exists():
                mode = params["value"]
        else:
            raise ValueError("Unsupported config option")
        result = {"configOptions": config()}
    elif method == "session/set_mode":
        mode = params["modeId"]
        result = {}
    elif method == "session/set_model":
        result = {}
    elif method == "session/prompt":
        count += 1
        if (state / "test-modes").exists():
            with (state / "mode-prompts").open("a") as prompts:
                print(mode, file=prompts)
            update("agent_message_chunk", content={"type": "text", "text": f"Mode {mode}."})
            send(id=mid, result={"stopReason": "end_turn"})
            continue
        if (state / "test-command-updates").exists():
            blocks = params["prompt"]
            text = blocks[0]["text"] if len(blocks) == 1 else ""
            update("agent_message_chunk", content={"type": "text", "text": text if text.startswith("/") else "Ready."})
            send(id=mid, result={"stopReason": "end_turn"})
            if count == 1:
                deadline = time.monotonic() + 10
                while not (state / "change-commands").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                update("available_commands_update", availableCommands=[{"name": "usage"}])
            continue
        send(id="opaque-tool", method="session/request_permission", params={
            "sessionId": "conversation", "toolCall": {"toolCallId": "opaque", "kind": "read", "title": "Read sample"},
            "options": [{"kind": "allow_once", "optionId": "yes", "name": "Allow once"}],
        })
        assert json.loads(next(sys.stdin))["result"]["outcome"] == {"outcome": "cancelled"}
        send(id="tool-request", method="session/request_permission", params={
            "sessionId": "conversation", "toolCall": {"toolCallId": "read", "kind": "read", "title": "Read sample",
                                                      "rawInput": {"command": "cat sample.txt"}},
            "options": [{"kind": "allow_once", "optionId": "yes", "name": "Allow once"},
                        {"kind": "reject_once", "optionId": "no", "name": "Decline"}],
        })
        answer = json.loads(next(sys.stdin))["result"]["outcome"]
        text = f"Decision {answer.get('optionId', 'cancelled')} in turn {count}."
        update("agent_message_chunk", content={"type": "text", "text": text})
        update("usage_update", used=7, size=64000)
        result = {"stopReason": "end_turn", "usage": {"totalTokens": 7}}
    else:
        send(id=mid, error={"code": -32601, "message": "Method not available"})
        continue
    send(id=mid, result=result)
