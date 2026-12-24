"""A disposable Linux workspace and its per-run, credential-free guest connection."""
import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

from . import acp_workspace, pr_review_source, review_engine
from .pr_checks import RunnerUnavailable
from .github_source import SourceError

HELPER = ["python", "-I", "/opt/chaathans/guest.py"]
PROXY = "http://127.0.0.1:5319"
NET_ENV = {"HTTPS_PROXY": PROXY, "HTTP_PROXY": PROXY, "NO_PROXY": "127.0.0.1,localhost",
           "https_proxy": PROXY, "http_proxy": PROXY, "no_proxy": "127.0.0.1,localhost",
           "UV_PYTHON_INSTALL_MIRROR": PROXY + "/python", "GIT_TERMINAL_PROMPT": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}


def tool(name, description, fields, required):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields, "required": required, "additionalProperties": False}}


STRING = {"type": "string"}
READ = tool("read_pr_file", "Read additional source at the pinned pull request revision.",
            {"path": STRING, "offset": {"type": "integer"}}, ["path"])
FEEDBACK = tool("read_github_feedback", "Read this review's captured comments. Follow next to read the remaining text.",
                {"index": {"type": "integer", "minimum": 0}, "offset": {"type": "integer", "minimum": 0}}, [])
DRAFT = tool("draft_github_reply", "Save a local review draft for the owner.",
             {"repository": STRING, "number": {"type": "integer"}, "body": STRING,
              "action": {"enum": ["comment", "review"]}, "revision": STRING}, ["repository", "number", "body", "action"])
REVIEW = tool("request_independent_review", "Ask the configured reviewers to check this work.",
              {"reason": STRING, "profile": STRING}, [])


async def account_token(root):
    from . import copilot_adapter
    account = await asyncio.to_thread(copilot_adapter.selected_account)
    gh = shutil.which("gh") or shutil.which("gh", path=os.pathsep.join(("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")))
    if not gh or not account:
        raise RunnerUnavailable("Sign in to Copilot and GitHub CLI with the same GitHub account to use Copilot inside the worker.")
    code, raw, truncated = await review_engine.command([gh, "auth", "token", "--hostname", "github.com", "--user", account["login"]],
                                                       root, seconds=15, max_bytes=2048, check=False)
    if code or truncated or not raw.strip():
        raise RunnerUnavailable("GitHub CLI has no sign-in for the selected Copilot account.")
    return raw.decode().strip()


def candidate(inputs, delta):
    writes, deletes = delta["writes"], delta["deletes"]
    if not isinstance(writes, dict) or not isinstance(deletes, list) or len(writes) > 5000:
        raise ValueError("Invalid worker file manifest.")
    result = inputs.copy()
    if any(name not in inputs or name in writes for name in deletes):
        raise ValueError("Invalid worker deletion.")
    for name in deletes:
        result.pop(name)
    size = 0
    for name, row in writes.items():
        if not pr_review_source.repository_path(name) or not isinstance(row, dict) or set(row) != {"base64", "executable"} or type(row["executable"]) is not bool:
            raise ValueError("Invalid worker file.")
        contents = pr_review_source.file_bytes(row)
        size += len(contents)
        if len(contents) > 8 * 1024**2 or size > 32 * 1024**2:
            raise ValueError("The candidate exceeds the file export limit.")
        result[name] = {**pr_review_source.tree_record(name, contents), "executable": row["executable"]}
    return result


def feedback_page(rows, args):
    """Keep the same bounded, per-review cursor as the local workspace tool."""
    index, offset = args.get("index", 0), args.get("offset", 0)
    if (args.keys() - {"index", "offset"} or type(index) is not int or not 0 <= index < len(rows)
            or type(offset) is not int or not 0 <= offset <= len(rows[index]["content"])):
        return {"error": "Choose a valid feedback index and offset."}
    items, remaining = [], 12000
    while index < len(rows) and remaining and len(items) < 8:
        row = rows[index]
        content = row["content"][offset:offset + remaining]
        items.append({"index": index, "offset": offset, "id": row.get("source_id"),
                      "reviewer": row.get("reviewer"), "title": row.get("title"),
                      "url": row.get("url"), "content": content, "truncated": bool(row.get("truncated"))})
        remaining -= len(content)
        offset += len(content)
        if offset == len(row["content"]):
            index, offset = index + 1, 0
    cursor = {"index": index, "offset": offset} if index < len(rows) else None
    return {"items": items, "count": len(rows), "next": cursor}


