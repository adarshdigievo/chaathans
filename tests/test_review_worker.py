import asyncio
import base64
import json
import os
from pathlib import Path
import sys

import pytest

from chaathans import pr_review_source, review_engine, review_worker
from test_core_api import client


def test_candidate_keeps_committed_bytes_and_rejects_paths_outside_copy():
    original = {"old.py": pr_review_source.tree_record("old.py", b"old\n")}
    data = b"\xffvalue"
    row = {"executable": True, "base64": base64.b64encode(data).decode()}
    updated = review_worker.candidate(original, {"writes": {"bin/tool": row}, "deletes": ["old.py"]})
    assert set(updated) == {"bin/tool"}
    assert pr_review_source.file_bytes(updated["bin/tool"]) == data and updated["bin/tool"]["executable"]
    for delta in ({"writes": {"../rogue": row}, "deletes": []}, {"writes": {}, "deletes": ["untracked"]},
                  {"writes": {"old.py": row}, "deletes": ["old.py"]}):
        with pytest.raises(ValueError):
            review_worker.candidate(original, delta)
    assert set(original) == {"old.py"}


def test_setup_is_single_flight_and_can_be_disabled(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(review_engine.sys, "platform", "linux")
    started, finish = threading.Event(), threading.Event()
    calls = []
    async def setup(root, mode):
        calls.append(root)
        started.set()
        await asyncio.to_thread(finish.wait, 3)
        root.mkdir(exist_ok=True)
        (root / "enabled.json").write_text(json.dumps({"version": review_engine.image_key(), "engine": "local"}))
    monkeypatch.setattr(review_engine, "setup", setup)
    with client(tmp_path / "data") as http:
        assert http.get("/api/review-worker").json()["state"] == "off"
        try:
            for _ in range(2):
                assert http.post("/api/review-worker/setup", json={}).json()["state"] == "setting_up"
            assert started.wait(2)
            assert http.delete("/api/review-worker").status_code == 409
        finally:
            finish.set()
        from test_core_api import eventually
        eventually(lambda: http.get("/api/review-worker").json()["state"] == "ready")
        assert len(calls) == 1
        assert http.delete("/api/review-worker").json()["state"] == "off"


def test_default_settings_do_not_start_an_engine(tmp_path, monkeypatch):
    def surprise():
        raise AssertionError("Docker discovery on the default chat path")
    monkeypatch.setattr(review_engine, "docker_command", surprise)
    assert review_engine.status(tmp_path / "new-profile") == {"state": "off"}


def test_disabling_private_vm_preserves_active_reviews_and_can_be_reversed(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(review_engine.sys, "platform", "linux")
    from test_core_api import eventually

    stopped = threading.Event()
    root = tmp_path / "data" / "review-worker"
    (root / "runs").mkdir(parents=True)
    lease = root / "runs" / "chaathans-review-example"

    async def setup(root, mode):
        (root / "enabled.json").write_text(json.dumps({"version": review_engine.image_key(), "engine": "managed"}))

    async def stop(root):
        stopped.set()

    monkeypatch.setattr(review_engine, "setup", setup)
    monkeypatch.setattr(review_engine, "stop_managed", stop)
    with client(tmp_path / "data") as http:
        for attempt in range(2):
            http.post("/api/review-worker/setup", json={}).raise_for_status()
            eventually(lambda: http.get("/api/review-worker").json()["state"] == "ready")
            lease.touch(exist_ok=True)
            assert http.delete("/api/review-worker").json()["state"] == "off"
            assert not stopped.is_set()
        lease.unlink()
        assert stopped.wait(3)
        stopped.clear()
    assert stopped.is_set()


@pytest.mark.parametrize(("replies", "removed"), [
    ([(1, b"volume is in use"), (0, b"removed")], True),
    ([(1, b"no such volume")], True),
    ([(1, b"engine unavailable")], False),
])
def test_worker_retries_detaching_volumes_and_keeps_unfinished_leases(tmp_path, monkeypatch, replies, removed):
    lease = tmp_path / "chaathans-review-test"
    lease.touch()
    pending = iter(replies)

    async def command(argv, root, **kwargs):
        if argv[1:3] == ["volume", "rm"]:
            assert argv[3] == lease.name + "-ipc"
            return (*next(pending), False)
        assert argv[1:] == ["rm", "-f", lease.name, lease.name + "-proxy"]
        return 0, b"", False

    monkeypatch.setattr(review_engine, "command", command)
    assert asyncio.run(review_worker.remove_run(["docker"], tmp_path, lease)) is removed
    assert lease.exists() is not removed
    assert list(pending) == []


@pytest.mark.skipif(not os.environ.get("CHAATHANS_TEST_REVIEW_WORKER"), reason="Opt in to starting a real isolated Linux workspace")
def test_real_worker_runs_commands_without_host_credentials(tmp_path):
    async def check():
        root = tmp_path / "review-worker"
        assert (await review_engine.setup(root, "local"))["state"] == "ready"
        source = tmp_path / "source"
        source.mkdir()
        (source / "main.py").write_text("print(6*7)\n")
        commands = review_worker.Commands()
        try:
            result = await commands.run(root, source, ["sh", "-ec", "test ! -e /var/run/docker.sock; test ! -e ~/.ssh/id_ed25519; test -z \"$SSH_AUTH_SOCK$GH_TOKEN\"; python main.py > answer"], "one")
            assert result["outcome"] == "passed", result
            again = await commands.run(root, source, ["cat", "answer"], "one")
            assert again["outcome"] == "passed" and "42" in again["content"]
            fresh = await commands.run(root, source, ["test", "!", "-e", "answer"], "two")
            assert fresh["outcome"] == "passed"
            assert list(source.iterdir()) == [source / "main.py"]
        finally:
            await commands.close()
        leases = root / ("apple-runs" if sys.platform == "darwin" else "runs")
        assert list(leases.iterdir()) == []
    asyncio.run(check())


@pytest.mark.skipif(os.name != "posix", reason="Unix socket path limit")
def test_long_profile_paths_reuse_private_short_vm_socket_names(tmp_path):
    root = tmp_path / ("long directory name " * 5) / "review-worker"
    short = review_engine.lima_home(root)
    assert short != root / "instances" and short == review_engine.lima_home(root)
    assert short != review_engine.lima_home(root.parent / "second")
    assert len(os.fsencode(short / "review/ssh.sock.1234567890123456")) < 104


@pytest.mark.parametrize("previous", ["local", "managed", None])
def test_mac_uses_apple_first_and_migrates_enabled_profiles(tmp_path, monkeypatch, previous):
    from chaathans import review_apple
    monkeypatch.setattr(review_engine.sys, "platform", "darwin")
    def unexpected(*args):
        pytest.fail("Mac setup must not probe Docker or start Lima")
    monkeypatch.setattr(review_engine, "docker_command", unexpected)
    monkeypatch.setattr(review_engine, "managed", unexpected)
    async def prepare(root):
        dest = review_apple.base(root)
        dest.mkdir(parents=True)
        for name in ("disk.raw", "efi", "hosts", "id"):
            (dest / name).touch()
    monkeypatch.setattr(review_apple, "setup", prepare)
    if previous:
        (tmp_path / "enabled.json").write_text(json.dumps({"engine": previous, "version": review_engine.image_key()}))
        assert review_engine.status(tmp_path) == {"state": "update", "engine": "apple"}
    else:
        assert review_engine.status(tmp_path) == {"state": "off"}
    assert asyncio.run(review_engine.setup(tmp_path, previous or "auto")) == {"state": "ready", "engine": "apple"}
    (review_apple.base(tmp_path) / "disk.raw").unlink()
    assert review_engine.status(tmp_path)["state"] == "update"


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple virtualization workspace")
def test_apple_gateway_keeps_custom_trust_out_of_guest_commands(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from chaathans import review_apple_worker

    worker = review_apple_worker.AppleWorker(tmp_path)
    monkeypatch.setattr(review_engine, "status", lambda root: {"state": "ready"})
    monkeypatch.setattr(review_engine, "command", AsyncMock())
    monkeypatch.setattr(worker.vm, "boot", AsyncMock())
    monkeypatch.setattr(worker.vm, "ready", AsyncMock())
    monkeypatch.setattr(worker.vm, "close", AsyncMock())
    monkeypatch.setattr(review_apple_worker, "socket_directory", lambda run: tmp_path / "sockets")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    trust = {"SSL_CERT_FILE": "/custom/roots.pem", "SSL_CERT_DIR": "/custom/roots"}
    for key, value in trust.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("UNRELATED_SECRET", "private")
    launch = AsyncMock(side_effect=OSError("stop at gateway launch"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with pytest.raises(OSError, match="stop at gateway"):
        asyncio.run(worker.start({}))
    assert "--review-gateway" in launch.call_args.args
    env = launch.call_args.kwargs["env"]
    assert trust.items() <= env.items()
    assert "UNRELATED_SECRET" not in env
    assert trust.keys().isdisjoint(review_engine.environment(tmp_path))


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple virtualization workspace")
def test_recovery_only_discards_released_vm_disks(tmp_path, monkeypatch):
    import fcntl
    from chaathans import review_apple_worker
    live, stale = tmp_path / ("1" * 32), tmp_path / ("2" * 32)
    live.mkdir()
    stale.mkdir()
    sockets = tmp_path / "sockets"
    monkeypatch.setattr(review_apple_worker, "socket_directory", lambda run: sockets / run.name)
    for directory in (live, stale):
        (sockets / directory.name).mkdir(parents=True)
        (sockets / directory.name / "gateway").touch()
    with (live / "lease").open("w") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX)
        review_apple_worker.reap([live, stale])
        assert live.is_dir() and not stale.exists()
        assert (sockets / live.name).is_dir() and not (sockets / stale.name).exists()
    review_apple_worker.reap([live])
    assert not live.exists()


@pytest.mark.skipif(sys.platform != "linux" or not os.environ.get("CHAATHANS_TEST_LIMA_INSTALL"), reason="Download the helper for this host")
def test_installed_lima_runs_on_this_host(tmp_path):
    review_engine.install_lima(tmp_path)
    _, output, _ = asyncio.run(review_engine.command([review_engine.lima(tmp_path), "--version"], tmp_path))
    assert b"limactl version" in output
