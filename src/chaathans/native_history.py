"""Import user-selected native conversations into the local workspace."""

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
import time
from weakref import WeakValueDictionary

from fastapi import Query
from pydantic import Field, model_validator

from . import chat_lifecycle, custom_adapters, project_lifecycle, project_picker
from .acp_transport import AgentError
from .codex_projectless import codex_projectless_sessions, is_codex_projectless
from .models import Input, ProjectCreate, Short
from .native_dates import copilot_last_message, history_activity, native_timestamp
from .native_pull_requests import imported_pull_request
from .store import Problem, now


class SessionImport(Input):
    session_id: str = Field(min_length=1, max_length=1024)
    account: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    project_id: Short | None = None
    use_session_folder: bool = False
    confirm_launch: bool = False

    @model_validator(mode="after")
    def one_destination(self):
        if self.project_id and self.use_session_folder:
            raise ValueError("Choose one destination for the imported chat.")
        return self

    @property
    def destination(self):
        if self.use_session_folder:
            return "original"
        if self.project_id:
            return "project"
        if {"project_id", "use_session_folder"} & self.model_fields_set:
            return "standalone"
        return "automatic"


class Browse(Input):
    confirm_launch: bool
    cursor: str | None = Field(None, max_length=8192)


def folder_matches(cwd, project):
    if not cwd or not project:
        return False
    try:
        return Path(cwd).is_absolute() and Path(cwd).resolve(strict=True) == Path(project["path"]).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return False


def source_path(cwd):
    if not isinstance(cwd, str) or not cwd or len(cwd) > 4096 or "\0" in cwd:
        return None
    try:
        folder = Path(cwd)
        return folder.resolve() if folder.is_absolute() else None
    except (OSError, RuntimeError, ValueError):
        return None


def is_claude_scratch_workspace(cwd: str | Path | None) -> bool:
    """Claude Desktop assigns transient working folders to chats without a project."""
    if not isinstance(cwd, (str, Path)) or "scratch-workspaces" not in str(cwd).casefold():
        return False
    folder = Path(os.path.normpath(cwd))
    if not folder.is_absolute():
        return False
    home = Path.home()
    app_data_dirs = (
        home / "Library" / "Application Support",
        Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming"),
        Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config"),
    )
    for directory in app_data_dirs:
        scratch = directory / "Claude" / "scratch-workspaces"
        if not folder.is_relative_to(scratch):
            continue
        try:
            # A linked directory may point to a user-selected project outside the scratch tree.
            if folder.resolve() != scratch.resolve() / folder.relative_to(scratch):
                return False
            for parent in (folder, *folder.parents):
                try:
                    (parent / ".git").lstat()
                except FileNotFoundError:
                    pass
                else:
                    return False
                if parent == scratch:
                    return True
        except (OSError, RuntimeError, ValueError):
            return False
    return False


def copilot_chats_root():
    return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser() / "chats"


def is_copilot_chat_folder(cwd, session_id):
    """Copilot names its generated working folder with the first eight characters of the native session ID."""
    if not isinstance(cwd, (str, Path)) or not isinstance(session_id, str):
        return False
    folder = Path(cwd)
    root = copilot_chats_root()
    if not folder.is_absolute() or not folder.is_relative_to(root):
        return False
    relative = folder.relative_to(root)
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2})/[a-z0-9]+(?:-[a-z0-9]+)*-([a-f0-9]{8})", relative.as_posix())
    if not match or match[2] != session_id[:8].lower():
        return False
    try:
        datetime.fromisoformat(match[1])
        if folder.resolve() != root.resolve() / relative:
            return False
        return not any((parent / ".git").exists() for parent in (folder, folder.parent, root))
    except (OSError, RuntimeError, ValueError):
        return False


def _one_off_folder(provider, session_id, cwd, codex_sessions):
    return (is_claude_scratch_workspace(cwd)
            or (provider == "copilot" and is_copilot_chat_folder(cwd, session_id))
            or is_codex_projectless(codex_sessions, session_id, cwd))


