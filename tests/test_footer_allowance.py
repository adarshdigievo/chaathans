import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chaathans import acp_allowance, agent_runtime, antigravity_quota, copilot_adapter
from chaathans.acp_allowance import copilot_event, copilot_subscription
from test_core_api import Runtime, client


@pytest.fixture(autouse=True)
def disposable_usage_cache(tmp_path, monkeypatch):
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))


@pytest.mark.parametrize("provider", ["codex", "claude", "copilot"])
def test_native_windows_balance_does_not_authorize_unbound_experiments(provider):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from chaathans import initiative

    now = datetime.now(UTC)
    window = {"name": "weekly", "remaining_percent": 77, "resets_at": now.timestamp() + 3600}
    report = acp_allowance.event(provider, [window], "fixture")
    store = SimpleNamespace(setting=lambda key, default: {provider: report})
    assert initiative.current_windows(store, provider, now) == [window]
    expected = [] if os.name == "nt" and provider in {"codex", "claude"} else [window]
    assert initiative.expiring_windows(store, provider, now) == expected
    window["remaining_percent"] = 0
    assert initiative.exhausted(initiative.current_windows(store, provider, now))


class Quota(Runtime):
    def __init__(self):
        super().__init__()
        self.account = "first"
        self.now = 10_000
        self.reads = []
        self.fail = False
        self.changed = False

    def allowance_identity(self, provider):
        return self.account

    async def provider_allowance(self, provider):
        self.reads.append(provider)
        await asyncio.sleep(0.015)
        if self.changed:
            self.account = "second"
        if self.fail:
            raise OSError("private diagnostic")
        return {
            "provider": provider, "observed_at": self.now, "source": "native account",
            "windows": [{"name": "five_hour", "remaining_percent": 71, "resets_at": self.now + 90}],
        }


@pytest.mark.skipif(os.name != "nt", reason="Windows native import keys")
@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_windows_usage_identity_keeps_old_native_chat_keys(provider):
    from types import SimpleNamespace
    from chaathans.native_history import NativeHistory

    runtime = SimpleNamespace()
    history = NativeHistory(SimpleNamespace(runtime=runtime, store=SimpleNamespace(setting=lambda *_: "salt")))
    old = asyncio.run(history.account({"id": provider}))
    runtime.allowance_identity = lambda _: "new usage key"
    new = asyncio.run(history.account({"id": provider, "allowance_account": "tag"}, refresh=True))
    assert new == old


@pytest.mark.skipif(os.name != "nt", reason="Windows read-only hard links")
def test_read_only_login_is_never_made_writable_by_cleanup(tmp_path, monkeypatch):
    import stat

    auth = tmp_path / "auth.json"
    auth.write_text("{}")
    auth.chmod(stat.S_IREAD)
    probes = []

    async def probe(*args, **kwargs):
        probes.append(kwargs["cwd"])
        raise OSError("fixture")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", probe)
    try:
        assert asyncio.run(acp_allowance.inspect("codex", sys.executable, None, None, {}, auth)) is None
        assert auth.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
        assert auth.stat().st_nlink == 1
        assert not probes and list(tmp_path.iterdir()) == [auth]
    finally:
        auth.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.skipif(os.name != "nt", reason="Windows non-replacing directory rename")
