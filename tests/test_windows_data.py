import os
import sqlite3
import stat
import sys
from contextlib import closing

import pytest

from chaathans import cli
from chaathans.store import Store


def test_migration_waits_for_a_closing_host_and_reclaims_interrupted_copy(tmp_path, monkeypatch):
    from chaathans import windows_data
    old = tmp_path / "Chaathans"
    with closing(Store(old)):
        pass
    abandoned = tmp_path / ".ChaathansData-migration"
    abandoned.mkdir()
    (abandoned / "owner").write_bytes(b"Chaathans workspace migration v1")
    (abandoned / "workspace").mkdir()
    (abandoned / "workspace/Cookies").write_bytes(b"stale")
    (abandoned / "workspace/Cookies").chmod(stat.S_IREAD)
    if os.name == "nt":
        (abandoned / "workspace").chmod(stat.S_IREAD)
    attempts = []
    acquire = windows_data.lock_workspace

    def closing_host(handle):
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionError("closing")
        acquire(handle)

    monkeypatch.setattr(windows_data, "lock_workspace", closing_host)
    migrate(monkeypatch, tmp_path)
    assert len(attempts) == 2 and not abandoned.exists()
    assert not (tmp_path / "ChaathansData/Cookies").exists()


def test_second_launch_waits_for_a_migration_in_progress(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from chaathans import windows_data

    with closing(Store(tmp_path / "Chaathans")):
        pass
    stage = tmp_path / ".ChaathansData-migration"
    stage.mkdir()
    (stage / "owner").write_bytes(b"Chaathans workspace migration v1")
    current = tmp_path / "ChaathansData"
    elapsed = 0

    def wait(_delay):
        nonlocal elapsed
        elapsed += 1
        if elapsed == 5:
            current.mkdir()
            (current / "workspace.sqlite3").write_bytes(b"published by first launch")

    def busy(handle):
        raise PermissionError("migration in progress")

    monkeypatch.setattr(windows_data, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=wait))
    monkeypatch.setattr(windows_data, "lock_workspace", busy)
    windows_data.migrate(tmp_path)
    assert elapsed == 5
    assert (current / "workspace.sqlite3").read_bytes() == b"published by first launch"


def test_migration_retries_after_copying_read_only_git_objects(tmp_path, monkeypatch):
    from chaathans import windows_data

    old = tmp_path / "Chaathans"
    with closing(Store(old)):
        pass
    obj = old / "sessions/chat/.git/objects/aa/blob"
    obj.parent.mkdir(parents=True)
    obj.write_bytes(b"keep")
    obj.chmod(stat.S_IREAD)
    if os.name == "nt":
        # Go's module cache also makes entire subdirectories read-only.
        obj.parent.chmod(stat.S_IREAD)

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", unavailable)
        with pytest.raises(sqlite3.OperationalError, match="disk full"):
            windows_data.migrate(tmp_path)
    assert not (tmp_path / ".ChaathansData-migration").exists()
    windows_data.migrate(tmp_path)
    for path in (obj, tmp_path / "ChaathansData" / obj.relative_to(old)):
        assert path.read_bytes() == b"keep"
        assert not path.stat().st_mode & stat.S_IWRITE
        if os.name == "nt":
            assert path.parent.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY


@pytest.mark.skipif(os.name != "nt", reason="Windows refuses to delete read-only files")
def test_migration_cleanup_never_changes_a_hard_link_target(tmp_path):
    from chaathans import windows_data

    original = tmp_path / "original"
    original.write_bytes(b"untouched")
    stage = tmp_path / "workspace"
    stage.mkdir()
    (stage / "linked").hardlink_to(original)
    original.chmod(stat.S_IREAD)
    try:
        with pytest.raises(PermissionError):
            windows_data.remove_stage(stage)
        assert original.read_bytes() == b"untouched"
        assert not original.stat().st_mode & stat.S_IWRITE
    finally:
        original.chmod(stat.S_IWRITE)


def test_migration_never_clears_unknown_staging_data(tmp_path, monkeypatch):
    with closing(Store(tmp_path / "Chaathans")):
        pass
    stage = tmp_path / ".ChaathansData-migration/workspace"
    stage.mkdir(parents=True)
    (stage / "unrelated").write_bytes(b"keep")
    with pytest.raises(SystemExit):
        migrate(monkeypatch, tmp_path)
    assert (stage / "unrelated").read_bytes() == b"keep"


def test_migration_status_stops_on_error_and_is_opt_in(monkeypatch):
    from chaathans import windows_data
    stopped = []

    def status(done):
        stopped.append(done.wait(2))

    monkeypatch.setattr(windows_data, "show_status", status)
    with windows_data.migration_status(False):
        pass
    assert not stopped
    with pytest.raises(OSError), windows_data.migration_status(True):
        raise OSError("out of space")
    assert stopped == [True]


