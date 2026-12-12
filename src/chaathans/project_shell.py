"""Native desktop terminal worker. Control frames arrive only on a private stdin pipe."""

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

MAX_FRAME = 256 * 1024
MIN_COLS, MAX_COLS = 2, 500
MIN_ROWS, MAX_ROWS = 1, 250
PRIVATE_PROMPT = "Enter credential (input hidden): "


def dimensions(cols, rows):
    if not (
        type(cols) is int and MIN_COLS <= cols <= MAX_COLS
        and type(rows) is int and MIN_ROWS <= rows <= MAX_ROWS
    ):
        raise ValueError("Invalid terminal size.")
    return cols, rows


def shell_environment(*, provider_profiles=False):
    allowed = {
        "HOME", "USER", "LOGNAME", "SHELL", "PATH", "LANG", "LANGUAGE", "TMPDIR", "TMP", "TEMP",
        "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "USERNAME", "APPDATA",
        "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PATHEXT",
        "HOMEDRIVE", "HOMEPATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
        "SSH_AUTH_SOCK", "DISPLAY", "WAYLAND_DISPLAY", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS",
    }
    if provider_profiles:
        allowed.update({"CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME", "GH_CONFIG_DIR"})
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed or key.startswith("LC_")}
    env.update(TERM="xterm-256color", COLORTERM="truecolor", TERM_PROGRAM="Chaathans")
    return env


class PosixTerminal:
    def __init__(self, directory, cols, rows, env, argv=None, *, private_input=False):
        import pwd
        from ptyprocess import PtyProcess

        if argv is None:
            shell = env.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
            if not os.path.isabs(shell) or not os.access(shell, os.X_OK):
                shell = "/bin/sh"
            argv = [shell, "-i"]
        self.process = PtyProcess.spawn(
            argv, cwd=str(directory), env=env, dimensions=(rows, cols), echo=not private_input
        )

    def read(self):
        return self.process.read(16384)

    def write(self, text):
        self.process.write(text.encode("utf-8"))

    def resize(self, cols, rows):
        self.process.setwinsize(rows, cols)

    def close(self):
        proc = self.process
        # Job control can place background commands in separate process groups.
        # ps supplies only numeric PIDs. The kernel session ID identifies this PTY.
        members = {proc.pid}
        try:
            result = subprocess.run(
                ["/bin/ps", "-ax", "-o", "pid="], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1.0,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, check=True,
            )
            for item in result.stdout.split():
                if item.isdigit():
                    pid = int(item)
                    with contextlib.suppress(OSError):
                        if os.getsid(pid) == proc.pid:
                            members.add(pid)
        except (subprocess.SubprocessError, OSError):
            with contextlib.suppress(OSError):
                group = os.tcgetpgrp(proc.fd)
                if group > 0 and os.getsid(group) == proc.pid:
                    os.killpg(group, signal.SIGHUP)

        def signal_members(sig):
            for pid in members:
                with contextlib.suppress(OSError):
                    if os.getsid(pid) == proc.pid:
                        os.kill(pid, sig)

        signal_members(signal.SIGHUP)
        try:
            proc.close(force=True)
        finally:
            signal_members(signal.SIGKILL)
        if proc.exitstatus is not None:
            return proc.exitstatus
        return 128 + proc.signalstatus if proc.signalstatus is not None else 1


