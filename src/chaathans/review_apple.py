"""Prepare a Debian base once and boot a networkless Apple VM for each PR run."""
import asyncio
import base64
import contextlib
import functools
import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import review_engine
from .pr_checks import RunnerUnavailable

ASSETS = Path(__file__).with_name("mac_vm")
RELEASE = "20261130-2678"
ARCHIVES = {
    "arm64": "6cd5543611e0d68a8217a481aeb34e0b80d3183bd8ec6bc9cf6e1fde0615c8b52d750e5409b89e09164cc6e07016234105d14d9d1078313d0bf8da75b6fc143e",
    "amd64": "3a12c401679dadb7c2119a590e69230118ddfecf4641be77af51e05c30c7bf248f5e79419fdd5fc5ef627a8743e06cbf5f8d2d99872367d0b5401f778d79e5ba",
}


def helper():
    return (Path(sys.executable).parent if getattr(sys, "frozen", False) else ASSETS) / "chaathans-vm"


@functools.cache
def architecture():
    # A process translated by Rosetta must still boot the host CPU's guest.
    try:
        cpu = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, timeout=5)
        if cpu.stdout.strip() == b"1":
            return "arm64"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "arm64" if platform.machine() in ("aarch64", "arm64") else "amd64"


@functools.cache
def version():
    # The image contract is the same in a wheel, a checkout and the desktop app.
    parts = [RELEASE.encode(), architecture().encode(), b"ssh-vsock-4"]
    parts.extend((ASSETS / filename).read_bytes() for filename in ("provision.sh", "uv.txt"))
    parts.extend((review_engine.ASSETS / filename).read_bytes() for filename in ("guest.py", "gateway.py", "install.py"))
    return hashlib.sha256(b"\0".join(parts)).hexdigest()[:24]


def base(root):
    return root / "apple" / version()


