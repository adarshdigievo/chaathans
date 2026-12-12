"""Commands a person can review and launch from the host's setup terminal."""

import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import agent_runtime
from .store import Problem


PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex", "copilot": "@github/copilot"}
CASKS = {"claude": ("claude-code", "claude-code@latest"), "codex": ("codex",),
         "copilot": ("copilot-cli", "copilot-cli@prerelease")}
WINGET = {"claude": "Anthropic.ClaudeCode", "copilot": "GitHub.Copilot", "gh": "GitHub.cli"}
SIGNIN = {"claude": ["auth", "login"], "codex": ["login"], "copilot": ["login"],
          "gh": ["auth", "login", "--hostname", "github.com"]}


def locate(name):
    path = agent_runtime.executable(name)
    if not path or not Path(path).is_absolute():
        return None
    return Path(path)


@dataclass
class Command:
    args: list[str]
    argv: list[str]
    detail: str = ""

    @property
    def display(self):
        if not self.args:
            return None
        if os.name == "nt":
            return " ".join(arg if re.fullmatch(r"[\w.:/@\\-]+", arg) else "'" + arg.replace("'", "''") + "'"
                            for arg in self.args)
        return shlex.join(self.args)


def unavailable(reason):
    return Command([], [], reason)


def npm_manifest(folder, package):
    try:
        with (folder / "package.json").open("rb") as stream:
            data = json.loads(stream.read(262145))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) and data.get("name") == package else {}


def windows_argv(name, path):
    if path.suffix.lower() in (".exe", ".com"):
        return [str(path)]
    if name == "copilot":
        from .copilot_adapter import native_binary
        if exe := native_binary(str(path)):
            return [exe]
    if name != "npm" and name not in PACKAGES:
        return []
    # npm's Windows global install puts the batch shims alongside node_modules.
    # Resolve the named package's own manifest instead of invoking cmd.exe.
    package = PACKAGES.get(name, "npm")
    folder = (path.parent / "node_modules" / package).resolve()
    entry = npm_manifest(folder, package).get("bin")
    if isinstance(entry, dict):
        entry = entry.get(name)
    if not isinstance(entry, str):
        return []
    script = (folder / entry).resolve()
    if not script.is_relative_to(folder) or not script.is_file():
        return []
    if script.suffix.lower() == ".exe":
        return [str(script)]
    node = locate("node")
    if script.suffix.lower() in (".js", ".cjs", ".mjs") and node and node.suffix.lower() == ".exe":
        return [str(node), str(script)]
    return []


def command(name, *args):
    preview = [name, *args]
    path = locate(name)
    argv = [str(path), *args] if path else []
    if path and os.name == "nt":
        launcher = windows_argv(name, path)
        argv = [*launcher, *args] if launcher else []
    return Command(preview, argv, "" if argv else f"Install a native {name} executable on this host to run this command.")


def cask_for(provider, cli):
    parts = Path(cli).resolve().parts
    if "Caskroom" in parts:
        index = parts.index("Caskroom") + 1
        if index < len(parts) and parts[index] in CASKS.get(provider, ()):
            return parts[index]


def npm_installation(provider, cli):
    package = PACKAGES[provider]
    if os.name == "nt" and cli.suffix.lower() in (".cmd", ".ps1", ".bat"):
        if metadata := npm_manifest(cli.parent / "node_modules" / package, package):
            return cli.parent, metadata.get("version")
    for folder in (Path(cli).resolve(), *Path(cli).resolve().parents):
        if folder.as_posix().endswith("/node_modules/" + package):
            modules = folder.parent.parent
            if modules.parent.name == "lib":
                prefix = modules.parent.parent
            elif os.name == "nt":
                prefix = modules.parent
            else:
                return None  # A project dependency or another JS package manager.
            if metadata := npm_manifest(folder, package):
                return prefix, metadata.get("version")
    return None


