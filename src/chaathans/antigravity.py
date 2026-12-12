"""Discover Google Antigravity and select flags supported by the installed CLI."""

import json
import os
import re
import secrets
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from .acp_transport import AgentError
from .experiment_workspace import allowed_edit

_catalog_epoch = secrets.token_hex(8)
PRIVATE_FLAGS = {"--gemini-dir", "--include-default-customizations", "--sandbox"}


def environment():
    from .agent_runtime import base_env

    env = base_env()
    for key in ("SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PATHEXT", "TMP", "TEMP"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


@lru_cache(maxsize=8)
def _help_flags(path, modified, size):
    try:
        proc = subprocess.run([path, "acp", "--help"], cwd=tempfile.gettempdir(), env=environment(),
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    text = (proc.stdout + proc.stderr)[:128000].decode("utf-8", "replace")
    if proc.returncode or "agy acp" not in text:
        return frozenset()
    return frozenset(re.findall(r"--[a-z][a-z0-9-]*", text))


def flags(cli):
    try:
        stat = Path(cli).stat() if cli else None
    except OSError:
        stat = None
    return _help_flags(cli, stat.st_mtime_ns, stat.st_size) if stat else frozenset()


def refresh():
    global _catalog_epoch
    # The CLI does not report a stable sign-in identity. Reconnect or refresh
    # must discard model lists from another account or installation.
    _catalog_epoch = secrets.token_hex(8)
    _help_flags.cache_clear()


def status(cli, node):
    available = flags(cli)
    supports_acp = "--sandbox" in available
    private_session = PRIVATE_FLAGS <= available
    ready = supports_acp and bool(node)
    revision = _catalog_epoch
    if cli:
        try:
            stat = Path(cli).stat()
            revision += f"-{stat.st_ino}-{stat.st_mtime_ns}-{stat.st_size}"
        except OSError:
            ready = False
    if ready:
        detail = ("Uses your CLI sign-in for chats, scheduled work and independent reviews." if private_session else
                  "Interactive chats are available. Update Antigravity CLI for isolated background work and reviews.")
    elif supports_acp:
        detail = "Install Node.js to run the Chaathans workspace tools."
    elif cli:
        detail = "Run agy update to install a version with ACP and sandbox support."
    else:
        detail = "Install Antigravity CLI and sign in with agy acp --login."
    return {
        "id": "antigravity", "name": "Google Antigravity", "adapter": "agy acp",
        "available": ready, "status": "installed" if ready else "unsupported" if cli else "unavailable",
        "detail": detail, "steering": False, "queue": True, "background": bool(ready and private_session),
        "review": bool(ready and private_session),
        "workspace_tools": "native_project",
        "catalog_revision": "live:" + revision,
    }


def command(cli, extensions, *, private_profile=None):
    available = flags(cli)
    args = [cli, "acp", "--sandbox"]
    if "--disable-telemetry" in available:
        args.append("--disable-telemetry")
    if (not extensions.get("native_owner_tools") or extensions.get("command_preview")) and "--include-default-customizations" in available:
        args.append("--include-default-customizations=false")
    if "--process-per-session" in available and any(s.get("type") == "http" for s in extensions.get("mcp_servers", [])):
        args.append("--process-per-session")
    if private_profile is not None:
        if not PRIVATE_FLAGS <= available:
            raise AgentError("Update Antigravity CLI to use a private permissions profile for background work and reviews.")
        directory = private_profile / "antigravity-cli"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The CLI reuses the OS sign-in. User-wide permission grants and tools
        # belong to interactive chats and must not authorize unattended work.
        settings = {"agentMode": "", "toolPermission": "strict", "enableTerminalSandbox": True, "notifications": False}
        (directory / "settings.json").write_text(json.dumps(settings))
        args += ["--gemini-dir", str(private_profile)]
    return args


def review_file(workspace, kind, title, raw):
    if not isinstance(raw, dict) or not isinstance(title, str) or not title.startswith("File ") or kind not in ("read", "edit"):
        return False
    fields = {"Path", "StartLine", "EndLine"} if kind == "read" else {"Path", "Target", "Replacement", "Content"}
    return raw.keys() <= fields and allowed_edit(workspace, {"file_path": raw.get("Path")})


def watch_tool(kind, title, extensions):
    # The strict profile loads only the host's MCP server. The host validates
    # the project and captured revision again before recording each proposal.
    if kind != "other" or not isinstance(title, str) or not title.startswith("Run mcp_chaathans-workspace_"):
        return False
    name = title.removeprefix("Run mcp_chaathans-workspace_")
    if name == "propose_watch":
        return bool(extensions.get("maintainer_experiment") and not extensions.get("github_fix"))
    if name == "notebook_pages":
        return bool(extensions.get("notebook_target"))
    if name == "run_pr_tests":
        return bool(extensions.get("pr_tests"))
    return name in {"request_independent_review", "propose_rule", "propose_view", "draft_github_reply", "read_github_feedback"}
