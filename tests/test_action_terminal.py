import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from chaathans.project_shell import WindowsTerminal


def test_interactive_command_in_native_terminal_preserves_arguments_and_exit_code(tmp_path):
    # The same test exercises ConPTY on Windows and the POSIX PTY on macOS/Linux.
    # Use a Python command so the test never needs a provider or account.
    child = tmp_path / "fixture with spaces.py"
    child.write_text(
        "import os,sys\n"
        "assert sys.stdin.isatty() and sys.stdout.isatty()\n"
        "assert sys.argv[1:] == ['two words', 'x&y']\n"
        "assert 'GH_TOKEN' not in os.environ\n"
        "assert os.getcwd() == os.environ['GH_CONFIG_DIR']\n"
        "print('Answer?', flush=True)\n"
        "print('received-' + input(), flush=True)\n"
        "sys.exit(7)\n"
    )
    argv = [sys.executable, str(child), "two words", "x&y"]
    runner = (
        "from chaathans.project_shell import run\n"
        "import sys\n"
        "sys.exit(run(sys.argv[1], 80, 24, argv=sys.argv[2:]))"
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", runner, str(tmp_path.resolve()), *argv],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={**os.environ, "GH_CONFIG_DIR": str(tmp_path.resolve()), "GH_TOKEN": "test-fixture-only"},
    )
    try:
        assert worker.stderr.readline() == b"READY\n"
        worker.stdin.write(json.dumps({"type": "input", "data": "fixture\r"}).encode() + b"\n")
        worker.stdin.flush()
        assert worker.wait(timeout=12) == 7
        result = worker.stdout.read()
        assert b"Answer?" in result and b"received-fixture" in result
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.communicate(timeout=5)


def test_windows_action_passes_only_quoted_arguments_to_conpty(monkeypatch, tmp_path):
    spawned = []
    class FakePTY:
        def __init__(self, cols, rows):
            assert (cols, rows) == (82, 25)

        def spawn(self, path, **options):
            spawned.append((path, options))

    monkeypatch.setitem(sys.modules, "winpty", SimpleNamespace(PTY=FakePTY))
    exe = r"C:\Program Files\Example\agent.exe"
    arguments = ["auth", "argument with spaces", 'quote"here', "literal&data"]
    WindowsTerminal(Path(tmp_path), 82, 25, {"TERM_PROGRAM": "Chaathans"}, [exe, *arguments])
    assert spawned == [(exe, {
        "cwd": str(tmp_path), "env": "TERM_PROGRAM=Chaathans\0",
        "cmdline": " " + subprocess.list2cmdline(arguments),
    })]
