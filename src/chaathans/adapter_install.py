"""Install the exact packaged ACP adapters for a headless host."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def manifest_directory():
    embedded = Path(__file__).with_name("adapter-manifest")
    if (embedded / "package-lock.json").is_file():
        return embedded
    return Path(__file__).resolve().parents[2] / "agents"


def installed_agents_directory():
    from .cli import default_directory

    lock = manifest_directory() / "package-lock.json"
    identifier = hashlib.sha256(lock.read_bytes()).hexdigest()[:20] if lock.is_file() else "unavailable"
    return default_directory() / "agents" / identifier


def install():
    source = manifest_directory()
    if not (source / "package-lock.json").is_file():
        raise RuntimeError("The installed Chaathans package is missing its adapter lockfile.")
    target = installed_agents_directory()
    expected = ["@agentclientprotocol/claude-agent-acp", "@agentclientprotocol/codex-acp"]
    if all((target / "node_modules" / package / "dist/index.js").is_file() for package in expected):
        return target
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    if not npm or not node:
        raise RuntimeError("Install Node.js 22 or later and npm, then run this command again.")
    version = subprocess.check_output([node, "--version"], text=True, timeout=5).strip()
    if int(version.removeprefix("v").split(".")[0]) < 22:
        raise RuntimeError(f"Chaathans requires Node.js 22 or later. Found {version}.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".install-") as directory:
        stage = Path(directory) / "adapters"
        stage.mkdir()
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(source / name, stage / name)
        proc = subprocess.run(
            [npm, "ci", "--ignore-scripts", "--omit=dev", "--no-audit", "--no-fund"],
            cwd=stage,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode or not all(
            (stage / "node_modules" / package / "dist/index.js").is_file() for package in expected
        ):
            raise RuntimeError("npm did not finish installing the locked ACP adapters.")
        try:
            stage.rename(target)
        except OSError:
            if not all(
                (target / "node_modules" / package / "dist/index.js").is_file() for package in expected
            ):
                raise RuntimeError(f"The adapter destination already exists and is incomplete: {target}")
    return target
