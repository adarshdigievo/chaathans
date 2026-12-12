"""Select and prepare the host platform’s isolated Linux review workspace."""
import asyncio
from contextlib import suppress
import hashlib
import io
import json
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import tempfile
from pathlib import Path

from urllib.request import urlopen

from .pr_checks import RunnerUnavailable, docker_command

ASSETS = Path(__file__).with_name("review_image")
FILES = ("Dockerfile", "gateway.py", "guest.py", "install.py")
LIMA_VERSION = "2.3.1"
LIMA_HASHES = {
    "Linux-aarch64": "95860913c46c8e6be92c56fa12e878fd81d37f072edae4456bde10433146e1fc",
    "Linux-x86_64": "7689effbf7725295236084c620d8f6c53e3a5a8d262f14c92fd2e19459e51f13",
}
DEBIAN_HASHES = {
    "amd64": "f5bb8e84eb2b99de53f38b2cfaad68364bdcebace3007235c367678f03b628d18b09fc20ee214c25c85a6f3e6eb4cdb68fce9978337e8939ca1f35d76ecf8407",
    "arm64": "8254d49dc756d25f7b0f4cf867eeef535882603734e8db258670da42e29cc58dc0c0b72792ae4be26a64aa75d9be80c608cba7e5928822f36394ea2b5ae7a050",
}


def lima_home(root):
    # Lima resolves symlinks before checking UNIX_PATH_MAX. Choose a short
    # physical home for long profiles, including Application Support on macOS.
    directory = (root / "instances").resolve()
    suffix = "review/ssh.sock.1234567890123456"
    if os.name != "posix" or len(os.fsencode(directory / suffix)) < 104:
        return directory
    key = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
    cache = Path.home().resolve() / ".chaathans-vms" / key
    if len(os.fsencode(cache / suffix)) < 104:
        return cache
    return Path("/var/tmp").resolve() / f"chaathans-vms-{os.getuid()}" / key


def prepare_lima_home(root):
    directory = lima_home(root)
    if directory.parent != root.resolve():
        directory.parent.mkdir(mode=0o700, exist_ok=True)
        info = directory.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise RunnerUnavailable("The private VM cache directory has unsafe permissions.")
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def environment(root):
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "HOME", "USER", "TMPDIR", "SystemRoot", "USERPROFILE", "LOCALAPPDATA", "TEMP", "TMP", "PATHEXT",
    }}
    env.update(LIMA_HOME=str(lima_home(root)), DOCKER_CONFIG=str(root / "docker-config"))
    return env


