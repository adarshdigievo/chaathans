"""Coalesce subscription reads and bind every cached observation to its native account."""

import asyncio
import math
import time


BOUND_PROVIDERS = {"codex", "claude", "copilot"}
PROVIDERS = {*BOUND_PROVIDERS, "antigravity"}
FRESH_SECONDS = 180
STALE_SECONDS = 900
BACKOFF = 30


class UsageUnsupported(RuntimeError):
    """A local prerequisite is missing. Only pass fixed, user-facing messages."""


def response(provider, status, checked, retry, detail, report=None):
    return {
        "provider": provider, "status": status, "checked_at": checked,
        "retry_after_seconds": max(1, math.ceil(retry)), "detail": detail, "report": report,
    }


def visible(report, now):
    """A newer native status affects its window without rejuvenating old percentages."""
    if not report:
        return None
    latest = report.get("last_event") or {}
    age = now - report["observed_at"]
    if age >= STALE_SECONDS:
        return latest if latest and now - latest["observed_at"] < STALE_SECONDS else None
    if not latest:
        return report
    if age >= FRESH_SECONDS and now - latest["observed_at"] < FRESH_SECONDS:
        return latest
    windows = {item["name"]: dict(item) for item in report["windows"]}
    for item in latest["windows"]:
        existing = windows.setdefault(item["name"], {})
        existing.update(item)
        if item.get("status") == "exhausted":
            existing.pop("remaining_percent", None)
    return {k: v for k, v in {**report, "windows": list(windows.values())}.items() if k != "last_event"}


def windows_balance(report):
    return any(item.get("reset_eligible") is False for item in (report, report.get("last_event") or {}))


