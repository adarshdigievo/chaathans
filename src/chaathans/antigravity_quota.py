"""Read the signed-in CLI's native status-line quota without submitting a prompt."""

import json
import os
import tempfile
import time
from pathlib import Path

from .acp_allowance import event, number, window
from .project_shell import PosixTerminal, WindowsTerminal, shell_environment


# The status-line payload also contains identity and session metadata. Only copy
# the quota object out of the native CLI, once it reports a signed-in account.
_CALLBACK = """
const fs = require("node:fs");
const path = require("node:path");
const data = JSON.parse(fs.readFileSync(0, "utf8"));
if (typeof data.email === "string" && data.email.trim() && data.quota && Object.keys(data.quota).length) {
  const result = path.join(__dirname, "quota.json");
  const pending = result + "." + process.pid;
  fs.writeFileSync(pending, JSON.stringify(data.quota), {mode: 0o600});
  fs.renameSync(pending, result);
}
"""

_NAMES = {
    "gemini-5h": "Gemini · 5h", "gemini-weekly": "Gemini · weekly",
    "3p-5h": "Third-party models · 5h", "3p-weekly": "Third-party models · weekly",
}


def report(buckets):
    if not isinstance(buckets, dict):
        return None
    windows = []
    for key in dict.fromkeys((*_NAMES, *buckets)):
        raw = buckets.get(key)
        if not isinstance(raw, dict) or not isinstance(key, str) or not key:
            continue
        name = _NAMES.get(key, key)
        item = window(name, None, raw.get("reset_time")) or {"name": name}
        seconds = raw.get("reset_in_seconds")
        if "resets_at" not in item and number(seconds) and seconds >= 0:
            item["resets_at"] = int(time.time() + seconds)
        fraction = raw.get("remaining_fraction")
        amount = raw.get("remaining_amount")
        if raw.get("disabled") is True:
            item["status"] = "disabled"
        elif number(fraction) and 0 <= fraction <= 1:
            item.update(remaining_percent=100 * fraction, status="allowed" if fraction else "exhausted")
        elif number(amount) and amount >= 0:
            item.update(remaining_amount=amount, status="allowed" if amount else "exhausted")
        else:
            continue
        windows.append(item)
    return event("antigravity", windows, "Antigravity CLI status line")


def read(cli, node):
    if not cli or not node:
        return None
    # The hook runs under the CLI's sh -c or cmd /c. The command is fixed and
    # quoted paths are passed as environment variables, including in packaged apps.
    command = ('"%CHAATHANS_QUOTA_NODE%" "%CHAATHANS_QUOTA_CALLBACK%"' if os.name == "nt" else
               '"$CHAATHANS_QUOTA_NODE" "$CHAATHANS_QUOTA_CALLBACK"')
    settings = {"statusLine": {"type": "command", "command": command, "enabled": True}, "notifications": False}
    with tempfile.TemporaryDirectory(prefix="chaathans-antigravity-quota-") as tmp:
        directory = Path(tmp)
        workspace = directory / "workspace"
        workspace.mkdir()
        callback = directory / "capture.cjs"
        callback.write_text(_CALLBACK, encoding="utf-8")
        env = {
            **shell_environment(), "CHAATHANS_QUOTA_NODE": str(node), "CHAATHANS_QUOTA_CALLBACK": str(callback),
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
            # In remote authentication mode a signed-out CLI displays a URL inside
            # the private terminal instead of opening a browser on the user's desktop.
            "SSH_CONNECTION": "127.0.0.1 1 127.0.0.1 22", "SSH_CLIENT": "127.0.0.1 1 22",
        }
        terminal = (WindowsTerminal if os.name == "nt" else PosixTerminal)(
            workspace, 80, 24, env, [cli, "--settings", json.dumps(settings)]
        )
        try:
            result = directory / "quota.json"
            until = time.monotonic() + 8
            while time.monotonic() < until:
                if result.exists():
                    with result.open("rb") as stream:
                        data = stream.read(65537)
                    return report(json.loads(data)) if len(data) <= 65536 else None
                if not terminal.process.isalive():
                    return None
                time.sleep(0.1)
        finally:
            terminal.close()
    return None
