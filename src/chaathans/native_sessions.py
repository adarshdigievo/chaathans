"""Read local chat histories through each installed provider's history interface."""

import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

from . import __version__, copilot_adapter
from .acp_transport import AgentError, Connection, process_group
from .native_dates import native_timestamp


def unavailable(detail):
    return {"supported": False, "detail": detail, "sessions": [], "next_cursor": None}


async def claude_history(request):
    from . import agent_runtime as runtime

    env = runtime.base_env()
    with tempfile.TemporaryDirectory(prefix="chaathans-history-") as tmp:
        try:
            result = await asyncio.to_thread(
                subprocess.run,
                [runtime.node(), str(Path(__file__).with_name("claude_history.cjs")), str(runtime.agents_dir())],
                input=json.dumps(request).encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                check=True, timeout=60, cwd=tmp, env=env,
            )
            return json.loads(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise AgentError("Claude could not read the selected local conversation.") from exc


def codex_messages(entries):
    for entry in entries:
        item = entry.get("item", entry)
        if item.get("type") == "userMessage":
            parts = []
            for block in item.get("content", []):
                if block.get("type") == "text" and isinstance(block.get("text"), str):
                    parts.append(block["text"])
                elif block.get("type") in ("image", "localImage"):
                    parts.append("[Image]")
            text = "\n".join(parts)
            role = "user"
        elif item.get("type") == "agentMessage":
            text, role = item.get("text"), "assistant"
        else:
            continue
        if isinstance(text, str) and text.strip():
            # thread/items/list can report item timing on the outer entry. Older
            # thread/read responses embed it in the item or omit it entirely.
            stamp = None
            for field in ("completedAtMs", "startedAtMs"):
                stamp = native_timestamp(entry.get(field), milliseconds=True) or native_timestamp(item.get(field), milliseconds=True)
                if stamp:
                    break
            yield {"role": role, "text": text, **({"timestamp": stamp} if stamp else {})}


async def codex_history(conn, cursor, session_id, cwd):
    await conn.request("initialize", {
        "clientInfo": {"name": "chaathans", "version": __version__},
        "capabilities": {"experimentalApi": True},
    })
    await conn.send({"method": "initialized"})
    if session_id is None:
        page = await conn.request("thread/list", {
            "limit": 50, "cursor": cursor, "sourceKinds": ["cli", "vscode", "appServer", "unknown"],
        })
        sessions = []
        for row in page["data"]:
            sessions.append({
                "id": row["id"], "title": (row.get("name") or row.get("preview") or "Untitled chat")[:180],
                "cwd": row.get("cwd"), "updated_at": native_timestamp(row.get("updatedAt")),
                "created_at": native_timestamp(row.get("createdAt")), "native_project_id": row.get("projectId"),
            })
        return {"supported": True, "detail": "", "sessions": sessions, "next_cursor": page.get("nextCursor")}

    params = {"threadId": session_id}
    thread = (await conn.request("thread/read", params))["thread"]
    original = thread.get("cwd")
    native_project_id = thread.get("projectId")
    if thread.get("id") != session_id or (cwd and original != cwd):
        raise AgentError("The native chat folder changed. Refresh the import list.")
    messages = []
    last_turn_at = None
    if thread.get("historyMode") == "paginated":
        seen = set()
        size = 0
        cursor = None
        while True:
            page = await conn.request("thread/items/list", {
                **params, "sortDirection": "asc", "limit": 50, "cursor": cursor,
            })
            for message in codex_messages(page["data"]):
                messages.append(message)
                size += len(message["text"].encode())
            if len(messages) > 16000 or size > 32 * 1024 * 1024:
                raise AgentError("This conversation exceeds the local import limit.")
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if cursor in seen:
                raise AgentError("Codex returned the same history page twice.")
            seen.add(cursor)
    else:
        thread = (await conn.request("thread/read", {**params, "includeTurns": True}))["thread"]
        native_project_id = thread.get("projectId") or native_project_id
        turns = thread["turns"]
        messages.extend(codex_messages(item for turn in turns for item in turn["items"]))
        if turns:
            last_turn_at = native_timestamp(turns[-1].get("completedAt")) or native_timestamp(turns[-1].get("startedAt"))
    return {"messages": messages, "cwd": original, "native_project_id": native_project_id,
            "updated_at": last_turn_at or native_timestamp(thread.get("updatedAt")), "created_at": native_timestamp(thread.get("createdAt")),
            "can_resume": False, "detail": "" if messages else "Codex returned no conversation text."}


async def history(provider, *, cursor=None, session_id=None, cwd=None):
    from . import agent_runtime as runtime

    if provider == "claude":
        return await claude_history({"action": "load" if session_id else "list", "id": session_id,
                                     "cursor": cursor, "cwd": cwd})
    if provider not in ("codex", "copilot"):
        return unavailable("This agent does not offer native chat import.")

    cli = runtime.executable(provider)
    if not cli:
        return unavailable("Install the agent to read its local conversations.")
    with tempfile.TemporaryDirectory(prefix="chaathans-history-") as tmp:
        if provider == "copilot":
            from . import acp_history

            argv, env, setup = copilot_adapter.launch(cli, Path(tmp), tmp)
            env["COPILOT_HOME"] = os.environ.get("COPILOT_HOME") or str(Path.home() / ".copilot")
            return await acp_history.query((argv, env, setup, tmp), cursor=cursor, session_id=session_id, cwd=cwd)

        env = runtime.base_env()
        if home := os.environ.get("CODEX_HOME"):
            env["CODEX_HOME"] = home
        proc = await asyncio.create_subprocess_exec(
            cli, "app-server", "--listen", "stdio://", env=env, cwd=tmp, stdin=-1, stdout=-1, stderr=-3,
            **process_group(), limit=64 * 1024 * 1024,
        )

        async def ignore(_method, _params):
            pass

        async def deny(method, _params):
            raise KeyError(method)

        conn = Connection(proc, ignore, deny, versioned=False)
        try:
            async with asyncio.timeout(60):
                return await codex_history(conn, cursor, session_id, cwd)
        finally:
            await conn.close()


async def list_native_sessions(provider, cursor=None):
    return await history(provider, cursor=cursor)


async def load_native_session(provider, session_id, cwd):
    return await history(provider, session_id=session_id, cwd=cwd)
