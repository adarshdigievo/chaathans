"""Per-chat deliverables and reproducible checks run on the isolated worker."""

import asyncio
import base64
import os
import re
import ssl
import tempfile
from pathlib import Path

from . import experiment_shell, project_inspect, review_engine, review_worker
from .github_source import SourceError
from .pr_checks import bounded, redacted

REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*")
REVISION = re.compile(r"[0-9a-f]{40}")
PROJECT_FIELDS = {
    "create_project": {"project_name", "move_chat", "folders"},
    "move_chat": {"project_name"},
    "save_folders": {"folders"},
}
FIELDS = {
    **PROJECT_FIELDS,
    "info": set(),
    "checkout": {"repository", "revision"},
    "command": {"command", "timeout_seconds", "capture_output", "cwd"},
    "attach": {"path"},
    "verify": {
        "command",
        "timeout_seconds",
        "inputs",
        "images",
        "browser",
        "connection",
        "capture_output",
        "repository",
        "revision",
    },
}


def check_args(args):
    if (
        not isinstance(args, dict)
        or not isinstance(action := args.get("action"), str)
        or action not in FIELDS
    ):
        raise ValueError("Choose a task workspace action.")
    if args.keys() - (FIELDS[action] | {"action"}):
        raise ValueError("Unexpected arguments for this action.")
    if action in {"command", "verify"} and (
        not isinstance(cmd := args.get("command"), str)
        or not cmd.strip()
        or "\0" in cmd
        or len(cmd.encode()) > 12000
        or type(timeout := args.get("timeout_seconds", 120)) is not int
        or not 1 <= timeout <= experiment_shell.MAX_COMMAND_SECONDS
    ):
        raise ValueError("Supply a command with a valid timeout.")
    if action == "checkout" or "repository" in args or "revision" in args:
        if (
            not isinstance(repo := args.get("repository"), str)
            or not REPOSITORY.fullmatch(repo)
            or len(repo) > 150
        ):
            raise ValueError("Supply a public GitHub owner/repository.")
        if not isinstance(sha := args.get("revision"), str) or not REVISION.fullmatch(
            sha
        ):
            raise ValueError("Supply the full commit SHA to verify.")
    if "browser" in args and type(args["browser"]) is not bool:
        raise ValueError("Set browser to true or false.")
    if "capture_output" in args and type(args["capture_output"]) is not bool:
        raise ValueError("Set capture_output to true or false.")
    if "cwd" in args and not project_inspect._visible(args["cwd"]):
        raise ValueError("Choose a relative workspace directory.")
    for field, limit in (("inputs", 80), ("images", 4)):
        paths = args.get(field, [])
        if (
            not isinstance(paths, list)
            or len(paths) > limit
            or not all(project_inspect._visible(p) for p in paths)
        ):
            raise ValueError(f"Choose up to {limit} relative {field} paths.")
    if action == "attach" and not project_inspect._visible(args.get("path")):
        raise ValueError("Choose a relative screenshot path.")
    if "connection" in args and not isinstance(args["connection"], str):
        raise ValueError("Choose one of the available connections.")


async def clone(area, repository, revision):
    # Git only executes in a fresh host-owned staging directory. Never run host Git
    # inside an editable checkout, including on retries.
    name = repository.replace("/", "--") + "-" + revision[:12]
    target = area / name
    if target.is_symlink() or target.exists() and not target.is_dir():
        raise ValueError("The checkout path is a link.")
    if target.exists():
        return {
            "path": name,
            "existing": True,
            "detail": "Inspect git status and HEAD before continuing.",
        }
    env = {
        "PATH": os.defpath,
        "HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_LFS_SKIP_SMUDGE": "1",
    }
    url = "https://github.com/" + repository + ".git"
    with tempfile.TemporaryDirectory(dir=area.parent) as temp:
        for argv in (
            ["init", "--template="],
            ["remote", "add", "origin", url],
            ["fetch", "--no-tags", "--depth=1", "origin", revision],
            ["checkout", "--detach", revision],
        ):
            code, _, err = await bounded(
                [
                    "git",
                    "-c",
                    "core.hooksPath=" + os.devnull,
                    "-c",
                    "http.followRedirects=false",
                    *argv,
                ],
                cwd=temp,
                env=env,
                seconds=180,
                stdout_cap=2048,
            )
            if code:
                raise SourceError("Public checkout failed: " + redacted(err))
        Path(temp).rename(target)
    return {"path": name, "revision": revision, "existing": False}


def task_inputs(area, paths):
    files = {}
    size = 0
    for path in paths:
        with project_inspect.open_project_file(area, path) as (stream, stat):
            if stat.st_size > 8 * 1024**2 or size + stat.st_size > 32 * 1024**2:
                raise ValueError("Selected inputs exceed the worker transfer limit.")
            raw = stream.read(stat.st_size + 1)
            if len(raw) != stat.st_size:
                raise ValueError("A selected input changed during transfer.")
            size += len(raw)
        files[path] = {
            "base64": base64.b64encode(raw).decode(),
            "executable": bool(stat.st_mode & 0o100),
        }
    return files


async def attach(emit, title, raw):
    from .browser_evidence import image_type

    mime = image_type(raw)
    if not mime:
        raise ValueError("The check did not produce a supported screenshot.")
    ref = await emit(
        {
            "type": "tool_image",
            "title": title,
            "mime": mime,
            "data": base64.b64encode(raw).decode(),
        }
    )
    if not ref:
        raise ValueError(
            "The screenshot could not be attached to this run. Check its image limit."
        )
    return ref