@pytest.mark.parametrize("race", ["interrupted", "competitor"])
def test_probe_publishes_only_a_complete_unused_slot(tmp_path, monkeypatch, race):
    root = tmp_path / ".chaathans-usage"
    rename = Path.rename

    def publish(source, target):
        assert target == root and source.parent == root.parent
        assert (source / "owner").read_bytes() == b"Chaathans Codex usage v1"
        if race == "interrupted":
            raise OSError("interrupted")
        root.mkdir()
        (root / "owner").write_bytes(b"unrelated")
        return rename(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", publish)
        with pytest.raises((OSError, RuntimeError)):
            with acp_allowance.windows_probe_path(tmp_path):
                pytest.fail("Unpublished slot was used")
    if race == "interrupted":
        assert not root.exists()
        with acp_allowance.windows_probe_path(tmp_path) as home:
            assert Path(home).is_dir()
    else:
        assert (root / "owner").read_bytes() == b"unrelated"
        assert not (root / "probe").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows hard-link recovery")
def test_recover_abandoned_login_only_after_lease_released(tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text("old")
    with acp_allowance.windows_probe_path(tmp_path) as home:
        link = Path(home) / "auth.json"
        link.hardlink_to(auth)
        with pytest.raises(OSError):
            with acp_allowance.windows_probe_path(tmp_path):
                pytest.fail("A second probe took over an active login")
        assert link.samefile(auth)
    # Simulate host exit before normal cleanup and external login rotation.
    auth.unlink()
    auth.write_text("new")

    async def recover():
        async with acp_allowance.probe_directory(tmp_path) as fresh:
            assert Path(fresh) == link.parent
            assert not link.exists()
            assert auth.read_text() == "new"

    asyncio.run(recover())
    assert not link.parent.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows hard-link recovery")
def test_probe_does_not_remove_unknown_folders(tmp_path):
    root = tmp_path / ".chaathans-usage"
    stage = root / "probe"
    stage.mkdir(parents=True)
    (root / "owner").write_bytes(b"unrelated")
    sentinel = stage / "keep.txt"
    sentinel.write_text("keep")
    with pytest.raises(RuntimeError):
        with acp_allowance.windows_probe_path(tmp_path):
            pytest.fail("Accepted an unrelated marker")
    assert sentinel.read_text() == "keep"


@pytest.mark.skipif(os.name != "nt", reason="Windows hard-link recovery")
def test_signout_reclaims_only_abandoned_probe(tmp_path, monkeypatch):
    auth = tmp_path / "auth.json"
    auth.write_text("fixture only")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(agent_runtime, "executable", lambda provider: None)
    with acp_allowance.windows_probe_path(tmp_path) as home:
        link = Path(home) / "auth.json"
        link.hardlink_to(auth)
        auth.unlink()
        assert agent_runtime.allowance_identity("codex") is None
        assert link.exists()  # The live lease must win.
    assert agent_runtime.allowance_identity("codex") is None
    assert not link.parent.exists() and not auth.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows probe staging")
def test_probe_disk_operations_do_not_block_host(tmp_path, monkeypatch):
    import threading

    calls = []
    host = threading.get_ident()

    def record(function):
        def wrapped(*args, **kwargs):
            calls.append((function.__name__, threading.get_ident()))
            return function(*args, **kwargs)
        return wrapped

    async def exercise():
        async with acp_allowance.probe_directory(tmp_path) as folder:
            assert Path(folder).is_dir()
            with pytest.raises(OSError):
                with acp_allowance.windows_probe_path(tmp_path):
                    pytest.fail("Lost lease")

    monkeypatch.setattr(os, "fsync", record(os.fsync))
    monkeypatch.setattr(acp_allowance, "clear_probe", record(acp_allowance.clear_probe))
    asyncio.run(exercise())
    assert {name for name, _ in calls} == {"fsync", "clear_probe"}
    assert all(thread != host for _, thread in calls)


@pytest.mark.skipif(os.name != "nt", reason="Windows staging cancellation")
def test_cancel_while_publishing_releases_slot(tmp_path, monkeypatch):
    import threading

    async def exercise():
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        resume = threading.Event()

        def slow_sync(fd):
            loop.call_soon_threadsafe(entered.set)
            assert resume.wait(5)

        async def stage():
            async with acp_allowance.probe_directory(tmp_path):
                pytest.fail("Cancelled probe ran")

        monkeypatch.setattr(os, "fsync", slow_sync)
        task = asyncio.create_task(stage())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not (tmp_path / ".chaathans-usage" / "probe").exists()
        async with acp_allowance.probe_directory(tmp_path) as fresh:
            assert Path(fresh).is_dir()

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="Windows redirected login")
def test_reclaim_old_slot_after_login_target_changes(tmp_path):
    current = tmp_path / "auth.json"
    old = tmp_path / "redirected"
    old.mkdir()
    previous = old / "auth.json"
    previous.write_text("previous fixture")
    with acp_allowance.windows_probe_path(old) as folder:
        link = Path(folder) / "auth.json"
        link.hardlink_to(previous)
        previous.unlink()
        current.write_text("new fixture")
        acp_allowance.recover_windows_probe()
        assert link.exists()
    acp_allowance.recover_windows_probe()
    assert not link.exists()
    assert current.read_text() == "new fixture"


def test_probe_abandons_pipe_held_by_another_process(monkeypatch):
    from types import SimpleNamespace

    async def exercise():
        closed = asyncio.Event()
        reader = asyncio.StreamReader()
        reader.set_transport(SimpleNamespace(close=closed.set))

        async def stopped(process):
            # The wrapper exited, but the subprocess transport still awaits EOF.
            await closed.wait()

        monkeypatch.setattr(acp_allowance, "stop_process_group", stopped)
        stdin = asyncio.Event()
        process = SimpleNamespace(stdout=reader, stdin=SimpleNamespace(close=stdin.set))
        probe = asyncio.create_task(acp_allowance.stop_probe(process))
        try:
            done, _ = await asyncio.wait([probe], timeout=3)
            assert done and closed.is_set() and stdin.is_set()
        finally:
            closed.set()
            reader.feed_eof()
            await probe

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="Windows hard-link attributes")
def test_read_only_during_probe_preserves_result_and_retries(tmp_path):
    import stat

    auth = tmp_path / "auth.json"
    auth.write_text("fixture")

    async def read():
        async with acp_allowance.probe_directory(tmp_path) as home:
            (Path(home) / "auth.json").hardlink_to(auth)
            auth.chmod(stat.S_IREAD)
            return 77

    try:
        assert asyncio.run(read()) == 77
        assert auth.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
        assert list(acp_allowance.probe_records().glob("*.json"))
    finally:
        auth.chmod(stat.S_IWRITE | stat.S_IREAD)
    acp_allowance.recover_windows_probe()
    assert auth.stat().st_nlink == 1
    assert not list(acp_allowance.probe_records().glob("*.json"))


