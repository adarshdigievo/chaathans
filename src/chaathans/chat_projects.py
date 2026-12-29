"""Projects created from a chat and additive exports from its private task folder."""

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unicodedata

from . import acp_workspace, chat_lifecycle, orchestration, project_inspect, project_lifecycle, project_picker


def projects_root():
    return Path.home().resolve() / "Chaathans Projects"


def valid_spelling(name):
    # Decomposed accents and vowel signs belong to the preceding letter or digit.
    has_base = False
    for index, char in enumerate(name):
        if has_base and unicodedata.category(char) in {"Mn", "Mc"}:
            continue
        has_base = char.isalnum()
        if not has_base and char not in ("_-" if index == 0 else "_- .()"):
            return False
    return True


def component(name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 100 or name.endswith((" ", "."))
            or not valid_spelling(name) or not project_inspect._visible(name)):
        raise ValueError("Use a single project or folder name without path separators.")
    # Linux limits directory components by encoded bytes, even for names
    # under the character cap. The managed root may not exist until approval.
    if sys.platform == "linux":
        root = projects_root()
        try:
            limit = os.pathconf(root if root.exists() else root.parent, "PC_NAME_MAX")
        except (OSError, ValueError):
            limit = -1  # Unknown limit. The actual directory operation is still authoritative.
        if limit > 0 and len(os.fsencode(name)) > limit:
            raise ValueError("Choose a shorter project or folder name for this filesystem.")
    return name


def project_name_key(name):
    # Compare canonical spellings without changing the path approved by the owner.
    # Reorder marks before folding can turn U+0345 into a separate letter.
    decomposed = unicodedata.normalize("NFD", name)
    return unicodedata.normalize("NFC", decomposed.casefold())


def matching_projects(store, name):
    key = project_name_key(name)
    return [p for p in store.items("project") if project_name_key(p["name"]) == key]


def folder_identity(path):
    info = path.stat()
    if not info.st_ino:
        raise ValueError("Cannot verify the managed project folder on this filesystem.")
    return f"{info.st_dev}:{info.st_ino}"


def in_checkout(path):
    return any(os.path.lexists(folder / ".git") for folder in (path, *path.parents))


def project_marker(path, project):
    # Filesystems may recycle the original directory ID after deletion.
    return path / f".chaathans-project-{project['id']}"


def destination(store, run, chat, *, owner):
    """Recheck the live project and schedule after copying, before publishing."""
    if not chat.get("project_id") or chat.get("archived"):
        return None
    project = store.get("project", chat["project_id"])
    if project.get("task_chat_id") != chat["id"]:
        return None
    preferences = store.setting("preferences", {})
    if (project.get("file_edits") or preferences.get("file_edits")) == "review":
        return None
    if not owner:
        if (run.get("watch_kind") != "schedule" or not run.get("watch_id") or run.get("tonight_id")
                or run.get("project_id") != project["id"]):
            return None
        watch = store.get("watch", run["watch_id"])
        if (watch.get("kind") != "schedule" or watch.get("chat_id") != chat["id"]
                or watch.get("project_id") != project["id"]
                or not (run.get("requested_schedule") or orchestration.watch_enabled(watch, project, preferences))):
            return None
    path = Path(project["path"])
    marker = project_marker(path, project)
    if (path.parent == projects_root() and path.resolve() == path and path.is_dir()
            and not in_checkout(path) and not marker.is_symlink() and marker.is_file()
            and project.get("task_folder_id") == folder_identity(path)):
        return path
    return None


def info(store, run, *, owner):
    target = destination(store, run, store.get("chat", run["chat_id"]), owner=owner)
    if not target:
        return {}
    folders = sorted(p.name for p in target.iterdir()
                     if project_inspect._visible(p.name) and not p.is_symlink() and p.is_dir())
    return {"managed_project": target.name, "project_folders": folders[:100]}


