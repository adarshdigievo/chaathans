"""A credential-free, offline command in a host-created experiment workspace."""
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile

from . import acp_toolchains, custom_adapters, experiment_workspace
from .github_source import SourceError

MAX_COMMAND_SECONDS = 15 * 60
TOOL_TIMEOUT_SECONDS = 2 * MAX_COMMAND_SECONDS + 30  # A paired check runs the same command twice.
OUTPUT_LIMIT = 32 * 1024
MAX_BYTES = 256 * 1024 * 1024
MAX_ENTRIES = 20000

# The writable source and scratch directories are the only host data granted
# to the shell. The sandbox follows child processes. Leaving its process group
# would defeat cancellation, so session and group creation are denied too.
MAC_POLICY = """(version 1)(deny default)
(import "dyld-support.sb")
(allow process-exec process-fork)
(deny syscall-unix (syscall-number SYS_setsid SYS_setpgid))
(allow signal (target same-sandbox))
(allow process-info* (target self))
(allow sysctl-read (sysctl-name-regex #"^hw\\.") (sysctl-name-regex #"^kern\\.(os|argmax|max)")
                   (sysctl-name "kern.usrstack64") (sysctl-name "kern.hostname") (sysctl-name "kern.version"))
(allow file-read* file-map-executable
    (subpath "/System/Library") (subpath "/usr/lib") (subpath "/usr/bin") (subpath "/bin")
    (subpath "/usr/share/locale") (subpath "/Library/Developer/CommandLineTools")
    (literal "/private/var/select/sh") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
(allow file-write-data (literal "/dev/null"))
(allow file-read* file-write* file-map-executable (subpath (param "WORK")) (subpath (param "SCRATCH")))
"""

# Apply hard limits before the shell reads the user's command. Platform shells
# use different switches for RLIMIT_NPROC (bash -u, dash -p).
LIMITS = """umask 077
if ulimit -u >/dev/null 2>&1; then ulimit -u "$4"; else ulimit -p "$4"; fi || exit 125
ulimit -c 0 && ulimit -f 131072 && ulimit -n 128 && ulimit -t "$1" || exit 125
exec "$3" -c "$2" """


def _process_limit():
    # NPROC is per real uid, not per process group. Leave room for a normal
    # test pool above jobs that are already running under the owner's account.
    import resource

    command = "/bin/ps" if Path("/bin/ps").is_file() else "/usr/bin/ps"
    try:
        listing = subprocess.run([command, "-U", str(os.getuid()), "-o", "pid="],
                                 env={"PATH": os.defpath, "LC_ALL":"C"}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=2)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SourceError("Cannot establish the sandbox process limit on this host.") from exc
    current = sum(line.strip().isdigit() for line in listing.stdout.splitlines())
    soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
    return min([current + 64, *[n for n in (soft, hard) if n != resource.RLIM_INFINITY]])


def supported():
    return custom_adapters.platform_runner() is not None


def _check_tree(root, *, before_launch=True):
    """Do not bind an existing device, shared socket or inode linked to the host."""
    links = {}
    total = count = 0

    def failed(error):
        if before_launch or not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            raise error

    for _, directories, files, fd in os.fwalk(root, onerror=failed, follow_symlinks=False):
        count += len(files) + len(directories)
        if count > MAX_ENTRIES:
            raise SourceError("The experiment exceeded its file count limit.")
        for name in files:
            try:
                item = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue  # Concurrent test workers can clear temporary files.
            if stat.S_ISLNK(item.st_mode):
                continue  # The kernel still checks the target against the sandbox.
            if not stat.S_ISREG(item.st_mode):
                if before_launch:
                    raise SourceError("The private workspace contains a device, socket or pipe.")
                continue
            total += item.st_size
            if total > MAX_BYTES:
                raise SourceError("The experiment exceeded its workspace size limit.")
            if before_launch and item.st_nlink > 1:
                key = (item.st_dev, item.st_ino, item.st_nlink)
                links[key] = links.get(key, 0) + 1
    if any(count != key[2] for key, count in links.items()):
        raise SourceError("A private workspace file has a link outside the workspace.")