class WindowsTerminal:
    def __init__(self, directory, cols, rows, env, argv=None, *, private_input=False):
        from winpty import PTY

        if argv is None:
            system = Path(os.environ["SystemRoot"]) / "System32"
            powershell = system / "WindowsPowerShell/v1.0/powershell.exe"
            argv = [str(powershell if powershell.is_file() else system / "cmd.exe")]
        self.process = PTY(cols, rows)
        # The raw ConPTY interface uses private handles. The higher-level
        # PtyProcess wrapper adds a loopback socket that is unnecessary here.
        environment = "\0".join(f"{k}={v}" for k, v in sorted(env.items())) + "\0"
        # pywinpty expects only the arguments in cmdline, prefixed by a space.
        options = {"cmdline": " " + subprocess.list2cmdline(argv[1:])} if len(argv) > 1 else {}
        # PyInstaller changes this worker's DLL search path. Do not pass its
        # private runtime libraries to PowerShell or other system programs.
        bundle = getattr(sys, "_MEIPASS", None) if os.name == "nt" else None
        if bundle:
            import ctypes

            set_directory = ctypes.WinDLL("kernel32", use_last_error=True).SetDllDirectoryW
            if not set_directory(None):
                raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.process.spawn(argv[0], cwd=str(directory), env=environment, **options)
        finally:
            if bundle and not set_directory(bundle):
                raise ctypes.WinError(ctypes.get_last_error())

    def read(self):
        while not self.process.iseof():
            data = self.process.read(blocking=True)
            if data:
                return data.encode("utf-8")
            time.sleep(0.01)
        return b""

    def write(self, text):
        self.process.write(text)

    def resize(self, cols, rows):
        self.process.set_size(cols, rows)

    def close(self):
        with contextlib.suppress(Exception):
            self.process.cancel_io()
        if self.process.isalive():
            taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
            subprocess.run(
                [str(taskkill), "/PID", str(self.process.pid), "/T", "/F"],
                timeout=2, check=False, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        code = self.process.get_exitstatus()
        return code if isinstance(code, int) else 1


def run(directory, cols, rows, *, argv=None, private_input=False, report_failure=False):
    selected = Path(directory)
    directory = selected.resolve(strict=True)
    if selected != directory or not directory.is_dir() or sys.stdin.isatty():
        raise ValueError("Choose an existing project in the desktop app.")
    cols, rows = dimensions(cols, rows)
    terminal = (WindowsTerminal if os.name == "nt" else PosixTerminal)(
        directory, cols, rows, shell_environment(provider_profiles=argv is not None), argv,
        private_input=private_input,
    )
    stop = threading.Event()
    prompt_ready = threading.Event()
    scan = None
    if report_failure and argv is not None and not private_input:
        from .terminal_failures import FailureScan
        scan = FailureScan()
    interactive_input = threading.Event()

    def input_loop():
        try:
            with os.fdopen(os.dup(0), "rb") as stream:
                while not stop.is_set():
                    frame = stream.readline(MAX_FRAME + 1)
                    if not frame or len(frame) > MAX_FRAME or not frame.endswith(b"\n"):
                        break
                    command = json.loads(frame)
                    if command["type"] == "input":
                        value = command["data"]
                        if not isinstance(value, str) or len(value) > 65536:
                            break
                        interactive_input.set()
                        while private_input and not prompt_ready.wait(0.1):
                            if stop.is_set():
                                return
                        terminal.write(value)
                    elif command["type"] == "size":
                        terminal.resize(*dimensions(command["cols"], command["rows"]))
                    else:
                        break
        except (EOFError, OSError, RuntimeError, ValueError, TypeError, KeyError):
            pass
        finally:
            stop.set()

    def output_loop():
        tail = b""
        try:
            while not stop.is_set():
                data = terminal.read()
                if not data:
                    break
                if private_input:
                    # Never relay child output from a credential terminal, even if
                    # a console driver echoes input or a vault backend prints it.
                    prompt = PRIVATE_PROMPT.encode()
                    if not prompt_ready.is_set():
                        tail = tail + data
                        if prompt in tail:
                            prompt_ready.set()
                            os.write(1, prompt)
                        tail = tail[-len(prompt):]
                    continue
                if scan is not None and not interactive_input.is_set():
                    scan.observe(data)
                view = memoryview(data)
                while view:
                    view = view[os.write(1, view):]
        except (EOFError, OSError, RuntimeError):
            pass
        finally:
            stop.set()

    try:
        os.write(2, b"READY\n")
        threading.Thread(target=input_loop, daemon=True).start()
        threading.Thread(target=output_loop, daemon=True).start()
        stop.wait()
    finally:
        status = terminal.close()
    if private_input:
        os.write(1, b"\r\nSaved to the system credential store.\r\n" if status == 0
                 else b"\r\nThe credential was not saved.\r\n")
    elif status and scan is not None and scan.code is not None and not interactive_input.is_set():
        os.write(2, f"{scan.code}\n".encode("ascii"))
    return status
