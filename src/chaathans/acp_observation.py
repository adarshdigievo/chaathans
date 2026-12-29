"""Read-only display of native ACP tool updates and adapter-reported terminal output."""

import hashlib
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
        if len(parts) == 1:
            return parts[0]
        if parts:
            return "\n".join(parts)
    return None


class TerminalChunk(str):
    """Terminal text already processed by the transport's stream redactor."""


def _record(value):
    return value if isinstance(value, dict) else {}


def terminal_output_field(meta):
    """Select the adapter's output field even when it only announces a terminal ID."""
    for field in ("terminal_output_delta", "terminal_output"):
        delta = _record(meta.get(field))
        if delta:
            return field, delta
    return None, {}


def _terminal_reference(content):
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "terminal":
                identifier = item.get("terminalId")
                if isinstance(identifier, str) and identifier:
                    return identifier


def _argument_marker(value):
    # An unusable marker must stay invalid after hashing.
    encoded = json.dumps(value, sort_keys=True)
    return "" if "[redacted]" in encoded else hashlib.sha256(encoded.encode()).hexdigest()


def complete_patch(content):
    return isinstance(content, list) and bool(content) and all(
        isinstance(item, dict) and item.get("type") == "diff"
        and isinstance(item.get("path"), str) and item["path"].strip()
        and isinstance(item.get("newText"), str) for item in content
    )


def action_markers(update):
    """Compare the action spelled out by a notification or an inline permission."""
    markers = {}
    if update.get("kind"):
        markers["kind"] = update["kind"]
    if _record(update.get("_meta")).get("is_mcp_tool_call") is True or update.get("mcp") is True:
        markers["mcp"] = "mcp"
    if complete_patch(update.get("content")):
        markers["patch"] = _argument_marker(update["content"])
    raw = update.get("rawInput")
    if raw is not None:
        # A terminal can echo just its command. Compare other inputs in
        # full without retaining private data or using the truncated preview.
        if "command" in _record(raw):
            command = raw["command"]
            argv = command if isinstance(command, list) else [command]
            valid = argv and all(isinstance(arg, str) for arg in argv) and argv[0].strip()
            value = ("command", command)
            if len(raw) > 1:
                # The same command can run in two different directories.
                markers["details"] = _argument_marker(raw)
        else:
            valid = raw.strip() if isinstance(raw, str) else isinstance(raw, (dict, list)) and raw
            value = ("input", raw)
        markers["arguments"] = _argument_marker(value) if valid else ""
    return markers


def retry_output_target(update, previous, current):
    """Match late output without relying on a tool ID shared by two commands."""
    meta = _record(update.get("_meta"))
    fields = ("terminal_info", "terminal_output", "terminal_output_delta", "terminal_exit")
    reference = _terminal_reference(update.get("content"))
    if (update.get("status") not in ("completed", "failed") and update.get("rawOutput") is None
            and not reference and not any(_record(meta.get(key)) for key in fields)):
        return "current"
    commands = {"previous": previous}
    if current is not None:
        commands["current"] = current
    # Every supplied marker must agree. An exit alone cannot disambiguate
    # later frames because adapters can append output after exit.
    markers = [("id", _record(meta.get(key)).get("terminal_id")) for key in fields]
    markers.append(("id", reference))
    markers.extend(action_markers(update).items())
    possible = set(commands)
    identified = current is None
    for field, value in markers:
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip() or "[redacted]" in value:
            return None
        matches = {name for name, state in commands.items() if state.get(field) == value}
        if len(matches) == 1:
            identified = True
        possible &= matches or {name for name, state in commands.items() if not state.get(field)}
    return possible.pop() if identified and len(possible) == 1 else None


