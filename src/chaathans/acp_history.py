"""Read advertised ACP v1 session history without creating or prompting a session."""

import asyncio

from . import __version__
from .acp_transport import AgentError, Connection, process_group

MAX_MESSAGES = 16_000
MAX_BYTES = 32 * 1024 * 1024


async def query(launch, *, cursor=None, session_id=None, cwd=None):
    argv, env, setup, process_cwd = launch
    messages, size, previous = [], 0, None

    async def notify(method, params):
        nonlocal size, previous
        if not session_id or method != "session/update" or params.get("sessionId") != session_id:
            return
        update = params.get("update") or {}
        role = {"agent_message_chunk": "assistant", "user_message_chunk": "user"}.get(update.get("sessionUpdate"))
        if not role:
            return
        content = update.get("content") or {}
        kind = content.get("type")
        text = content.get("text") if kind == "text" else None
        if kind in ("image", "audio", "resource", "resource_link"):
            text = "[" + (str(content.get("name") or kind).strip()[:240] or "attachment") + "]"
        if not isinstance(text, str) or not text:
            return
        size += len(text.encode("utf-8"))
        if size > MAX_BYTES:
            raise AgentError("This conversation exceeds the local import limit.")
        identity = role, update.get("messageId")
        if previous != identity:
            if len(messages) == MAX_MESSAGES:
                raise AgentError("This conversation exceeds the local message limit.")
            messages.append({"role": role, "chunks": [], "timestamp": update.get("timestamp")})
            previous = identity
        messages[-1]["chunks"].append(text)

    async def refuse(method, _params):
        if method == "session/request_permission":
            return {"outcome": {"outcome": "cancelled"}}
        raise ValueError("History access has no client tools.")

    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=process_cwd, env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=8 * 1024 * 1024, **process_group(),
    )
    conn = Connection(proc, notify, refuse)
    try:
        hello = await conn.request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                   "clientInfo": {"name": "chaathans", "version": __version__}})
        if hello.get("protocolVersion") != 1:
            raise AgentError("This adapter did not negotiate ACP v1.")
        caps = hello.get("agentCapabilities") or {}
        if session_id is None:
            if not isinstance((caps.get("sessionCapabilities") or {}).get("list"), dict):
                return {"supported": False, "detail": "This adapter does not advertise session listing.",
                        "sessions": [], "next_cursor": None}
            params = {}
            if cursor:
                params["cursor"] = cursor
            if cwd:
                params["cwd"] = cwd
            listed = await conn.request("session/list", params)
            return {"supported": True, "detail": "", "sessions": [
                {"id": item.get("sessionId"), "title": item.get("title"), "cwd": item.get("cwd"),
                 "updated_at": item.get("updatedAt")} for item in listed.get("sessions", []) if isinstance(item, dict)
            ], "next_cursor": listed.get("nextCursor")}
        if caps.get("loadSession") is not True:
            return {"can_resume": False, "messages": [], "detail": "This adapter does not advertise transcript replay."}
        await conn.request("session/load", {**setup, "cwd": cwd or setup["cwd"], "sessionId": session_id}, timeout=90)
        for message in messages:
            message["text"] = "".join(message.pop("chunks"))
        return {"can_resume": False, "messages": messages}
    finally:
        await conn.close()