class ReviewSession:
    github_feedback = None

    async def connect_gateway(self, model, token, emit, review):
        self.proc.stdin.write(json.dumps({"model": model, "token": token}).encode() + b"\n")
        await self.proc.stdin.drain()
        if await asyncio.wait_for(self.proc.stdout.readline(), timeout=30) != b'{"ready":true}\n':
            raise RunnerUnavailable("The private review gateway could not start.")
        self.bridge = asyncio.create_task(self.serve(emit, review))

    async def serve(self, emit, review):
        tools = [READ] if review else [READ, DRAFT, REVIEW]
        if not review and self.github_feedback:
            tools.append(FEEDBACK)
        while raw := await self.proc.stdout.readline():
            req = json.loads(raw)
            rpc = req["call"]
            method, params = rpc.get("method"), rpc.get("params") or {}
            reply = {"jsonrpc": "2.0", "id": rpc.get("id")}
            if method == "initialize":
                reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-03-26"),
                                   "serverInfo": {"name": "chaathans", "version": "1"}, "capabilities": {"tools": {}}}
            elif method == "tools/list":
                reply["result"] = {"tools": tools if emit else []}
            elif method == "ping":
                reply["result"] = {}
            elif method == "tools/call" and params.get("name") == "connection_request" and getattr(self, "task_connection", None):
                try:
                    reply["result"] = await self.task_connection(params.get("arguments"))
                except Exception:
                    reply["result"] = {"status":502,"body":{"error":"The connected service could not complete this request."}}
            elif method == "tools/call" and emit and params.get("name") in {t["name"] for t in tools}:
                name, args = params["name"], params.get("arguments", {})
                event = {"type": name, "arguments": args} if name == "read_pr_file" else {
                    "type": "workspace_proposal", "proposal": {"tool": name, "arguments": args}}
                try:
                    if not isinstance(args, dict):
                        value = {"error": "Expected an object"}
                    elif name == "read_github_feedback":
                        value = feedback_page(self.github_feedback, args)
                    else:
                        value = await emit(event)
                except Exception:
                    value = {"error": "The workspace could not complete this request."}
                reply["result"] = {"isError": isinstance(value, dict) and "error" in value,
                                   "content": [{"type": "text", "text": json.dumps(value)}]}
            else:
                reply["error"] = {"code": -32601, "message": "Unknown workspace method"}
            self.proc.stdin.write(json.dumps({"id": req["id"], "result": reply}).encode() + b"\n")
            await self.proc.stdin.drain()

    def copilot(self):
        env = {"COPILOT_OFFLINE": "true", "COPILOT_PROVIDER_BASE_URL": PROXY + "/model",
               "COPILOT_PROVIDER_TYPE": "openai", "COPILOT_PROVIDER_API_KEY": "worker-local",
               "COPILOT_MODEL": self.model, "COPILOT_PROVIDER_MODEL_ID": self.model, "COPILOT_PROVIDER_WIRE_MODEL": self.model,
               "COPILOT_PROVIDER_WIRE_API": "responses" if self.model.startswith("gpt-") else "completions"}
        return self.command_args(["copilot", "--acp", "--stdio", "--no-auto-update", "--disable-builtin-mcps",
                "--no-custom-instructions", "--sync-session=off", "--allow-all", "--model", self.model], env)

    async def export(self, target):
        manifest = {n: [v["sha256"], bool(v.get("executable"))] for n, v in self.inputs.items()}
        _, raw, _ = await review_engine.command(self.command_args([*HELPER, "export"]), self.root, data=json.dumps(manifest).encode(),
                                      max_bytes=48 * 1024**2, seconds=120)
        files = candidate(self.inputs, json.loads(raw))
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            staging = Path(directory) / "new"
            staging.mkdir(mode=0o700)
            await asyncio.to_thread(acp_workspace.materialize, files, staging, writable=True)
            old = Path(directory) / "original"
            target.rename(old)
            try:
                staging.rename(target)
            except BaseException:
                old.rename(target)
                raise


class ContainerWorker(ReviewSession):
    def __init__(self, root):
        self.root = Path(root)
        self.cli, self.image = review_engine.configured(self.root)
        self.name = "chaathans-review-" + uuid4().hex
        self.gateway = self.name + "-proxy"
        self.volume = self.name + "-ipc"
        self.proc = self.bridge = None
        self.inputs = {}
        self.owned = False
        self.model = ""
        self.label = "io.chaathans.review=" + hashlib.sha256(os.fsencode(self.root)).hexdigest()[:16]

    async def docker(self, *args, **kwargs):
        return await review_engine.command([*self.cli, *args], self.root, **kwargs)

    async def start(self, inputs, *, model="", emit=None, review=True):
        self.inputs, self.model = inputs, model
        # Only the trusted gateway receives the token, through stdin.
        token = await account_token(self.root) if model else ""
        try:
            if review_engine.status(self.root)["state"] == "off":
                raise RunnerUnavailable("The isolated review workspace was turned off.")
            pending = self.root / "runs"
            pending.mkdir(mode=0o700, exist_ok=True)
            (pending / self.name).touch(exist_ok=False)
            self.owned = True
            await review_engine.ensure_running(self.root, self.cli)
            await self.docker("volume", "create", "--label", self.label, self.volume)
            guard = ["--label", self.label, "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only"]
            await self.docker("create", "--rm", "-i", "--name", self.gateway, *guard, "--user=0", "--pids-limit=100",
                              "--memory=256m", "--tmpfs=/tmp:size=32m", "-v", self.volume + ":/ipc",
                              self.image, "python", "-I", "/opt/chaathans/gateway.py")
            self.proc = await asyncio.create_subprocess_exec(*self.cli, "start", "-ai", self.gateway, env=review_engine.environment(self.root),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=256000)
            await self.connect_gateway(model, token, emit, review)
            await self.docker("run", "-d", "--rm", "--name", self.name, *guard, "--network=none", "--pids-limit=384",
                              "--cpus=2", "--memory=3g", "--tmpfs=/work:rw,exec,uid=1000,gid=1000,size=2g",
                              "--tmpfs=/home/reviewer:rw,exec,uid=1000,gid=1000,size=768m",
                              "--tmpfs=/tmp:rw,exec,mode=1777,size=512m", "-v", self.volume + ":/ipc:ro",
                              self.image, *HELPER, "forward")
            await self.docker("exec", "-i", self.name, *HELPER, "seed", data=json.dumps(inputs).encode(), seconds=180)
        except BaseException:
            await self.close()
            raise

    def command_args(self, argv, env=None):
        flags = [part for k, v in {**NET_ENV, **(env or {})}.items() for part in ("-e", f"{k}={v}")]
        return [*self.cli, "exec", "-i", "-w", "/work", *flags, self.name, *argv]

    async def close(self):
        if not self.owned:
            return
        if self.bridge:
            self.bridge.cancel()
            await asyncio.gather(self.bridge, return_exceptions=True)
            self.bridge = None
        try:
            if await remove_run(self.cli, self.root, self.root / "runs" / self.name):
                self.owned = False
        finally:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
            if self.proc:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.proc.wait(), timeout=5)