def redact_terminal_output(original, session_id, credentials, prefixes):
    """Scrub appends and replacement snapshots before the first observable frame."""
    if not isinstance(original.get("toolCallId"), str):
        return
    call = (session_id if isinstance(session_id, str) else None, original["toolCallId"])
    meta = _record(original.get("_meta"))
    field, delta = terminal_output_field(meta)
    chunk = delta.get("data")
    raw = original.get("rawOutput")
    inputs = original.get("rawInput")
    # A tool can send its only terminal marker before a plain rawOutput.
    if (original.get("kind") == "execute" or isinstance(inputs, dict) and inputs.get("command")
            or _record(meta.get("terminal_info")) or _record(meta.get("terminal_exit"))
            or delta.get("terminal_id") or isinstance(chunk, str) or _terminal_reference(original.get("content"))
            or isinstance(raw, dict) and ("exitCode" in raw or "exit_code" in raw)):
        prefixes.setdefault(call, ("", 0))
    if not isinstance(chunk, str):
        chunk = text_result(raw) if call in prefixes else None
        if not chunk:
            # Even after status or exit, the adapter may append more output.
            # An ambiguous suffix stays private until a later frame decides it.
            return
        field = "rawOutput"
        prefixes[call] = ("", 0)
    # Work from wire text. A shorter credential already replaced by the
    # per-frame scrubber could otherwise hide a longer, split match.
    prefix, covered = prefixes[call]
    prefixes[call] = ("", 0)
    text = prefix + chunk
    parts = []
    for start, char in enumerate(text):
        hold = False
        end = start
        for secret in credentials:
            if not secret or secret[0] != char:
                continue
            if text.startswith(secret, start):
                end = max(end, start + len(secret))
            elif start + len(secret) > len(text) and secret.startswith(text[start:]):
                hold = True
        if end > start:
            if start >= covered:
                parts.extend((text[covered:start], "[redacted]"))
            covered = max(covered, end)
        if hold:
            # The suffix may overlap an already emitted marker. Remember
            # how much it covers so neither the marker nor its text repeats.
            prefixes[call] = text[start:], max(0, covered - start)
            text = text[:start]
            break
    parts.append(text[covered:])
    return field, TerminalChunk("".join(parts))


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
    meta = _record(update.get("_meta"))
    info = _record(meta.get("terminal_info"))
    _, delta = terminal_output_field(meta)
    exit_info = _record(meta.get("terminal_exit"))
    reference = _terminal_reference(content)
    identity = info.get("terminal_id") or delta.get("terminal_id") or exit_info.get("terminal_id") or reference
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
        terminal["id"] = fields["id"] = safe_message(identity)
    if info or reference or exit_info or command or update.get("kind") == "execute":
        fields["display"] = True
    if isinstance(command, (str, list)) and command:
        name = command if isinstance(command, str) else json.dumps(command, ensure_ascii=False)
        terminal["command"] = fields["command"] = safe_message(name)
    if event.get("title"):
        terminal["title"] = event["title"]
    cwd = info.get("cwd") or (raw.get("cwd") if isinstance(raw, dict) else None)
    if isinstance(cwd, str):
        fields["cwd"] = safe_message(cwd)
    # Both adapters append chunks. Standalone observers may receive
    # unfiltered frames, but never match against inserted markers again.
    chunk = delta.get("data")
    if credentials and not isinstance(chunk, TerminalChunk) and not isinstance(output, TerminalChunk):
        cleaned = redact_terminal_output(update, session_id, credentials, terminal.setdefault("prefixes", {}))
        if cleaned and cleaned[0] == "rawOutput":
            output = cleaned[1]
            event["result"] = safe_message(output)
        elif cleaned:
            chunk = cleaned[1]
    if isinstance(chunk, str):
        prior = terminal["raw"]
        raw_text = prior + chunk
        redacted = SECRET.sub("[redacted]", raw_text)[-OUTPUT_LIMIT:]
        sanitized_chunk = SECRET.sub("[redacted]", chunk)
        if "[redacted]" not in chunk and (SECRET.sub("[redacted]", prior) + sanitized_chunk)[-OUTPUT_LIMIT:] == redacted:
            fields["output_delta"] = sanitized_chunk[-OUTPUT_LIMIT:]
        else:
            fields["output"] = redacted
        terminal["raw"] = raw_text[-OUTPUT_LIMIT:]
        # Older activity clients consume the existing plain result field.
        event["result"] = safe_message(redacted)
        if len(raw_text) > OUTPUT_LIMIT:
            fields["truncated"] = True
    elif output is not None and (output or isinstance(output, TerminalChunk) or not terminal["raw"]):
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