@pytest.mark.skipif(os.name != "nt", reason="Windows recovery identity")
@pytest.mark.parametrize("method", ["different-login", "same-login", "new-probe"])
def test_recovery_record_cannot_remove_replaced_or_unknown_directory(tmp_path, method):
    slot = tmp_path / "old"
    slot.mkdir()
    with acp_allowance.windows_probe_path(slot) as home:
        stage = Path(home)
    stage.rename(stage.with_name("retired"))
    stage.mkdir()
    sentinel = stage / "auth.json"
    sentinel.write_text("unrelated")
    if method == "new-probe":
        with pytest.raises(RuntimeError):
            with acp_allowance.windows_probe_path(slot):
                pytest.fail("Reused a replaced probe directory")
    else:
        login = tmp_path if method == "different-login" else slot
        assert asyncio.run(acp_allowance.inspect("codex", "fixture", None, None, {}, login / "auth.json")) is None
        assert list(acp_allowance.probe_records().glob("*.json"))
    assert sentinel.read_text() == "unrelated"


@pytest.mark.skipif(os.name != "nt", reason="Windows recovery identity")
def test_active_cleanup_cannot_remove_replaced_directory(tmp_path):
    async def replace():
        async with acp_allowance.probe_directory(tmp_path) as home:
            stage = Path(home)
            stage.rename(stage.with_name("retired"))
            stage.mkdir()
            (stage / "keep").write_text("unrelated")

    with pytest.raises(RuntimeError):
        asyncio.run(replace())
    assert (tmp_path / ".chaathans-usage/probe/keep").read_text() == "unrelated"


@pytest.mark.skipif(os.name != "nt", reason="Windows probe directory sharing")
@pytest.mark.parametrize("recovery", [False, True])
def test_probe_directory_stays_pinned_during_cleanup(tmp_path, monkeypatch, recovery):
    from chaathans import windows_data

    stage = tmp_path / ".chaathans-usage/probe"
    retired = stage.with_name("retired")
    checked = []
    original = windows_data.check_path

    def check(path):
        info = original(path)
        if path == stage and (stage / "auth.json").exists():
            # Once cleanup verifies the path it must hold it through deletion.
            with pytest.raises(PermissionError):
                stage.rename(retired)
            checked.append(path)
        return info

    async def exercise():
        async with acp_allowance.probe_directory(tmp_path) as folder:
            (Path(folder) / "auth.json").write_text("fixture")
            monkeypatch.setattr(windows_data, "check_path", check)

    if recovery:
        with acp_allowance.windows_probe_path(tmp_path) as folder:
            (Path(folder) / "auth.json").write_text("fixture")
        monkeypatch.setattr(windows_data, "check_path", check)
        acp_allowance.recover_windows_probe()
    else:
        asyncio.run(exercise())
    assert checked and not stage.exists() and not retired.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows probe publication")
@pytest.mark.parametrize("after_record", [False, True])
def test_host_exit_during_registration_cannot_block_later_probes(tmp_path, after_record):
    # Abrupt exit must bypass all context manager and exception cleanup.
    child = """
import os
import sys
from pathlib import Path
from chaathans import acp_allowance

record = acp_allowance.record_stage
def stop(*args, **kwargs):
    if sys.argv[2] == "after":
        record(*args, **kwargs)
    os._exit(71)

acp_allowance.record_stage = stop
with acp_allowance.windows_probe_path(Path(sys.argv[1])):
    raise AssertionError("Unexpected probe")
"""
    phase = "after" if after_record else "before"
    result = subprocess.run([sys.executable, "-c", child, str(tmp_path), phase], timeout=20)
    assert result.returncode == 71
    assert bool(list(acp_allowance.registered_stages())) == after_record
    acp_allowance.recover_windows_probe()
    assert not list(acp_allowance.registered_stages())
    slot = tmp_path / ".chaathans-usage/probe"
    assert not slot.exists()
    with acp_allowance.windows_probe_path(tmp_path) as home:
        assert Path(home) == slot
        [(ticket, folder, identity)] = acp_allowance.registered_stages()
        assert folder == slot
        assert identity == (slot.stat().st_dev, slot.stat().st_ino)
    acp_allowance.recover_windows_probe()
    assert not slot.exists() and not ticket.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows redirected login")
