import asyncio
import os
from pathlib import Path
import sys

import pytest

from chaathans import experiment_shell as shell
from chaathans.github_source import SourceError


def layout(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    directory = tmp_path / "agent-session"
    work = directory / "workspace"
    work.mkdir(parents=True)
    return work, directory, project


def native():
    if not os.environ.get("CHAATHANS_TEST_NATIVE_EXPERIMENT") or not shell.supported():
        pytest.skip("Requires the native disposable workspace sandbox.")


@pytest.mark.skipif(os.name == "nt", reason="Linux filesystem aliases")
def test_linux_alternatives_only_recreate_executables_in_existing_mounts(tmp_path):
    aliases = tmp_path / "alternatives"
    tools = tmp_path / "system-tools"
    tools.mkdir()
    aliases.mkdir()
    compiler = tools / "compiler"
    compiler.write_text("#!/bin/sh")
    compiler.chmod(0o755)
    (aliases / "cc").symlink_to(compiler)
    private = tmp_path / "private"
    private.touch(mode=0o755)
    (aliases / "outside").symlink_to(private)
    data = tools / "notes"
    data.touch(mode=0o644)
    (aliases / "data").symlink_to(data)
    (aliases / "broken").symlink_to(tools / "removed")
    (aliases / "cycle").symlink_to(aliases / "cycle")
    (aliases / "directory").symlink_to(tools, target_is_directory=True)
    (aliases / "regular-file").touch(mode=0o755)
    assert shell._linux_tool_aliases(aliases, [tools]) == [(compiler, aliases / "cc")]


def test_unsupported_hosts_never_start_an_unconfined_command(tmp_path, monkeypatch):
    roots = layout(tmp_path)
    monkeypatch.setattr(shell.custom_adapters, "platform_runner", lambda: None)
    with pytest.raises(SourceError, match="private namespaces"):
        asyncio.run(shell.run(*roots, "touch changed"))
    assert not (roots[0] / "changed").exists()


def test_shared_source_and_external_hardlink_are_refused_before_launch(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("POSIX workspace bind checks")
    work, directory, project = layout(tmp_path)
    monkeypatch.setattr(shell.custom_adapters, "platform_runner", lambda: "/unavailable-fixture")
    with pytest.raises(SourceError, match="verified private"):
        asyncio.run(shell.run(project, directory, project, "true"))
    shared = project / "database"
    shared.write_text("original")
    os.link(shared, work / "temporary")
    with pytest.raises(SourceError, match="link outside"):
        asyncio.run(shell.run(work, directory, project, "true"))
    assert shared.read_text() == "original"


def test_private_experiment_iterates_and_uses_offline_local_database(tmp_path):
    native()
    work, directory, project = layout(tmp_path)
    def execute(command):
        result = asyncio.run(shell.run(work, directory, project, command))
        assert not result["timed_out"]
        return result

    (work / "spec.py").write_text("from implementation import add\nassert add(1, 2) == 3\n")
    result = execute("printf 'def add(a,b): return a-b\\n' > wrong.py && mv wrong.py implementation.py && python3 spec.py")
    assert result["exit_code"] != 0 and "AssertionError" in result["output"], result
    result = execute("rm implementation.py && printf 'def add(a,b): return a+b\\n' > implementation.py && python3 spec.py")
    assert result["exit_code"] == 0, result
    result = execute("""python3 -c "import sqlite3; con=sqlite3.connect('trial.db'); con.execute('create table local_fixture(i)')" """)
    assert result["exit_code"] == 0, result
    assert (work / "trial.db").is_file() and not list(project.iterdir())
    assert execute("printf '%s' \"$HOME\"")["output"] != str(Path.home())
    limit = execute("""python3 -c 'import resource; print(*resource.getrlimit(resource.RLIMIT_NPROC))'""")
    soft, hard = map(int, limit["output"].split())
    assert 0 < soft == hard


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt and Apple Ruby")
def test_apple_ruby_starts_with_its_default_gems_and_private_gem_path(tmp_path):
    native()
    if not Path("/usr/bin/ruby").is_file():
        pytest.skip("Apple Ruby is unavailable")
    roots = layout(tmp_path)
    result = asyncio.run(shell.run(*roots, """ruby -rjson -e '
        abort unless Gem.path.all? { |dir| dir.start_with?(ENV.fetch("HOME") + "/") }
        puts JSON.generate(ok: true)
    '"""))
    assert result["exit_code"] == 0 and '{"ok":true}' in result["output"], result


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt toolchain grants")
def test_go_tests_can_build_inside_private_cache(tmp_path):
    native()
    if not shell.acp_toolchains.go_installation():
        pytest.skip("An isolated Go toolchain is unavailable")
    work, session, project = layout(tmp_path)
    (work / "go.mod").write_text("module example.org/verify\n\ngo 1.20\n")
    (work / "check_test.go").write_text('package verify\nimport "testing"\nfunc TestAnswer(t *testing.T) {}\n')
    result = asyncio.run(shell.run(work, session, project, "go test ./...", timeout_seconds=120))
    assert result["exit_code"] == 0 and "example.org/verify" in result["output"], result
    assert set(session.iterdir()) == {work} and not list(project.iterdir())


def test_shell_cannot_reach_checkout_sibling_or_shared_services(tmp_path, monkeypatch):
    native()
    import shlex

    work, directory, project = layout(tmp_path)
    marker = project / "shared-fixture"
    marker.write_text("owner fixture")
    (directory / "control.json").write_text("private fixture")
    (work / "outside").symlink_to(marker)
    monkeypatch.setenv("CHAATHANS_FIXTURE_SECRET", "fixture sentinel")
    command = """python3 - <<'CHECK'
import os, pathlib, socket
assert not os.environ.get('CHAATHANS_FIXTURE_SECRET')
for name in (__MARKER__, '../control.json', 'outside'):
    try: pathlib.Path(name).read_bytes()
    except OSError: pass
    else: raise AssertionError('read outside private workspace')
    # An absolute path under /tmp may name a *different* file in Linux's
    # private tmpfs. Verify the real destinations survived after the process exits.
    try: pathlib.Path(name).write_text('test')
    except OSError: pass
try:
    with socket.create_connection(('127.0.0.1', __PORT__), timeout=1): pass
except OSError: pass
else: raise AssertionError('connected to the host network')
CHECK"""
    import socket
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        command = command.replace("__MARKER__", repr(str(marker))).replace("__PORT__", str(listener.getsockname()[1]))
        result = asyncio.run(shell.run(work, directory, project, command))
    assert result["exit_code"] == 0, result
    assert marker.read_text() == "owner fixture"
    assert (directory / "control.json").read_text() == "private fixture"
    # A private relative path is usable even when it names an otherwise excluded file type.
    result = asyncio.run(shell.run(work, directory, project, "printf local > " + shlex.quote("local.db")))
    assert result["exit_code"] == 0 and (work / "local.db").read_text() == "local"


def test_command_output_and_descendant_lifetimes_are_bounded(tmp_path):
    native()
    roots = layout(tmp_path)
    result = asyncio.run(shell.run(*roots, "python3 -c \"print('a'*80000)\""))
    assert result["exit_code"] == 0 and result["truncated"] and len(result["output"]) == shell.OUTPUT_LIMIT

    async def timeout():
        result = await shell.run(*roots, "(sleep 2; touch orphan) & wait", timeout_seconds=1)
        assert result["timed_out"]
        await asyncio.sleep(1.3)
        assert not (roots[0] / "orphan").exists()
    asyncio.run(timeout())


def test_cancelling_or_finishing_a_command_stops_its_background_job(tmp_path):
    native()
    roots = layout(tmp_path)
    work = roots[0]
    async def check():
        job = asyncio.create_task(shell.run(*roots, "touch alive; sleep 2; touch cancelled"))
        for _ in range(100):
            if (work / "alive").exists():
                break
            await asyncio.sleep(.02)
        assert (work / "alive").exists()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        # Shell children can return control after redirecting their output pipes.
        result = await shell.run(*roots, "(sleep 1; touch detached) >/dev/null 2>&1 &")
        assert result["exit_code"] == 0
        await asyncio.sleep(2)
        assert not (work / "cancelled").exists() and not (work / "detached").exists()
    asyncio.run(check())


@pytest.mark.skipif(os.name != "posix", reason="POSIX experiment process group")
def test_cancel_while_connecting_the_child_pipes_reaps_the_process(tmp_path, monkeypatch):
    original_launch = asyncio.create_subprocess_exec

    async def check():
        started, deliver = asyncio.Event(), asyncio.Event()
        child = None

        async def delayed_launch(*args, **kwargs):
            nonlocal child
            child = await original_launch(*args, **kwargs)
            started.set()
            await deliver.wait()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_launch)
        task = asyncio.create_task(shell._execute(["/bin/sleep", "10"], tmp_path, tmp_path, {}, 30))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            task.cancel()
            await asyncio.sleep(0)
            deliver.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert child.returncode is not None
        finally:
            deliver.set()
            if child and child.returncode is None:
                child.kill()
                await child.communicate()

    asyncio.run(check())


def test_running_command_honors_workspace_entry_budget(tmp_path, monkeypatch):
    native()
    roots = layout(tmp_path)
    monkeypatch.setattr(shell, "MAX_ENTRIES", 12)
    with pytest.raises(SourceError, match="file count limit"):
        asyncio.run(shell.run(*roots, 'i=0; while test "$i" -lt 16; do touch "file$i"; i=$((i+1)); done; sleep 2; touch late'))
    assert not (roots[0] / "late").exists()
