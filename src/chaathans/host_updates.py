"""Stable PyPI release checks for the Python host. Installation stays in the CLI."""

import asyncio
import json
import re
import shlex
import sys
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from urllib.request import Request, urlopen

from . import __version__
from .store import Problem, now


MANUAL_UPGRADE = {
    "source": "Update your checkout, sync dependencies and rebuild the web client.",
    "uv-wheel": "Download the newer wheel and run uv tool install --force with its file path.",
    "wheel": "Install the newer release wheel with the same Python package manager.",
    "pipx": "Run pipx upgrade chaathans.",
    "project": "Run uv sync --upgrade-package chaathans in the project.",
    "managed": "Use the package manager that installed Chaathans in this environment.",
}


def installation():
    try:
        package = distribution("chaathans")
    except PackageNotFoundError:
        return "source"
    prefix = Path(sys.prefix).resolve()
    tool = (prefix / "uv-receipt.toml").is_file()
    if tool and prefix.name != "chaathans":
        return "managed"
    direct = package.read_text("direct_url.json")
    if direct:
        try:
            origin = json.loads(direct)
        except ValueError:
            return "managed"
        if not isinstance(origin, dict):
            return "managed"
        if "dir_info" in origin or "vcs_info" in origin:
            return "source"
        return "uv-wheel" if tool else "wheel"
    if sys.prefix == sys.base_prefix or not Path(package.locate_file("")).resolve().is_relative_to(prefix):
        return "managed"
    if tool:
        return "uv-tool"
    if (prefix / "pipx_metadata.json").is_file():
        return "pipx"
    if prefix.name == ".venv" and (prefix.parent / "uv.lock").exists():
        return "project"
    installer = (package.read_text("INSTALLER") or "").strip()
    return installer if installer in {"uv", "pip"} else "managed"


def powershell_literal(path):
    # PowerShell treats typographic single quotes as delimiters too.
    return "'" + re.sub(r"['\u2018-\u201b]", lambda match: match[0] * 2, str(path)) + "'"


def upgrade_steps(kind, directory):
    from .cli import default_directory

    if kind in MANUAL_UPGRADE:
        return {"instructions": MANUAL_UPGRADE[kind]}
    command = "chaathans upgrade"
    if sys.platform == "win32":
        # Bypass the locked console launcher and wait for the installer's exit code.
        command = "& " + powershell_literal(sys.executable) + " -I -m chaathans upgrade"
    if directory != default_directory().resolve():
        # Quote the custom workspace for the user's terminal, including PowerShell on Windows.
        path = str(directory)
        quoted = powershell_literal(path) if sys.platform == "win32" else shlex.quote(path)
        command += " --data-dir " + quoted
    return {"command": command, **({"shell": "PowerShell"} if sys.platform == "win32" else {})}


def version_key(version):
    if isinstance(version, str) and re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", version):
        return tuple(map(int, version.split(".")))
    return None


def latest_release():
    request = Request("https://pypi.org/pypi/chaathans/json",
                      headers={"Accept": "application/json", "User-Agent": "Chaathans"})
    try:
        with urlopen(request, timeout=8) as response:
            raw = response.read(2_097_153)
        if len(raw) <= 2_097_152:
            info = json.loads(raw)["info"]
            if info["name"] == "chaathans" and info["yanked"] is False and version_key(info["version"]):
                return info["version"]
    except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError):
        pass
    raise RuntimeError("Could not verify the latest stable Chaathans release on PyPI. Try again later.")


def newer(latest):
    current, candidate = version_key(__version__), version_key(latest)
    return bool(current and candidate and candidate > current)


class HostUpdates:
    def __init__(self, store):
        self.store = store
        self.kind = installation()
        self.steps = upgrade_steps(self.kind, store.directory)
        self.task = None

    def report(self):
        saved = self.store.setting("host-release", {})
        latest = saved.get("latest")
        enabled = self.store.setting("host-checks", self.kind in {"uv-tool", "pip", "uv", "pipx"})
        return {
            "version": __version__, "installation": self.kind, **self.steps,
            "automatic": enabled, "checked_at": saved.get("checked_at"),
            "check_failed": saved.get("check_failed", False),
            "latest": latest, "available": newer(latest),
        }

    def check(self, *, force=False):
        if self.task and not self.task.done():
            return self.task
        if not force:
            report = self.report()
            if not report["automatic"]:
                return None
            if report["checked_at"]:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(report["checked_at"])
                if timedelta(0) <= age < timedelta(hours=6):
                    return None
        self.task = asyncio.create_task(self._check())
        return self.task

    async def _check(self):
        try:
            latest = await asyncio.to_thread(latest_release)
        except RuntimeError:
            latest = self.store.setting("host-release", {}).get("latest")
            self.store.set_setting("host-release", {"checked_at": now(), "latest": latest, "check_failed": True})
        else:
            self.store.set_setting("host-release", {"checked_at": now(), "latest": latest})

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


def register_routes(app):
    @app.post("/api/host/updates/check")
    async def check():
        updates = app.state.host_updates
        await asyncio.shield(updates.check(force=True))
        return updates.report()

    @app.post("/api/host/updates/automatic")
    async def automatic(body: dict):
        if type(body.get("enabled")) is not bool:
            raise Problem(422, "Set enabled to true or false.")
        updates = app.state.host_updates
        updates.store.set_setting("host-checks", body["enabled"])
        updates.check()
        return updates.report()
