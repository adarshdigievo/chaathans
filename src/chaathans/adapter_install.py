"""Install the exact packaged ACP adapters for a headless host."""

import asyncio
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


def adapters_ready(directory):
    return all(
        (directory / "node_modules" / "@agentclientprotocol" / package / "dist/index.js").is_file()
        for package in ("claude-agent-acp", "codex-acp")
    )


def install():
    source = manifest_directory()
    if not (source / "package-lock.json").is_file():
        raise RuntimeError("The installed Chaathans package is missing its adapter lockfile.")
    target = installed_agents_directory()
    if adapters_ready(target):
        return target
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    if not npm or not node:
        raise RuntimeError("Install Node.js 22 or later and npm, then run this command again.")
    check_node(node)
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
            timeout=300,
        )
        if proc.returncode or not adapters_ready(stage):
            raise RuntimeError("npm did not finish installing the locked ACP adapters.")
        try:
            stage.rename(target)
        except OSError:
            if not adapters_ready(target):
                raise RuntimeError(f"The adapter destination already exists and is incomplete: {target}")
    return target


def check_node(node):
    try:
        version = subprocess.check_output([node, "--version"], text=True, timeout=5).strip()
        major = int(version.removeprefix("v").split(".")[0])
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Could not read the Node.js version. Check your Node.js installation.") from exc
    if major < 22:
        raise RuntimeError(f"Chaathans requires Node.js 22 or later. Found {version}.")
    return version


def register_routes(app):
    from .store import Problem

    installing = asyncio.Lock()

    def status():
        from .agent_runtime import agents_dir

        directory = agents_dir()
        return {
            "ready": adapters_ready(directory),
            "managed": not os.environ.get("CHAATHANS_AGENTS_DIR")
            and manifest_directory() == Path(__file__).with_name("adapter-manifest")
            and directory == installed_agents_directory(),
        }

    @app.get("/api/host/adapters")
    async def adapters():
        return status()

    @app.post("/api/host/adapters/install")
    async def install_adapters():
        # Only the manifest embedded in the installed package is eligible.
        if not status()["managed"]:
            raise Problem(409, "This host manages its adapters separately.")
        async with installing:
            try:
                await asyncio.to_thread(install)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                raise Problem(409, "Check Node.js 22+ and npm, then run chaathans agents install in a terminal.") from exc
            await app.state.host.providers(refresh=True)
            return status()
