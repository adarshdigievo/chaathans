"""Bind an owner's access choice to a specific chat, provider and project."""

import asyncio
from pathlib import Path

from .store import Problem


def supported(provider):
    return ["auto", "ask", "full"] if provider in {"codex", "claude", "copilot"} else ["auto"]


async def validate_new_chat(mode, provider, project, preferences):
    protected = None
    if mode == "full" and provider == "codex" and project:
        from . import chat_worktrees

        protected = await asyncio.to_thread(chat_worktrees.committed_runtime_config, project)
    validate(mode, provider, project, preferences, protected=protected)


def validate(mode, provider, project, preferences, *, protected=None):
    if mode not in supported(provider):
        raise Problem(422, "Choose a supported permission mode for this agent.")
    if (
        mode == "full"
        and project
        and (project.get("file_edits") or preferences.get("file_edits")) == "review"
    ):
        raise Problem(
            409,
            "This project reviews file edits. Select native file edits in project settings to use Full access.",
        )
    if mode == "full" and provider == "codex" and project:
        from .agent_runtime import project_controls_runtime

        if protected is None:
            protected = project_controls_runtime(Path(project["path"]))
        if protected:
            raise Problem(
                409,
                "Codex uses a protected copy for this repository's runtime configuration. Choose Auto or Ask.",
            )


def for_message(chat, mode, provider, project, preferences):
    mode = mode or chat.get("permission_mode") or "auto"
    validate(mode, provider, project, preferences)
    if mode == "auto" and chat.get("permission_mode") == "ask" and chat.get("permission_provider") == provider:
        raise Problem(409, "This chat now uses Ask. Review the current permissions before sending.")
    if mode == "full" and (
        chat.get("permission_mode") != "full"
        or chat.get("permission_provider") != provider
    ):
        raise Problem(
            409, "Confirm Full access for this agent in the chat before sending."
        )
    return mode


def for_retry(chat, run):
    previous = run.get("permission_mode", "auto")
    current = chat.get("permission_mode") or "auto"
    if current == "full" and chat.get("permission_provider") != run.get("provider"):
        current = "auto"
    if previous == "ask" or (
        current == "ask" and "ask" in supported(run.get("provider"))
    ):
        return "ask"
    return "full" if previous == current == "full" else "auto"
