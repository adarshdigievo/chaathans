"""Copy a legacy workspace out of Squirrel's replaceable installation directory."""

import os
import shutil
import sqlite3
import stat
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, Thread

from .store import lock_workspace


def check_path(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError(f"Cannot migrate a linked workspace path: {path}")
    return info


def remove_stage(stage):
    check_path(stage)

    def retry_removal(function, name, error):
        # copytree preserves the read-only bit on Git objects and Go module
        # directories. Never change permissions through a link or junction.
        if os.name != "nt" or not isinstance(error, PermissionError):
            raise error
        path = Path(name)
        info = check_path(path)
        private_file = function is os.unlink and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        directory = function is os.rmdir and stat.S_ISDIR(info.st_mode)
        if not (private_file or directory) or not info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            raise error
        path.chmod(info.st_mode | stat.S_IWRITE)
        function(path)

    if sys.version_info >= (3, 12):
        shutil.rmtree(stage, onexc=retry_removal)
    else:
        shutil.rmtree(stage, onerror=lambda func, name, exc: retry_removal(func, name, exc[1]))


@contextmanager
def staging_directory(local):
    """Recover an interrupted copy while holding the old host lock."""
    root = local / ".ChaathansData-migration"
    root.mkdir(mode=0o700, exist_ok=True)
    check_path(root)
    marker = root / "owner"
    signature = b"Chaathans workspace migration v1"
    stage = root / "workspace"
    entries = {item.name for item in root.iterdir()}
    if entries:
        if "owner" not in entries or entries - {"owner", "workspace"}:
            raise RuntimeError(f"Unexpected migration files in {root}.")
        check_path(marker)
        if marker.stat().st_size != len(signature) or marker.read_bytes() != signature:
            raise RuntimeError(f"Unknown migration marker in {root}.")
        if "workspace" in entries:
            remove_stage(stage)
    else:
        with marker.open("xb") as stream:
            stream.write(signature)
    try:
        yield stage
    finally:
        if stage.exists():
            remove_stage(stage)
        marker.unlink()
        root.rmdir()


def show_status(done):
    # The profile must be in place before Electron can open any windows.
    # A native STATIC window can run independently of the blocked main process.
    if done.wait(1):
        return
    import ctypes
    from ctypes import wintypes as wt

    ui = ctypes.WinDLL("user32")
    ui.CreateWindowExW.restype = wt.HWND
    ui.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, *([ctypes.c_int] * 4),
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    width, height = 420, 88
    x = (ui.GetSystemMetrics(0) - width) // 2
    y = (ui.GetSystemMetrics(1) - height) // 2
    # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW, WS_POPUP | WS_VISIBLE | WS_BORDER |
    # SS_CENTERIMAGE | SS_CENTER. Never take focus away from the active app.
    handle = ui.CreateWindowExW(0x08000080, "STATIC", "Chaathans is copying your workspace…",
                                0x90800201, x, y, width, height, None, None, None, None)
    if not handle:
        return
    message = wt.MSG()
    try:
        while not done.wait(0.05):
            while ui.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                ui.DispatchMessageW(ctypes.byref(message))
    finally:
        ui.DestroyWindow(wt.HWND(handle))


@contextmanager
def migration_status(enabled):
    if not enabled:
        yield
        return
    done = Event()
    worker = Thread(target=show_status, args=(done,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        done.set()
        worker.join(timeout=1)


def migrate(local, *, show_progress=False):
    legacy, current = local / "Chaathans", local / "ChaathansData"
    database = legacy / "workspace.sqlite3"
    if (current / database.name).exists() or not database.is_file():
        return
    check_path(legacy)
    check_path(database)
    lock = legacy / "host.lock"
    if lock.exists() or lock.is_symlink():
        check_path(lock)

    def ignore(folder, names):
        excluded = set()
        for name in names:
            key = name.casefold()
            if Path(folder) == legacy and (key in {
                "host.lock", ".desktop-host-stopping", "update.exe", "packages", "squirrelsetup.log",
                "workspace.sqlite3", "workspace.sqlite3-shm", "workspace.sqlite3-wal", "workspace.sqlite3-journal",
            } or key.startswith("app-")):
                excluded.add(name)
            else:
                check_path(Path(folder) / name)
        return excluded

    with lock.open("a+b") as handle, migration_status(show_progress):
        started = time.monotonic()
        while True:
            try:
                lock_workspace(handle)
                break
            except OSError as exc:
                # Another launch may still be copying a large workspace. Its
                # atomic rename publishes a complete database before unlocking.
                if (current / database.name).exists():
                    return
                migrating = (local / ".ChaathansData-migration/owner").is_file()
                if time.monotonic() - started >= (120 if migrating else 3):
                    raise RuntimeError("Close the other Chaathans host and try again.") from exc
                time.sleep(0.1)
        if (current / database.name).exists():
            return
        if current.exists():
            check_path(current)
            if any(current.iterdir()):
                raise RuntimeError(f"Refusing to overwrite existing files in {current}.")
        # Stage on the same volume. Keep the original intact, including on
        # interruption, and publish the profile and database together.
        with staging_directory(local) as stage:
            shutil.copytree(legacy, stage, ignore=ignore)
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(stage / database.name)) as target:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("The workspace database did not pass its integrity check.")
            if current.exists():
                current.rmdir()  # Only an empty directory can be replaced on Windows.
            stage.rename(current)
