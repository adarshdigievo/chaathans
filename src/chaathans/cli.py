"""Local Chaathans host and frozen worker entry points."""

import argparse
import asyncio
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

from . import __version__


def default_directory():
    override = os.environ.get("CHAATHANS_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Chaathans"
    if sys.platform == "win32":
        # Keep in sync with windowsDataDirectory in desktop/app/host.cjs.
        local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        current, legacy = local / "ChaathansData", local / "Chaathans"
        if not (current / "workspace.sqlite3").exists() and (legacy / "workspace.sqlite3").exists():
            return legacy
        return current
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "chaathans"


def desktop_parent_stream():
    stream = sys.stdin.buffer
    if sys.platform != "win32":
        return stream
    # A pending Windows pipe read can block a child process that inherits
    # the same stdin handle. Keep the parent heartbeat on a private descriptor.
    fd = stream.fileno()
    parent = os.fdopen(os.dup(fd), "rb", buffering=0)
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), fd)
    return parent


async def serve(args):
    import uvicorn

    from .api import create_app

    token = secrets.token_urlsafe(40)
    desktop_child = os.environ.get("CHAATHANS_DESKTOP_CHILD") == "1"
    if desktop_child:
        parent = desktop_parent_stream()
    app = create_app(args.data_dir, token, desktop_child=desktop_child)
    config = uvicorn.Config(
        app,
        host=args.host,
        port=args.port,
        loop="asyncio",
        http="h11",
        ws="none",
        lifespan="on",
        access_log=False,
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=10,
        log_level="warning",
    )
    server = uvicorn.Server(config)
    family = socket.AF_INET6 if args.host == "::1" else socket.AF_INET
    with socket.socket(family) as sock:
        if desktop_child:
            # Keep the renderer's origin after a service restart. Unix can reclaim a
            # closed listener with connections in TIME_WAIT. Windows uses exclusive
            # binds because its SO_REUSEADDR also permits a competing live listener.
            if sys.platform == "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((args.host, args.port))
        port = sock.getsockname()[1]
        address = f"[{args.host}]" if family == socket.AF_INET6 else args.host
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started and not task.done():
            await asyncio.sleep(0.025)
        if not server.started:
            await task
            return 1
        url = f"http://{address}:{port}/auth/{token}"
        print(json.dumps({"url": url, "port": port, "version": __version__}), flush=True)
        if desktop_child:
            loop = asyncio.get_running_loop()

            def stop_desktop():
                if not server.should_exit and not task.done():
                    try:
                        app.state.host.store.desktop_stopping.touch(mode=0o600)
                    finally:
                        server.should_exit = True

            def watch_parent():
                try:
                    while parent.read(1):
                        pass
                finally:
                    if sys.platform == "win32":
                        parent.close()
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(stop_desktop)

            threading.Thread(target=watch_parent, daemon=True, name="desktop-parent").start()
        await task
    return 0