async def _codex_projectless_for(row):
    if row["id"] == "codex" and not row.get("custom"):
        return await asyncio.to_thread(codex_projectless_sessions)
    return {}


def _codex_project_id(row, metadata):
    value = metadata.get("native_project_id")
    if row["id"] == "codex" and not row.get("custom") and isinstance(value, str) and 0 < len(value) <= 1024:
        return value
    return None


def _git_pointer(file, prefix=b""):
    # Git writes a single path, either absolute or relative to the pointer file.
    if not file.is_file():
        return None
    with file.open("rb") as stream:
        line = stream.read(8193)
    value = line.removeprefix(prefix).rstrip(b"\r\n")
    if len(line) > 8192 or not line.startswith(prefix) or not value or b"\0" in value:
        return None
    return (file.parent / os.fsdecode(value)).resolve()


def copilot_worktree_project(folder: Path | None) -> Path | None:
    """Find the main checkout for <base>/copilot-worktrees/<repo>/<worktree>[/…]."""
    if folder is None or not folder.is_absolute() or "copilot-worktrees" not in folder.parts:
        return None
    try:
        for root in (folder, *folder.parents):
            if root.parent.parent.name != "copilot-worktrees":
                # A nested checkout (including a submodule) owns its own chats.
                if (root / ".git").exists():
                    return None
                continue
            marker = root / ".git"
            if not root.exists():
                sibling = root.parents[2] / root.parent.name
                if (sibling / ".git").exists():
                    return sibling.resolve(strict=True)
                return None
            admin = _git_pointer(marker, b"gitdir: ")
            if admin is None or admin.parent.name != "worktrees":
                return None
            common = _git_pointer(admin / "commondir")
            if common is None or common.name != ".git" or common != admin.parent.parent:
                return None
            if _git_pointer(admin / "gitdir") == marker:
                return common.parent
            return None
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def project_folders(store):
    return {
        Path(path): None if removed else identifier
        for path, identifier, removed in store.db.execute("""
            SELECT json_extract(data,'$.path'), id, json_extract(data,'$.workspace_removed_at')
            FROM objects WHERE kind='project'
        """)
    }


def owning_project(folder, folders):
    if not folder or not folders:
        return None
    for candidate in (folder, *folder.parents):
        if candidate in folders:
            return folders[candidate]
        # A nested repository or linked worktree is its own checkout.
        if (candidate / ".git").exists():
            break
    return None


def mapped_import(source, project):
    can_resume = bool(source.get("supports_resume") and folder_matches(source.get("cwd"), project))
    detail = ("Continue from the native conversation in a new branch." if can_resume else
              "Your next message starts a new session with context from the imported chat.")
    return {**source, "can_resume": can_resume, "detail": detail}


def imported(store, provider, account, session_id):
    row = store.db.execute("""SELECT id FROM objects WHERE kind='chat'
        AND json_extract(data,'$.native_import.provider')=?
        AND json_extract(data,'$.native_import.account')=?
        AND json_extract(data,'$.native_import.session_id')=? LIMIT 1""", (provider, account, session_id)).fetchone()
    return store.get("chat", row[0]) if row else None


def result(chat, created):
    source = chat["native_import"]
    return {"chat_id": chat["id"], "imported": created, "can_resume": source["can_resume"], "detail": source["detail"]}


