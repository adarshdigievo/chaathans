"""Read-only display of native ACP tool updates and adapter-reported terminal output."""

import json

from .acp_transport import safe_message
from .acp_workspace import SECRET
from .browser_evidence import omit_image_data

OUTPUT_LIMIT = 32_000
_CODE_MODE_WARNING = "Warning: Code Mode is unavailable because code-mode host is disabled."


def codex_setup_notice(line):
    return line.rstrip() in {
        _CODE_MODE_WARNING,
        _CODE_MODE_WARNING + " Code mode will fail closed; enable `features.code_mode_host` and install `codex-code-mode-host`.",
    }


def text_result(value):
    """Extract plain tool output without serializing binary attachments into the event log."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = [text for item in value if (text := text_result(item)) is not None]
        return "\n".join(parts) if parts else None
    if isinstance(value, dict):
        if value.get("type") == "content":
            return text_result(value.get("content"))
        if value.get("type") == "text" and isinstance(value.get("text"), str):
            return value["text"]
        parts = [value[k] for k in ("stdout", "stderr") if isinstance(value.get(k), str)]
        if parts:
            return "\n".join(parts)
    return None


def observe_tool(update, session_id, terminals, *, credentials=()):
    """Return the partial tool event and optional terminal-exit evidence for its run."""
    call = update["toolCallId"]
    event = {"type": "tool", "id": call, "session_id": session_id}
    for key in ("title", "kind", "status"):
        if update.get(key) is not None:
            event[key] = safe_message(update[key])
    raw = update.get("rawInput")
    if raw is not None:
        event["input"] = safe_message(json.dumps(raw, ensure_ascii=False))
    if update.get("locations") is not None:
        event["locations"] = [safe_message(item["path"]) for item in update["locations"][:24]
                              if isinstance(item, dict) and isinstance(item.get("path"), str)]
    content = update.get("content")
    if content is not None:
        event["result"] = safe_message(json.dumps(omit_image_data(content), ensure_ascii=False))
    meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
    info = meta.get("terminal_info") or {}
    delta = meta.get("terminal_output_delta") or meta.get("terminal_output") or {}
    exit_info = meta.get("terminal_exit") or {}
    refs = [item.get("terminalId") for item in (content or []) if isinstance(item, dict) and item.get("type") == "terminal"]
    identity = info.get("terminal_id") or delta.get("terminal_id") or exit_info.get("terminal_id") or next(iter(refs), None)
    command = raw.get("command") if isinstance(raw, dict) else None
    raw_result = update.get("rawOutput")
    # Codex uses "execute" for MCP calls, even for a remote search with no shell.
    mcp = (meta.get("is_mcp_tool_call") is True or terminals.get(call, {}).get("mcp")
           or isinstance(raw, dict) and isinstance(raw.get("server"), str) and isinstance(raw.get("tool"), str))
    if mcp:
        state = terminals.setdefault(call, {"raw": "", "command": None, "title": None})
        state["mcp"] = event["mcp"] = True
        if not content:
            result = raw_result.get("result") if isinstance(raw_result, dict) else None
            output = text_result(result.get("content")) if isinstance(result, dict) else text_result(raw_result)
            if output is not None:
                event["result"] = safe_message(output)
        if not (identity or info or delta or exit_info or state.get("execution")):
            return event, None
    exit_code = raw_result.get("exit_code", raw_result.get("exitCode")) if isinstance(raw_result, dict) else None
    output = text_result(raw_result)
    if output is not None and not event.get("result"):
        event["result"] = safe_message(output)
    if not (identity or command or update.get("kind") == "execute" or call in terminals or exit_code is not None):
        return event, None
    terminal = terminals.setdefault(call, {"raw": "", "command": None, "title": None})
    if command or identity or update.get("kind") == "execute":
        terminal["execution"] = True
    fields = {}
    if identity:
        fields["id"] = safe_message(identity)
    if info or refs or exit_info or command or update.get("kind") == "execute":
        fields["display"] = True
    if isinstance(command, (str, list)) and command:
        name = command if isinstance(command, str) else json.dumps(command, ensure_ascii=False)
        terminal["command"] = fields["command"] = safe_message(name)
    if event.get("title"):
        terminal["title"] = event["title"]
    cwd = info.get("cwd") or (raw.get("cwd") if isinstance(raw, dict) else None)
    if isinstance(cwd, str):
        fields["cwd"] = safe_message(cwd)
    if isinstance(delta.get("data"), str):
        # Both adapters use append chunks for terminal_output and terminal_output_delta.
        chunk = delta["data"]
        prior = terminal["raw"]
        raw_text = prior + chunk
        # The transport scrubs each frame separately. A credential split
        # across output chunks becomes visible only after joining them.
        for secret in credentials:
            if secret:
                raw_text = raw_text.replace(secret, "[redacted]")
        redacted = SECRET.sub("[redacted]", raw_text)[-OUTPUT_LIMIT:]
        sanitized_chunk = SECRET.sub("[redacted]", chunk)
        if (SECRET.sub("[redacted]", prior) + sanitized_chunk)[-OUTPUT_LIMIT:] == redacted:
            fields["output_delta"] = sanitized_chunk[-OUTPUT_LIMIT:]
        else:
            fields["output"] = redacted
        terminal["raw"] = raw_text[-OUTPUT_LIMIT:]
        # Older activity clients consume the existing plain result field.
        event["result"] = safe_message(redacted)
        if len(raw_text) > OUTPUT_LIMIT:
            fields["truncated"] = True
    elif output is not None and (output or not terminal["raw"]):
        terminal["raw"] = output[-OUTPUT_LIMIT:]
        fields["output"] = SECRET.sub("[redacted]", output)[-OUTPUT_LIMIT:]
        fields["truncated"] = len(output) > OUTPUT_LIMIT
    if exit_info:
        exit_code = exit_info.get("exit_code")
        terminal["exit_code"] = exit_code
        if isinstance(exit_info.get("signal"), str):
            fields["signal"] = safe_message(exit_info["signal"])
        fields["exited"] = True
    if type(exit_code) is int:
        fields["exit_code"] = exit_code
        terminal["exit_code"] = exit_code
    if fields:
        event["terminal"] = fields
    evidence = None
    done = update.get("status") in ("completed", "failed") and terminal.get("execution")
    exit_code = terminal.get("exit_code")
    if exit_info or (done and type(exit_code) is int):
        terminal["exited"] = True
    if terminal.get("exited"):
        outcome = f"Exit code {exit_code}." if type(exit_code) is int else "Terminal exited."
        evidence = {
            "type": "evidence", "kind": "check", "title": terminal["command"] or terminal["title"] or "Agent command",
            "session_id": session_id, "tool_call_id": call,
            "content": outcome + "\n" + SECRET.sub("[redacted]", terminal["raw"]),
            **({"exit_code": exit_code} if type(exit_code) is int else {}),
        }
        if evidence == terminal.get("last_evidence"):
            return event, None
        terminal["last_evidence"] = evidence
    return event, evidence