def _mac_command(runner, work, private, scratch, env, python_version=None):
    # Discover installed tools from a new empty directory, never a repository
    # .venv, startup file, wrapper, or package manager configuration.
    tool_env, grants = acp_toolchains.foreground_tools(private, private, scratch=scratch, python_version=python_version)
    env.update(tool_env)
    # Apple's Ruby loads its system default gem specifications at process startup.
    # Grant just those directories; installed user gems and their configs stay private.
    env.setdefault("GEM_HOME", str(scratch / "gems"))
    env.setdefault("GEM_PATH", env["GEM_HOME"])
    for defaults in Path("/Library/Ruby/Gems").glob("*/specifications/default"):
        if defaults.is_dir() and defaults.resolve() == defaults and defaults.stat().st_uid == 0:
            grants[defaults] = "read"
    command_line_tools = Path("/Library/Developer/CommandLineTools")
    if command_line_tools.is_dir():
        # /usr/bin/git and clang are xcode-select shims. Use the installed
        # toolchain directly instead of querying the owner's Xcode selection.
        env["PATH"] = f"{private / 'tool-bin'}:{command_line_tools / 'usr/bin'}:/usr/bin:/bin"
        env["DEVELOPER_DIR"] = str(command_line_tools)
        sdk = command_line_tools / "SDKs/MacOSX.sdk"
        if sdk.is_dir():
            env["SDKROOT"] = str(sdk)
    env["TMPDIR"] = str(scratch)
    params = ["-D", "WORK=" + str(work), "-D", "SCRATCH=" + str(scratch)]
    policy = MAC_POLICY
    # Only stat the directories leading to these paths; never list their siblings.
    parents = set(work.parents) | set(scratch.parents) | set(command_line_tools.parents) | {Path("/usr"), Path("/System")}
    protected = []
    for i, (path, mode) in enumerate(grants.items()):
        if mode == "write":
            continue
        parents.update(path.parents)
        key = f"TOOL{i}"
        params += ["-D", key + "=" + str(path)]
        scope = "subpath" if path.is_dir() or mode == "deny" else "literal"
        target = f'({scope} (param "{key}"))'
        if mode == "deny":
            protected.append(f"(deny file-read* file-map-executable {target})")
        else:
            policy += f"(allow file-read* file-map-executable {target})\n"
    for i, path in enumerate(sorted(parents)):
        key = f"DIR{i}"
        params += ["-D", key + "=" + str(path)]
        policy += f'(allow file-read-metadata (literal (param "{key}")))\n'
    policy += "\n".join(protected)
    return [runner, *params, "-p", policy], "/bin/bash"


def _linux_tool_aliases(directory, system_dirs):
    """Recreate executable aliases into existing mounts without binding the host's /etc."""
    try:
        aliases = sorted(directory.iterdir())
    except OSError:
        return []
    links = []
    for alias in aliases:
        if not alias.is_symlink():
            continue
        try:
            target = alias.resolve(strict=True)
            if not any(target.is_relative_to(root) for root in system_dirs):
                continue
            mode = target.stat().st_mode
        except (OSError, RuntimeError):
            continue
        if stat.S_ISREG(mode) and mode & 0o111:
            links.append((target, alias))
    return links


def _linux_command(runner, work, env):
    argv = [runner, "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--dev", "/dev", "--proc", "/proc", "--size", str(MAX_BYTES), "--tmpfs", "/tmp"]
    system_dirs = [Path(path) for path in ("/usr/bin", "/usr/include", "/usr/lib", "/usr/lib64", "/usr/libexec",
                                           "/usr/share", "/bin", "/lib", "/lib64") if Path(path).is_dir()]
    for path in system_dirs:
        argv += ["--ro-bind", str(path), str(path)]
    for target, alias in _linux_tool_aliases(Path("/etc/alternatives"), system_dirs):
        argv += ["--symlink", str(target), str(alias)]
    # Desktop ships Node beside the host service. A packaged install can run JS
    # tests even when the distribution has no system Node. Expose one binary.
    desktop_node = Path(os.environ.get("CHAATHANS_NODE", ""))
    if (desktop_node.is_absolute() and desktop_node.name == "node" and desktop_node.is_file()
            and desktop_node.with_name("chaathans-service").is_file()):
        argv += ["--ro-bind", str(desktop_node.resolve()), "/chaathans-bin/node"]
        env["PATH"] += ":/chaathans-bin"
    argv += ["--bind", str(work), str(work), "--remount-ro", "/", "--chdir", str(work), "--"]
    return argv, "/bin/sh"


