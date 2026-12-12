"""Run a reviewer-selected command in a disposable, offline copy of a pinned PR."""

import asyncio
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
from xml.etree import ElementTree
from uuid import uuid4

from . import experiment_shell, pr_checks
from .github_source import SourceError

CHECK_SECONDS = 180
WINDOWS_RUNNER = "windows-sandbox"
WINDOWS_REQUIRED = "Enable Windows Sandbox and its wsb CLI on Windows 11 24H2 or later to run this check locally."


def _receipt(runner, outcome, detail, *, retryable=False):
    result = {"kind": "check", "title": "Local repository command", "runner": runner,
              "outcome": outcome, "content": detail}
    if retryable:
        result["retryable"] = True
    return result


def _verify_tree(source):
    # Git/archive staging writes regular files. Reject links (including Windows
    # junctions) before copying or exposing any directory to a guest.
    def check(path, *, directory):
        info = path.lstat()
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ordinary = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if reparse or not ordinary:
            raise SourceError("Only a staged repository of regular files can be checked.")

    def failed(error):
        raise error

    check(source, directory=True)
    for root, dirs, files in os.walk(source, onerror=failed, followlinks=False):
        for name in dirs:
            check(Path(root) / name, directory=True)
        for name in files:
            check(Path(root) / name, directory=False)


def _copy_writable(source, destination):
    def copy(src, dst):
        shutil.copy(src, dst)
        Path(dst).chmod(Path(dst).stat().st_mode | stat.S_IWUSR)
    shutil.copytree(source, destination, copy_function=copy)


def windows_executable():
    # Never launch wsb.exe from the current checkout or another PATH entry.
    for key, relative in (("SystemRoot", "System32/wsb.exe"), ("LOCALAPPDATA", "Microsoft/WindowsApps/wsb.exe")):
        if base := os.environ.get(key):
            candidate = Path(base) / relative
            if candidate.is_absolute() and candidate.is_file():
                return str(candidate)
    return None


def _windows_config(source, control):
    root = ElementTree.Element("Configuration")
    for tag in ("Networking", "ClipboardRedirection", "AudioInput", "VideoInput", "PrinterRedirection", "vGPU"):
        ElementTree.SubElement(root, tag).text = "Disable"
    ElementTree.SubElement(root, "MemoryInMB").text = "2048"
    folders = ElementTree.SubElement(root, "MappedFolders")
    for path, guest in ((source, r"C:\ChaathansSource"), (control, r"C:\ChaathansControl")):
        item = ElementTree.SubElement(folders, "MappedFolder")
        ElementTree.SubElement(item, "HostFolder").text = str(path)
        ElementTree.SubElement(item, "SandboxFolder").text = guest
        ElementTree.SubElement(item, "ReadOnly").text = "true"
    return ElementTree.tostring(root, encoding="unicode")


# The CLI has no guest stdout. Use explicit result codes from this launcher so
# an infrastructure error (or a CLI that did not wait) cannot count as a pass.
WINDOWS_CHECK = r"""$ErrorActionPreference = 'Stop'
try {
    $spec = Get-Content -LiteralPath 'C:\ChaathansControl\command.json' -Raw -Encoding UTF8 | ConvertFrom-Json
    $work = 'C:\ChaathansWork'
    Copy-Item -LiteralPath 'C:\ChaathansSource' -Destination $work -Recurse
    Get-ChildItem -LiteralPath $work -File -Force -Recurse | ForEach-Object { $_.IsReadOnly = $false }
    Set-Location -LiteralPath $work
    [Environment]::CurrentDirectory = $work
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.WorkingDirectory = $work
    $info.FileName = $spec.file
    $info.Arguments = $spec.arguments
    $p = [Diagnostics.Process]::Start($info)
    $p.WaitForExit()
    if ($p.ExitCode -eq 0) { exit 75 } else { exit 76 }
} catch {
    if ($_.Exception.GetBaseException().NativeErrorCode -eq 2) { exit 77 }
    exit 78
}
"""