class NativeHistory:
    def __init__(self, host):
        self.host = host
        self.recent = OrderedDict()
        self.accounts = {}
        self.pages = OrderedDict()
        self.locks = WeakValueDictionary()
        self.replay_slots = asyncio.Semaphore(3)

    async def provider(self, provider):
        row = next((p for p in await self.host.providers() if p["id"] == provider), None)
        if not row:
            raise Problem(404, "Unknown agent.")
        return row

    async def account(self, row, *, refresh=False):
        provider = row["id"]
        # Windows Codex and Claude imports predate usage support. Their native
        # transcripts are local to this profile, independent of the quota cache.
        local_history = os.name == "nt" and provider in ("codex", "claude") and not row.get("custom")
        current = None if local_history else row.get("allowance_account")
        previous = self.accounts.get(provider)
        if not refresh and previous and current and previous[0] == current:
            return previous[1]
        identity = None if local_history else getattr(self.host.runtime, "allowance_identity", None)
        raw = await asyncio.to_thread(identity, provider) if identity and not row.get("custom") else None
        salt = self.host.store.setting("native-import-salt", "")
        if not salt:
            salt = secrets.token_hex(32)
            self.host.store.set_setting("native-import-salt", salt)
        marker = hmac.new(salt.encode(), (provider + "/" + (raw or current or "local")).encode(), hashlib.sha256).hexdigest()
        self.accounts[provider] = current, marker
        return marker

    async def page(self, row, cursor, confirm=False, refresh=False):
        provider = row["id"]
        listing = getattr(self.host.runtime, "list_native_sessions", None)
        unavailable = None
        if row.get("custom") and row["available"] and not confirm:
            return {"supported": True, "requires_launch_confirmation": True, "detail": "Launch the registered adapter once to list its chats.",
                    "sessions": [], "next_cursor": None}
        if listing is None and not row.get("custom"):
            unavailable = "This agent does not offer native chat import."
        elif not row.get("subscription_available", row["available"]):
            unavailable = "Sign in to the local agent to see its previous chats."
        if unavailable:
            return {"supported": False, "detail": unavailable, "sessions": [], "next_cursor": None}
        account = await self.account(row, refresh=True)
        key = (provider, account, cursor)
        try:
            if row.get("custom"):
                report = await custom_adapters.history(self.host.store, row, cursor=cursor)
            else:
                async with self.locks.setdefault(("page", *key), asyncio.Lock()):
                    if refresh:
                        for old in list(self.pages):
                            if old[:2] == key[:2]:
                                del self.pages[old]
                    cached = self.pages.get(key)
                    if cached and cached[0] > time.monotonic():
                        report = cached[1]
                    else:
                        report = await listing(provider, cursor)
                        current = await self.provider(provider)
                        if not current.get("subscription_available", current["available"]) or await self.account(current, refresh=True) != account:
                            raise Problem(409, "The signed-in agent changed while listing chats. Refresh the list.")
                        self.pages[key] = time.monotonic() + 60, report
                        self.pages.move_to_end(key)
                        if len(self.pages) > 64:
                            self.pages.popitem(last=False)
        except (AgentError, OSError, TimeoutError) as exc:
            raise Problem(502, "The agent could not list its previous chats. Try again.") from exc
        page = []
        for item in report.get("sessions", []):
            identifier = item.get("id")
            if not isinstance(identifier, str) or not 0 < len(identifier) <= 1024:
                continue
            cwd = item.get("cwd")
            if not isinstance(cwd, str) or len(cwd) > 4096 or "\0" in cwd:
                cwd = None
            entry = {"id": identifier, "cwd": cwd, "title": str(item.get("title") or "Imported chat")[:240],
                     "updated_at": native_timestamp(item.get("updated_at"))}
            if created := native_timestamp(item.get("created_at")):
                entry["created_at"] = created
            if native_id := _codex_project_id(row, item):
                entry["native_project_id"] = native_id
            key = (provider, account, identifier)
            self.recent[key] = time.monotonic() + 600, entry
            self.recent.move_to_end(key)
            if len(self.recent) > 4096:
                self.recent.popitem(last=False)
            page.append(entry)
        imported_ids = dict(self.host.store.db.execute("""
            SELECT json_extract(data,'$.native_import.session_id'), id FROM objects WHERE kind='chat'
            AND json_extract(data,'$.native_import.provider')=? AND json_extract(data,'$.native_import.account')=?
            AND json_extract(data,'$.native_import.session_id') IN (SELECT value FROM json_each(?))
            """, (provider, account, json.dumps([entry["id"] for entry in page]))))
        folders = project_folders(self.host.store)
        projectless = await _codex_projectless_for(row)
        destinations = {}
        sessions = []
        for entry in page:
            cwd = entry["cwd"]
            if not entry.get("native_project_id") and _one_off_folder(provider, entry["id"], cwd, projectless):
                destination = {"project_path": None, "suggested_project_id": row.get("project_id")}
            else:
                if cwd not in destinations:
                    folder = source_path(cwd)
                    owner = copilot_worktree_project(folder)
                    destinations[cwd] = {
                        "suggested_project_id": row.get("project_id") or owning_project(owner or folder, folders),
                        **({"project_path": str(owner)} if owner else {}),
                    }
                destination = destinations[cwd]
            sessions.append({**entry, "imported_chat_id": imported_ids.get(entry["id"]), **destination})
        return {"supported": bool(report.get("supported", True)), "detail": report.get("detail", ""), "account": account,
                "sessions": sessions, "next_cursor": report.get("next_cursor")}

    async def source(self, row, identifier):
        key = (row["id"], await self.account(row), identifier)
        known = self.recent.get(key)
        if row.get("subscription_available", row["available"]) and known and known[0] > time.monotonic():
            return known[1]
        if row.get("custom"):
            raise Problem(409, "List this adapter's chats again before importing.")
        cursor, seen = None, set()
        while cursor not in seen and len(seen) < 100:
            seen.add(cursor)
            page = await self.page(row, cursor)
            if not page["supported"]:
                raise Problem(409, page["detail"])
            for item in page["sessions"]:
                if item["id"] == identifier:
                    return item
            cursor = page["next_cursor"]
            if not cursor:
                break
        if cursor:
            raise Problem(409, "Select this chat again in the agent's history list.")
        raise Problem(404, "This chat is no longer listed by the signed-in agent. Refresh the list.")

    async def import_chat(self, provider, request, open_project):
        row = await self.provider(provider)
        account = await self.account(row)
        if request.account and request.account != account:
            raise Problem(409, "The signed-in agent changed. Refresh its history before importing.")
        item = await self.source(row, request.session_id)
        if row.get("project_id") and request.destination in ("standalone", "project") and request.project_id != row["project_id"]:
            raise Problem(403, "Import this adapter's chat into its registered project.")
        key = ("import", provider, account, request.session_id)
        async with self.locks.setdefault(key, asyncio.Lock()):
            return await self._copy(row, item, account, request, open_project)

    async def _copy(self, row, item, account, request, open_project):
        provider = row["id"]
        store = self.host.store
        if existing := imported(store, provider, account, request.session_id):
            if await self.account(row, refresh=True) != account:
                raise Problem(409, "The signed-in agent changed. Refresh its history before importing.")
            return result(existing, False)
        fixed_project_id = row.get("project_id") or request.project_id
        if fixed_project_id:
            store.get("project", fixed_project_id)

        try:
            async with self.replay_slots:
                if row.get("custom"):
                    if not request.confirm_launch:
                        raise Problem(403, "Approve one launch of the registered adapter to import this chat.")
                    replay = await custom_adapters.history(store, row, session_id=item["id"])
                else:
                    replay = await self.host.runtime.load_native_session(provider, item["id"], item["cwd"])
        except (AgentError, OSError, TimeoutError) as exc:
            raise Problem(409, "The agent could not replay this chat. Refresh its history and try again.") from exc
        messages = replay.get("messages") or []
        if not messages:
            raise Problem(409, replay.get("detail") or "The native agent returned no conversation messages.")
        size = 0
        for msg in messages:
            if msg.get("role") not in ("user", "assistant") or not isinstance(msg.get("text"), str):
                raise Problem(422, "This native transcript contains an unsupported message.")
            size += len(msg["text"].encode("utf-8"))
        if len(messages) > 16000 or size > 32 * 1024 * 1024:
            raise Problem(413, "This conversation exceeds the local import limit.")
        cwd = item["cwd"] or (replay.get("cwd") if not row.get("custom") else None)
        if cwd is not None and (not isinstance(cwd, str) or len(cwd) > 4096 or "\0" in cwd):
            cwd = None
        native_project_id = _codex_project_id(row, replay) or item.get("native_project_id")
        use_original = request.destination == "original"
        if cwd and request.destination == "automatic" and not fixed_project_id:
            if native_project_id:
                use_original = True
            else:
                projectless = await _codex_projectless_for(row)
                use_original = not _one_off_folder(provider, item["id"], cwd, projectless)
        imported_at = now()
        message_dates = [native_timestamp(msg.get("timestamp")) for msg in messages]
        pull_request = None
        if provider == "copilot" and not row.get("custom"):
            pull_request = await asyncio.to_thread(imported_pull_request, {"provider": provider, "session_id": item["id"]})
        if provider == "copilot" and not row.get("custom") and message_dates[-1] is None:
            # ACP can replay text without its date. Use the native event only when
            # it identifies the same conversation and final message.
            event_at = await asyncio.to_thread(copilot_last_message, copilot_chats_root().parent,
                                               item["id"], imported_at, cwd=cwd, message=messages[-1],
                                               previous=messages[-2] if len(messages) > 1 else None)
            if event_at:
                message_dates[-1] = event_at
        current = await self.provider(provider)
        if not current.get("subscription_available", current["available"]) or await self.account(current, refresh=True) != account:
            raise Problem(409, "The signed-in agent changed during import. Refresh its history and try again.")
        if existing := imported(store, provider, account, request.session_id):
            return result(existing, False)
        project = None
        if fixed_project_id:
            project = store.get("project", fixed_project_id)
        elif use_original:
            folder = source_path(cwd)
            original = copilot_worktree_project(folder) or folder
            if original and project_picker.selectable(original, store.directory):
                matched = owning_project(original, project_folders(store))
                if matched:
                    project = store.get("project", matched)
                elif original.is_dir():
                    try:
                        project = await open_project(ProjectCreate(path=str(original)))
                    except project_lifecycle.ProjectAlreadyOpen as conflict:
                        # Another import can open the same folder during Git's async check.
                        project = conflict.project
            if not project:
                raise Problem(422, "The original folder cannot be opened. Choose another project or a one-off chat.")
        native_start = native_timestamp(replay.get("created_at")) or item.get("created_at")
        native_end = native_timestamp(replay.get("updated_at")) or item.get("updated_at")
        last_activity = history_activity(message_dates, native_end, last_message_dated=bool(message_dates[-1]))
        started = min(filter(None, (native_start, *message_dates, last_activity)), key=datetime.fromisoformat, default=None)
        source = mapped_import({"provider": provider, "session_id": item["id"], "cwd": cwd, "destination":request.destination,
                                "imported_at": imported_at, "last_activity_at": last_activity,
                                "account": account, "scope_project_id":row.get("project_id"),
                                **({"native_project_id":native_project_id} if native_project_id else {}),
                                "supports_resume": bool(replay.get("can_resume"))}, project)
        if pull_request:
            source["pull_request"] = {"repository": pull_request[0], "number": pull_request[1]}
        with store.transaction():
            if existing := imported(store, provider, account, request.session_id):
                return result(existing, False)
            chat = store.add("chat", title=item["title"], project_id=project["id"] if project else None,
                             created_at=started or imported_at, updated_at=last_activity or imported_at,
                             provider=provider, native_import=source, archived=False, origin="user", author="You")
            for msg, stamp in zip(messages, message_dates):
                model = msg.get("model")
                effort = msg.get("effort")
                store.add("message", created_at=stamp or imported_at, chat_id=chat["id"], role=msg["role"], content=msg["text"],
                                  imported=True, provider=provider, run_id=None,
                                  **({"native_time_unknown": True} if stamp is None else {}),
                                  model=model[:256] if isinstance(model, str) and msg["role"] == "assistant" else None,
                                  **({"effort":effort[:240]} if msg["role"] == "assistant" and isinstance(effort, str) and effort else {}))
        return result(chat, True)