async def run(work, directory, project, command, *, timeout_seconds=60, python_version=None, subdirectory=None):
    if (not isinstance(command, str) or not command.strip() or "\x00" in command
            or len(command.encode("utf-8", errors="surrogatepass")) > 12000
            or type(timeout_seconds) is not int or not 1 <= timeout_seconds <= MAX_COMMAND_SECONDS):
        raise SourceError(f"Use a command of up to 12,000 bytes and a timeout from 1 to {MAX_COMMAND_SECONDS} seconds.")
    runner = await asyncio.to_thread(custom_adapters.platform_runner)
    if not runner:
        raise SourceError("Isolated commands require macOS sandbox-exec or Linux Bubblewrap with private namespaces.")
    if not experiment_workspace.private_workspace(work, directory, project):
        raise SourceError("This command requires a verified private experiment workspace.")
    root = Path(work).resolve(strict=True)
    if subdirectory is not None:
        from .acp_workspace import source_path
        if not isinstance(subdirectory, str) or not source_path(subdirectory):
            raise SourceError("Choose a directory inside this workspace.")
        selected = root / subdirectory
        if selected.resolve() != selected or not selected.is_dir() or not selected.is_relative_to(root):
            raise SourceError("Choose an existing workspace directory without links.")
        root = selected
    try:
        await asyncio.to_thread(_check_tree, root)
        with tempfile.TemporaryDirectory(prefix="command-", dir=Path(directory)) as temporary:
            private = Path(temporary)
            scratch = private / "scratch"
            scratch.mkdir(mode=0o700)
            home = str(scratch) if sys.platform == "darwin" else "/tmp"
            env = {"HOME": home, "TMPDIR": home, "PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C",
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
                   "GIT_TERMINAL_PROMPT": "0", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
                   "PYTHONPYCACHEPREFIX": home + "/pycache", "UV_OFFLINE": "1"}
            if sys.platform == "darwin":
                argv, shell = await asyncio.to_thread(_mac_command, runner, root, private, scratch, env, python_version)
            else:
                argv, shell = await asyncio.to_thread(_linux_command, runner, root, env)
            process_limit = await asyncio.to_thread(_process_limit)
            result = await _execute([*argv, shell, "-c", LIMITS, "experiment", str(timeout_seconds), command,
                                     shell, str(process_limit)], root, scratch, env, timeout_seconds)
            await asyncio.to_thread(_check_tree, root, before_launch=False)
            return result
    except (OSError, UnicodeError) as exc:
        raise SourceError("The isolated command could not start or its workspace became unavailable.") from exc


def _stop_group(pid):
    # Freeze the group first. A shell woken by a dying child can otherwise
    # begin the next command while the kernel is still delivering SIGKILL.
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGSTOP)
        os.killpg(pid, signal.SIGKILL)


async def _execute(argv, work, scratch, env, timeout):
    launch = asyncio.create_task(asyncio.create_subprocess_exec(*argv, cwd=work, env=env, start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT))
    try:
        process = await asyncio.shield(launch)
    except asyncio.CancelledError:
        # A child can already be running while asyncio connects its pipes.
        process = await launch
        _stop_group(process.pid)
        await process.communicate()
        raise
    output = bytearray()
    truncated = timed_out = False

    async def collect():
        nonlocal truncated
        while chunk := await process.stdout.read(32768):
            space = OUTPUT_LIMIT - len(output)
            output.extend(chunk[:space])
            truncated |= len(chunk) > space
        await process.wait()

    async def supervise_space():
        while True:
            await asyncio.sleep(.5)
            for path in (work, scratch):
                await asyncio.to_thread(_check_tree, path, before_launch=False)

    readers = [asyncio.create_task(collect()), asyncio.create_task(supervise_space())]
    try:
        async with asyncio.timeout(timeout):
            done, _ = await asyncio.wait(readers, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
    except TimeoutError:
        timed_out = True
    finally:
        # Children can outlive the shell even on a successful command.
        _stop_group(process.pid)
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await process.communicate()
    return {"exit_code": process.returncode, "timed_out": timed_out, "truncated": truncated,
            "output": output.decode("utf-8", errors="replace")}
