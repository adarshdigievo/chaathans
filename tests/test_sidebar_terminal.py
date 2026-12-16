import hashlib
import json
import os
import secrets
import subprocess
import sys
import textwrap

import pytest

from chaathans.sidebar_terminal import run_action
from chaathans.project_shell import PRIVATE_PROMPT
from chaathans.terminal_failures import FAILURE_KINDS, FailureScan


@pytest.mark.parametrize("message,kind", [
    (b"OSError: [Errno 48] Address already in use", "address_in_use"),
    (b"Error [ERR_MODULE_NOT_FOUND]: cannot import a module", "missing_dependency"),
    (b"PermissionError: restricted", "permission_denied"),
    (b"ConnectionRefusedError: [WinError 10061]", "connection_refused"),
    (b"AssertionError: private detail", "assertion_failed"),
])
def test_failure_markers_can_span_every_pty_chunk_boundary(message, kind):
    scan = FailureScan()
    for value in message:
        scan.observe(bytes([value]))
    assert FAILURE_KINDS[scan.code][0] == kind
    scan.observe(b"x" * 16384)
    assert len(scan.tail) < 64


@pytest.mark.skipif(os.name != "nt", reason="Windows executable search order")
@pytest.mark.parametrize("name", ["python", "python.exe"])
def test_sidebar_resolves_project_python_before_embedded_runtime(tmp_path, monkeypatch, name):
    from chaathans import project_shell, sidebar_terminal

    project = tmp_path / "Café project"
    project.mkdir()
    (project / "python.exe").touch()
    interpreter = tmp_path / "Python installation/python.exe"
    interpreter.parent.mkdir()
    interpreter.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(interpreter.parent))
    monkeypatch.setattr(project_shell, "run", lambda *args, **kwargs: kwargs["argv"])
    command = ["-B", "-m", "unittest", "test_example"]
    request = ("run_command", project, "a" * 32, "", json.dumps([name, *command]), 80, 24)
    assert sidebar_terminal.start(*request) == [str(interpreter), *command]
    monkeypatch.setenv("PATH", str(tmp_path / "missing"))
    with pytest.raises(FileNotFoundError):
        sidebar_terminal.start(*request)


def test_private_paste_before_prompt_never_reaches_terminal_output(tmp_path):
    # The simulated native vault deliberately prints the supplied value. Neither
    # the child PTY output nor its diagnostics should cross the public bridge.
    scope = "a" * 32
    fake_vault = tmp_path / "fixture-vault.py"
    fake_vault.write_text(textwrap.dedent(f"""
        import hashlib, sys
        from pathlib import Path
        from chaathans import sidebar_terminal, system_vault
        class Vault:
            def set_password(self, service, account, value):
                assert service == 'Chaathans Project Credentials' and account == '{scope}:SDK_KEY'
                print(value, file=sys.stderr, flush=True)
                Path({str(tmp_path / "digest")!r}).write_text(hashlib.sha256(value.encode()).hexdigest())
        system_vault.vault = Vault
        sidebar_terminal.run_action("save_credential", {str(tmp_path.resolve())!r}, "{scope}", "SDK_KEY")
    """))
    worker = textwrap.dedent(f"""
        import sys
        from pathlib import Path
        from chaathans import project_shell
        sys.exit(project_shell.run(Path({str(tmp_path.resolve())!r}), 80, 24,
            argv=[sys.executable, '-I', {str(fake_vault)!r}], private_input=True))
    """)
    child = subprocess.Popen([sys.executable, "-I", "-c", worker], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    marker = secrets.token_hex(20)
    try:
        child.stdin.write((json.dumps({"type": "input", "data": marker + "\r"}) + "\n").encode())
        child.stdin.flush()
        child.wait(timeout=20)
        out, err = child.communicate(timeout=2)
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()
    assert child.returncode == 0
    assert (tmp_path / "digest").read_text() == hashlib.sha256(marker.encode()).hexdigest()
    assert marker.encode() not in out + err
    assert out == PRIVATE_PROMPT.encode() + b"\r\nSaved to the system credential store.\r\n"


def test_sidebar_file_names_are_printed_as_data(tmp_path, capsys):
    if os.name == "nt":
        pytest.skip("Control characters cannot appear in Windows filenames")
    (tmp_path / "source\x1b[1m.py").touch()
    (tmp_path / "visible.py").touch()
    run_action("list_files", tmp_path.resolve(), "f" * 32, "")
    output = capsys.readouterr().out
    assert "\x1b" not in output
    assert output == "visible.py\n"
    folder = tmp_path / "checkout\x1b[1m"
    folder.mkdir()
    run_action("pwd", folder.resolve(), "f" * 32, "")
    assert capsys.readouterr().out.endswith("checkout\\x1b[1m\n")


def test_sidebar_git_actions_read_the_checkout_and_compare_only_unstaged_files(tmp_path, capsys):
    path = tmp_path.resolve()
    def git(*args):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)
    git("init", "-b", "main")
    (path / "tracked.txt").write_text("one\n")
    git("add", "tracked.txt")
    (path / "tracked.txt").write_text("one\ntwo\n")
    (path / "new.txt").write_text("three\n")
    scope = "b" * 32
    run_action("git_branch", path, scope, "")
    assert capsys.readouterr().out.strip() == "main"
    run_action("git_status", path, scope, "")
    status = capsys.readouterr().out
    assert "tracked.txt" in status and "new.txt" in status
    run_action("git_diff_stat", path, scope, "")
    assert capsys.readouterr().out == "tracked.txt  +1 -0\n"