@lru_cache(maxsize=32)
def _advertises_update(path, stamp, size):
    env = {**agent_runtime.base_env(), "DISABLE_AUTOUPDATER": "1", "COPILOT_AUTO_UPDATE": "false",
           "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    for key in ("SystemRoot", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP"):
        if key in os.environ:
            env[key] = os.environ[key]
    try:
        result = subprocess.run([path, "--help"], cwd=Path.home(), env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and re.search(rb"(?m)^\s+update(?:\|upgrade)?\s", result.stdout[:180000]) is not None


def upgrade(provider):
    cli = locate(provider)
    if not cli:
        return unavailable("This agent is no longer installed. Refresh the version check.")
    if cask := cask_for(provider, cli):
        cellar = next(folder for folder in cli.resolve().parents if folder.name == "Caskroom")
        manager = cellar.parent / "bin" / "brew"
        active = locate("brew")
        if manager.is_file() and os.access(manager, os.X_OK) and (not active or active.resolve() != manager.resolve()):
            args = [str(manager), "upgrade", "--cask", cask]
            return Command(args, args)
        return command("brew", "upgrade", "--cask", cask)
    resolved = cli.resolve()
    parts = [part.casefold() for part in resolved.parts]
    if "winget" in parts and provider in WINGET:
        package = WINGET[provider]
        if provider == "copilot" and any(p.startswith("github.copilot.prerelease_") for p in parts):
            package += ".Prerelease"
        return command("winget", "upgrade", "--id", package, "--exact")
    if installation := npm_installation(provider, cli):
        from .agent_updates import release_channel, version_key

        prefix, version = installation
        if not version_key(version):
            return unavailable("Check the installed npm package version before choosing an update channel.")
        channel = release_channel(provider, version)
        return command("npm", "install", "--global", "--prefix", str(prefix), PACKAGES[provider] + "@" + channel)
    # The native installer owns these binaries. A CLI from a different package
    # manager could advertise 'update' yet instruct the user to use that manager.
    native_claude = provider == "claude" and resolved.parent.name == "versions" and resolved.parent.parent.name == "claude"
    native_codex = provider == "codex" and "standalone" in parts and "releases" in parts
    native_copilot = provider == "copilot" and resolved.parent in (
        Path.home() / ".local" / "bin", Path("/usr/local/bin"),
    )
    if native_claude or native_codex or native_copilot:
        try:
            info = cli.stat()
            if _advertises_update(str(cli), info.st_mtime_ns, info.st_size):
                return command(provider, "update")
        except OSError:
            pass
    return unavailable("Chaathans could not identify this installation’s updater. Use the agent’s update guide.")


def install(provider):
    if locate(provider):
        return unavailable("This CLI is already installed. Refresh its status.")
    if (sys.platform == "darwin" or (provider == "gh" and sys.platform.startswith("linux"))) and locate("brew"):
        return command("brew", "install", "gh") if provider == "gh" else command("brew", "install", "--cask", CASKS[provider][0])
    if sys.platform == "win32" and provider in WINGET and locate("winget"):
        return command("winget", "install", "--id", WINGET[provider], "--exact")
    if provider in PACKAGES and locate("npm"):
        return command("npm", "install", "--global", PACKAGES[provider])
    if provider == "gh" and sys.platform.startswith("linux"):
        for manager in ("apt-get", "dnf"):
            if path := locate(manager):
                if os.geteuid() == 0:
                    return command(manager, "install", "gh")
                if sudo := locate("sudo"):
                    return Command(["sudo", manager, "install", "gh"], [str(sudo), str(path), "install", "gh"])
    return unavailable("Open the installation guide for this operating system.")


def _plan(action_id):
    provider, _, operation = action_id.partition(".")
    if action_id == "antigravity.signin":
        return command("agy", "acp", "--login")
    if operation == "signin" and provider in SIGNIN:
        return command(provider, *SIGNIN[provider])
    if operation == "update" and provider in PACKAGES:
        return upgrade(provider)
    if operation == "install" and provider in SIGNIN:
        return install(provider)
    if operation == "version" and provider in PACKAGES:
        return command(provider, "--version")
    if action_id == "chaathans.adapters":
        return command("chaathans", "agents", "install")
    raise Problem(404, "Unknown setup command.")


def command_info(action_id):
    plan = _plan(action_id)
    return {"id": action_id, "command": plan.display, "runnable": bool(plan.argv),
            **({"detail": plan.detail} if plan.detail else {})}


def setup_action(provider):
    if not locate(provider):
        return command_info(provider + ".install")
    if (provider in ("claude", "codex") and not getattr(sys, "frozen", False)
            and not agent_runtime.entry(provider).is_file() and locate("chaathans")):
        return command_info("chaathans.adapters")
    diagnostic = command_info(provider + ".version")
    if diagnostic["runnable"]:
        diagnostic["detail"] = "Check that the CLI starts on this host, then refresh the agent’s status."
    return diagnostic


def resolve_command(action_id, expected_command):
    plan = _plan(action_id)
    if not plan.argv:
        raise Problem(409, plan.detail or "This command is unavailable.")
    if expected_command != plan.display:
        raise Problem(409, "The recommended command changed. Refresh and review it again.")
    return plan.argv, Path.home()