def stage_folders(area, staging, folders):
    """Copy only files that the project browser can read, without following links."""
    if not isinstance(folders, list) or len(folders) > 50:
        raise ValueError("Choose up to 50 task folders.")
    results = []
    total = count = 0
    for item in folders:
        if not isinstance(item, dict) or item.keys() - {"name", "source"}:
            raise ValueError("Supply a folder name and optional task source directory.")
        name = component(item.get("name"))
        target = staging / name
        if target.exists():
            raise ValueError("Choose a different name for each folder.")
        target.mkdir(mode=0o700)
        files = 0
        pending = []
        if "source" in item:
            if not project_inspect._visible(item["source"]):
                raise ValueError("Choose a visible task subdirectory.")
            pending.append((item["source"], target))
        while pending:
            source, folder = pending.pop()
            listing = project_inspect.list_files(area, source)
            count += len(listing["entries"])
            if listing["truncated"] or count > 5000:
                raise ValueError("Choose a smaller deliverable folder instead of the whole checkout.")
            for entry in listing["entries"]:
                path = folder / entry["name"]
                if entry["kind"] == "directory":
                    path.mkdir(mode=0o700)
                    pending.append((entry["path"], path))
                    continue
                with project_inspect.open_project_file(area, entry["path"]) as (stream, info):
                    total += info.st_size
                    if info.st_size > acp_workspace.MAX_FILE or total > acp_workspace.MAX_SNAPSHOT:
                        raise ValueError("Choose up to 32 MiB of deliverables, at most 8 MiB per file.")
                    content = stream.read(info.st_size + 1)
                    if len(content) != info.st_size:
                        raise ValueError("A task file changed while it was being copied.")
                with path.open("xb") as out:
                    out.write(content)
                path.chmod(0o700 if info.st_mode & 0o100 else 0o600)
                files += 1
        if "source" in item and not files:
            raise ValueError("No visible files found in the selected task folder.")
        results.append({"name": name, "files": files})
    return results


def publish(staged, path):
    # POSIX rename can replace an empty directory. Reserve the name exclusively first.
    # Windows rename already fails if the destination exists.
    if os.name != "nt":
        path.mkdir(mode=0o700)
    staged.rename(path)


def move(store, chat, project, *, moving_run=None, new_project=False):
    """Called inside the project transaction. The running turn retains its original cwd."""
    changes = dict(project_id=project["id"], permission_mode="auto", permission_provider=None,
                   native_options=None, registry_mode=None, registry_mode_revision=None)
    chat_lifecycle.check_move(store, chat, changes, moving_run=moving_run)
    chat_lifecycle.detach_side_chats(store, chat["id"])
    chat_lifecycle.pause_schedules(store, chat["id"], project["id"],
                                   keep_chat_schedules=new_project and not chat.get("project_id"))
    store.update("chat", chat["id"], **changes)
    return [w["name"] for w in store.items("watch", chat_id=chat["id"]) if w.get("enabled")]


def create(store, chat, name, staged, *, move_chat, moving_run=None):
    path = projects_root() / component(name)
    if (path.resolve() != path or not project_picker.selectable(path, store.directory)
            or in_checkout(path.parent) or os.path.lexists(path) or project_lifecycle.by_folder(store, path)):
        raise ValueError("This folder is unavailable. Choose a new name or move to an open project.")
    with store.transaction():
        # Another chat may have opened an equivalent name during approval or staging.
        if matching_projects(store, name):
            raise ValueError("A project with this name is open. Use move_chat or choose another name.")
        project = store.add("project", name=name, path=str(path), mode="open", is_git=False,
                            task_chat_id=chat["id"], task_folder_id=folder_identity(staged))
        project_marker(staged, project).touch(mode=0o600, exist_ok=False)
        result = {"project": name, "path": str(path), "moved": move_chat}
        if move_chat:
            result["active_schedules"] = move(store, chat, project, moving_run=moving_run, new_project=True)
        publish(staged, path)
    return result


