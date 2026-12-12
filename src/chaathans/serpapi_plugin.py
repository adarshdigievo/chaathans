"""SerpApi's hosted MCP server. Only an opaque credential reference belongs in SQLite."""
import asyncio
import json
import sys
from uuid import uuid4

from fastapi import Request

from .linux_vault import SecretServiceUnavailable
from .store import Problem
from .system_vault import vault

ENDPOINT = "https://mcp.serpapi.com/mcp"
NAME = "chaathans-serpapi"
SETTING = "builtin:serpapi"
SERVICE = "Chaathans SerpApi MCP"
_session_keys = {}


class CredentialUnavailable(Problem):
    """The configured built-in credential cannot be read from its vault."""


def store_key(ref, key, storage):
    if storage == "session":
        _session_keys[ref] = key
        return
    try:
        vault().set_password(SERVICE, ref, key)
    except SecretServiceUnavailable as exc:
        raise Problem(409, f"{exc} You can also choose This host session.") from None
    except Exception:
        raise Problem(409, "The system credential store is unavailable. Unlock it or choose This host session.") from None


def load_key(ref, storage):
    if storage == "session":
        key = _session_keys.get(ref)
    else:
        try:
            key = vault().get_password(SERVICE, ref)
        except Exception:
            key = None
    if not key:
        raise CredentialUnavailable(409, "Reconnect SerpApi in Settings → Extensions.")
    return key


def remove_key(record):
    ref = record.get("ref")
    if not ref:
        return
    if record.get("storage") == "session":
        _session_keys.pop(ref, None)
        return
    try:
        vault().delete_password(SERVICE, ref)
    except Exception as exc:
        if sys.platform in {"darwin", "win32"}:
            from keyring.errors import PasswordDeleteError
            # Native keyring can report this for both access failures and absent entries.
            if isinstance(exc, PasswordDeleteError) and not load_if_present(ref):
                return
        raise Problem(409, "Unlock the credential store and retry disconnecting SerpApi.") from None


def load_if_present(ref):
    try:
        return bool(vault().get_password(SERVICE, ref))
    except Exception:
        raise Problem(409, "The system credential store is unavailable.") from None


def status(store):
    row = store.setting(SETTING, {})
    connected = bool(row.get("ref") and (row.get("storage") != "session" or row["ref"] in _session_keys))
    result = {"enabled": bool(connected and row.get("enabled")), "connected": connected, "storage": row.get("storage")}
    if row.get("retired") and not connected:
        result["cleanup_pending"] = True
    return result


def server(store):
    if not status(store)["enabled"]:
        return None
    row = store.setting(SETTING, {})
    return {"name": NAME, "type": "http", "url": ENDPOINT, "headers": [],
            "_serpapi_ref": row["ref"], "_serpapi_storage": row["storage"]}


def is_builtin_server(server):
    return (
        isinstance(server, dict) and server.get("name") == NAME and server.get("url") == ENDPOINT
        and server.get("type") == "http" and server.get("headers", []) == []
        and isinstance(server.get("_serpapi_ref"), str) and bool(server["_serpapi_ref"])
        and server.get("_serpapi_storage") in ("system", "session")
        and server.keys() <= {"name", "type", "url", "headers", "_serpapi_ref", "_serpapi_storage"}
    )


async def validate(key):
    from .native_extensions import check_mcp
    await check_mcp({"name":NAME, "config":{"type":"http","url":ENDPOINT}}, verify_serpapi_key=key)


async def retire_keys(store, row):
    """Keep failed vault deletions reachable for the next disconnect or rotation."""
    pending = []
    for entry in row.get("retired", []):
        try:
            await asyncio.to_thread(remove_key, entry)
        except Problem:
            pending.append(entry)
    if row.get("retired") != pending:
        store.set_setting(SETTING, {**row, "retired": pending})
    return pending


def retired_keys(row):
    entries = list(row.get("retired", []))
    if row.get("ref"):
        entries.append({"ref": row["ref"], "storage": row["storage"]})
    return entries


def register(app, db):
    lock = asyncio.Lock()

    @app.get("/api/builtins/serpapi")
    async def get_status():
        return status(db())

    @app.put("/api/builtins/serpapi")
    async def connect(request: Request):
        # A malformed credential should never be echoed in validation errors.
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 2048:
                raise Problem(422, "Enter a valid SerpApi API key.")
            body.extend(chunk)
        try:
            data = json.loads(body)
            key, storage = data["key"].strip(), data.get("storage", "system")
            if not 8 <= len(key) <= 512 or not key.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in key) or storage not in ("system","session"):
                raise ValueError
        except (AttributeError, TypeError, KeyError, ValueError):
            raise Problem(422, "Enter a valid SerpApi API key and choose where to keep it.") from None
        async with lock:
            await validate(key)
            old = db().setting(SETTING,{})
            ref = uuid4().hex
            await asyncio.to_thread(store_key, ref, key, storage)
            new = {"ref":ref,"storage":storage,"enabled":True,"retired":retired_keys(old)}
            try:
                db().set_setting(SETTING,new)
            except Exception:
                await asyncio.to_thread(remove_key, new)
                raise
            await retire_keys(db(), new)
            return status(db())

    @app.patch("/api/builtins/serpapi")
    async def toggle(enabled: bool):
        async with lock:
            row = db().setting(SETTING,{})
            if enabled and not status(db())["connected"]:
                raise Problem(409,"Enter your SerpApi key first.")
            db().set_setting(SETTING,{**row,"enabled":enabled})
            return status(db())

    @app.delete("/api/builtins/serpapi")
    async def disconnect():
        async with lock:
            row = db().setting(SETTING,{})
            retired = {"retired": retired_keys(row)}
            db().set_setting(SETTING, retired)
            if await retire_keys(db(), retired):
                raise Problem(409, "SerpApi is disconnected. Unlock the credential store and retry removing the saved key.")
            return status(db())

