"""Discover ACP agents from the official stable index and connect a chosen release."""

import asyncio
import json
import re
import shutil
import subprocess
import tarfile
import time
import zipfile
from functools import cache
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError

from . import acp_registry_install as installer
from .models import Input, Short
from .registry_runtime import launcher_available
from .store import Problem

INDEX_URL = "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json"
CACHE_KEY = "acp_registry_index"
CACHE_SECONDS = 3600
RETRY_SECONDS = 60
MAX_INDEX = 4 * 1024 * 1024
ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,95}")
VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,100}")
BUILTINS = {"claude-acp": "claude", "codex-acp": "codex", "github-copilot-cli": "copilot", "antigravity-acp": "antigravity"}
FETCH_ERRORS = (OSError, ValueError, EOFError, HTTPException)
INSTALL_ERRORS = (*FETCH_ERRORS, RuntimeError, subprocess.SubprocessError, tarfile.TarError, zipfile.BadZipFile)


class Connect(Input):
    version: Short


def parse_index(raw):
    if len(raw) > MAX_INDEX:
        raise ValueError("The catalog exceeds its size limit.")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("version"), str) or data["version"].split(".")[0] != "1":
        raise ValueError("Unsupported catalog format.")
    agents = data.get("agents")
    if not isinstance(agents, list) or len(agents) > 5000:
        raise ValueError("Invalid catalog.")
    result = {}
    for item in agents:
        if not isinstance(item, dict):
            continue
        key, name, version = (item.get(field) for field in ("id", "name", "version"))
        if (not isinstance(key, str) or not ID.fullmatch(key) or not isinstance(name, str)
                or not name.strip() or len(name) > 200 or not isinstance(version, str) or not VERSION.fullmatch(version)):
            continue
        if key in result:
            raise ValueError("Conflicting agent identifiers in the catalog.")
        result[key] = item
    if not result:
        raise ValueError("The catalog has no readable agents.")
    return list(result.values())


def fetch_index(cached):
    validators = {}
    if cached.get("etag"):
        validators["If-None-Match"] = cached["etag"]
    if cached.get("modified"):
        validators["If-Modified-Since"] = cached["modified"]
    try:
        with installer.open_download(INDEX_URL, headers=validators, timeout=8) as response:
            agents = parse_index(response.read(MAX_INDEX + 1))
            headers = response.headers
        previous = {}
    except HTTPError as exc:
        with exc:
            if exc.code != 304 or not validators:
                raise
            agents, headers, previous = cached["agents"], exc.headers, cached

    policy = headers.get("Cache-Control", previous.get("cache_control", ""))
    directives = {}
    for directive in policy.split(","):
        key, _, value = directive.strip().partition("=")
        directives[key.lower()] = value.strip('"')
    lifetime = CACHE_SECONDS
    max_age = directives.get("max-age", "")
    if max_age.isascii() and max_age.isdecimal() and len(max_age) <= 10:
        lifetime = min(lifetime, int(max_age))
    age = headers.get("Age", "")
    if age.isascii() and age.isdecimal() and len(age) <= 10:
        lifetime = max(0, lifetime - int(age))
    now = time.time()
    result = {"agents": agents, "fetched_at": now, "fresh_until": now + (0 if "no-cache" in directives else lifetime),
              "etag": headers.get("ETag", previous.get("etag", "")),
              "modified": headers.get("Last-Modified", previous.get("modified", "")), "cache_control": policy}
    return result, "no-store" not in directives


def row(entry, connected, target, have_manager):
    plan, detail = installer.select_distribution(entry, target, have_manager=have_manager)
    builtin = BUILTINS.get(entry["id"])
    text = entry.get("description")
    return {
        "id": entry["id"], "name": entry["name"], "version": entry["version"],
        "description": text[:2048] if isinstance(text, str) else "",
        **{key: entry[key] if installer.https_url(entry.get(key)) else "" for key in ("website", "repository")},
        "license": entry.get("license", "") if isinstance(entry.get("license"), str) else "",
        "distribution": plan["kind"] if plan else None, "source": plan["source"] if plan else "",
        "available": bool(plan), "detail": detail, "builtin": bool(builtin),
        "provider_id": builtin or (connected["id"] if connected else None),
        "connected_version": connected["version"] if connected else None,
    }


def remove_files(base, record):
    if record and record.get("install_dir"):
        path = Path(record["install_dir"])
        if path.parent == base and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


