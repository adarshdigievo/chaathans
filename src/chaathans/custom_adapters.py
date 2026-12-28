"""Explicit, foreground-only ACP v1 registrations for self-contained local executables."""

import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from . import acp_workspace
from .acp_transport import AgentError
from .models import Input, LocalPath, Short
from .store import Problem

MAX_BINARY = 256 * 1024 * 1024


class Registration(Input):
    name: Short
    executable: LocalPath
    argv: list[str] = Field(default_factory=list, max_length=32)
    scope: str = Field(pattern="^(project|workspace)$")
    project_id: Short | None = None
    trusted: bool


@lru_cache(maxsize=1)
def _bubblewrap_available(runner, minute):
    # Docker and some Linux desktops install Bubblewrap but disallow its namespaces.
    # Probe with a trusted system executable and refresh once a minute.
    try:
        result = subprocess.run(
            [runner, "--unshare-all", "--new-session", "--die-with-parent", "--cap-drop", "ALL",
             "--ro-bind", "/", "/", "--dev", "/dev", "--tmpfs", "/tmp", "--", "/bin/true"],
            env={"PATH": os.defpath, "LANG": "C"},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def platform_runner():
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        return "/usr/bin/sandbox-exec"
    if sys.platform == "linux":
        runner = "/usr/bin/bwrap"
        if Path(runner).is_file() and _bubblewrap_available(runner, int(time.monotonic() // 60)):
            return runner
    return None


def read_binary(path, target=None):
    """Hash exactly the bytes which will execute, never a FIFO or device."""
    fd = os.open(
        path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BINARY:
            raise ValueError("Choose an installed regular executable under 256 MiB.")
        digest = hashlib.sha256()
        total = 0
        while chunk := source.read(512 * 1024):
            total += len(chunk)
            if total > MAX_BINARY:
                raise ValueError("The executable exceeds 256 MiB.")
            digest.update(chunk)
            if target:
                target.write(chunk)
        return digest.hexdigest()


def identify(request):
    raw = Path(request.executable)
    if not raw.is_absolute() or not request.trusted:
        raise Problem(
            422, "Trust an absolute executable path and its arguments explicitly."
        )
    if any(not arg or len(arg) > 512 or not arg.isprintable() for arg in request.argv):
        raise Problem(
            422, "Use up to 32 printable arguments, each up to 512 characters."
        )
    sensitive = re.compile(
        r"(?:^|[-_])(?:token|key|password|secret|credential|auth|authorization)(?:[=_-]|$)",
        re.I,
    )
    if any(
        Path(arg).is_absolute()
        or acp_workspace.SECRET.search(arg)
        or sensitive.search(arg)
        or re.match(r"^[A-Z][A-Z0-9_]+=", arg)
        for arg in request.argv
    ):
        raise Problem(
            422,
            "Use literal flags for a self-contained executable. File arguments and credentials are unavailable.",
        )
    try:
        path = raw.resolve(strict=True)
        if not os.access(path, os.X_OK) or path.name in {
            "sh",
            "bash",
            "zsh",
            "fish",
            "env",
            "cmd",
            "powershell",
            "pwsh",
        }:
            raise ValueError("Choose the ACP executable itself.")
        digest = read_binary(path)
    except (OSError, ValueError) as exc:
        raise Problem(
            422, "Choose an executable regular ACP file under 256 MiB."
        ) from exc
    return {
        "name": request.name,
        "path": str(path),
        "sha256": digest,
        "argv": request.argv,
        "project_id": request.project_id,
    }


def provider_rows(store):
    adapters = store.items("adapter")
    if not adapters:
        return []
    runner = platform_runner()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "custom": True,
            "project_id": r.get("project_id"),
            "available": bool(runner),
            "background": bool(runner),
            "review": bool(runner),
            "status": "registered" if runner else "unsupported",
            "detail": "Runs in an isolated read-only workspace. Interactive launches ask for confirmation."
            if runner
            else "This host needs macOS sandbox-exec or Linux Bubblewrap with permission to create private namespaces.",
        }
        for r in adapters
    ]


def check_scope(store, run):
    cfg = store.get("adapter", run["provider"])
    if cfg.get("project_id") and cfg["project_id"] != run.get("project_id"):
        raise Problem(403, "This adapter is registered for another project.")
    return cfg


def make_launch(cfg, project, scratch, frozen_inputs=None):
    runner = platform_runner()
    if not runner:
        raise AgentError("Custom adapters require macOS sandbox-exec or Linux Bubblewrap with permission to create private namespaces.")
    binary, work = scratch / "adapter", scratch / "source"
    with binary.open("xb") as dst:
        if read_binary(cfg["path"], dst) != cfg["sha256"]:
            raise AgentError(
                "The registered executable changed. Remove and register the new version before launching."
            )
    binary.chmod(0o500)
    work.mkdir(mode=0o700)
    inputs = frozen_inputs if frozen_inputs is not None else acp_workspace.snapshot(project)
    acp_workspace.materialize(inputs, work)
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": "/nonexistent"}
    if sys.platform == "darwin":
        # SBPL parameters keep paths out of the policy language. No file writes,
        # forks, network, host IPC services, user configuration or helper executables.
        policy = """(version 1)(deny default)
(import "dyld-support.sb")
(allow file-map-executable (literal (param "BINARY")) (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* (subpath (param "SOURCE")) (literal (param "BINARY"))
    (subpath "/System/Library") (subpath "/usr/lib") (literal "/dev/null") (literal "/dev/urandom"))
(allow process-exec (literal (param "BINARY")))
(allow sysctl-read)"""
        argv = [
            runner,
            "-D",
            "SOURCE=" + str(work),
            "-D",
            "BINARY=" + str(binary),
            "-p",
            policy,
            str(binary),
            *cfg["argv"],
        ]
        cwd = str(work)
    else:
        # A fresh mount, PID, user and network namespace. Only public OS runtime
        # files, the pinned binary, and the read-only filtered source are mounted.
        argv = [
            runner,
            "--die-with-parent",
            "--new-session",
            "--unshare-all",
            "--cap-drop",
            "ALL",
            "--dir",
            "/usr",
            "--ro-bind",
            "/usr/lib",
            "/usr/lib",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
        ]
        if Path("/usr/lib64").is_dir():
            argv += ["--ro-bind", "/usr/lib64", "/usr/lib64"]
        for name in ("/lib", "/lib64"):
            p = Path(name)
            if p.is_symlink():
                argv += ["--symlink", os.readlink(p), name]
            elif p.is_dir():
                argv += ["--ro-bind", name, name]
        argv += [
            "--ro-bind",
            str(work),
            "/source",
            "--ro-bind",
            str(binary),
            "/adapter",
            "--chdir",
            "/source",
            "--",
            "/adapter",
            *cfg["argv"],
        ]
        cwd = "/source"
    return argv, env, {"cwd": cwd, "mcpServers": []}, work


async def history(store, row, *, cursor=None, session_id=None):
    from .acp_history import query

    project_id = row.get("project_id")
    cfg = check_scope(store, {"provider": row["id"], "origin": "user", "project_id": project_id})
    with tempfile.TemporaryDirectory(prefix="chaathans-history-") as temporary:
        scratch = Path(temporary).resolve()
        if project_id:
            project = Path(store.get("project", project_id)["path"]).resolve(strict=True)
        else:
            project = scratch / "empty"
            project.mkdir(mode=0o700)
        launch = await asyncio.to_thread(make_launch, cfg, project, scratch)
        sandbox_cwd = launch[2]["cwd"]
        report = await query(launch, cursor=cursor, session_id=session_id)
        if session_id is None:
            entries = report.get("sessions", [])
            if project_id:
                entries = [item for item in entries if item.get("cwd") in (sandbox_cwd, str(project))]
            for item in entries:
                if item.get("cwd") == sandbox_cwd:
                    item["cwd"] = str(project) if project_id else None
            report["sessions"] = entries
        return report


async def execute(
    store,
    run,
    *,
    prompt,
    cwd,
    emit,
    cancel,
    ask,
    on_steer_ready,
    model=None,
    effort=None,
    images=None,
    files=None,
    has_handoff=False,
    before_prompt=None,
    verified_pr_inputs=None,
    review_packet_inputs=None,
    **_,
):
    from .agent_runtime import Session

    cfg = check_scope(store, run)
    command = json.dumps([cfg["path"], *cfg["argv"]], ensure_ascii=False)
    scope = (
        store.get("project", run["project_id"])["name"]
        if run.get("project_id")
        else "One-off chat"
    )
    interactive = run.get("origin") == "user" and not run.get("review_of") and not run.get("source_run_id")
    if interactive:
        approval = await ask(
            {
                "kind": "permission",
                "tool": {"kind": "adapter", "title": cfg["name"], "input": command},
                "message": f"Start {cfg['name']} for this turn in {scope}? It receives your message, recent chat excerpts and read-only filtered source. Network and original files are inaccessible.\n{command}\nSHA-256 {cfg['sha256']}",
                "requestedSchema": {
                    "type": "object",
                    "required": ["launch"],
                    "properties": {
                        "launch": {
                            "type": "string",
                            "title": "Launch",
                            "enum": ["deny", "once"],
                            "oneOf": [
                                {"const": "deny", "title": "Decline"},
                                {"const": "once", "title": "Launch once"},
                            ],
                        }
                    },
                },
            }
        )
        if not isinstance(approval, dict) or approval.get("launch") != "once":
            raise AgentError("You declined this adapter launch.")
    check_scope(store, run)
    if cancel.is_set():
        raise asyncio.CancelledError()
    with tempfile.TemporaryDirectory(prefix="chaathans-acp-") as temp:
        scratch = Path(temp).resolve()
        inputs = verified_pr_inputs if verified_pr_inputs is not None else review_packet_inputs
        argv, env, setup, work = await asyncio.to_thread(make_launch, cfg, cwd, scratch, inputs)
        if cancel.is_set():
            raise asyncio.CancelledError()
        session = Session(run["provider"], Path(cwd), scratch, not interactive, bool(run.get("review_of")), {})

        async def turn():
            await session.open(None, emit, custom_launch=(argv, env, setup, work))
            store.update("adapter", cfg["id"], reported=session.capabilities())
            return await session.turn(
                prompt,
                model,
                effort,
                emit,
                ask,
                on_steer_ready,
                "handoff" if has_handoff else "new",
                images,
                files,
                **({"before_prompt": before_prompt} if before_prompt else {}),
            )

        task = asyncio.create_task(turn())
        stopping = asyncio.create_task(cancel.wait())
        try:
            await asyncio.wait({task, stopping}, return_when=asyncio.FIRST_COMPLETED)
            if cancel.is_set():
                raise asyncio.CancelledError()
            return await task
        finally:
            for t in (task, stopping):
                t.cancel()
            await asyncio.gather(task, stopping, return_exceptions=True)
            await session.close()


def register_routes(app, host):
    @app.get("/api/registered-adapters")
    async def list_adapters():
        return {
            "adapters": host().store.items("adapter"),
            "supported": bool(await asyncio.to_thread(platform_runner)),
        }

    @app.post("/api/registered-adapters")
    async def register_adapter(request: Registration):
        store = host().store
        if (request.scope == "project") != bool(request.project_id):
            raise Problem(422, "Choose a specific project or workspace scope.")
        if request.project_id:
            store.get("project", request.project_id)
        cfg = await asyncio.to_thread(identify, request)
        if len(store.items("adapter")) >= 16:
            raise Problem(409, "Remove an adapter before adding another.")
        return store.add("adapter", identifier="custom-" + uuid4().hex, **cfg)

    @app.delete("/api/registered-adapters/{identifier}")
    async def remove_adapter(identifier: str):
        service = host()
        if any(
            r.get("provider") == identifier
            and r["status"]
            in ("queued", "running", "waiting", "starting", "cancelling")
            for r in service.store.items("run")
        ):
            raise Problem(
                409, "Stop its current or queued turns before removing this adapter."
            )
        service.store.remove("adapter", identifier)
        return {"removed": True}
