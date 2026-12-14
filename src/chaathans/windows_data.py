"""Copy a legacy workspace out of Squirrel's replaceable installation directory."""

import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from .store import lock_workspace


def check_path(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError(f"Cannot migrate a linked workspace path: {path}")


def migrate(local):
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

    with lock.open("a+b") as handle:
        try:
            lock_workspace(handle)
        except OSError as exc:
            raise RuntimeError("Close the other Chaathans host and try again.") from exc
        if (current / database.name).exists():
            return
        if current.exists():
            check_path(current)
            if any(current.iterdir()):
                raise RuntimeError(f"Refusing to overwrite existing files in {current}.")
        # Stage on the same volume. Keep the original intact, including on
        # interruption, and publish the profile and database together.
        with tempfile.TemporaryDirectory(dir=local, prefix=".chaathans-migration-") as temp:
            stage = Path(temp) / "workspace"
            shutil.copytree(legacy, stage, ignore=ignore)
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(stage / database.name)) as target:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise RuntimeError("The workspace database did not pass its integrity check.")
            if current.exists():
                current.rmdir()  # Only an empty directory can be replaced on Windows.
            stage.rename(current)