async def _wsb(executable, action, instance, *arguments, seconds):
    # The native wsb client controls an OS-owned guest by ID. Only the guest
    # receives the PR. It cannot write to a host result directory or pipe.
    host_env = {key: os.environ[key] for key in ("SystemRoot", "SystemDrive", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP") if key in os.environ}
    process = await asyncio.create_subprocess_exec(
        executable, action, "--id", instance, *arguments, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, env=host_env,
    )
    try:
        return await asyncio.wait_for(process.wait(), timeout=seconds)
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def _windows(source, control, argv):
    executable = windows_executable()
    if not executable:
        return _receipt(WINDOWS_RUNNER, "incomplete", WINDOWS_REQUIRED)
    instance = str(uuid4())
    (control / "check.ps1").write_text(WINDOWS_CHECK, encoding="ascii")
    (control / "command.json").write_text(json.dumps({"file": argv[0], "arguments": subprocess.list2cmdline(argv[1:])}), encoding="utf-8")
    started = False
    try:
        boot = await _wsb(executable, "start", instance, "--config", _windows_config(source, control), seconds=90)
        if boot != 0:
            # WSB is single-instance. Do not reuse or stop someone else's guest.
            busy = (boot & 0xffff) in {170, 183}  # ERROR_BUSY / ERROR_ALREADY_EXISTS
            return _receipt(WINDOWS_RUNNER, "incomplete", "Windows Sandbox is busy." if busy else
                            f"Windows Sandbox could not start (exit {boot}). {WINDOWS_REQUIRED}", retryable=busy)
        started = True
        # No connect or ExistingLogin request. Both need an interactive desktop.
        command = (r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -NonInteractive "
                   r"-ExecutionPolicy Bypass -File C:\ChaathansControl\check.ps1")
        code = await _wsb(executable, "exec", instance, "--run-as", "System", "--command", command, seconds=CHECK_SECONDS)
        if code in {75, 76}:
            return _receipt(WINDOWS_RUNNER, "passed" if code == 75 else "failed",
                            ("Command succeeded." if code == 75 else "Command returned a nonzero exit code.")
                            + " Windows Sandbox reports exit status only.")
        return _receipt(WINDOWS_RUNNER, "incomplete", "The executable is unavailable inside the Windows sandbox." if code == 77 else
                        f"Windows Sandbox did not return a verified check result (exit {code}).")
    except TimeoutError:
        return _receipt(WINDOWS_RUNNER, "incomplete", "The check timed out." if started else "Windows Sandbox did not start in time.",
                        retryable=not started)
    finally:
        # A cancelled or timed-out start can still have created this UUID.
        try:
            stopped = await _wsb(executable, "stop", instance, seconds=30)
            if started and stopped:
                raise SourceError(f"Windows Sandbox could not stop the review instance {instance} (exit {stopped}).")
        except (OSError, TimeoutError) as exc:
            raise SourceError(f"Could not confirm the review sandbox {instance} stopped.") from exc


def valid_command(argv):
    return (isinstance(argv, list) and bool(argv) and all(isinstance(arg, str) and "\0" not in arg for arg in argv)
            and bool(argv[0].strip()) and len(shlex.join(argv).encode("utf-8", "surrogatepass")) <= 12000)


async def run(source: Path, scratch: Path, argv: list[str]):
    """Run a local check against immutable, host-staged regular files. Scratch must be new."""
    runner = {"darwin": "seatbelt", "linux": "bubblewrap", "win32": WINDOWS_RUNNER}.get(sys.platform, "unavailable")
    if not valid_command(argv):
        return _receipt(runner, "incomplete", "Supply a command and its literal arguments, up to 12,000 bytes.")
    if source.resolve().is_relative_to(scratch.resolve()) or scratch.resolve().is_relative_to(source.resolve()):
        return _receipt(runner, "incomplete", "The check requires separate staging and scratch directories.")
    try:
        await asyncio.to_thread(_verify_tree, source)
        scratch.mkdir(mode=0o700)
        if sys.platform == "win32":
            return await _windows(source, scratch, argv)
        if not await asyncio.to_thread(experiment_shell.supported):
            return _receipt(runner, "incomplete", "The native sandbox is unavailable. "
                            "Local commands require macOS Seatbelt or Linux Bubblewrap with private namespaces.")
        work = scratch.resolve() / "workspace"
        await asyncio.to_thread(_copy_writable, source, work)
        version_file = source / ".python-version"
        options = {}
        if sys.platform == "darwin" and version_file.is_file() and version_file.stat().st_size <= 32:
            options["python_version"] = version_file.read_bytes().decode("ascii", "replace").strip()
        result = await experiment_shell.run(work, scratch.resolve(), source.resolve(), "exec " + shlex.join(argv),
                                            timeout_seconds=CHECK_SECONDS, **options)
        code = result["exit_code"]
        output = pr_checks.redacted(result["output"].replace(str(work), ".").encode("utf-8"))
        if result["timed_out"]:
            outcome, status = "incomplete", "Command timed out."
        elif code in {126, 127}:
            outcome, status = "incomplete", "The requested executable or a dependency could not run."
        elif (code and argv[:2] == ["uv", "run"] and
              ("Network connectivity is disabled" in output and "wasn't found in the cache" in output
               or "No interpreter found for Python" in output)):
            outcome, status = "incomplete", "uv could not start the command with the offline interpreter and dependencies."
        elif code == 125 or output.startswith(("sandbox-exec: sandbox_apply:", "bwrap:")):
            outcome, status = "incomplete", "The OS sandbox could not start the check."
        else:
            outcome, status = ("passed" if code == 0 else "failed"), f"Command exited with status {code}."
        return _receipt(runner, outcome, f"{status}\n{output}".strip())
    except (OSError, SourceError, ValueError) as exc:
        return _receipt(runner, "incomplete", str(exc) or type(exc).__name__)