def main():
    parser = argparse.ArgumentParser(prog="chaathans")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    host = commands.add_parser("serve", help="Start a local workspace host")
    host.add_argument("--host", choices=("127.0.0.1", "::1", "localhost"), default="127.0.0.1")
    host.add_argument("--port", type=int, default=0)
    host.add_argument("--data-dir", type=Path)
    if sys.platform == "win32":
        migration = commands.add_parser("_migrate-windows-data", help=argparse.SUPPRESS)
        migration.add_argument("local", type=Path)
        migration.add_argument("--show-progress", action="store_true")
    agents = commands.add_parser("agents", help="Manage headless coding-agent adapters")
    agents.add_argument("action", choices=["install"])
    commands.add_parser("doctor", help="Check the Python host, coding clients and adapters")
    upgrade = commands.add_parser("upgrade", help="Upgrade the Python host after stopping it")
    upgrade.add_argument("--check", action="store_true", help="Only check the latest stable version on PyPI")
    upgrade.add_argument("--data-dir", type=Path, default=default_directory(),
                         help="Workspace to lock and back up, as passed to serve")
    extensions = commands.add_parser("extensions", help="List or import workspace extensions")
    extensions.add_argument("--data-dir", type=Path, default=default_directory())
    catalog = extensions.add_subparsers(dest="action", required=True)
    catalog.add_parser("list", help="List installed components and scopes")
    importer = catalog.add_parser("import", help="Import a skill, plugin directory or MCP JSON file")
    importer.add_argument("path", type=Path)
    importer.add_argument("--preview", action="store_true", help="Inspect names and kinds without installing")
    importer.add_argument("--project", help="Scope components to this workspace project ID")
    worker = commands.add_parser("_compat", help=argparse.SUPPRESS)
    worker.add_argument("directory")
    shell = commands.add_parser("_desktop-shell", help=argparse.SUPPRESS)
    shell.add_argument("directory", type=Path)
    shell.add_argument("cols", type=int)
    shell.add_argument("rows", type=int)
    action = commands.add_parser("_desktop-action", help=argparse.SUPPRESS)
    action.add_argument("action_id")
    action.add_argument("expected_command")
    action.add_argument("cols", type=int)
    action.add_argument("rows", type=int)
    for name in ("_desktop-agent-terminal", "_terminal-operation"):
        operation = commands.add_parser(name, help=argparse.SUPPRESS)
        operation.add_argument("operation")
        operation.add_argument("directory", type=Path)
        operation.add_argument("scope")
        operation.add_argument("key_name")
        if name == "_desktop-agent-terminal":
            operation.add_argument("argv_json")
            operation.add_argument("--report-failure", action="store_true")
            operation.add_argument("cols", type=int)
            operation.add_argument("rows", type=int)
    args = parser.parse_args()
    if args.command in ("doctor", "upgrade"):
        from . import maintenance

        try:
            if args.command == "doctor":
                parser.exit(0 if maintenance.doctor() else 1)
            maintenance.upgrade(args)
        except (OSError, RuntimeError, subprocess.SubprocessError, sqlite3.Error) as exc:
            parser.exit(1, f"{exc}\n")
        return
    default_host = args.command == "serve" and args.data_dir is None
    if args.command == "_migrate-windows-data" or (
        default_host and sys.platform == "win32" and not os.environ.get("CHAATHANS_DATA_DIR")
    ):
        from .windows_data import migrate

        try:
            migrate(default_directory().parent if default_host else args.local,
                    show_progress=not default_host and args.show_progress)
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            parser.exit(1, f"Cannot copy the legacy Windows workspace: {exc}\n")
        if not default_host:
            return
    if default_host:
        args.data_dir = default_directory()
    if args.command in ("_desktop-agent-terminal", "_terminal-operation"):
        from . import sidebar_terminal
        values = (args.operation, args.directory, args.scope, args.key_name)
        try:
            if args.command == "_terminal-operation":
                sidebar_terminal.run_action(*values)
                return
            status = sidebar_terminal.start(*values, args.argv_json, args.cols, args.rows, report_failure=args.report_failure)
        except sidebar_terminal.ExecutableNotFound:
            parser.exit(127, "EXECUTABLE_NOT_FOUND\n")
        except (KeyboardInterrupt, Exception):
            # A vault backend may include sensitive diagnostics in its exception.
            parser.exit(1, "The terminal action could not be completed.\n")
        parser.exit(status)
    if args.command == "_desktop-action":
        from .project_shell import run as run_terminal
        from .provider_commands import resolve_command
        from .store import Problem

        try:
            argv, directory = resolve_command(args.action_id, args.expected_command)
            code = run_terminal(directory.resolve(strict=True), args.cols, args.rows, argv=argv)
        except (OSError, ValueError, RuntimeError, Problem):
            parser.exit(1, "Command unavailable. Refresh its instructions.\n")
        parser.exit(code)
    if args.command == "_desktop-shell":
        from .project_shell import run as run_shell

        try:
            run_shell(args.directory, args.cols, args.rows)
        except (OSError, ValueError, RuntimeError) as exc:
            parser.exit(1, f"Could not start a project terminal: {exc}\n")
        return
    if args.command == "extensions":
        from .extension_cli import run
        from .store import Problem

        try:
            print(json.dumps(run(args), indent=2, ensure_ascii=False))
        except (Problem, OSError, ValueError, RuntimeError) as exc:
            parser.exit(1, f"{exc}\n")
        return
    if args.command == "agents":
        from .adapter_install import install

        try:
            print(f"Installed ACP adapters at {install()}")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"{exc}\n")
        return
    if args.command == "_compat":
        from .compatibility import main as compare

        compare(args.directory)
        return
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    try:
        raise SystemExit(asyncio.run(serve(args)))
    except OSError as exc:
        parser.exit(1, f"Cannot start Chaathans: {exc.strerror}\n")


if __name__ == "__main__":
    main()
