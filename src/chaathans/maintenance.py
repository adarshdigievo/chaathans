"""Local checks and upgrades for Python installations."""

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from . import __version__, host_updates
from .adapter_install import adapters_ready, check_node, installed_agents_directory
from .store import backup_database, lock_workspace


def doctor():
    from .agent_runtime import ADAPTERS, agents_dir, executable, node

    print(f"Chaathans {__version__} ({host_updates.installation()}) · Python {sys.version.split()[0]}")
    ready = True
    try:
        if not (binary := node()):
            raise RuntimeError("Install Node.js 22 or later.")
        print("Node.js", check_node(binary))
    except RuntimeError as exc:
        print(exc)
        ready = False
    if not shutil.which("npm.cmd" if os.name == "nt" else "npm"):
        print("npm missing. Install npm to set up the coding adapters.")
        ready = False
    else:
        print("npm found")
    if adapters_ready(agents_dir()):
        print("Codex and Claude ACP adapters installed")
    else:
        print("Missing ACP adapters. Run chaathans agents install.")
        ready = False
    clients = [label for name, (label, _) in ADAPTERS.items() if executable(name if name != "antigravity" else "agy")]
    print("Coding clients on PATH: " + (", ".join(clients) or "none. See Settings → Agents to connect one."))
    print("GitHub CLI found" if executable("gh") else "Optional: install gh for GitHub watches.")
    return ready


def upgrade_command(kind):
    if kind in host_updates.MANUAL_UPGRADE:
        raise RuntimeError(host_updates.MANUAL_UPGRADE[kind] + " Then run chaathans agents install.")
    if not host_updates.version_key(__version__):
        raise RuntimeError("Use your package manager to upgrade this development version.")
    requirement = "chaathans>=" + __version__
    if kind == "uv-tool":
        root = subprocess.check_output(["uv", "tool", "dir"], text=True, timeout=10).strip()
        if not root or (Path(root) / "chaathans").resolve() != Path(sys.prefix).resolve():
            raise RuntimeError("uv targets a different tools directory. Use the environment that installed Chaathans.")
        return ["uv", "tool", "upgrade", requirement]
    if kind == "uv":
        return ["uv", "pip", "install", "--python", sys.executable, "--upgrade", requirement]
    if kind == "pip":
        return [sys.executable, "-I", "-m", "pip", "install", "--upgrade", requirement]
    raise RuntimeError("Could not identify this installation. Use your original package manager.")


def check_windows_launchers(kind, folder):
    """Fail before uninstall if Windows won't let the package manager replace a launcher."""
    import _winapi

    launchers = {Path(sys.prefix) / "Scripts" / "chaathans.exe"}
    if kind == "uv-tool":
        binary_dir = subprocess.check_output(["uv", "tool", "dir", "--bin"], text=True, timeout=10).strip()
        launchers.add(Path(binary_dir) / "chaathans.exe")
    for launcher in launchers:
        # Probe write AND delete access without modifying the file. An open
        # reader can permit writes but block the package manager's rename.
        delete_access = 0x10000
        share_read_write_delete = 7
        try:
            handle = _winapi.CreateFile(str(launcher), _winapi.GENERIC_WRITE | delete_access,
                                        share_read_write_delete, 0, _winapi.OPEN_EXISTING, 0, 0)
        except FileNotFoundError:
            continue
        except OSError as exc:
            command = host_updates.upgrade_steps(kind, folder)["command"]
            raise RuntimeError(f"Windows cannot replace {launcher}. Close all chaathans.exe processes, "
                               f"then run this command in PowerShell:\n{command}") from exc
        _winapi.CloseHandle(handle)


def upgrade(args):
    if args.check:
        latest = host_updates.latest_release()
        print(f"Installed {__version__} · Latest on PyPI {latest}")
        print("Update available." if host_updates.newer(latest) else "No newer stable release.")
        return
    kind = host_updates.installation()
    command = upgrade_command(kind)
    refresh = not os.environ.get("CHAATHANS_AGENTS_DIR") and adapters_ready(installed_agents_directory())
    # Keep the workspace locked from the backup until the new host's adapters are ready.
    folder = args.data_dir.expanduser().resolve()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "host.lock").open("a+b") as lock:
        try:
            lock_workspace(lock)
        except OSError as exc:
            raise RuntimeError("Another Chaathans host owns this data directory. Stop it before upgrading.") from exc
        if sys.platform == "win32":
            check_windows_launchers(kind, folder)
        database = folder / "workspace.sqlite3"
        if database.is_file():
            # Opening a Store here would migrate the workspace before taking the snapshot.
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                print(f"Saved a workspace database backup at {backup_database(db, folder)}", flush=True)
        if subprocess.run(command).returncode:
            raise RuntimeError("The package manager could not upgrade Chaathans. Check its output above.")
        # Import only in a fresh process after replacing the running package.
        cli = [sys.executable, "-I", "-m", "chaathans"]
        version = subprocess.check_output([*cli, "--version"], text=True, timeout=30).strip()
        if refresh and subprocess.run([*cli, "agents", "install"]).returncode:
            raise RuntimeError(f"Chaathans {version} is installed. Retry chaathans agents install before restarting.")
        if version == __version__:
            print(f"Chaathans is still at {version}. Check your package index and version constraints if you expected an update.")
        else:
            print(f"Chaathans {__version__} -> {version}")
        print("Restart chaathans serve with your usual options.")