def open_worker(root):
    state = review_engine.status(root)
    if state["state"] != "ready":
        raise RunnerUnavailable("Set up the isolated review workspace in Settings.")
    if state["engine"] == "apple":
        from .review_apple_worker import AppleWorker
        return AppleWorker(root)
    return ContainerWorker(root)


async def remove_run(cli, root, lease):
    name = lease.name
    try:
        for delay in (0.1, 0.4, 1.6, None):
            await review_engine.command([*cli, "rm", "-f", name, name + "-proxy"], root, seconds=20, check=False)
            code, output, _ = await review_engine.command([*cli, "volume", "rm", name + "-ipc"], root, seconds=10, check=False)
            if not code or b"no such volume" in output.lower():
                lease.unlink(missing_ok=True)
                return True
            # Docker can still be detaching the volume after removing its containers.
            if delay is None or b"in use" not in output.lower():
                break
            await asyncio.sleep(delay)
    except (OSError, TimeoutError):
        pass
    return False


async def reap(root, stale):
    """Collect only this profile's run IDs recorded before the service opened."""
    import re
    if not stale:
        return
    try:
        engine = json.loads((root / "enabled.json").read_bytes())["engine"]
        if engine not in ("local", "managed"):
            return
        cli = review_engine.docker(root, engine)
    except (OSError, ValueError, KeyError, RunnerUnavailable):
        return
    for entry in stale:
        if re.fullmatch(r"chaathans-review-[a-f0-9]{32}", entry.name):
            await remove_run(cli, root, entry)


def staged_files(source):
    from . import pr_native_checks
    pr_native_checks._verify_tree(source)
    files = {}
    for path in source.rglob("*"):
        if path.is_file():
            name = path.relative_to(source).as_posix()
            if not pr_review_source.repository_path(name):
                raise SourceError(f"The staged checkout contains an unsupported path: {name}")
            files[name] = {**pr_review_source.tree_record(name, path.read_bytes()), "executable": bool(path.stat().st_mode & 0o100)}
    return files


class Commands:
    """Keep installed dependencies and test outputs within one run and revision."""
    def __init__(self):
        self.worker = self.revision = None
        self.lock = asyncio.Lock()

    async def close(self):
        if self.worker:
            await self.worker.close()
            self.worker = None

    async def run(self, root, source, argv, revision):
        async with self.lock:
            if self.worker is None or revision != self.revision:
                await self.close()
                worker = open_worker(root)
                await worker.start(await asyncio.to_thread(staged_files, source))
                self.worker, self.revision = worker, revision
            return await _execute(self.worker, argv)


async def _execute(worker, argv):
    from . import pr_checks, pr_native_checks
    code, raw, truncated = await review_engine.command(worker.command_args(argv), worker.root,
            seconds=pr_native_checks.CHECK_SECONDS, max_bytes=16000, check=False)
    status = "incomplete" if code in (125, 126, 127) else ("passed" if code == 0 else "failed")
    message = f"Command exited with status {code}.\n" + pr_checks.redacted(raw)
    if truncated:
        message += "\nOutput truncated."
    return pr_native_checks._receipt("linux-review-worker", status, message)


async def run_check(root, source, argv, *, commands=None, revision=None):
    from . import pr_native_checks
    own = commands is None
    commands = commands or Commands()
    try:
        return await commands.run(root, source, argv, revision)
    except (OSError, TimeoutError, ValueError, SourceError) as exc:
        await commands.close()
        return pr_native_checks._receipt("linux-review-worker", "incomplete", str(exc) or "The review worker timed out.", retryable=True)
    finally:
        if own:
            await commands.close()