def migrate(monkeypatch, local):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "argv", ["chaathans", "_migrate-windows-data", str(local)])
    cli.main()


def test_serve_migrates_only_the_default_workspace(tmp_path, monkeypatch):
    old, new = tmp_path / "Chaathans", tmp_path / "ChaathansData"
    with closing(Store(old)):
        pass
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    selected = []

    async def serve(args):
        selected.append(args.data_dir)
        return 0

    def launch(*options):
        monkeypatch.setattr(sys, "argv", ["chaathans", "serve", *options])
        with pytest.raises(SystemExit) as exit:
            cli.main()
        assert exit.value.code == 0

    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setenv("CHAATHANS_DATA_DIR", str(tmp_path / "custom"))
    launch()
    monkeypatch.delenv("CHAATHANS_DATA_DIR")
    launch("--data-dir", str(old))
    assert not new.exists()
    launch()
    assert selected == [tmp_path / "custom", old, new]
    assert (new / "workspace.sqlite3").is_file()


def test_migration_copies_workspace_and_profile_once_without_installer_files(tmp_path, monkeypatch):
    old, new = tmp_path / "Chaathans", tmp_path / "ChaathansData"
    with closing(Store(old)) as store:
        store.set_setting("test", "kept")
    for name in ("artifacts/ab/file", "desktop/composer-drafts/draft", "chat-workspaces/id/file", "backups/db",
                 "Update.exe", "app-1.0.0/Chaathans.exe", "packages/RELEASES"):
        target = old / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(b"original")
    migrate(monkeypatch, tmp_path)
    assert not (new / "Update.exe").exists() and not (new / "app-1.0.0").exists() and not (new / "packages").exists()
    assert (old / "workspace.sqlite3").exists() and (old / "Update.exe").is_file()
    for name in ("artifacts/ab/file", "desktop/composer-drafts/draft", "chat-workspaces/id/file", "backups/db"):
        assert (new / name).read_bytes() == b"original"
    with closing(Store(new)) as store:
        assert store.setting("test", None) == "kept"
        store.set_setting("test", "new")
    migrate(monkeypatch, tmp_path)
    with closing(Store(new)) as store:
        assert store.setting("test", None) == "new"


def test_migration_stops_on_active_host_and_never_publishes_incomplete_data(tmp_path, monkeypatch):
    old, new = tmp_path / "Chaathans", tmp_path / "ChaathansData"
    with closing(Store(old)) as store:
        store.set_setting("test", "kept")
        with pytest.raises(SystemExit) as blocked:
            migrate(monkeypatch, tmp_path)
        assert blocked.value.code == 1
        assert not new.exists()
    import shutil
    (old / "artifacts").mkdir()
    (old / "artifacts/file").write_bytes(b"attachment")
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise OSError("disk full")
        patch.setattr(shutil, "copytree", interrupted)
        with pytest.raises(SystemExit) as failure:
            migrate(patch, tmp_path)
        assert failure.value.code == 1
    assert not new.exists() and (old / "artifacts/file").is_file()
    new.mkdir()
    (new / "unrelated").write_bytes(b"keep")
    with pytest.raises(SystemExit):
        migrate(monkeypatch, tmp_path)
    assert (new / "unrelated").read_bytes() == b"keep" and not (new / "workspace.sqlite3").exists()


def test_migration_keeps_committed_wal_rows_and_refuses_corrupt_input(tmp_path, monkeypatch):
    old, new = tmp_path / "Chaathans", tmp_path / "ChaathansData"
    old.mkdir()
    db = old / "workspace.sqlite3"
    db.write_bytes(b"damaged")
    with pytest.raises(SystemExit) as failure:
        migrate(monkeypatch, tmp_path)
    assert failure.value.code == 1 and not new.exists()
    db.unlink()
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE saved AS SELECT 42 AS value")
        writer.commit()
        migrate(monkeypatch, tmp_path)
    with closing(sqlite3.connect(new / "workspace.sqlite3")) as copy:
        assert copy.execute("SELECT value FROM saved").fetchone() == (42,)


@pytest.mark.skipif(os.name == "nt", reason="Symlinks may require Developer Mode")
def test_migration_does_not_follow_links_outside_the_workspace(tmp_path, monkeypatch):
    old = tmp_path / "Chaathans"
    with closing(Store(old)):
        pass
    (old / "artifacts").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(SystemExit) as error:
        migrate(monkeypatch, tmp_path)
    assert error.value.code == 1 and not (tmp_path / "ChaathansData").exists()
