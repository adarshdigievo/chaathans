import os
from functools import partial
from hashlib import sha256
from types import SimpleNamespace

from chaathans import acp_workspace, peers, windows_source


def test_windows_dispatch_preserves_file_and_byte_budgets(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    for name, data in (("a.py", b"one"), ("b.py", b"four"), ("c.py", b"x")):
        (root / name).write_bytes(data)
    file_names = {p.stat().st_ino: p for p in root.iterdir()}

    # Route through the real portable traversal. Substitute only the native handle query on macOS/Linux.
    if os.name != "nt":
        monkeypatch.setattr(acp_workspace, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(
            windows_source,
            "snapshot",
            partial(windows_source.snapshot, handle_path=lambda fd: file_names[os.fstat(fd).st_ino]),
        )
    assert list(acp_workspace.snapshot(root, max_files=1)) == ["a.py"]
    snapshot = acp_workspace.snapshot(root, max_bytes=4)
    assert list(snapshot) == ["a.py", "c.py"]
    assert sum(len(d["text"].encode()) for d in snapshot.values()) == 4
    assert acp_workspace.snapshot(root, max_files=0) == {}


def test_helper_reads_named_source_after_automatic_scan_limit(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for n in range(1600):
        (root / f"a{n:04}.py").touch()
    source = ("# Later file\r\n" + "é" * 11500).encode("utf-8")
    (root / "z.py").write_bytes(source)
    (root / "z-big.py").write_bytes(b"a" * (acp_workspace.MAX_FILE + 1))
    (root / "z-binary.py").write_bytes(b"a\0b")
    (root / "z-private.py").write_text("private", encoding="utf-8")
    (root / "z-other.ini").write_text("unsupported", encoding="utf-8")
    (root / "z-settings.py").write_text("password = 'example-only-synthetic-123'", encoding="utf-8")
    outside = tmp_path / "ordinary.txt"
    outside.write_text("outside this project's source", encoding="utf-8")
    (root / "z-linked.txt").hardlink_to(outside)
    hidden = root / ".internal"
    hidden.mkdir()
    (hidden / "note.md").write_text("private", encoding="utf-8")
    selected = [
        "z.py",
        "z-big.py",
        "z-binary.py",
        "z-private.py",
        "z-other.ini",
        ".internal/note.md",
        "z-settings.py",
        "z-linked.txt",
    ]
    result = peers.source_context(root, "Read the last source file", selected)
    assert set(result["files"]) == {"z.py", "z-private.py", "z-other.ini", "z-settings.py"}
    assert result["files"]["z.py"] == {
        "text": source.decode()[:10000],
        "truncated": True,
        "sha256": sha256(source).hexdigest(),
    }
    assert result["available_paths"][0] == "z.py"
    assert len(result["available_paths"]) == 140


def test_windows_staging_uses_the_verified_handle_and_preserves_executable_mode(tmp_path, monkeypatch):
    import contextlib
    import shutil
    import subprocess
    from pathlib import Path

    from chaathans import git_actions, project_inspect

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], stderr=subprocess.DEVNULL)

    git("init", "-b", "main")
    source = tmp_path / "task.py"
    source.write_bytes(b"initial\n")
    git("add", "task.py")
    git("update-index", "--chmod=+x", "task.py")
    source.write_bytes(b"approved contents\n")
    used_handles = []

    if os.name != "nt":

        class WindowsOS:
            name = "nt"

            def __getattr__(self, name):
                return getattr(os, name)

        binary = shutil.which("git")
        which = shutil.which
        monkeypatch.setattr(
            shutil, "which", lambda name, *a, **kw: binary if name == "git.exe" else which(name, *a, **kw)
        )
        monkeypatch.setattr(git_actions, "os", WindowsOS())
        monkeypatch.setattr(project_inspect, "os", WindowsOS())

        def confirm(fd):
            assert os.path.samestat(os.fstat(fd), source.stat())
            used_handles.append(fd)
            return source

        monkeypatch.setattr(windows_source, "final_handle_path", confirm)
    else:
        confirm = windows_source.final_handle_path

        def record(fd):
            used_handles.append(fd)
            return confirm(fd)

        monkeypatch.setattr(windows_source, "final_handle_path", record)

    opened = []
    lock_index = git_actions.locked_index

    @contextlib.contextmanager
    def record_lock(root):
        with lock_index(root) as locked:
            opened.append(locked[2])
            yield locked

    monkeypatch.setattr(git_actions, "locked_index", record_lock)
    replace = git_actions.os.replace

    def closed_before_publish(original, target):
        if Path(original).name == "index.lock":
            assert opened[-1].closed
        replace(original, target)

    monkeypatch.setattr(git_actions.os, "replace", closed_before_publish)

    draft = git_actions.draft(tmp_path, {"action": "stage", "paths": ["task.py"]})
    assert draft["files"][0]["mode"] == "100755"
    output = git("show", ":task.py")
    assert output == b"initial\n"
    git_actions.apply_local(tmp_path, draft)
    assert git("show", ":task.py") == b"approved contents\n"
    assert git("ls-files", "--stage", "task.py").startswith(b"100755 ")
    assert len(used_handles) >= 2 and (tmp_path / ".git" / "index.lock").exists() is False