def register_routes(app, host):
    fetch_lock = asyncio.Lock()
    install_lock = asyncio.Lock()
    checked_at = retry_at = 0.0

    def offline(cached):
        if cached:
            return cached, "The registry is unavailable. Showing the last downloaded catalog."
        raise Problem(502, "Could not load the official ACP Registry. Check your network connection and try again.")

    async def catalog(store, refresh=False):
        nonlocal checked_at, retry_at
        started = time.monotonic()
        async with fetch_lock:
            cached = store.setting(CACHE_KEY, {})
            shared = started <= checked_at
            if retry_at and (shared or not refresh and started < retry_at):
                return offline(cached)
            if cached and (shared or not refresh and time.time() < cached.get("fresh_until", cached["fetched_at"] + CACHE_SECONDS)):
                return cached, ""
            try:
                result, persist = await asyncio.to_thread(fetch_index, cached)
            except FETCH_ERRORS:
                retry_at = time.monotonic() + RETRY_SECONDS
                return offline(cached)
            finally:
                checked_at = time.monotonic()
            retry_at = 0
            store.set_setting(CACHE_KEY, result if persist else {})
            return result, ""

    @app.get("/api/acp-registry")
    async def list_agents(refresh: bool = False):
        store = host().store
        cached, detail = await catalog(store, refresh)
        connected = {item["registry_id"]: item for item in store.items("registry_agent")}
        target = installer.platform_target()
        have_manager = cache(installer.manager_available)
        rows = [row(agent, connected.get(agent["id"]), target, have_manager) for agent in cached["agents"]]
        # A delisted agent can still be used and disconnected from this workspace.
        for identifier in connected.keys() - {item["id"] for item in rows}:
            item = connected[identifier]
            rows.append({
                "id": identifier, "name": item["name"], "version": item["version"],
                "description": "", "website": "", "repository": "", "license": "",
                "distribution": item["distribution"], "source": item["source"],
                "available": False, "detail": "This installed version is no longer listed in the registry.",
                "builtin": False, "provider_id": item["id"], "connected_version": item["version"],
            })
        return {"agents": rows, "fetched_at": cached["fetched_at"], "stale": bool(detail), "detail": detail}

    @app.post("/api/acp-registry/{identifier}/connect")
    async def connect(identifier: str, request: Connect):
        service = host()
        store = service.store
        base = store.directory / "registry-agents"
        cached, _ = await catalog(store)
        agent = next((a for a in cached["agents"] if a["id"] == identifier), None)
        if not agent:
            raise Problem(404, "This agent is absent from the official catalog.")
        if agent["version"] != request.version:
            raise Problem(409, "The listed version changed. Refresh the registry and review the new release.")
        if identifier in BUILTINS:
            raise Problem(409, "This agent is included in Chaathans. Use its built-in connection.")
        plan, detail = installer.select_distribution(agent, installer.platform_target())
        if not plan:
            raise Problem(422, detail)
        provider = "registry-" + identifier
        async with install_lock:
            existing = next((a for a in store.items("registry_agent") if a["id"] == provider), None)
            if not existing or existing["version"] != request.version or not launcher_available(existing):
                if existing:
                    service.require_idle_registry_agent(provider)
                try:
                    incoming = await asyncio.to_thread(installer.prepare, base, agent, plan)
                except INSTALL_ERRORS as exc:
                    raise Problem(502, "Could not install this ACP agent. " + str(exc)[:350]) from exc
                try:
                    if existing:
                        await service.disconnect_registry_agent(provider)
                        store.update("registry_agent", provider, **incoming)
                    else:
                        store.add("registry_agent", identifier=provider, **incoming)
                except BaseException:
                    await asyncio.to_thread(remove_files, base, incoming)
                    raise
                await asyncio.to_thread(remove_files, base, existing)
        return {"provider_id": provider, "name": agent["name"], "version": agent["version"]}

    @app.delete("/api/acp-registry/{identifier}/connection")
    async def disconnect(identifier: str):
        service = host()
        store = service.store
        async with install_lock:
            provider = "registry-" + identifier
            existing = store.get("registry_agent", provider)
            await service.disconnect_registry_agent(provider)
            store.remove("registry_agent", provider)
            await asyncio.to_thread(remove_files, store.directory / "registry-agents", existing)
        return {"removed": True}