def regroup_native_imports(store, add_project):
    """Correct automatic imports in place. Preserve explicit destinations and historical run scope."""
    codex_root = Path.home() / "Documents" / "Codex"
    copilot_root = copilot_chats_root()
    projectless_sessions = None
    for alias in store.items("project"):
        folder = Path(alias.get("path") or "")
        scratch = is_claude_scratch_workspace(folder)
        copilot_candidate = folder.is_relative_to(copilot_root) and not alias.get("is_git")
        codex_candidate = folder.is_relative_to(codex_root)
        owner = None if scratch else copilot_worktree_project(folder)
        target = None
        if owner:
            if owner == folder or not project_picker.selectable(owner, store.directory):
                continue
            target = project_lifecycle.by_folder(store, owner)
            if target and target.get("workspace_removed_at"):
                continue
        elif not scratch and not codex_candidate and not copilot_candidate:
            continue

        eligible = []
        destinations = (None, "automatic", "original") if owner else (None, "automatic")
        for chat in store.items("chat", project_id=alias["id"]):
            source = chat.get("native_import")
            if not source or source.get("scope_project_id") or source.get("destination") not in destinations:
                continue
            cwd = source_path(source.get("cwd"))
            if not cwd or not cwd.is_relative_to(folder):
                continue
            one_off = scratch and (cwd == folder or is_claude_scratch_workspace(cwd))
            if copilot_candidate and source.get("provider") == "copilot":
                one_off = is_copilot_chat_folder(source.get("cwd"), source.get("session_id"))
            if (codex_candidate and source.get("provider") == "codex"
                    and not source.get("native_project_id") and source.get("destination") != "original"):
                if projectless_sessions is None:
                    projectless_sessions = codex_projectless_sessions()
                one_off = is_codex_projectless(projectless_sessions, source.get("session_id"), source["cwd"])
            if not one_off and (not owner or (cwd != folder and copilot_worktree_project(cwd) != owner)):
                continue
            if not chat_lifecycle.archive_block(store, chat["id"]):
                eligible.append((chat, one_off))

        if not eligible:
            continue
        with store.transaction():
            for chat, one_off in eligible:
                if not one_off and not target:
                    target = add_project(ProjectCreate(path=str(owner)), owner, (owner / ".git").exists())
                project = None if one_off else target
                project_id = project["id"] if project else None
                source = mapped_import(chat["native_import"], project)
                changes = {"project_id": project_id, "native_import": source}
                if chat.get("project_id") != project_id:
                    chat_lifecycle.pause_schedules(store, chat["id"], project_id)
                    changes.update(permission_mode="auto", permission_provider=None)
                # Keep timestamps, chat IDs and all attachments in place.
                store.update("chat", chat["id"], touch=False, **changes)
            # Manual projects and records that still need the old working directory keep their project.
            if ((not copilot_candidate or owner or folder.parent.parent == copilot_root)
                    and not alias.get("sidebar_pinned") and not alias.get("top_pinned")
                    and alias.get("mode") == "open" and alias["name"] == folder.name
                    and (alias.get("role_source") == "default" or ("role_source" not in alias and alias.get("role") == "Maintainer"))
                    and alias.get("updated_at") == alias.get("created_at")
                    and not store.db.execute("SELECT 1 FROM objects WHERE json_extract(data,'$.project_id')=? LIMIT 1",
                                             (alias["id"],)).fetchone()
                    and not store.db.execute("SELECT 1 FROM settings WHERE instr(data,?) OR instr(id,?) LIMIT 1",
                                             (alias["id"], alias["id"])).fetchone()):
                # Soft retirement retains the original project ID and allows reopening the checkout.
                store.db.execute("UPDATE objects SET data=json_set(data,'$.workspace_removed_at',?) WHERE kind='project' AND id=?",
                                 (now(), alias["id"]))


def register(app, host, open_project):
    @app.get("/api/providers/{provider}/sessions")
    async def sessions(provider: str, cursor: str | None = Query(None, max_length=8192), refresh: bool = False):
        history = host().native_history
        return await history.page(await history.provider(provider), cursor, refresh=refresh)

    @app.post("/api/providers/{provider}/sessions/list")
    async def confirmed_list(provider: str, request: Browse):
        history = host().native_history
        return await history.page(await history.provider(provider), request.cursor, confirm=request.confirm_launch)

    @app.post("/api/providers/{provider}/sessions/import")
    async def import_session(provider: str, request: SessionImport):
        return await host().native_history.import_chat(provider, request, open_project)