async def command(argv, root, *, data=None, input_file=None, seconds=90, max_bytes=1024 * 1024, check=True):
    """Bound output even if a repository program emits indefinitely."""
    stdin = asyncio.subprocess.PIPE if data is not None else input_file
    proc = await asyncio.create_subprocess_exec(*map(str, argv), env=environment(root),
        stdin=stdin if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    async def write():
        if data is not None:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                proc.stdin.close()
    async def collect():
        output = bytearray()
        truncated = False
        while chunk := await proc.stdout.read(65536):
            room = max_bytes - len(output)
            output.extend(chunk[:room])
            truncated |= len(chunk) > room
        return bytes(output), truncated
    try:
        async with asyncio.timeout(seconds):
            _, (out, truncated) = await asyncio.gather(write(), collect())
            code = await proc.wait()
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.communicate()
    if check and (code or truncated):
        raise RunnerUnavailable(out[-1400:].decode(errors="replace") if code else "Worker output exceeded its limit.")
    return code, out, truncated


def image_key():
    hash_ = hashlib.sha256()
    for name in FILES:
        hash_.update((ASSETS / name).read_bytes())
    return hash_.hexdigest()[:24]


def status(root):
    try:
        value = json.loads((root / "enabled.json").read_text())
        if sys.platform == "darwin" and value["engine"] in ("apple", "local", "managed"):
            from . import review_apple
            prepared = (value["engine"] == "apple" and value["version"] == review_apple.version()
                        and review_apple.prepared(review_apple.base(root)))
            return {"state": "ready" if prepared else "update", "engine": "apple"}
        if value["version"] == image_key() and value["engine"] in ("local", "managed"):
            return {"state": "ready", "engine": value["engine"]}
        return {"state": "update", "engine": value["engine"]} if value["engine"] in ("local", "managed") else {"state": "off"}
    except (OSError, ValueError, KeyError, TypeError):
        return {"state": "off"}


def lima(root):
    return str(root / "lima" / "bin" / "limactl")


def docker(root, engine):
    if engine == "local":
        return docker_command()
    return [lima(root), "shell", "--workdir=/tmp", "review", "sudo", "-n", "docker"]


def install_lima(root):
    executable = Path(lima(root))
    if executable.is_file():
        return
    destination = executable.parents[1]
    arch = platform.machine()
    target = f"{platform.system()}-{arch}"
    if target not in LIMA_HASHES:
        raise RunnerUnavailable("Install and start a local Docker engine using Linux containers, then retry setup.")
    url = f"https://github.com/lima-vm/lima/releases/download/v{LIMA_VERSION}/lima-{LIMA_VERSION}-{target}.tar.gz"
    checksum = LIMA_HASHES[target]
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        archive = Path(tmp) / "lima.tar"
        digest = hashlib.sha256()
        with urlopen(url, timeout=120) as response, archive.open("wb") as out:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != checksum:
            raise RunnerUnavailable("The Lima download failed its checksum. Retry setup.")
        directory = Path(tmp) / "unpacked"
        with tarfile.open(archive, "r:*") as stream:
            stream.extractall(directory, filter="data")
        directory.rename(destination)


async def managed(root):
    if sys.platform == "linux":
        arch = "aarch64" if platform.machine() == "aarch64" else "x86_64"
        if not shutil.which(f"qemu-system-{arch}"):
            raise RunnerUnavailable("Start a local Docker engine, or install the QEMU system package for this CPU and retry setup.")
    instances = prepare_lima_home(root)
    await asyncio.to_thread(install_lima, root)
    arch = "arm64" if platform.machine() in ("arm64", "aarch64") else "amd64"
    release = "20261130-2678"
    config = root / "review.yaml"
    config.write_text(json.dumps({
        "vmType": "qemu",
        "images": [{"location": f"https://cloud.debian.org/images/cloud/trixie/{release}/debian-13-genericcloud-{arch}-{release}.qcow2",
                    "digest": "sha512:" + DEBIAN_HASHES[arch]}],
        "mounts": [], "ssh": {"forwardAgent": False}, "portForwards": [
            {"guestIP": "0.0.0.0", "guestIPMustBeZero": False, "proto": "any", "ignore": True}],
        "containerd": {"system": False, "user": False}, "cpus": 4, "memory": "5GiB", "disk": "24GiB",
        "provision": [{"mode": "system", "script": "#!/bin/sh\nset -eu\napt-get update\nDEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-cli\nsystemctl enable --now docker\n"}],
    }))
    existing = (instances / "review" / "lima.yaml").is_file()
    args = ["review"] if existing else ["--name=review", str(config)]
    await command([lima(root), "start", "--tty=false", *args], root, seconds=1200)


async def setup(root, mode="auto"):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform == "darwin":
        from . import review_apple
        await review_apple.setup(root)
        return enable(root, {"version": review_apple.version(), "engine": "apple"})
    (root / "docker-config").mkdir(exist_ok=True, mode=0o700)
    try:
        cli = docker_command()
        if mode == "managed":
            raise RunnerUnavailable("Managed Linux selected")
        _, output, _ = await command([*cli, "info", "--format", "{{.OSType}}"], root, seconds=10)
        if output.strip() != b"linux":
            raise RunnerUnavailable("Switch the Docker engine to Linux containers.")
        engine = "local"
    except (OSError, TimeoutError, RunnerUnavailable):
        if os.name == "nt" or mode == "local":
            raise RunnerUnavailable("Start a local Linux container engine and retry setup.") from None
        await managed(root)
        engine = "managed"
        cli = docker(root, engine)
    context = io.BytesIO()
    with tarfile.open(fileobj=context, mode="w:gz", format=tarfile.GNU_FORMAT) as archive:
        for name in FILES:
            blob = (ASSETS / name).read_bytes()
            entry = tarfile.TarInfo(name)
            entry.mode, entry.size = 0o644, len(blob)
            archive.addfile(entry, io.BytesIO(blob))
    version = image_key()
    tag = "chaathans-review:" + version
    inspect = [*cli, "image", "inspect", "--format", "{{.Id}}", tag]
    missing, raw, _ = await command(inspect, root, check=False)
    if missing:
        await command([*cli, "build", "--quiet", "-t", tag, "-"], root, data=context.getvalue(), seconds=1800)
        _, raw, _ = await command(inspect, root)
    image = raw.decode().strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise RunnerUnavailable("The container engine returned an invalid image ID.")
    await command([*cli, "run", "--rm", "-i", "--network=none", "--cap-drop=ALL", "--read-only",
                   "--tmpfs=/home/reviewer:rw,exec,uid=1000,gid=1000,size=768m", "--tmpfs=/tmp:rw,exec,mode=1777,size=128m", image,
                   "sh", "-ec", "python -I /opt/chaathans/guest.py export && copilot --version"], root, data=b"{}")
    return enable(root, {"version": version, "engine": engine, "image": image})


def enable(root, config):
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as out:
        json.dump(config, out)
    os.replace(out.name, root / "enabled.json")
    return status(root)


async def ensure_running(root, cli):
    if cli[0] == lima(root):
        if not Path(cli[0]).is_file():
            await asyncio.to_thread(install_lima, root)
        await command([lima(root), "start", "--tty=false", "review"], root, seconds=240)


async def stop_managed(root):
    if not (lima_home(root) / "review" / "ha.pid").is_file():
        return
    # Only the profile's private Lima instance is ours to shut down.
    binary = Path(lima(root))
    legacy = root / "lima-ventura" / "bin" / "limactl"
    if sys.platform == "darwin" and legacy.is_file():
        binary = legacy
    if binary.is_file():
        with suppress(OSError, TimeoutError):
            await command([binary, "stop", "review"], root, seconds=30, check=False)


def configured(root):
    if status(root)["state"] != "ready":
        raise RunnerUnavailable("Set up the isolated review workspace in Settings.")
    config = json.loads((root / "enabled.json").read_bytes())
    return docker(root, config["engine"]), config["image"]
