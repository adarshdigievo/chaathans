"""Run the shared review protocol over SSH on an Apple virtio socket."""
import asyncio
import contextlib
import fcntl
import json
import os
import re
import shutil
import sys
from pathlib import Path
from uuid import uuid4

from . import review_apple, review_engine, review_worker
from .pr_checks import RunnerUnavailable


def socket_directory(run):
    # UNIX socket paths must fit even when the profile lives under Application Support.
    return Path("/tmp") / ("chpr-" + run.name)


def reap(directories):
    for directory in directories:
        if not re.fullmatch(r"[a-f0-9]{32}", directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            with (directory / "lease").open("a") as lease:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                sockets = socket_directory(directory)
                if sockets.is_dir() and not sockets.is_symlink() and sockets.stat().st_uid == os.getuid():
                    shutil.rmtree(sockets)
                shutil.rmtree(directory)
        except (FileNotFoundError, BlockingIOError):
            pass


class AppleWorker(review_worker.ReviewSession):
    def __init__(self, root):
        self.root = Path(root)
        self.base = review_apple.base(self.root)
        self.directory = self.root / "apple-runs" / uuid4().hex
        self.vm = review_apple.Machine(self.root, self.directory, self.base)
        self.proc = self.bridge = self.tunnel = self.socket_dir = self.lease = None

    async def start(self, inputs, *, model="", emit=None, review=True):
        self.inputs, self.model = inputs, model
        token = await review_worker.account_token(self.root) if model else ""
        if review_engine.status(self.root)["state"] != "ready":
            raise RunnerUnavailable("The isolated review workspace is unavailable.")
        self.directory.mkdir(parents=True, mode=0o700)
        try:
            self.lease = (self.directory / "lease").open("xb")
            fcntl.flock(self.lease, fcntl.LOCK_EX)
            for file in ("disk.raw", "efi"):
                await review_engine.command(["/bin/cp", "-c", self.base / file, self.directory / file], self.root, seconds=180)
            await self.vm.boot(lease=self.lease)
            await self.vm.ready()
            sockets = socket_directory(self.directory)
            sockets.mkdir(mode=0o700)
            self.socket_dir = sockets
            path = sockets / "gateway"
            gateway = ([sys.executable, "--review-gateway"] if getattr(sys, "frozen", False) else
                       [sys.executable, "-I", review_engine.ASSETS / "gateway.py"])
            # The host gateway shares the service's trust settings. Keep the VM and SSH environments separate.
            gateway_env = review_engine.environment(self.root)
            gateway_env.update({key: os.environ[key] for key in ("SSL_CERT_FILE", "SSL_CERT_DIR") if key in os.environ})
            self.proc = await asyncio.create_subprocess_exec(*gateway, path, env=gateway_env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=256000)
            await self.connect_gateway(model, token, emit, review)
            control = path.with_name("ssh")
            options = ["-N", "-M", "-S", control, "-o", "ExitOnForwardFailure=yes", "-R", f"127.0.0.1:5319:{path}"]
            self.tunnel = await asyncio.create_subprocess_exec(*self.vm.ssh([], options=options),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                env=review_engine.environment(self.root))
            async with asyncio.timeout(30):
                while not control.exists():
                    if self.tunnel.returncode is not None:
                        raise RunnerUnavailable("The guest could not open its dependency and model connection. " +
                                                (await self.tunnel.stderr.read(400)).decode(errors="replace"))
                    await asyncio.sleep(0.1)
            await review_engine.command(self.command_args([*review_worker.HELPER, "seed"]), self.root,
                                        data=json.dumps(inputs).encode(), seconds=180)
        except BaseException:
            await self.close()
            raise

    def command_args(self, argv, env=None):
        return self.vm.command(argv, {**review_worker.NET_ENV, **(env or {})})

    async def close(self):
        try:
            await self.vm.close()
            if self.bridge:
                self.bridge.cancel()
                await asyncio.gather(self.bridge, return_exceptions=True)
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
            for proc in (self.tunnel, self.proc):
                if proc and proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                    await proc.wait()
        finally:
            if self.socket_dir:
                shutil.rmtree(self.socket_dir, ignore_errors=True)
            if self.lease:
                self.lease.close()
            if self.directory.exists():
                shutil.rmtree(self.directory)
