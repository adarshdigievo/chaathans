"""Discover native composer commands and keep their spelling and authority intact."""

import asyncio
import re
import time
from pathlib import Path

from . import orchestration
from .native_extensions import runtime_extensions
from .store import Problem


NAME = re.compile(r"\$?[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}")
CONTROL_COMMANDS = {"allow-all", "yolo", "permissions", "autopilot", "remote", "remote-control",
                    "login", "logout", "sandbox", "cwd", "share", "delegate", "add-dir", "mcp", "plugin", "reset-allowed-tools"}


def catalog(provider, advertised, skills=None):
    items = {}
    for entry in advertised if isinstance(advertised, list) else []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in items:
            continue
        skill = name.startswith("$") or name.startswith("chaathans-skills:")
        invocation = name if name.startswith("$") else "/" + name
        description = entry.get("description")
        row = {"name": name, "invocation": invocation, "kind": "skill" if skill else "command",
               "description": " ".join(description.split())[:500] if isinstance(description, str) else ""}
        leaf = name.casefold().removeprefix("$").rsplit(":", 1)[-1]
        if leaf in CONTROL_COMMANDS:
            row["disabled_reason"] = "Manage this setting in the provider’s own client."
        items[name] = row
        if len(items) >= 512:
            break
    return list(items.values())


def check_invocation(content, invocation):
    if (not isinstance(invocation, str) or invocation[:1] not in {"/", "$"}
            or not NAME.fullmatch(invocation.removeprefix("/")) or not isinstance(content, str)
            or content.split(maxsplit=1)[:1] != [invocation] or "\x00" in content):
        raise Problem(422, "Choose the command again. Its name must match the start of your message.")
    return content.strip()


class CommandCatalogs:
    def __init__(self, host):
        self.host = host
        self.cache = {}
        self.inflight = {}

    @staticmethod
    def key(provider, work, revision, extensions, chat_id, model, effort):
        return orchestration.fingerprint([provider, str(work), revision, chat_id, model, effort, extensions.get("permission_mode", "auto"),
                                          extensions.get("skills", []), extensions.get("mcp_servers", [])])

    def remember(self, key, result, *, from_session=False):
        self.cache.pop(key, None)
        if len(self.cache) >= 32:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = time.monotonic(), result, from_session

    async def read(self, provider, chat_id=None, project_id=None, *, model=None, effort=None):
        host = self.host
        chat = host.store.get("chat", chat_id) if chat_id else {}
        if chat and project_id and chat.get("project_id") != project_id:
            raise Problem(409, "This chat belongs to a different workspace.")
        project_id = chat.get("project_id", project_id)
        project = host.store.get("project", project_id) if project_id else {}
        row = next((p for p in await host.providers() if p["id"] == provider), {})
        if not row or row.get("custom"):
            return {"commands": [], "detail": "This adapter has no native command picker."}
        if not row.get("subscription_available", row.get("available")):
            return {"commands": [], "detail": "Sign in to this agent to see its commands."}
        if project and (project.get("file_edits") or host.preferences().get("file_edits")) == "review":
            return {"commands": [], "detail": "This project uses a private review copy."}
        if project:
            if chat.get("worktree"):
                from . import chat_worktrees
                project = await chat_worktrees.for_chat(host.store, project, chat_id)
            work = Path(project["path"])
            if not work.is_dir():
                return {"commands": [], "detail": "Open the project folder to load its commands."}
            if provider == "codex":
                from .agent_runtime import project_controls_runtime
                if project_controls_runtime(work):
                    return {"commands": [], "detail": "Codex uses a protected copy of this project."}
        else:
            work = host.store.directory / ("chat-workspaces" if chat_id else "command-preview")
            if chat_id:
                work = work / chat_id
            work.mkdir(parents=True, exist_ok=True, mode=0o700)
        extensions = runtime_extensions(host.store, project_id, provider)
        extensions["native_owner_tools"] = True
        if provider in {"claude", "codex"}:
            extensions["native_web_search"] = True
        if chat.get("permission_provider") == provider and chat.get("permission_mode") in {"ask", "full"}:
            extensions["permission_mode"] = chat["permission_mode"]
        selection = orchestration.model_selection(await host.model_defaults(), project, chat,
                                                  {"provider": provider, "model": model, "effort": effort})
        key = self.key(provider, work, row.get("catalog_revision"), extensions, chat_id,
                       selection.get("model"), selection.get("effort"))
        existing = self.cache.get(key)
        if existing and (existing[2] or time.monotonic() - existing[0] < 60):
            rows = existing[1]
        elif row.get("registry_id"):
            return {"commands": [], "detail": "Agent commands appear when the agent advertises them in this chat."}
        elif not getattr(host.runtime, "discover_commands", None):
            return {"commands": [], "detail": "This adapter has no native command preview."}
        else:
            if key not in self.inflight:
                self.inflight[key] = asyncio.create_task(self._load(key, provider, work, extensions, selection))
            rows = await asyncio.shield(self.inflight[key])
            if rows is None:
                return {"commands": [], "detail": "The agent could not load its commands. Reopen the picker to retry."}
        return {"commands": catalog(provider, rows, extensions.get("skills"))}

    async def _load(self, key, provider, work, extensions, selection):
        try:
            started = time.monotonic()
            rows = await self.host.runtime.discover_commands(provider, work, extensions,
                                                             model=selection.get("model"), effort=selection.get("effort"))
            current = self.cache.get(key)
            if current and current[0] > started:
                return current[1]
            self.remember(key, rows)
            return rows
        except (OSError, RuntimeError, TimeoutError):
            current = self.cache.get(key)
            if current and current[2]:
                return current[1]
            return None
        finally:
            self.inflight.pop(key, None)

    async def close(self):
        tasks = list(self.inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
