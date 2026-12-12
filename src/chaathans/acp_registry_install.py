"""Install the distribution selected from the official ACP index into this workspace."""

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from . import agent_runtime
from .project_shell import shell_environment

ARCHIVE_LIMIT = 512 * 1024 * 1024
EXPANDED_LIMIT = 1536 * 1024 * 1024
MAX_FILES = 25000
NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
PYPI_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]*")
SAFE_ENV = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")


def platform_target():
    system = {"win32": "windows", "darwin": "darwin", "linux": "linux"}.get(sys.platform)
    machine = platform.machine().lower()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    musl = system == "linux" and (platform.libc_ver()[0].lower() == "musl"
                                   or bool(list(Path("/lib").glob("ld-musl-*.so.1"))))
    return f"{system}-{arch}" + ("-musl" if musl else "")


def https_url(value):
    if not isinstance(value, str) or len(value) > 4096 or not value.isprintable():
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None and parsed.password is None
    except ValueError:
        return False


class SecureRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not https_url(newurl):
            raise ValueError("The registry download redirected to an insecure address.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_download(url, *, headers=None, timeout=30):
    return build_opener(SecureRedirect()).open(
        Request(url, headers={"User-Agent": "Chaathans ACP Registry", **(headers or {})}), timeout=timeout
    )


def command_path(name):
    return agent_runtime.executable(name + ".cmd" if os.name == "nt" and name == "npm" else name)


def relative_path(value):
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ValueError("The archive contains an invalid path.")
    normalized = value.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or PureWindowsPath(normalized).drive or ".." in path.parts or ":" in normalized:
        raise ValueError("The archive contains a path outside its installation folder.")
    if os.name == "nt" and any(PureWindowsPath(p).is_reserved() or p.endswith((" ", ".")) for p in path.parts):
        raise ValueError("The archive contains an unsupported Windows path.")
    return path


def launch_fields(spec):
    args, env = spec.get("args", []), spec.get("env", {})
    if not isinstance(args, list) or len(args) > 128 or any(
        not isinstance(arg, str) or len(arg) > 8192 or not arg.isprintable() for arg in args
    ):
        raise ValueError("Invalid launch arguments.")
    if not isinstance(env, dict) or len(env) > 128 or any(
        not SAFE_ENV.fullmatch(key) or not isinstance(value, str) or len(value) > 8192 or "\x00" in value
        for key, value in env.items()
    ):
        raise ValueError("Invalid launch environment.")
    return {"args": args, "env": env}


def package_name(kind, spec, version):
    raw = spec.get("package", "")
    if not isinstance(raw, str):
        raise ValueError("Invalid registry package.")
    pattern = NPM_NAME if kind == "npx" else PYPI_NAME
    for suffix in (("@" + version,) if kind == "npx" else ("==" + version, "@" + version)):
        if raw.endswith(suffix):
            raw = raw[:-len(suffix)]
            break
    if not pattern.fullmatch(raw):
        raise ValueError("The registry package does not match the listed version.")
    return raw


def manager_available(kind):
    return bool(command_path("npm") and agent_runtime.node()) if kind == "npx" else bool(command_path("uv"))


def select_distribution(entry, target, *, have_manager=manager_available):
    dist, version = entry.get("distribution"), entry["version"]
    if not isinstance(dist, dict):
        return None, "The registry entry has no distribution."
    reasons = []
    for kind in ("binary", "npx", "uvx"):
        spec = dist.get(kind)
        if kind == "binary" and isinstance(spec, dict):
            spec = spec.get(target)
        if not isinstance(spec, dict):
            continue
        try:
            fields = launch_fields(spec)
            if kind == "binary":
                if not https_url(spec.get("archive")):
                    raise ValueError("Invalid archive URL.")
                cmd = relative_path(spec.get("cmd"))
                if not cmd.parts:
                    raise ValueError("Missing binary command.")
                checksum = spec.get("sha256")
                if checksum is not None and (not isinstance(checksum, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", checksum)):
                    raise ValueError("Invalid archive checksum.")
                return dict(kind=kind, cmd=str(cmd), source=spec["archive"], sha256=checksum, **fields), ""
            package = package_name(kind, spec, version)
            if not have_manager(kind):
                runtime = "Node.js and npm" if kind == "npx" else "uv"
                reasons.append(f"Install {runtime} to connect this agent.")
                continue
            return dict(kind=kind, package=package,
                        source=package + ("@" if kind == "npx" else "==") + version, **fields), ""
        except (ValueError, TypeError) as exc:
            reasons.append(str(exc))
    return None, " ".join(reasons) or "No compatible distribution for this platform."


def fetch_archive(plan, destination):
    digest = hashlib.sha256()
    total = 0
    with open_download(plan["source"]) as remote, destination.open("xb") as out:
        while chunk := remote.read(512 * 1024):
            total += len(chunk)
            if total > ARCHIVE_LIMIT:
                raise ValueError("The agent download exceeds the size limit.")
            out.write(chunk)
            digest.update(chunk)
    if not total or (plan["sha256"] and digest.hexdigest() != plan["sha256"].lower()):
        raise ValueError("The agent archive is empty or failed its SHA-256 integrity check.")


def unpack_archive(archive, root, source, command):
    """Extract regular files and internal links only. Create links after all writes."""
    expanded = 0
    links = []

    def copy_file(name, size, mode, stream):
        nonlocal expanded
        expanded += size
        if size < 0 or expanded > EXPANDED_LIMIT:
            raise ValueError("The unpacked agent exceeds the size limit.")
        path = root / relative_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            shutil.copyfileobj(stream, out, 512 * 1024)
        path.chmod(0o700 if mode & 0o111 else 0o600)

    ext = urlsplit(source).path.lower()
    if ext.endswith(".zip") or zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as package:
            if len(package.infolist()) > MAX_FILES:
                raise ValueError("The agent archive contains too many entries.")
            for item in package.infolist():
                name = relative_path(item.filename)
                mode = item.external_attr >> 16
                if item.is_dir():
                    (root / name).mkdir(parents=True, exist_ok=True)
                elif stat.S_ISLNK(mode):
                    if item.file_size > 4096:
                        raise ValueError("Invalid archive link.")
                    links.append((name, package.read(item).decode(), False))
                elif stat.S_IFMT(mode) in (0, stat.S_IFREG):
                    with package.open(item) as stream:
                        copy_file(item.filename, item.file_size, mode, stream)
                else:
                    raise ValueError("Unsupported file type in archive.")
    elif ext.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2")) or tarfile.is_tarfile(archive):
        with tarfile.open(archive) as package:
            for ordinal, item in enumerate(package, 1):
                if ordinal > MAX_FILES:
                    raise ValueError("The agent archive contains too many entries.")
                name = relative_path(item.name)
                if item.isdir():
                    (root / name).mkdir(parents=True, exist_ok=True)
                elif item.issym() or item.islnk():
                    links.append((name, item.linkname, item.islnk()))
                elif item.isfile():
                    with package.extractfile(item) as stream:
                        copy_file(item.name, item.size, item.mode, stream)
                else:
                    raise ValueError("Unsupported file type in archive.")
    else:
        path = root / relative_path(command)
        path.parent.mkdir(parents=True, exist_ok=True)
        archive.replace(path)
    for name, target, hard in links:
        path = root / name
        if (not target or not target.isprintable() or "\\" in target or ":" in target
                or PurePosixPath(target).is_absolute()):
            raise ValueError("Invalid archive link target.")
        destination = ((root if hard else path.parent) / target).resolve()
        if not destination.is_relative_to(root) or not path.parent.resolve().is_relative_to(root):
            raise ValueError("The archive contains a link outside its installation folder.")
        path.parent.mkdir(parents=True, exist_ok=True)
        if hard:
            os.link(destination, path)
        else:
            path.symlink_to(os.path.relpath(destination, path.parent))
    entry = (root / command).resolve(strict=True)
    if not entry.is_relative_to(root) or not entry.is_file():
        raise ValueError("The archive is missing the listed executable.")
    entry.chmod(0o700)
    return str(entry)


def install_process(argv, cwd, overrides=None):
    env = shell_environment()
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
                "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"):
        if key in os.environ:
            env[key] = os.environ[key]
    if node := agent_runtime.node():
        env["PATH"] = os.pathsep.join([str(Path(node).parent), env.get("PATH", os.defpath)])
    env.update(overrides or {})
    result = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=300, check=False)
    if result.returncode:
        raise ValueError(f"The package installer exited with status {result.returncode}. Check your package manager and network connection.")


def install_npm(plan, directory):
    npm = Path(command_path("npm"))
    node = agent_runtime.node()
    argv = [str(npm)]
    if os.name == "nt":
        script = npm.parent / "node_modules/npm/bin/npm-cli.js"
        if not script.is_file():
            raise ValueError("Install Node.js with npm to connect this agent.")
        argv = [node, str(script)]
    (directory / "package.json").write_text('{"name":"chaathans-acp-install","private":true}', encoding="utf-8")
    install_process([*argv, "install", "--no-audit", "--no-fund", "--save-exact", "--", plan["source"]], directory)
    root = directory / "node_modules" / plan["package"]
    meta = json.loads((root / "package.json").read_text(encoding="utf-8"))
    if meta.get("name") != plan["package"] or meta.get("version") != plan["source"].rsplit("@", 1)[1]:
        raise ValueError("npm did not install the selected package version.")
    bins = meta.get("bin")
    name = plan["package"].rsplit("/", 1)[-1]
    if isinstance(bins, dict):
        bins = next(iter(bins.values())) if len(set(bins.values())) == 1 else bins.get(name)
    entry = (root / relative_path(bins)).resolve(strict=True)
    if not entry.is_relative_to(root) or not entry.is_file():
        raise ValueError("The npm package is missing its CLI entry point.")
    with entry.open("rb") as stream:
        shebang = stream.readline(512).lower()
    if entry.suffix.lower() in (".js", ".cjs", ".mjs") or (shebang.startswith(b"#!") and b"node" in shebang):
        return node, [str(entry)]
    return str(entry), []


def install_uv(plan, directory):
    uv = command_path("uv")
    scripts = directory / "bin"
    install_process([uv, "tool", "install", plan["source"]], directory, {
        "UV_TOOL_DIR": str(directory / "tools"), "UV_TOOL_BIN_DIR": str(scripts),
    })
    entry = scripts / (plan["package"] + (".exe" if os.name == "nt" else ""))
    if not entry.is_file():
        raise ValueError("The Python package is missing the console command named in the registry.")
    return str(entry), []


def prepare(base, entry, plan):
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = Path(tempfile.mkdtemp(prefix=entry["id"] + "-", dir=base)).resolve()
    try:
        if plan["kind"] == "binary":
            archive = directory / "download"
            fetch_archive(plan, archive)
            root = directory / "agent"
            root.mkdir()
            path = unpack_archive(archive, root, plan["source"], plan["cmd"])
            archive.unlink(missing_ok=True)
            prefix = []
        elif plan["kind"] == "npx":
            path, prefix = install_npm(plan, directory)
        else:
            path, prefix = install_uv(plan, directory)
        return dict(path=path, argv=[*prefix, *plan["args"]], env=plan["env"], install_dir=str(directory), connection_id=uuid4().hex,
                    registry_id=entry["id"], name=entry["name"], version=entry["version"],
                    distribution=plan["kind"], source=plan["source"])
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