async def save_image(area, emit, title, raw):
    from .browser_evidence import image_type

    mime = image_type(raw)
    if not mime:
        raise ValueError("Unsupported screenshot.")
    fd, name = tempfile.mkstemp(
        prefix="evidence-", suffix="." + mime.split("/")[1], dir=area
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
    return {"path": Path(name).name, "reference": await attach(emit, title, raw)}


async def capture_result(area, result, emit):
    from .browser_evidence import capture_output

    try:
        raw = await asyncio.to_thread(capture_output, result)
        result.setdefault("images", []).append(
            await save_image(area, emit, "Command output", raw)
        )
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        result.setdefault("image_errors", []).append(str(exc))


async def verify(directory, area, args, connections, emit):
    from .browser_evidence import MAX_BYTES

    connection = args.get("connection")
    if connection is not None and connection not in connections:
        raise ValueError("This connection is unavailable for this run.")
    inputs = await asyncio.to_thread(task_inputs, area, args.get("inputs", []))
    worker = review_worker.open_worker(directory / "review-worker")
    try:
        requests = []
        live_errors = []
        if connection:

            async def live_request(arguments):
                if len(requests) >= 10:
                    raise ValueError("Live check request limit reached.")
                position = len(requests)
                requests.append(None)
                try:
                    response = await asyncio.to_thread(connections[connection], arguments)
                except ssl.SSLCertVerificationError:
                    # The worker's 502 is local. Never expose a credentialed URL from the exception.
                    reason = "The host could not verify the service's TLS certificate. No HTTP request was sent."
                    live_errors.append(f"Request {position + 1}: {reason}")
                    return {"status": 502, "body": {"error": reason}}
                requests[position] = response["status"]
                return response

            worker.task_connection = live_request
        await worker.start(inputs)
        command = ["sh", "-c", args["command"]]
        if args.get("browser"):
            from . import task_browser

            launcher = await task_browser.prepare(worker)
            command = [
                "env",
                "CHAATHANS_BROWSER=" + launcher,
                *command,
            ]
        if connection:
            from .task_connections import GUEST_RELAY as relay

            command = ["python", "-I", "-c", relay, *command]
        if repository := args.get("repository"):
            # Inputs live beside checkout/ so applying the candidate is explicit and
            # cannot silently replace the baseline before its revision is checked.
            for argv in (
                ["git", "init", "-q", "checkout"],
                [
                    "git",
                    "-C",
                    "checkout",
                    "fetch",
                    "--depth=1",
                    "--no-tags",
                    review_worker.PROXY + "/git/" + repository + ".git",
                    args["revision"],
                ],
                ["git", "-C", "checkout", "checkout", "--detach", "FETCH_HEAD"],
            ):
                await review_engine.command(
                    worker.command_args(argv), worker.root, seconds=180
                )
        code, raw, clipped = await review_engine.command(
            worker.command_args(command),
            worker.root,
            seconds=args.get("timeout_seconds", 120),
            max_bytes=32000,
            check=False,
        )
        result = {"exit_code": code, "output": redacted(raw), "truncated": clipped}
        if connection:
            result["live_http_statuses"] = requests
        if live_errors:
            result["live_errors"] = live_errors
        await emit(
            {
                "type": "evidence",
                "kind": "check",
                "source": "task_workspace",
                "title": "Isolated verification",
                "content": f"Exit {code}. "
                + (f"{connection} HTTP statuses: {requests}. " if connection else "")
                + " ".join(live_errors)
                + "\n"
                + result["output"][:2000],
                "exit_code": code,
            }
        )
        if args.get("capture_output"):
            await capture_result(area, result, emit)
        for path in args.get("images", []):
            # Validate the returned bytes on the host. Nothing in the guest selects a host path.
            status, raw, clipped = await review_engine.command(
                worker.command_args(["cat", "--", path]),
                worker.root,
                seconds=20,
                max_bytes=MAX_BYTES,
                check=False,
            )
            if status or clipped:
                result.setdefault("image_errors", []).append(path)
            else:
                try:
                    result.setdefault("images", []).append(
                        await save_image(area, emit, path, raw)
                    )
                except ValueError:
                    result.setdefault("image_errors", []).append(path)
        return result
    finally:
        await worker.close()


async def execute(store, chat, args, *, online, connections, emit, project_action=None):
    check_args(args)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", chat):
        raise ValueError("Invalid chat workspace.")
    parent = store.directory.resolve() / "task-workspaces" / chat
    area = parent / "workspace"
    if area.resolve() != area:
        raise ValueError("The managed task directory is unavailable.")
    area.mkdir(parents=True, exist_ok=True, mode=0o700)
    action = args["action"]
    if action in PROJECT_FIELDS:
        if not project_action:
            raise ValueError("Project actions are unavailable for this task.")
        return await project_action(args, area)
    if action == "info":
        return {
            "path": str(area),
            "checkouts": sorted(
                p.name for p in area.iterdir() if p.is_dir() and not p.is_symlink()
            )[:100],
            "public_checkout": online,
            "verification": review_engine.status(store.directory / "review-worker")[
                "state"
            ],
            "connections": {
                name: {"endpoint": op.endpoint, "parameters": sorted(op.parameters)}
                for name, op in connections.items()
            },
        }
    if action == "command":
        result = await experiment_shell.run(
            area,
            parent,
            store.directory / "sessions",
            args["command"],
            timeout_seconds=args.get("timeout_seconds", 120),
            subdirectory=args.get("cwd"),
        )
        if args.get("capture_output"):
            await capture_result(area, result, emit)
        return result
    if action == "attach":
        raw, _ = await asyncio.to_thread(project_inspect.read_image, area, args["path"])
        return {"image": await attach(emit, args["path"], raw)}
    if not online:
        raise ValueError("Public network access is disabled for this task.")
    if action == "checkout":
        return await clone(area, args["repository"], args["revision"])
    return await verify(store.directory, area, args, connections, emit)