def test_unusable_record_store_prevents_staging_login(tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text("fixture")
    records = acp_allowance.probe_records()
    records.parent.mkdir(parents=True, exist_ok=True)
    records.write_text("occupied")
    with pytest.raises(OSError):
        asyncio.run(acp_allowance.inspect("codex", "unavailable", None, None, {}, auth))
    assert auth.stat().st_nlink == 1
    assert records.read_text() == "occupied"
    records.unlink()
    with acp_allowance.windows_probe_path(tmp_path) as home:
        assert not list(Path(home).iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows redirected login")
def test_recovery_retries_when_original_volume_becomes_available(tmp_path):
    slot = tmp_path / "redirected"
    slot.mkdir()
    with acp_allowance.windows_probe_path(slot) as home:
        link = Path(home) / "auth.json"
        link.write_text("old")
    offline = slot.rename(tmp_path / "offline")
    acp_allowance.recover_windows_probe()
    offline.rename(slot)
    assert link.exists()
    acp_allowance.recover_windows_probe()
    assert not link.exists()
    assert not list(acp_allowance.probe_records().glob("*.json"))


@pytest.mark.skipif(os.name != "nt", reason="Windows hard-link attributes")
def test_recovery_removes_read_only_last_link_only(tmp_path):
    import stat

    auth = tmp_path / "auth.json"
    auth.write_text("fixture")
    with acp_allowance.windows_probe_path(tmp_path) as home:
        link = Path(home) / "auth.json"
        link.hardlink_to(auth)
    auth.unlink()
    link.chmod(stat.S_IREAD)
    try:
        acp_allowance.recover_windows_probe()
        assert not link.exists()
        assert not list(acp_allowance.probe_records().glob("*.json"))
    finally:
        if link.exists():
            link.chmod(stat.S_IWRITE | stat.S_IREAD)


@pytest.mark.skipif(os.name != "nt", reason="Windows workspace migration")
def test_usage_before_default_workspace_migration(tmp_path):
    from contextlib import closing
    from chaathans import windows_data
    from chaathans.store import Store

    local = Path(os.environ["LOCALAPPDATA"])
    with closing(Store(local / "Chaathans")):
        pass
    with acp_allowance.windows_probe_path(tmp_path):
        pass
    windows_data.migrate(local)
    assert (local / "ChaathansData/workspace.sqlite3").is_file()
    acp_allowance.recover_windows_probe()


@pytest.mark.skipif(os.name != "nt", reason="Windows usage recovery")
def test_recover_populated_slot_before_reusing_it(tmp_path):
    with acp_allowance.windows_probe_path(tmp_path) as home:
        stage = Path(home)
        (stage / "auth.json").write_text("fixture")
        (stage / "session.log").write_text("other data")
    acp_allowance.recover_windows_probe()
    assert not (stage / "auth.json").exists()
    assert (stage / "session.log").exists()
    with acp_allowance.windows_probe_path(tmp_path) as fresh:
        assert not list(Path(fresh).iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows redirected login")
def test_login_staging_uses_resolved_file_and_directory(tmp_path, monkeypatch):
    original = tmp_path / "auth.json"
    original.write_text("{}")
    resolved = tmp_path / "other volume" / "auth.json"
    resolved.parent.mkdir()
    resolved.write_text("{}")
    resolve = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda p, **kw: resolved if p == original else resolve(p, **kw))
    checked = []

    async def probe(*args, **kwargs):
        directory = Path(kwargs["cwd"])
        assert directory.is_relative_to(resolved.parent)
        login = directory / "auth.json"
        assert login.is_symlink() and login.samefile(resolved)
        # A Codex refresh atomically replaces the target even if the
        # account query did not explicitly request a token refresh.
        assert resolved.stat().st_nlink == 1
        fresh = resolved.with_suffix(".tmp")
        fresh.write_text("refreshed")
        fresh.replace(login.resolve(strict=True))
        assert login.read_text() == "refreshed"
        checked.append(directory)
        raise OSError("fixture")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", probe)
    asyncio.run(acp_allowance.inspect("codex", sys.executable, None, None, {}, original))
    assert len(checked) == 1 and not checked[0].exists()
    assert resolved.read_text() == "refreshed" and original.read_text() == "{}"


@pytest.mark.skipif(os.name != "nt", reason="Windows Codex login sharing")
@pytest.mark.parametrize("case", ["no_symlinks", "legacy_link"])
def test_probe_requires_safe_login_sharing(tmp_path, monkeypatch, case):
    auth = tmp_path / "auth.json"
    auth.write_text("fixture")
    if case == "legacy_link":
        (tmp_path / "prior").hardlink_to(auth)
    else:
        def refuse(*args, **kwargs):
            raise PermissionError("No symbolic links")

        monkeypatch.setattr(os, "symlink", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **kw: pytest.fail("Unsafe probe"))

    class WindowsQuota(Quota):
        async def provider_allowance(self, provider):
            self.reads.append(provider)
            return await acp_allowance.inspect(provider, sys.executable, None, None, {}, auth)

    runtime = WindowsQuota()
    with client(tmp_path / "host", runtime) as http:
        for _ in range(2):
            result = http.get("/api/allowances/codex").json()
            assert result["status"] == "unsupported" and result["report"] is None
            assert ("Developer Mode" if case == "no_symlinks" else "hard link") in result["detail"]
            assert str(tmp_path) not in result["detail"]
    assert runtime.reads == ["codex"]
    assert auth.read_text() == "fixture"
    assert not (tmp_path / ".chaathans-usage" / "probe").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows delayed handle release")
def test_probe_retries_busy_directory_without_chmod(tmp_path, monkeypatch):
    attempts = []
    remove = acp_allowance.clear_probe

    def busy(path):
        attempts.append(path)
        if len(attempts) == 1:
            error = PermissionError("Child is still exiting")
            error.winerror = 32
            raise error
        remove(path)

    async def exercise():
        async with acp_allowance.probe_directory(tmp_path) as folder:
            assert Path(folder).is_dir()
        assert attempts == [Path(folder)] * 2
        assert not Path(folder).exists()

    monkeypatch.setattr(acp_allowance, "clear_probe", busy)
    asyncio.run(exercise())


def test_probe_teardown_survives_caller_cancellation(monkeypatch):
    async def exercise():
        entered = asyncio.Event()
        reaped = asyncio.Event()

        async def stop(process):
            entered.set()
            await asyncio.sleep(0.03)
            reaped.set()

        monkeypatch.setattr(acp_allowance, "stop_process_group", stop)
        from types import SimpleNamespace
        task = asyncio.create_task(acp_allowance.stop_probe(SimpleNamespace(stdout=None)))
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert reaped.is_set()

    asyncio.run(exercise())


def test_oversized_usage_output_cannot_block_process_teardown(tmp_path, monkeypatch):
    spawn = acp_allowance.spawn_reader
    children = []

    async def probe(*argv, **kwargs):
        script = "import sys,time; sys.stdout.buffer.write(b'x' * 2000000); time.sleep(3)"
        child = await spawn(sys.executable, "-I", "-c", script, **kwargs)
        children.append(child)
        return child

    async def exercise():
        task = asyncio.create_task(acp_allowance.inspect("claude", "fake", sys.executable, tmp_path, dict(os.environ), None))
        done, _ = await asyncio.wait([task], timeout=5)
        if not done:
            # Rescue a regressed reader so a failing test cannot stall the suite.
            task.cancel()
            await children[0].stdout.read()
            await asyncio.gather(task, return_exceptions=True)
            pytest.fail("Oversized stdout blocked quota probe cleanup")
        assert await task is None
        assert len(children) == 1 and children[0].returncode is not None

    monkeypatch.setattr(acp_allowance, "spawn_reader", probe)
    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process group cleanup")
def test_probe_stops_group_even_after_wrapper_exit(tmp_path, monkeypatch):
    import fcntl

    # A separate lock avoids treating an already reaped or zombie child as alive.
    ready = tmp_path / "ready"
    lock = tmp_path / "child.lock"
    spawn = acp_allowance.spawn_reader

    async def probe(*argv, **kwargs):
        child = """
import fcntl, sys, time
from pathlib import Path
with open(sys.argv[1], "w") as f:
    fcntl.flock(f, fcntl.LOCK_EX)
    Path(sys.argv[2]).touch()
    time.sleep(6)
"""
        wrapper = """
import subprocess, sys, time
from pathlib import Path
subprocess.Popen([sys.executable, "-I", "-c", *sys.argv[1:]],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(200):
    if Path(sys.argv[3]).exists():
        break
    time.sleep(0.01)
print('{"five_hour":{"utilization":23}}')
"""
        process = await spawn(sys.executable, "-I", "-c", wrapper, child, str(lock), str(ready), **kwargs)
        await process.wait()
        return process

    async def exercise():
        result = await acp_allowance.inspect("claude", "fake", sys.executable, tmp_path, dict(os.environ), None)
        assert result["windows"][0]["remaining_percent"] == 77 and ready.exists()
        with lock.open() as stream:
            for _ in range(100):
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    await asyncio.sleep(0.01)
        pytest.fail("SDK process still owns the lock")

    monkeypatch.setattr(acp_allowance, "spawn_reader", probe)
    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "nt", reason="Windows job cleanup")
def test_windows_probe_exits_if_host_disappears_before_assignment(tmp_path, monkeypatch):
    spawn = asyncio.create_subprocess_exec
    exits = []

    async def disconnect(*argv, **kwargs):
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        child = await spawn(*argv, **kwargs)
        try:
            # A host exit closes the sole writer before a job can be assigned.
            child.stdin.close()
            exits.append(await asyncio.wait_for(child.wait(), 4))
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
        raise OSError("host left")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", disconnect)
    asyncio.run(acp_allowance.inspect("claude", "fixture", sys.executable, tmp_path, dict(os.environ), None))
    assert exits == [0]


@pytest.mark.skipif(os.name != "nt", reason="Windows job cleanup")
def test_windows_probe_reaps_sdk_child_after_wrapper_exit(tmp_path, monkeypatch):
    import _winapi

    pid = tmp_path / "sdk-child"
    spawn = acp_allowance.spawn_reader

    async def probe(*argv, **kwargs):
        script = """
import ctypes, subprocess, sys
from pathlib import Path
window = ctypes.windll.kernel32.GetConsoleWindow()
assert not window or not ctypes.windll.user32.IsWindowVisible(window)
child = subprocess.Popen([sys.executable, "-I", "-c", "import time;time.sleep(10)"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
Path(sys.argv[1]).write_text(str(child.pid))
print('{"five_hour":{"utilization":23}}')
"""
        process = await spawn(sys.executable, "-I", "-c", script, str(pid), **kwargs)
        # Let any venv redirector start its interpreter before job assignment.
        await asyncio.sleep(0.75)
        return process

    monkeypatch.setattr(acp_allowance, "spawn_reader", probe)
    env = dict(os.environ)
    result = asyncio.run(acp_allowance.inspect("claude", "fake", sys.executable, tmp_path, env, None))
    assert result["windows"][0]["remaining_percent"] == 77
    try:
        child = _winapi.OpenProcess(0x00100000, False, int(pid.read_text()))  # SYNCHRONIZE
    except OSError as error:
        assert error.winerror == 87  # No such process
    else:
        try:
            assert _winapi.WaitForSingleObject(child, 1500) == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(child)


def test_antigravity_native_windows_keep_model_scopes_and_units(monkeypatch):
    monkeypatch.setattr(antigravity_quota.time, "time", lambda: 1000)
    report = antigravity_quota.report({
        "3p-weekly": {"remaining_amount": 8, "reset_time": "1970-01-02T00:00:00Z", "reset_in_seconds": 1},
        "gemini-weekly": {"remaining_fraction": 0, "reset_in_seconds": 30},
        "gemini-5h": {"remaining_fraction": 0.625, "reset_time": "invalid", "reset_in_seconds": 2},
        "3p-5h": {"remaining_fraction": 0.8, "disabled": True},
        "other bucket": {"remaining_amount": 0},
        "unknown value": {"remaining_fraction": 3, "reset_in_seconds": -1},
        "bool": {"remaining_amount": False},
    })
    assert report["provider"] == "antigravity"
    assert report["windows"] == [
        {"name": "Gemini · 5h", "remaining_percent": 62.5, "status": "allowed", "resets_at": 1002},
        {"name": "Gemini · weekly", "remaining_percent": 0, "status": "exhausted", "resets_at": 1030},
        {"name": "Third-party models · 5h", "status": "disabled"},
        {"name": "Third-party models · weekly", "remaining_amount": 8, "status": "allowed", "resets_at": 86400},
        {"name": "other bucket", "remaining_amount": 0, "status": "exhausted"},
    ]
    assert antigravity_quota.report({"bad": []}) is None


def test_antigravity_coalesces_signed_in_read_and_cannot_reuse_it_after_logout(tmp_path):
    runtime = Quota()
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        host.account_usage.clock = lambda: runtime.now

        async def overlapping():
            return await asyncio.gather(*(host.account_usage.get("antigravity") for _ in range(3)))

        results = http.portal.call(overlapping)
        assert len(runtime.reads) == 1 and all(r["status"] == "fresh" for r in results)
        runtime.fail = True
        signed_out = http.get("/api/allowances/antigravity").json()
        assert signed_out["status"] == "unavailable" and signed_out["report"] is None
        assert "/usage" in signed_out["detail"]
        assert "antigravity" not in http.get("/api/state").json()["allowances"]
        assert not runtime.prompts


def test_owner_subscription_read_coalesces_and_independent_of_initiative(tmp_path):
    runtime = Quota()
    with client(tmp_path, runtime) as http:
        usage = http.app.state.host.account_usage
        usage.clock = lambda: runtime.now
        assert http.get("/api/state").is_success and not runtime.reads
        path = "/api/allowances/claude"
        assert http.get(path, headers={"Authorization": "Bearer other"}).status_code == 401
        assert http.get("/api/allowances/unknown").status_code == 404

        async def concurrent():
            return await asyncio.gather(*(usage.get("claude") for _ in range(4)))

        results = http.portal.call(concurrent)
        assert len(runtime.reads) == 1 and all(item == results[0] for item in results)
        result = http.get(path)
        assert result.headers["cache-control"] == "no-store"
        assert result.json()["status"] == "fresh" and result.json()["retry_after_seconds"] == 90
        assert not runtime.prompts and runtime.reads == ["claude"]

        assert http.patch("/api/preferences", json={"foreground_credentials": {"claude": "environment"}}).status_code == 422
        assert http.get(path).json()["status"] == "fresh"


def test_stale_backoff_account_switch_and_logout(tmp_path):
    runtime = Quota()
    with client(tmp_path, runtime) as http:
        http.app.state.host.account_usage.clock = lambda: runtime.now
        path = "/api/allowances/codex"
        assert http.get(path).json()["status"] == "fresh"
        runtime.now += 91
        runtime.fail = True
        stale = http.get(path).json()
        assert stale["status"] == "stale" and stale["report"]["observed_at"] == 10000
        assert stale["retry_after_seconds"] == 30 and http.get(path).json() == stale
        assert runtime.reads == ["codex", "codex"]
        runtime.now += 810
        assert http.get(path).json()["report"] is None
        runtime.account = "second"
        runtime.fail = False
        assert http.get(path).json()["status"] == "fresh"
        runtime.account = None
        assert http.get(path).json()["report"] is None


def test_login_changed_during_read_and_passive_account_matches(tmp_path):
    runtime = Quota()
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        host.account_usage.clock = lambda: runtime.now
        path = "/api/allowances/claude"
        runtime.changed = True
        result = http.get(path).json()
        assert result["status"] == "unavailable" and result["report"] is None
        assert not http.get("/api/state").json()["allowances"]
        runtime.changed = False
        assert http.get(path).json()["status"] == "fresh"
        runtime.now += 2
        event = {"provider": "claude", "observed_at": runtime.now, "source": "Claude ACP rate-limit event",
                 "windows": [{"name": "five_hour", "status": "exhausted"}]}
        http.portal.call(host.record_allowance, event, "second")
        observed = http.get(path).json()["report"]
        assert observed["windows"][0]["status"] == "exhausted"
        assert "remaining_percent" not in observed["windows"][0]
        assert observed["observed_at"] == 10000
        runtime.account = "first"
        runtime.fail = True
        assert http.get(path).json()["report"] is None


def test_copilot_entitlements_use_only_reported_quantities():
    result = copilot_event({"quotaSnapshots": {
        "chat": {"isUnlimitedEntitlement": True, "remainingPercentage": 0, "resetDate": "2001-01-01T00:00:00Z"},
        "premium_interactions": {"remainingPercentage": 37.25, "resetDate": "2026-12-01T00:00:00Z"},
        "unused": {"usedRequests": 28},
    }})
    metered, chat = result["windows"]
    assert metered["remaining_percent"] == 37.25 and isinstance(metered["resets_at"], int)
    assert chat == {"name": "chat", "status": "unlimited"}


def test_copilot_uses_selected_github_account_and_actual_credit_usage(tmp_path, monkeypatch):
    account = {"login": "Alice", "host": "https://github.com"}
    monkeypatch.setattr(copilot_adapter, "selected_account", lambda: account)
    monkeypatch.setattr(copilot_adapter, "native_binary", lambda cli: cli)
    monkeypatch.setattr(agent_runtime, "executable", lambda name: "/bin/gh")
    monkeypatch.setenv("GH_TOKEN", "unrelated-env-token")
    snapshots = {
        "login": "alice", "quota_reset_date_utc": "2026-12-01T00:00:00Z",
        "token_based_billing": True,
        "quota_snapshots": {"premium_interactions": {
            "unlimited": True, "credits_used": 1234.5, "quota_reset_at": 0, "percent_remaining": 100,
        }},
    }

    def github(argv, **options):
        assert argv[:5] == ["/bin/gh", "api", "--hostname", "github.com", "/copilot_internal/user"]
        assert "GH_TOKEN" not in options["env"] and options["stdin"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(argv, 0, json.dumps(snapshots).encode())

    monkeypatch.setattr(subprocess, "run", github)
    report = asyncio.run(acp_allowance.copilot_quota("/bin/copilot", tmp_path))
    assert report["windows"] == [
        {"name": "ai_credits", "status": "unlimited", "resets_at": 1796083200, "credits_used": 1234.5}
    ]
    assert copilot_subscription(snapshots, "Other") is None
    assert copilot_subscription({"quota_snapshots": {}}, "Alice") is None


def test_copilot_preserves_metered_and_legacy_entitlements():
    data = {"login": "test", "quota_snapshots": {"premium_interactions": {
        "percent_remaining": 12.5, "quota_reset_at": 1796083200,
        "token_based_billing": False, "credits_used": 0,
    }}}
    assert copilot_subscription(data, "test")["windows"] == [
        {"name": "premium_interactions", "remaining_percent": 12.5, "resets_at": 1796083200, "status": "allowed"}
    ]
    data["quota_snapshots"]["premium_interactions"].update(token_based_billing=True, credits_used=0)
    assert copilot_subscription(data, "test")["windows"][0]["credits_used"] == 0


def test_settings_snapshot_uses_discovered_identity_without_quota_calls(tmp_path):
    runtime = Quota()
    runtime.account_tag = lambda identity: "tag-" + identity
    runtime.providers = lambda: [{"id": "claude", "available": True, "allowance_account": "tag-" + runtime.account}]
    with client(tmp_path, runtime) as http:
        http.app.state.host.account_usage.clock = lambda: runtime.now
        assert http.get("/api/allowances/claude").json()["status"] == "fresh"
        assert "claude" in http.get("/api/state").json()["allowances"]
        runtime.account = "second"
        assert "claude" not in http.get("/api/state").json()["allowances"]
        assert runtime.reads == ["claude"]


@pytest.mark.parametrize("provider", ["codex", "claude"])
def test_native_usage_from_provider_list_to_footer(tmp_path, monkeypatch, provider):
    # Exercise discovery, account binding and the real subprocess and HTTP paths
    # without requiring a subscription or sending a model prompt.
    auth = tmp_path / "auth.json"
    auth.write_text("{}")
    monkeypatch.setattr(agent_runtime, "ADAPTERS", {provider: agent_runtime.ADAPTERS[provider]})
    monkeypatch.setattr(agent_runtime, "STATUS_CACHE", {})
    monkeypatch.setattr(agent_runtime, "_CODEX_SIGNIN_CACHE", {})
    monkeypatch.setattr(agent_runtime, "executable", lambda name: sys.executable)
    monkeypatch.setattr(agent_runtime, "entry", lambda name: Path(__file__))
    monkeypatch.setattr(agent_runtime, "agents_dir", lambda: tmp_path)
    monkeypatch.setattr(agent_runtime, "codex_auth_file", lambda: auth)
    run = subprocess.run
    spawn = acp_allowance.spawn_reader
    probes = []

    def status(argv, **kwargs):
        if argv[1:] == ["login", "status"]:
            output = b"Logged in using ChatGPT"
        elif argv[1:] == ["auth", "status", "--json"]:
            output = b'{"loggedIn":true,"authMethod":"claude.ai","accountUuid":"fixture"}'
        else:
            return run(argv, **kwargs)
        if os.name == "nt":
            assert kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW
        return subprocess.CompletedProcess(argv, 0, output, b"")

    async def probe(*argv, **kwargs):
        directory = Path(kwargs["cwd"])
        probes.append(directory)
        if provider == "codex":
            assert argv[1:] == ("app-server", "--listen", "stdio://")
            assert Path(kwargs["env"]["CODEX_HOME"]) == directory
            link = directory / "auth.json"
            assert link.samefile(auth) and link.is_symlink() and auth.stat().st_nlink == 1
            script = """
import json, sys
for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialized":
        continue
    result = {"initialize": {}, "account/read": {"account": {"type": "chatgpt"}},
              "account/rateLimits/read": {"rateLimits": {"primary": {"usedPercent": 23}}}}[request["method"]]
    print(json.dumps({"id": request["id"], "result": result}), flush=True)
"""
        else:
            assert Path(argv[1]).name == "claude_usage.cjs"
            assert kwargs["env"]["CLAUDE_CODE_SAFE_MODE"] == "1"
            script = """print('{"five_hour":{"utilization":23}}')"""
        return await spawn(sys.executable, "-I", "-c", script, **kwargs)

    monkeypatch.setattr(subprocess, "run", status)
    monkeypatch.setattr(acp_allowance, "spawn_reader", probe)
    with client(tmp_path / "host", agent_runtime) as http:
        row, = http.get("/api/state").json()["providers"]
        assert row["allowance_supported"] and row["allowance_account"]
        result = http.get("/api/allowances/" + provider).json()
        assert result["status"] == "fresh"
        assert result["report"]["windows"][0]["remaining_percent"] == 77
        assert http.get("/api/state").json()["allowances"][provider] == result["report"]
        assert len(probes) == 1 and not probes[0].exists()
        assert auth.read_text() == "{}"

def test_summary_etag_tracks_unverified_balances(tmp_path):
    runtime = Quota()
    runtime.account_tag = lambda identity: "tag-" + identity
    runtime.providers = lambda: [{"id": "claude", "available": True, "allowance_account": "tag-first"}]
    with client(tmp_path, runtime) as http:
        host = http.app.state.host
        report = {"provider": "claude", "observed_at": runtime.now, "reset_eligible": False,
                  "windows": [{"name": "weekly", "remaining_percent": 0}]}
        host.record_allowance(report, "first")
        headers = {"x-chaathans-view": "summary"}
        http.get("/api/state")
        initial = http.get("/api/state", headers=headers)
        assert initial.json()["allowances"]["claude"] == report
        headers["if-none-match"] = initial.headers["etag"]
        assert http.get("/api/state", headers=headers).status_code == 304
        runtime.account = None
        assert http.get("/api/allowances/claude").json()["report"] is None
        changed = http.get("/api/state", headers=headers)
        assert changed.status_code == 200
        assert "claude" not in changed.json()["allowances"]