def prepared(directory):
    return all((directory / name).is_file() for name in ("disk.raw", "efi", "hosts", "id"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha512").hexdigest()


async def archive(root, arch):
    name = f"debian-13-genericcloud-{arch}-{RELEASE}.tar.xz"
    cached = root / "apple" / name
    if cached.is_file() and await asyncio.to_thread(digest, cached) == ARCHIVES[arch]:
        return cached
    with tempfile.TemporaryDirectory(dir=cached.parent) as tmp:
        download = Path(tmp) / "debian.tar.xz"
        url = f"https://cloud.debian.org/images/cloud/trixie/{RELEASE}/{name}"
        await review_engine.command(["/usr/bin/curl", "--fail", "--silent", "--show-error", "--location",
                                     "--proto", "=https", "--retry", "2", "--output", download, url], root, seconds=1200)
        if await asyncio.to_thread(digest, download) != ARCHIVES[arch]:
            raise RunnerUnavailable("The Debian guest image did not match its published checksum. Retry setup.")
        os.replace(download, cached)
    return cached


async def seed(root, setup):
    directory = setup / "seed"
    directory.mkdir(mode=0o700)
    for key in ("id", "host"):
        await review_engine.command(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", setup / key], root)
    pub = (setup / "host.pub").read_text().split()
    (setup / "hosts").write_text(f"chaathans-review {pub[0]} {pub[1]}\n")
    files = {}
    for name in ("install.py", "guest.py", "gateway.py"):
        files["/opt/chaathans/" + name] = (review_engine.ASSETS / name).read_bytes()
    for name in ("provision.sh", "uv.txt"):
        files["/opt/chaathans/" + name] = (ASSETS / name).read_bytes()
    files.update({
        "/etc/ssh/chaathans-authorized": (setup / "id.pub").read_bytes(),
        "/etc/systemd/system/review-ssh.socket": b"[Socket]\nListenStream=vsock::22\nAccept=yes\nMaxConnections=32\n[Install]\nWantedBy=sockets.target\n",
        "/etc/systemd/system/review-ssh@.service": b"[Service]\nExecStart=-/usr/sbin/sshd -i -f /etc/ssh/chaathans.conf\nStandardInput=socket\nStandardOutput=socket\n",
        "/etc/ssh/chaathans.conf": b"HostKey /etc/ssh/ssh_host_ed25519_key\nAllowUsers reviewer\nAuthorizedKeysFile /etc/ssh/chaathans-authorized\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nUsePAM yes\nAllowAgentForwarding no\nAllowTcpForwarding remote\nGatewayPorts no\nPermitListen 127.0.0.1:5319\nPermitTTY no\nX11Forwarding no\n",
    })
    # Cloud-init accepts JSON below its format header. No interactive password
    # or administrator login is provisioned, including for the review account.
    config = {"users": [{"name": "reviewer", "shell": "/bin/sh", "lock_passwd": True}],
              "bootcmd": [["mount", "-o", "remount,nodiscard", "/"],
                          ["sed", "-i", "s/,discard,/,nodiscard,/", "/etc/fstab"]],
              "ssh_keys": {"ed25519_private": (setup / "host").read_text(), "ed25519_public": (setup / "host.pub").read_text()},
              "write_files": [{"path": path, "encoding": "b64", "content": base64.b64encode(data).decode()} for path, data in files.items()],
              "runcmd": [["sh", "-c", "mkdir -p /run/sshd; systemctl daemon-reload; systemctl start review-ssh.socket; "
                          "echo 'Preparing review tools' >/dev/hvc0; "
                          "sh /opt/chaathans/provision.sh >/var/log/chaathans-setup.log 2>&1; "
                          "result=$?; tail -c 3000 /var/log/chaathans-setup.log >/dev/hvc0; "
                          "echo CHAATHANS_PROVISION_RESULT=$result >/dev/hvc0; sync; systemctl poweroff --no-block"]]}
    (directory / "user-data").write_text("#cloud-config\n" + json.dumps(config))
    (directory / "meta-data").write_text("instance-id: chaathans-review-base\nlocal-hostname: chaathans-review\n")
    iso = setup / "seed.iso"
    await review_engine.command(["/usr/bin/hdiutil", "makehybrid", "-quiet", "-iso", "-joliet",
                                 "-default-volume-name", "cidata", "-o", iso, directory], root)
    return iso


class Machine:
    def __init__(self, root, directory, keys):
        self.root, self.directory, self.keys = root, directory, keys
        self.proc = self.port = None

    async def boot(self, seed_iso=None, lease=None):
        with (self.directory / "boot.log").open("wb") as log:
            args = [helper(), self.directory / "disk.raw", self.directory / "efi"]
            if seed_iso:
                args.append(seed_iso)
            self.proc = await asyncio.create_subprocess_exec(*args, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=log, pass_fds=(() if lease is None else (lease.fileno(),)),
                env=review_engine.environment(self.root))
        try:
            line = await asyncio.wait_for(self.proc.stdout.readline(), 60)
            if not line:
                raise RunnerUnavailable(self.diagnostic() or "Apple virtualization could not start the Linux guest.")
            self.port = int(line)
        except BaseException:
            await self.close()
            raise

    def diagnostic(self):
        with (self.directory / "boot.log").open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 1250))
            return stream.read().decode(errors="replace").strip()

    async def provisioning(self):
        async with asyncio.timeout(1500):
            while self.proc.returncode is None:
                tail = self.diagnostic()
                if "CHAATHANS_PROVISION_RESULT=" in tail:
                    if "CHAATHANS_PROVISION_RESULT=0" not in tail:
                        raise RunnerUnavailable("Linux guest setup failed. " + tail)
                    await asyncio.wait_for(self.proc.wait(), 60)
                    break
                await asyncio.sleep(1)
        with (self.directory / "boot.log").open("rb") as log:
            if self.proc.returncode or not any(b"CHAATHANS_PROVISION_RESULT=0" in line for line in log):
                raise RunnerUnavailable("Linux guest setup failed. " + self.diagnostic())

    def ssh(self, args, *, options=()):
        hosts = json.dumps(str(self.keys / "hosts").replace("%", "%%"), ensure_ascii=False)
        return ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "IdentityAgent=none", "-o", "ForwardAgent=no", "-o", "HostKeyAlias=chaathans-review",
                "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}",
                "-o", "GlobalKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=4",
                "-i", self.keys / "id", "-p", str(self.port), *options, "reviewer@127.0.0.1", *args]

    def command(self, argv, env=None):
        args = ["env", *(f"{k}={v}" for k, v in (env or {}).items()), *argv]
        return self.ssh(["cd /work && exec " + shlex.join(args)])

    async def ready(self):
        last = b""
        for _ in range(90):
            if self.proc.returncode is not None:
                break
            status, last, _ = await review_engine.command(self.ssh(["test -f /var/lib/chaathans-ready"]),
                                                           self.root, seconds=10, check=False)
            if not status:
                return
            await asyncio.sleep(1)
        raise RunnerUnavailable("The Linux guest did not open its review connection. " + last.decode(errors="replace")[-350:])

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
                await self.proc.wait()


async def setup(root):
    import fcntl
    await review_engine.command([helper(), "check"], root)
    destination = base(root)
    destination.parent.mkdir(mode=0o700, exist_ok=True)
    with (destination.parent / "setup.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.25)
        if prepared(destination):
            return
        for abandoned in destination.parent.glob("setup-*"):
            shutil.rmtree(abandoned)
        await build_base(root, destination, lock)


async def build_base(root, destination, lock):
    image = await archive(root, architecture())
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix="setup-") as tmp:
        working = Path(tmp)
        out = working / "base"
        out.mkdir(mode=0o700)
        await review_engine.command(["/usr/bin/tar", "-xf", image, "-C", out, "disk.raw"], root, seconds=600)
        with (out / "disk.raw").open("r+b") as disk:
            disk.truncate(10 * 1024**3)
        iso = await seed(root, out)
        vm = Machine(root, out, out)
        try:
            await vm.boot(iso, lease=lock)
            await vm.provisioning()
            # Verify a disposable copy so the cached disk ends with the guest's
            # own clean shutdown, even if setup is interrupted during this boot.
            probe = working / "probe"
            probe.mkdir(mode=0o700)
            for name in ("disk.raw", "efi"):
                await review_engine.command(["/bin/cp", "-c", out / name, probe / name], root, seconds=180)
            vm = Machine(root, probe, out)
            await vm.boot(lease=lock)
            await vm.ready()
        finally:
            await vm.close()
        for name in ("host", "host.pub", "id.pub", "seed.iso", "boot.log"):
            (out / name).unlink()
        shutil.rmtree(out / "seed")
        if destination.exists():
            shutil.rmtree(destination)  # Partial generations are never selected for review.
        out.rename(destination)