class AccountUsage:
    def __init__(self, host):
        self.host = host
        self.tasks = {}
        self.attempts = {}
        self.unverified = set()
        self.clock = time.time

    async def get(self, provider, foreground=True):
        if provider in self.host.store.setting("preferences", {}).get("disabled_providers", []):
            return response(provider, "unsupported", self.clock(), 180, "This agent is disabled in Settings → Agents.")
        runtime = self.host.runtime
        supported = getattr(runtime, "allowance_supported", None)
        if (provider not in PROVIDERS or not getattr(runtime, "allowance_identity", None) or not getattr(runtime, "provider_allowance", None)
                or (supported and not supported(provider))):
            return response(provider, "unsupported", self.clock(), 180, "This agent has no native subscription usage reader.")
        existing = self.tasks.get(provider)
        if not existing:
            existing = asyncio.create_task(self.read(provider))
            self.tasks[provider] = existing
            existing.add_done_callback(lambda _: self.tasks.pop(provider, None))
        result = await asyncio.shield(existing)
        return result

    def for_state(self, providers):
        reports = self.host.store.setting("allowances", {})
        tag = getattr(self.host.runtime, "account_tag", None)
        if tag is None:
            return reports
        bindings = self.host.store.setting("allowance_bindings", {})
        current = {p["id"]: p.get("allowance_account") for p in providers}
        return {p: report for p, report in reports.items() if bindings.get(p) and p not in self.unverified
                and current.get(p) == tag(bindings[p])}

    def saved(self, provider, identity):
        store = self.host.store
        if store.setting("allowance_bindings", {}).get(provider) != identity:
            return None
        return visible(store.setting("allowances", {}).get(provider), self.clock())

    def discard_other_account(self, provider, identity):
        store = self.host.store
        bindings = store.setting("allowance_bindings", {})
        reports = store.setting("allowances", {})
        # Codex uses login-file metadata, which also changes on token
        # refresh. Only a new observation can replace its Windows hold.
        # Claude provides an account identity that can confirm a switch.
        if windows_balance(reports.get(provider, {})) and (
                not identity or (provider == "codex" and bindings.get(provider) != identity)):
            self.unverified.add(provider)
            return
        self.unverified.discard(provider)
        if provider in reports and (not identity or bindings.get(provider) != identity):
            reports.pop(provider)
            bindings.pop(provider, None)
            with store.transaction():
                store.set_setting("allowances", reports)
                store.set_setting("allowance_bindings", bindings)

    def observation(self, provider):
        store = self.host.store
        return (store.setting("allowance_bindings", {}).get(provider),
                store.setting("allowances", {}).get(provider))

    async def reconcile_windows_accounts(self, providers):
        """Retire a previous Windows login's balance only after confirming a switch."""
        tag = getattr(self.host.runtime, "account_tag", None)
        if not tag or not getattr(self.host.runtime, "allowance_identity", None):
            return
        store = self.host.store
        for row in providers:
            provider = row["id"]
            current = row.get("allowance_account")
            if provider not in {"codex", "claude"} or not current:
                continue
            report = store.setting("allowances", {}).get(provider, {})
            if not windows_balance(report):
                continue
            previous = store.setting("allowance_bindings", {}).get(provider)
            if not previous or (tag(previous) == current and provider not in self.unverified):
                continue
            # Discovery can be cached. Never erase a fresh balance on the
            # strength of a stale catalog, a failed probe or a concurrent read.
            identity = await self.identity(provider)
            if identity and tag(identity) == current and self.observation(provider) == (previous, report):
                self.discard_other_account(provider, identity)

    async def identity(self, provider):
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.host.runtime.allowance_identity, provider), 5)
        except (TimeoutError, OSError, RuntimeError, ValueError):
            return None

    async def read(self, provider):
        if provider == "antigravity":
            # Its signed-in identity and model quotas arrive in a single native
            # callback. A separate identity check for persisted snapshots isn't
            # available. Coalesce in-flight checks and return only this reading.
            try:
                report = await asyncio.wait_for(self.host.runtime.provider_allowance(provider), 15)
            except (OSError, TimeoutError, RuntimeError, ValueError):
                report = None
            now = self.clock()
            if report and report.get("provider") == provider and report.get("windows"):
                return response(provider, "fresh", now, self.expiry(report) - now, "", report)
            return response(provider, "unavailable", now, BACKOFF,
                            "Open Antigravity CLI and enter /usage to check your model limits.")
        now = self.clock()
        attempt = self.attempts.get(provider)
        if attempt and attempt[0] is None and now < attempt[2]:
            return response(provider, "unavailable", attempt[1], attempt[2] - now,
                            "Open the installed agent and check its subscription sign-in.")
        # A chat may publish a new account observation during either native
        # check. An older in-flight read must not hide or replace it.
        before = self.observation(provider)
        identity = await self.identity(provider)
        now = self.clock()
        if before != self.observation(provider):
            return response(provider, "unavailable", now, 1, "Usage changed during the sign-in check.")
        self.discard_other_account(provider, identity)
        if not identity:
            self.attempts[provider] = (None, now, now + BACKOFF, False)
            return response(provider, "unavailable", now, BACKOFF,
                            "Open the installed agent and check its subscription sign-in.")
        report = self.saved(provider, identity)
        attempt = self.attempts.get(provider)
        if attempt and attempt[0] == identity and now < attempt[2]:
            return self.result(provider, report, *attempt[1:])
        if report and report["source"] != "Claude ACP rate-limit event" and now < self.expiry(report):
            return self.result(provider, report, report["observed_at"], self.expiry(report), True)
        before = self.observation(provider)
        prerequisite = None
        try:
            observed = await asyncio.wait_for(self.host.runtime.provider_allowance(provider), 15)
        except UsageUnsupported as exc:
            observed = None
            prerequisite = str(exc)
        except (TimeoutError, OSError, RuntimeError, ValueError):
            observed = None
        checked = self.clock()
        current_identity = await self.identity(provider)
        if before != self.observation(provider):
            return response(provider, "unavailable", checked, 1, "Usage changed during the sign-in check.")
        if identity != current_identity:
            self.discard_other_account(provider, current_identity)
            self.attempts.pop(provider, None)
            return response(provider, "unavailable", checked, 1, "The agent sign-in changed during the usage check.")
        success = bool(observed and observed.get("provider") == provider and observed.get("windows"))
        if success:
            self.host.record_allowance(observed, identity)
        report = self.saved(provider, identity)
        retry_at = max(checked + 1, self.expiry(observed)) if success else checked + BACKOFF
        self.attempts[provider] = (identity, checked, retry_at, success, prerequisite)
        return self.result(provider, report, checked, retry_at, success, prerequisite)

    @staticmethod
    def expiry(report):
        stamp = report["observed_at"]
        resets = [w["resets_at"] for w in report["windows"] if w.get("resets_at", 0) > stamp]
        return min(stamp + FRESH_SECONDS, *resets) if resets else stamp + FRESH_SECONDS

    def result(self, provider, report, checked, retry_at, success, prerequisite=None):
        now = self.clock()
        if prerequisite and not report:
            return response(provider, "unsupported", checked, retry_at - now, prerequisite)
        if (report and (success or report["observed_at"] > checked or report["source"] == "Claude ACP rate-limit event")
                and now < self.expiry(report)):
            return response(provider, "fresh", checked, min(retry_at, self.expiry(report)) - now, "", report)
        if report:
            return response(provider, "stale", checked, retry_at - now,
                            "The latest usage check is unavailable. Showing the last native observation.", report)
        return response(provider, "unavailable", checked, retry_at - now,
                        "The signed-in agent did not report subscription usage.")
