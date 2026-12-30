"""Bidirectional ACP v1 JSON-RPC over a local adapter's stdio."""

import asyncio
import contextlib
import json
import os
import signal
import subprocess
from pathlib import Path

from .acp_workspace import SECRET


# Distinguish a provider's withdrawal from a host shutdown, which saves the form.
FORM_WITHDRAWN = object()
PERMISSION_WITHDRAWN = object()


def process_group():
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


async def stop_process_group(process):
    """Stop an adapter or a short-lived CLI probe, including any SDK children."""
    if os.name == "nt":
        # Keep the root alive while taskkill resolves its descendants.
        if process.returncode is None:
            taskkill = (
                Path(os.environ.get("SystemRoot", r"C:\Windows"))
                / "System32"
                / "taskkill.exe"
            )
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                await asyncio.to_thread(
                    subprocess.run,
                    [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                )
    else:
        with contextlib.suppress(OSError):
            process.stdin.close()
        # A stopped adapter can leave an SDK or MCP child in its process group.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), 1.5)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    await process.wait()


class AgentError(RuntimeError):
    def __init__(self, message, *, code=None, rpc_rejection=False):
        super().__init__(message)
        self.code = code
        self.rpc_rejection = rpc_rejection


class AgentResponseError(AgentError):
    """The adapter ended the turn with a provider failure instead of an answer."""


class AgentUpdateRequired(AgentError):
    """The installed CLI cannot support the requested secure startup."""


class AgentDisconnected(AgentError):
    def __init__(self):
        super().__init__("The adapter disconnected. Check that its CLI can start, then retry.")


class AgentConnectionFailed(AgentError):
    """The provider reported a network failure, without its raw diagnostic."""


class AgentStartupOffline(AgentConnectionFailed):
    """The connection failed before the agent could receive a prompt."""


class AgentAuthenticationRequired(AgentError):
    """The adapter explicitly returned ACP's authentication-required error."""

    @classmethod
    def from_error(cls, error):
        if not isinstance(error, dict) or error.get("code") != -32000:
            return None
        data = error.get("data")
        if isinstance(data, dict) and (data.get("reason") == "claude_subscription_not_supported" or
                                      data.get("startupFailureReason") in ("org_pin_mismatch", "org_config_refused")):
            return None
        return cls("The agent requires sign-in through its local client.")


def connection_error(error):
    if not isinstance(error, dict):
        return None
    data = error.get("data")
    if error.get("code") == -32603 and isinstance(data, dict):
        if data.get("category") == "connection":
            return AgentConnectionFailed("The agent could not connect. Check your network connection and retry.")
        # The adapter wraps SDK startup failures as "Internal error". Never
        # forward raw details, which can contain private configuration.
        details = data.get("details")
        if isinstance(details, str) and "too old to read MCP servers" in details:
            return AgentUpdateRequired("Update Claude Code to load MCP servers securely, then retry.", code=-32603)
    return AgentAuthenticationRequired.from_error(error)


def safe_message(value):
    return SECRET.sub("[redacted]", str(value))[:1000]


# Fixed ACP permission identifiers are compared locally. Free-form mode labels,
# tool inputs, model names and custom mode IDs still go through redaction.
PERMISSION_MODES = ("default", "auto", "acceptEdits", "bypassPermissions", "plan", "dontAsk",
                    "agent-full-access", "read-only", "agent-read-only", "permission-profile:chaathans-workspace")


class PermissionGrant(dict):
    """Keep a local validity check alongside a JSON-serializable ACP reply."""

    def __init__(self, option, still_allowed, notify_owner=None):
        super().__init__(outcome={"outcome": "selected", "optionId": option})
        self.still_allowed = still_allowed
        self.notify_owner = notify_owner


class RedactedTool(dict):
    """The adapter has different permission inputs. Never authorize this call."""


class LateToolStatus(dict):
    """Tool output or status buffered before another prompt, for display only."""

    def __init__(self, update):
        # Select only output from the already scrubbed frame. Never copy
        # inputs, patches, locations or provider-specific approval metadata.
        self.activity_key = getattr(update, "approval_key", update["toolCallId"])
        super().__init__({key: update[key] for key in ("sessionUpdate", "toolCallId", "rawOutput")
                          if key in update})
        if update.get("status") in ("completed", "failed"):
            self["status"] = update["status"]
        meta = update.get("_meta")
        if isinstance(meta, dict):
            fields = ("terminal_info", "terminal_output", "terminal_output_delta", "terminal_exit")
            self["_meta"] = {key: meta[key] for key in fields if isinstance(meta.get(key), dict)}


def _approval_meta(meta):
    """Only terminal output text is display-only. Preserve IDs and all other metadata."""
    if not isinstance(meta, dict):
        return meta
    result = meta.copy()
    for field in ("terminal_output", "terminal_output_delta"):
        chunk = meta.get(field)
        if isinstance(chunk, dict) and isinstance(chunk.get("data"), str):
            result[field] = {**chunk, "data": ""}
    return result


def redact_payload(message, field, request_method, secret):
    """Decode permission notifications before scrubbing their user-controlled values."""
    payload = message[field]
    options = None
    if isinstance(payload, dict) and field == "result" and request_method in (
        "session/new", "session/load", "session/resume", "session/set_config_option",
    ):
        options = payload.get("configOptions")
    if (field == "params" and message.get("method") == "session/request_permission"
            and isinstance(payload, dict) and isinstance(payload.get("options"), list)):
        # Keep the protocol key separate from an identically named tool input.
        clean = redact_credential({k: v for k, v in payload.items() if k != "options"}, secret, session=True)
        clean["options"] = [redact_credential(entry, secret, permission=True) for entry in payload["options"]]
        # Keep the marker local and sticky across multiple credentials. Literal
        # "[redacted]" in a user's command is not evidence of a substitution.
        # A scrubbed display name cannot change the chosen option. Keep the
        # cleaned name for display, but compare every other field as before.
        def decision(option):
            if not isinstance(option, dict):
                return option
            return {k: v for k, v in option.items() if k != "name"}

        def evidence(request):
            return {**request, "options": [decision(o) for o in request["options"]]}

        if isinstance(payload, RedactedTool) or evidence(clean) != evidence(payload):
            return RedactedTool(clean)
        return clean
    if (field == "params" and message.get("method") == "session/update"
            and "id" not in message and isinstance(payload, dict)):
        update = payload.get("update")
        kind = update.get("sessionUpdate") if isinstance(update, dict) else None
        if kind in ("tool_call", "tool_call_update"):
            # The session can reuse these fields for a later permission request.
            # Preserve the notification envelope even for a secret like "update".
            clean = redact_credential({k: v for k, v in update.items() if k not in ("sessionUpdate", "toolCallId")}, secret)
            clean["sessionUpdate"] = kind
            clean["toolCallId"] = redact_credential(update.get("toolCallId"), secret)
            fields = ("toolCallId", "rawInput", "title", "name", "kind", "content", "locations")
            # Scrubbing either the status key or its terminal value must
            # still revoke permission for the finished call.
            if update.get("status") in ("completed", "failed"):
                fields += ("status",)
            missing = object()
            if (isinstance(update, RedactedTool)
                    or _approval_meta(clean.get("_meta", missing)) != _approval_meta(update.get("_meta", missing))
                    or any(clean.get(k, missing) != update.get(k, missing) for k in fields)):
                clean = RedactedTool(clean)
            return {"sessionId": redact_credential(payload.get("sessionId"), secret), "update": clean}
        if kind in ("config_option_update", "current_mode_update"):
            # Pass only the fields consumed by the permission observer. A credential
            # such as "config" must not change the notification type or hide it.
            clean = {"sessionUpdate": kind}
            if kind == "config_option_update":
                if "configOptions" in update:
                    options = update["configOptions"]
                    clean["configOptions"] = redact_credential(options, secret, options=options)
            else:
                mode = update.get("currentModeId")
                clean["currentModeId"] = mode if mode in PERMISSION_MODES else redact_credential(mode, secret)
            return {"sessionId": redact_credential(payload.get("sessionId"), secret), "update": clean}
    session = (field == "params" and message.get("method") == "session/update") or (
        field == "result" and request_method in ("session/new", "session/load", "session/resume")
    )
    return redact_credential(payload, secret, options=options, session=session)


def redact_credential(value, secret, *, options=None, config_option=False, choice=False,
                      session=False, permission=False, mode_choice=False, public=False):
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [redact_credential(item, secret, options=options, config_option=value is options, public=public)
                for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            # Preserve only protocol syntax and known permission constants.
            # Never exempt free-form values or nested tool payloads.
            option_list = key == "configOptions" and isinstance(item, list) and item is options
            if (config_option or choice) and key == "options" and isinstance(item, list):
                modes = mode_choice or (config_option and value.get("id") == "mode")
                result[key] = [redact_credential(entry, secret, choice=True, mode_choice=modes, public=public)
                               for entry in item]
                continue
            field = ((config_option and key in ("id", "category", "currentValue", "name", "type", "description"))
                     or (choice and key in ("value", "name", "description", "group")))
            routing = (session and key == "sessionId") or (permission and key in ("optionId", "kind"))
            name = key if option_list or field or routing else key.replace(secret, "[redacted]")
            selector = (key in ("id", "category") and item in ("mode", "model")) or (key == "id" and item == "allow_all")
            copilot_mode = (config_option and key == "currentValue" and value.get("id") == "allow_all"
                            and item in ("on", "off"))
            mode = (config_option and key == "currentValue" and value.get("id") == "mode") or (mode_choice and key == "value")
            decision = permission and key == "kind" and item in ("allow_once", "reject_once", "allow_always", "reject_always")
            if not public and ((config_option and selector) or copilot_mode or (mode and item in PERMISSION_MODES) or decision):
                result[name] = item
            else:
                result[name] = redact_credential(item, secret, options=options)
        return result
    return value


def permission_values(kind, payload):
    """Read built-in permission selectors from a redacted reply or notification."""
    values = {}
    if not isinstance(payload, dict):
        return values
    if kind == "current_mode_update":
        current = payload.get("currentModeId")
        return {"mode": current} if isinstance(current, str) else {}
    if kind in ("session/new", "session/resume", "session/load"):
        modes = payload.get("modes")
        if isinstance(modes, dict) and isinstance(modes.get("currentModeId"), str):
            values["mode"] = modes["currentModeId"]
    options = payload.get("configOptions")
    if isinstance(options, list):
        for option in options:
            if (isinstance(option, dict) and option.get("id") in ("mode", "allow_all")
                    and isinstance(option.get("currentValue"), str)):
                values.setdefault(option["id"], option["currentValue"])
    return values


class Connection:
    def __init__(self, process, notify, handle, *, credential=None, versioned=True, check_prompt=None,
                 read_permissions=permission_values):
        self.process = process
        self.notify = notify
        self.check_prompt = check_prompt
        self.read_permissions = read_permissions
        self.handle = handle
        self.versioned = versioned
        self.credentials = (credential,) if isinstance(credential, str) else tuple(credential or ())
        self.sequence = 0
        self.pending = {}
        self._wire_session = self._local_session = None
        self._private_calls = {}
        self._terminal_prefixes = {}
        self._previous_private_calls = {}
        self._previous_prefixes = {}
        self.output_target = None
        self.prompt_number = 0
        self._prompt_response = None
        self.serving = set()
        self.elicitations = {}
        self.lock = asyncio.Lock()
        self.failure = None
        self._frames_read = 0
        self._before_prompt = 0
        self.buffered_tool_ids = set()
        self._applying_evidence = False
        self._applying_mode = False
        self._newer_modes = {}
        self._reader_progress = asyncio.Event()
        self.reader = asyncio.create_task(self.read())

    @property
    def session_id_redacted(self):
        return self._wire_session != self._local_session

    @property
    def local_session_id(self):
        return self._local_session

    def reopen_id(self, previous):
        # The previous ID never passes through the host or the resume file.
        # Keep its redactions in force even if credentials changed on reopen.
        self.credentials = tuple(dict.fromkeys((*self.credentials, *previous.credentials)))
        return previous._wire_session

    def buffered_permission_change(self, *, before_prompt=False, session_id=None):
        # StreamReader has no public peek. When delivery of another event
        # is blocked, only pass complete frames known to be informational.
        buffer = getattr(self.process.stdout, "_buffer", None)
        if not isinstance(buffer, (bytes, bytearray)):
            return True
        start = 0
        while (end := buffer.find(b"\n", start)) >= 0:
            try:
                frame = json.loads(buffer[start:end])
            except (ValueError, RecursionError):
                return True
            if not isinstance(frame, dict):
                return True
            if before_prompt:
                # A mode notification can be waiting behind a slow callback.
                # Never let a prompt overtake unprocessed permission evidence.
                params = frame.get("params")
                if (frame.get("method") == "session/update" and isinstance(params, dict)
                        and params.get("sessionId") == session_id):
                    update = params.get("update")
                    if isinstance(update, dict) and update.get("sessionUpdate") in (
                        "current_mode_update", "config_option_update",
                    ):
                        return True
                start = end + 1
                continue
            if "id" in frame or frame.get("method") != "session/update":
                return True
            if self.versioned and frame.get("jsonrpc") != "2.0":
                return True
            params = frame.get("params")
            update = params.get("update") if isinstance(params, dict) else None
            if not isinstance(update, dict) or update.get("sessionUpdate") not in (
                "plan", "agent_thought_chunk", "agent_message_chunk", "usage_update",
            ):
                return True
            start = end + 1
        return start != len(buffer)  # An unfinished frame is still unclassified.

    async def send(self, message, *, permission_prompt=None, before_write=None):
        # A provider may issue an ID containing a configured secret. Only the
        # active connection can translate its display value back to the wire ID.
        params = message.get("params")
        if (self.session_id_redacted and isinstance(params, dict)
                and params.get("sessionId") == self._local_session):
            # The queued stdout frames and the outbound prompt both use
            # the exact wire identity, even when its display alias collides.
            params = {**params, "sessionId": self._wire_session}
            message = {**message, "params": params}
        grant = message.get("result")
        guarded = permission_prompt is not None and isinstance(grant, PermissionGrant)
        notify_owner = grant.notify_owner if guarded else None
        if guarded:
            # An immediate background decision can run before read() has
            # dispatched the next line in the same batch. Give the reader
            # a turn for those complete lines only, without holding the lock.
            async with self.lock:
                buffer = getattr(self.process.stdout, "_buffer", None)
                queued = buffer.count(b"\n") if isinstance(buffer, (bytes, bytearray)) else 0
                through = self._frames_read + queued
            # Let an in-flight line finish outside the write lock. If it
            # stays incomplete the final check cancels this grant.
            if isinstance(buffer, (bytes, bytearray)) and buffer and not buffer.endswith(b"\n"):
                for _ in range(5):
                    await asyncio.sleep(0.005)
                    if not buffer or buffer.endswith(b"\n"):
                        break
            while self._frames_read < through:
                before = self._frames_read
                await asyncio.sleep(0)
                if self._frames_read == before:
                    break  # Do not block on an unrelated notification.
            if self._applying_evidence:
                await self._reader_progress.wait()
        async with self.lock:
            if before_write:
                await before_write()
            # No await between checking current evidence and writing.
            if guarded and (self._applying_evidence or self.buffered_permission_change()):
                grant = None
            # A prompt can end before the decision reaches the write lock.
            # A later prompt may reuse the very same session.
            expired = permission_prompt is not None and (
                permission_prompt is not self._prompt_response or permission_prompt.done()
            )
            cancelled = expired or (guarded and (
                self.failure or self.reader.done() or grant is None or not grant.still_allowed()
            ))
            if cancelled:
                message = {"id": message["id"], "result": {"outcome": {"outcome": "cancelled"}}}
            wire = json.dumps({"jsonrpc": "2.0", **message} if self.versioned else message, ensure_ascii=False)
            if message.get("method") == "session/prompt":
                # The adapter can change permissions while the write lock
                # is busy. Recheck before publishing the prompt to the reader.
                if self.check_prompt is not None:
                    self.check_prompt()
                    if self._applying_mode or self.buffered_permission_change(
                        before_prompt=True, session_id=params.get("sessionId"),
                    ):
                        raise AgentError("The agent still has pending permission updates. Retry the turn.")
                # Until the prompt is written, late callbacks cannot belong to it.
                self.prompt_number += 1
                # A delayed reader can still be dispatching the previous
                # turn. Even a partial line already received belongs to it.
                buffer = getattr(self.process.stdout, "_buffer", None)
                self._before_prompt = self._frames_read
                if isinstance(buffer, (bytes, bytearray)) and buffer:
                    self._before_prompt += buffer.count(b"\n") + int(not buffer.endswith(b"\n"))
                self._prompt_response = self.pending[message["id"]][1]
            self.process.stdin.write(wire.encode() + b"\n")
            await self.process.stdin.drain()
        if cancelled and notify_owner:
            # The submitted decision remains in the transcript. Report the
            # final disposition separately, outside the transport write lock.
            with contextlib.suppress(Exception):
                await notify_owner({"type": "notice", "text": "Your permission choice was cancelled before delivery."})

    @property
    def prompt_open(self):
        # The reader can process the very next line before the awaiting turn resumes.
        return self._prompt_response is not None and not self._prompt_response.done()

    async def request(self, method, params, timeout=60, *, before_write=None):
        if self.failure:
            raise self.failure
        if method in ("session/resume", "session/load", "session/new"):
            self._wire_session = self._local_session = None if method == "session/new" else params.get("sessionId")
            for secret in self.credentials:
                self._local_session = redact_credential(self._local_session, secret)
        self.sequence += 1
        identifier = self.sequence
        result = asyncio.get_running_loop().create_future()

        async def register():
            # Check the checkout under the write lock before accepting a reply.
            await before_write()
            if self.failure:
                raise self.failure
            self.pending[identifier] = (method, result)

        message = {"id": identifier, "method": method, "params": params}
        try:
            try:
                if before_write is None:
                    self.pending[identifier] = (method, result)
                    await self.send(message)
                else:
                    await self.send(message, before_write=register)
            except ConnectionError as exc:
                # The stdout reader may already have failed this request before drain returned.
                if result.done() and not result.cancelled():
                    result.exception()
                raise AgentDisconnected() from exc
            value = await asyncio.wait_for(result, timeout)
            if result in self._newer_modes:
                confirmed = self.read_permissions(method, value)
                if any(key in confirmed and confirmed[key] != mode for key, mode in self._newer_modes[result].items()):
                    raise AgentError("The agent changed its permissions during setup. The prompt was withheld.")
            if method == "session/prompt" and isinstance(value, dict) and value.get("stopReason") == "error":
                if error := connection_error(value.get("error")):
                    raise error
            return value
        except TimeoutError as exc:
            raise AgentError(f"The adapter timed out during {method}.") from exc
        finally:
            self.pending.pop(identifier, None)
            self._newer_modes.pop(result, None)
            if self._prompt_response is result:
                self._prompt_response = None

    async def serve(self, message, permission_prompt=None):
        # Drop the owner dialog as soon as its turn finishes, including errors
        # and cancellation. A queued callback must never interrupt send().
        handler = asyncio.current_task()

        def withdraw(_):
            if handler is not None:
                handler.cancel(PERMISSION_WITHDRAWN)

        if permission_prompt is not None:
            permission_prompt.add_done_callback(withdraw)
        try:
            try:
                if (message["method"] == "session/request_permission"
                        and (permission_prompt is not self._prompt_response or not self.prompt_open)):
                    result = {"outcome": {"outcome": "cancelled"}}
                else:
                    result = await self.handle(message["method"], message.get("params", {}))
            except asyncio.CancelledError as exc:
                if exc.args == (PERMISSION_WITHDRAWN,):
                    result = {"outcome": {"outcome": "cancelled"}}
                elif exc.args == (FORM_WITHDRAWN,):
                    result = {"action": "cancel"}
                else:
                    raise
            finally:
                handler = None
                if permission_prompt is not None:
                    permission_prompt.remove_done_callback(withdraw)
                identifier = message["id"]
                if type(identifier) in (int, str) and self.elicitations.get(identifier) is asyncio.current_task():
                    self.elicitations.pop(identifier)
            await self.send({"id": message["id"], "result": result}, permission_prompt=permission_prompt)
        except (KeyError, ValueError):
            await self.send(
                {
                    "id": message["id"],
                    "error": {
                        "code": -32601,
                        "message": "Client operation unavailable",
                    },
                }
            )
        except Exception:  # noqa: BLE001 -- JSON-RPC callback boundary
            with contextlib.suppress(Exception):
                await self.send(
                    {
                        "id": message["id"],
                        "error": {"code": -32603, "message": "Client operation failed"},
                    }
                )

    def withdraw_form(self, identifier):
        if type(identifier) not in (int, str) or (task := self.elicitations.get(identifier)) is None:
            return

        def withdraw():
            if self.elicitations.get(identifier) is task:
                task.cancel(FORM_WITHDRAWN)

        # Both frames can arrive in one stdout read. Let serve() enter its
        # cancellation handler so it can still send exactly one ACP response.
        asyncio.get_running_loop().call_soon(withdraw)

    async def read(self):
        try:
            while True:
                line = await self.process.stdout.readline()
                if not line:
                    break
                self._frames_read += 1
                # Buffered completions still need the preceding prompt's
                # opaque IDs. Rotate them before the first new frame.
                if self._frames_read == self._before_prompt + 1:
                    self._previous_private_calls, self._private_calls = self._private_calls, {}
                    self._previous_prefixes, self._terminal_prefixes = self._terminal_prefixes, {}
                msg = json.loads(line)
                if not isinstance(msg, dict) or (self.versioned and msg.get("jsonrpc") != "2.0"):
                    raise AgentError("The provider returned an invalid ACP message.")
                # Classify before scrubbing. Only fixed, local exceptions survive.
                known_error = connection_error(msg.get("error"))
                # A configured string can itself be an envelope key such as "error"
                # or "id". Routing and cancellation identifiers stay local.
                # Only payloads can reach the host timeline.
                request_method, result = (None, None)
                if "method" not in msg:
                    request_method, result = self.pending.get(msg.get("id"), (None, None))
                # Compare the wire identity before redaction. Distinct sessions
                # can have the same display ID. Never authorize a request by it.
                params = msg.get("params")
                update = msg.get("method") == "session/update" and "id" not in msg
                request = msg.get("method") in ("session/request_permission", "elicitation/create") and "id" in msg
                routing = self._wire_session is not None and isinstance(params, dict) and (update or request)
                if routing:
                    matches = params.get("sessionId") == self._wire_session
                    if update and not matches:
                        continue
                    # Exclude only the routing field from the tool evidence.
                    params["sessionId"] = None
                created = msg.get("result") if request_method == "session/new" else None
                if msg.get("method") != "$/cancel_request" or "id" in msg:
                    for field in ("params", "error", "result"):
                        if field in msg:
                            for secret in self.credentials:
                                msg[field] = redact_payload(msg, field, request_method, secret)
                if (update or msg.get("method") == "session/request_permission") and isinstance(params, dict):
                    # A display ID containing a substitution can coincide with
                    # a literal ID. Keep the distinction private to this turn.
                    field = "update" if update else "toolCall"
                    original = params.get(field)
                    shown = msg["params"].get(field)
                    raw_id = original.get("toolCallId") if isinstance(original, dict) else None
                    if (isinstance(raw_id, str) and isinstance(shown, dict)
                            and shown.get("toolCallId") != raw_id):
                        target = RedactedTool(shown if update else msg["params"])
                        target.approval_key = self._private_calls.setdefault(
                            raw_id, self._previous_private_calls.get(raw_id, object())
                        )
                        if update:
                            msg["params"]["update"] = shown = target
                        else:
                            msg["params"] = target
                    if (update and self.credentials and isinstance(shown, dict)
                            and shown.get("sessionUpdate") in ("tool_call", "tool_call_update")):
                        from .acp_observation import redact_terminal_output
                        # Before session/new replies, notifications for several
                        # sessions can share a connection and a tool ID.
                        session = self._wire_session if routing else params.get("sessionId")
                        prefixes = self._terminal_prefixes
                        if (self.output_target and self._frames_read > self._before_prompt
                                and shown.get("sessionUpdate") == "tool_call_update"):
                            # Route before changing either command's held
                            # credential prefix. Ambiguous output affects neither.
                            target = self.output_target(shown)
                            if target is None:
                                # The session must still check for an explicit
                                # change to a pending permission on this frame.
                                prefixes = {}
                            elif target == "previous":
                                prefixes = self._previous_prefixes
                        output = redact_terminal_output(original, session, self.credentials, prefixes)
                        if output is not None:
                            name, data = output
                            if name == "rawOutput":
                                # Keep the exit metadata and the same plain text
                                # projection as the terminal observer.
                                raw = shown.get(name)
                                if isinstance(raw, dict):
                                    codes = {k: raw[k] for k in ("exitCode", "exit_code") if k in raw}
                                    shown[name] = {**codes, "stdout": data}
                                else:
                                    shown[name] = data
                            else:
                                meta = shown.get("_meta") or {}
                                shown["_meta"] = {**meta, name: {**(meta.get(name) or {}), "data": data}}
                if routing:
                    msg["params"]["sessionId"] = self._local_session if matches else None
                if (isinstance(created, dict) and isinstance(created.get("sessionId"), str)
                        and result is not None and not result.done() and "error" not in msg):
                    self._wire_session = created["sessionId"]
                    self._local_session = msg["result"]["sessionId"]
                if "method" in msg:
                    if "id" in msg:
                        prompt = (self._prompt_response if msg["method"] == "session/request_permission"
                                  and self._frames_read > self._before_prompt else None)
                        if prompt is not None:
                            self._applying_evidence = True
                        try:
                            task = asyncio.create_task(self.serve(msg, prompt))
                            self.serving.add(task)
                            task.add_done_callback(self.serving.discard)
                            if prompt is not None:
                                # The session checks replacement evidence before its
                                # first await. Do not wait for the owner's choice.
                                await asyncio.sleep(0)
                        finally:
                            if prompt is not None:
                                self._applying_evidence = False
                                self._reader_progress.set()
                                self._reader_progress.clear()
                        if msg["method"] == "elicitation/create" and type(msg["id"]) in (int, str):
                            self.elicitations[msg["id"]] = task
                    elif msg["method"] == "$/cancel_request":
                        params = msg.get("params")
                        if isinstance(params, dict):
                            self.withdraw_form(params.get("requestId"))
                    else:
                        params = msg.get("params")
                        update = params.get("update") if msg["method"] == "session/update" and isinstance(params, dict) else None
                        # Keep delayed tool evidence out of the next prompt's
                        # approval cache. Session-wide mode updates still apply.
                        if (isinstance(update, dict) and update.get("sessionUpdate") in ("tool_call", "tool_call_update")
                                and self._frames_read <= self._before_prompt):
                            if isinstance(update.get("toolCallId"), str):
                                late = LateToolStatus(update)
                                meta = late.get("_meta", {})
                                if ("status" in late or late.get("rawOutput") is not None
                                        or any(meta.get(key) for key in ("terminal_output", "terminal_output_delta", "terminal_exit"))):
                                    await self.notify(msg["method"], {**params, "update": late})
                                elif isinstance(late.activity_key, str):
                                    # The old call may consist only of this
                                    # discarded input. Never cache its data.
                                    self.buffered_tool_ids.add(late.activity_key)
                            continue
                        self._applying_mode = isinstance(update, dict) and update.get("sessionUpdate") in (
                            "current_mode_update", "config_option_update",
                        )
                        # The reader can consume a later mode change before the
                        # caller resumes to apply its earlier confirmation.
                        if self._applying_mode and routing:
                            for method, waiting in self.pending.values():
                                if waiting.done() and method in (
                                    "session/new", "session/resume", "session/load",
                                    "session/set_config_option", "session/set_model", "session/set_mode",
                                ):
                                    latest = self.read_permissions(update["sessionUpdate"], update)
                                    self._newer_modes.setdefault(waiting, {}).update(latest)
                        self._applying_evidence = isinstance(update, dict) and update.get("sessionUpdate") in {
                            "tool_call", "tool_call_update", "current_mode_update", "config_option_update",
                        }
                        try:
                            await self.notify(msg["method"], msg.get("params", {}))
                        finally:
                            self._applying_mode = False
                            if self._applying_evidence:
                                self._applying_evidence = False
                                self._reader_progress.set()
                                self._reader_progress.clear()
                    continue
                if result is None or result.done():
                    continue
                if "error" in msg:
                    err = msg["error"]
                    detail = err.get("message", "Unknown error")
                    result.set_exception(known_error or
                                         AgentError(safe_message(detail), code=err.get("code"), rpc_rejection=True))
                else:
                    if result is self._prompt_response:
                        # Some adapters finish an asynchronous question's turn
                        # before their withdrawal notification reaches the client.
                        for identifier in tuple(self.elicitations):
                            self.withdraw_form(identifier)
                    result.set_result(msg.get("result", {}))
            self.failure = AgentDisconnected()
        except Exception as exc:  # noqa: BLE001 -- wake every pending call on a broken stream
            self.failure = AgentError(
                f"Could not read the ACP stream: {safe_message(exc)}"
            )
        finally:
            self._reader_progress.set()
            for _, result in self.pending.values():
                if not result.done():
                    result.set_exception(
                        self.failure or AgentError("The connection closed.")
                    )

    async def close(self):
        for task in tuple(self.serving):
            task.cancel()
        if self.serving:
            await asyncio.gather(*self.serving, return_exceptions=True)
        await stop_process_group(self.process)
        await self.reader