async def confirm(ask, message):
    answer = await ask({
        "kind": "permission", "message": message,
        "tool": {"title": "Organize this chat", "kind": "other", "input": message},
        "requestedSchema": {"type": "object", "required": ["option"], "additionalProperties": False,
            "properties": {"option": {"type": "string", "title": "Decision", "enum": ["allow", "deny"],
                "oneOf": [{"const": "allow", "title": "Allow"}, {"const": "deny", "title": "Cancel"}]}}},
    })
    if not isinstance(answer, dict) or answer.get("option") != "allow":
        raise ValueError("The project change was declined.")


async def handle(store, run, args, area, *, owner, ask):
    action = args["action"]
    creating = action == "create_project"
    saving = action == "save_folders"
    if not owner and not saving:
        raise ValueError("Only the chat owner can create projects or move a chat.")

    def active_chat():
        current = store.get("run", run["id"])
        chat = store.get("chat", run["chat_id"])
        changed = chat.get("project_id") != run.get("project_id")
        if (current["status"] != "running" or current.get("stop_requested") or chat.get("archived")
                or changed and not (saving and owner)):
            raise ValueError("The chat changed. Continue in its current project on the next turn.")
        return chat

    chat = active_chat()
    if not saving:
        name = args.get("project_name")
        if creating:
            name = component(name)
        elif not isinstance(name, str) or not name.strip():
            raise ValueError("Choose an open project by name.")
        matches = matching_projects(store, name)
        if not creating:
            if len(matches) != 1:
                raise ValueError("Choose a unique open project by name.")
            target = matches[0]
            if chat.get("project_id") == target["id"]:
                return {"project": target["name"], "moved": False, "already_here": True}
            await confirm(ask, f"Move this conversation to {target['path']}? Its schedules will pause and access will reset to Auto.")
            with store.transaction():
                current = matching_projects(store, name)
                if (len(current) != 1 or current[0]["id"] != target["id"]
                        or current[0]["path"] != target["path"]):
                    raise ValueError("The destination changed. Try again.")
                move(store, active_chat(), target, moving_run=run["id"])
            return {"project": target["name"], "moved": True, "schedules_paused": True}
        if matches:
            raise ValueError("A project with this name is open. Use move_chat or choose another name.")
        if type(args.get("move_chat", False)) is not bool:
            raise ValueError("Set move_chat to true or false.")
        parent = projects_root()
        suffix = " and move this chat there" if args.get("move_chat") else ""
        message = f"Create {parent / name}{suffix}?"
        if args.get("folders"):
            message += " This copies the selected task folders."
        if args.get("move_chat"):
            message += " Access resets to Auto."
            if chat.get("project_id"):
                message += " Existing schedules will pause."
        await confirm(ask, message + " In this project, this chat and its schedules can add new folders without further approval.")
        active_chat()
        parent.mkdir(mode=0o700, exist_ok=True)
    else:
        parent = destination(store, run, chat, owner=owner)
        if not parent or not args.get("folders"):
            raise ValueError("Choose folders in this chat's own managed project.")
    if parent.resolve() != parent or not parent.is_dir() or in_checkout(parent):
        raise ValueError("The project directory is unavailable.")
    original = parent.stat()
    with tempfile.TemporaryDirectory(dir=projects_root(), prefix=".chaathans-") as temp:
        staging = Path(temp) / "files"
        staging.mkdir(mode=0o700)
        folders = await asyncio.to_thread(stage_folders, area, staging, args.get("folders", []))
        chat = active_chat()
        if not os.path.samestat(original, parent.stat()):
            raise ValueError("The project directory changed during the copy.")
        if creating:
            result = create(store, chat, name, staging, move_chat=args.get("move_chat", False), moving_run=run["id"])
        else:
            if (destination(store, run, chat, owner=owner) != parent
                    or any(os.path.lexists(parent / row["name"]) for row in folders)):
                raise ValueError("The project changed or a folder already exists. Choose fresh folder names.")
            for row in folders:
                publish(staging / row["name"], parent / row["name"])
            result = {"path": str(parent)}
        return {**result, "folders": folders}
