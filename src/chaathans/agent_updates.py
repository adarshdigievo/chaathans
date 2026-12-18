"""Read the installed CLI versions and vendor release tags. Never run an updater."""

import asyncio
import json
import os
import re
import subprocess
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from typing import Literal
from urllib.request import Request, urlopen

from .models import Input, Short
from . import provider_commands


RELEASES = {
    "claude": ("@anthropic-ai%2Fclaude-code", "https://code.claude.com/docs/en/setup#update-claude-code"),
    "codex": ("@openai%2Fcodex", "https://developers.openai.com/codex/cli/"),
    "copilot": ("@github%2Fcopilot", "https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli"),
}
SEMVER = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
                    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


def version_key(value):
    if not isinstance(value, str) or len(value) > 120 or not (match := SEMVER.fullmatch(value)):
        return None
    major, minor, patch, pre = match.groups()
    labels = [(0, int(p)) if p.isdigit() else (1, p) for p in pre.split(".")] if pre else []
    return int(major), int(minor), int(patch), pre is None, labels


def release_channel(provider, version):
    if provider == "claude":
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
        try:
            with (config / "settings.json").open("rb") as stream:
                settings = json.loads(stream.read(1_048_577))
            if isinstance(settings, dict) and settings.get("autoUpdatesChannel") == "stable":
                return "stable"
        except (ValueError, OSError, RecursionError):
            pass
    prerelease = version.partition("+")[0].partition("-")[2]
    if prerelease and provider == "copilot":
        return "unstable" if prerelease.startswith("unstable") else "prerelease"
    if provider == "codex" and prerelease.startswith(("alpha", "beta")):
        return prerelease.split(".")[0]
    return "latest"


def published_versions(package):
    request = Request("https://registry.npmjs.org/-/package/" + package + "/dist-tags",
                      headers={"Accept":"application/json", "User-Agent":"Chaathans"})
    with urlopen(request, timeout=5) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise ValueError("Oversized release metadata")
    tags = json.loads(raw)
    if not isinstance(tags, dict):
        raise ValueError("Invalid release metadata")
    return tags


def inspect_release(provider, find_executable, environment, *, cached=None):
    cli = find_executable(provider)
    if not cli:
        return None
    package, url = RELEASES[provider]
    report = {"provider":provider, "installed_version":None, "latest_version":None, "status":"unknown",
              "channel":"latest", "url":url}
    try:
        env = {**environment, "DISABLE_AUTOUPDATER":"1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC":"1",
               "COPILOT_AUTO_UPDATE":"false"}
        proc = subprocess.run([cli, "--version"], env=env, cwd=Path.home(), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True)
        first = proc.stdout[:2048].decode("utf-8", "replace").splitlines()
        for word in first[0].split() if first else ():
            version = word.removeprefix("v").rstrip(".")
            if version_key(version):
                break
        else:
            return report
        channel = release_channel(provider, version)
        cask = provider_commands.cask_for(provider, cli)
        if provider == "claude" and cask:
            channel = "latest" if cask.endswith("@latest") else "stable"
        elif provider == "copilot" and cask:
            channel = "prerelease" if cask.endswith("@prerelease") else "latest"
        report.update(installed_version=version, channel=channel)
        # A CLI may have self-updated since the daily check. Opening Settings
        # only reads the local version and must not mix release channels.
        if cached is not None:
            if cached.get("channel") != channel:
                return report
            tags = {channel: cached.get("latest_version")}
        else:
            tags = published_versions(package)
        released = tags.get(channel)
        latest = version_key(released)
        if latest is None:
            return report
        # A pre-release branch can graduate to a newer stable release.
        if channel not in ("stable", "latest") and (version_key(tags.get("latest")) or ()) > latest:
            released = tags["latest"]
        report.update(latest_version=released, status="update_available" if version_key(released) > version_key(version) else "current")
    except (OSError, ValueError, subprocess.SubprocessError, HTTPException, RecursionError):
        pass
    return report


class NoticeClaim(Input):
    id: Short
    surface: Literal["app", "desktop"] = "app"


class AgentUpdates:
    def __init__(self, host):
        self.host = host
        self.probe = getattr(host.runtime, "inspect_agent_release", None)
        self.clock = lambda: datetime.now().astimezone()
        self.task = None

    def report(self):
        report = self.host.store.setting("agent-release-report", {"checked_at":None, "agents":[]})
        disabled = self.host.store.setting("preferences", {}).get("disabled_providers", [])
        return {**report, "agents":[r for r in report["agents"] if r["provider"] not in disabled]}

    async def with_commands(self, *, fresh=False):
        report = self.report()
        local = getattr(self.host.runtime, "inspect_installed_release", None)

        def resolve(row):
            if row.get("status") != "update_available" or row.get("provider") not in RELEASES:
                return row
            if local and not fresh:
                row = local(row)
                if not row or row["status"] != "update_available":
                    return row
            return {**row, "update_action": provider_commands.command_info(row["provider"] + ".update")}

        rows = await asyncio.gather(*(asyncio.to_thread(resolve, row) for row in report["agents"]))
        return {**report, "agents":[row for row in rows if row is not None]}

    async def refresh(self):
        # An updater can finish after an in-flight probe sampled the old CLI.
        # Only a probe started after this request can refresh the saved notice too.
        previous = self.task
        task = self.check(force=True)
        if task is not None and task is previous:
            await asyncio.shield(task)
            task = self.check(force=True)
        if task is not None:
            await asyncio.shield(task)
        return await self.with_commands(fresh=task is not None)

    def check(self, *, force=False):
        if self.task and not self.task.done():
            return self.task
        if not self.probe or os.environ.get("CHAATHANS_AGENT_UPDATE_CHECKS") == "0" or self.host.stopping or self.host.draining:
            return None
        report = self.report()
        now = self.clock()
        if report["checked_at"] and not force:
            last = datetime.fromisoformat(report["checked_at"])
            if last.date() == now.date():
                retry = any(row["status"] == "unknown" for row in report["agents"])
                if not retry or (now - last).total_seconds() < 3600:
                    return None
        self.task = asyncio.create_task(self._check())
        return self.task

    async def _check(self):
        disabled = self.host.store.setting("preferences", {}).get("disabled_providers", [])
        results = await asyncio.gather(*(asyncio.to_thread(self.probe, p) for p in RELEASES if p not in disabled))
        self.host.store.set_setting("agent-release-report", {"checked_at":self.clock().isoformat(),
                                    "agents":[row for row in results if row is not None]})

    def notice(self, surface, has_desktop):
        pref = self.host.preferences()
        if pref["availability"] == "sleeping" or (surface == "desktop") != (has_desktop and pref["desktop_notifications"]):
            return None
        report = self.report()
        today = self.clock().date().isoformat()
        if not report["checked_at"] or report["checked_at"][:10] != today:
            return None
        providers = [r["provider"] for r in report["agents"] if r["status"] == "update_available"]
        receipt = self.host.store.setting("agent-update-notice-receipt", {})
        notice_id = "agent-updates-" + today
        if not providers or (receipt.get("id") == notice_id and (surface == "app" or receipt.get("surface") != "desktop")):
            return None
        return {"id":notice_id, "providers":providers}

    def claim(self, request, has_desktop):
        with self.host.store.transaction():
            notice = self.notice(request.surface, has_desktop)
            receipt = self.host.store.setting("agent-update-notice-receipt", {})
            if not notice or notice["id"] != request.id or receipt.get("id") == request.id:
                return False
            self.host.store.set_setting("agent-update-notice-receipt", request.model_dump())
            return True
