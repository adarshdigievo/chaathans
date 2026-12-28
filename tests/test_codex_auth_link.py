"""Codex refuses to save refreshed credentials while its account file has hard links."""

import os
import sys

import pytest

from chaathans import acp_codex, agent_runtime

windows = pytest.mark.skipif(os.name != "nt", reason="Checks the Windows account link.")


@pytest.fixture
def account(tmp_path, monkeypatch):
    path = tmp_path / "account" / "auth.json"
    path.parent.mkdir()
    path.write_text("first sign-in")
    monkeypatch.setenv("CODEX_HOME", str(path.parent))
    monkeypatch.setattr(acp_codex, "probe", lambda *args, **kwargs: True)
    return path


def open_session(tmp_path):
    project, directory = tmp_path / "project", tmp_path / "session"
    project.mkdir(exist_ok=True)
    directory.mkdir(exist_ok=True)
    agent_runtime.prepare("codex", directory, sys.executable, project, False, False)
    return directory / "codex" / "auth.json"


def test_session_shares_the_account_file_without_a_hard_link(tmp_path, account):
    session = open_session(tmp_path)
    assert session.samefile(account)
    assert account.stat().st_nlink == 1


def test_open_session_sees_a_new_sign_in(tmp_path, account):
    session = open_session(tmp_path)
    # Codex saves credentials by renaming a complete file into place.
    fresh = account.with_name("fresh.tmp")
    fresh.write_text("second sign-in")
    fresh.replace(account)
    assert session.read_text() == "second sign-in"


@windows
@pytest.mark.parametrize("reopen", [False, True])
def test_legacy_hard_link_blocks_refresh_even_in_a_new_session(tmp_path, account, reopen):
    legacy = tmp_path / ("session" if reopen else "old") / "codex" / "auth.json"
    legacy.parent.mkdir(parents=True)
    legacy.hardlink_to(account)
    with pytest.raises(agent_runtime.AgentError, match="hard link"):
        open_session(tmp_path)
    assert account.stat().st_nlink == 2 and legacy.samefile(account)
    # Simulate a fresh account sign-in without changing any old session files.
    account.unlink()
    account.write_text("second sign-in")
    session = open_session(tmp_path)
    assert session.is_symlink() and session.samefile(account)
    assert account.stat().st_nlink == 1 and session.read_text() == "second sign-in"


def test_reopening_a_session_follows_a_moved_account_file(tmp_path, account, monkeypatch):
    open_session(tmp_path)
    moved = tmp_path / "moved" / "auth.json"
    moved.parent.mkdir()
    account.replace(moved)
    monkeypatch.setenv("CODEX_HOME", str(moved.parent))
    assert open_session(tmp_path).samefile(moved)


def test_reopening_a_session_uses_the_selected_account(tmp_path, account, monkeypatch):
    open_session(tmp_path)
    selected = tmp_path / "Profil été" / "auth.json"
    selected.parent.mkdir()
    selected.write_text("selected sign-in")
    monkeypatch.setenv("CODEX_HOME", str(selected.parent))
    session = open_session(tmp_path)
    assert session.is_symlink() and session.samefile(selected)
    assert session.read_text() == "selected sign-in"
    assert account.read_text() == "first sign-in"
    assert selected.stat().st_nlink == 1


@pytest.mark.skipif(os.name == "nt", reason="Unix sessions can link to a pending sign-in.")
def test_reopening_a_session_waits_for_the_selected_sign_in(tmp_path, account, monkeypatch):
    open_session(tmp_path)
    selected = tmp_path / "new" / "auth.json"
    selected.parent.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(selected.parent))
    session = open_session(tmp_path)
    assert session.is_symlink() and not session.exists()
    selected.write_text("new sign-in")
    assert session.read_text() == "new sign-in"
    assert account.read_text() == "first sign-in"


@pytest.mark.skipif(os.name == "nt", reason="Windows migrates legacy session files.")
def test_reopening_preserves_a_regular_session_file(tmp_path, account):
    session = tmp_path / "session" / "codex" / "auth.json"
    session.parent.mkdir(parents=True)
    session.write_text("session sign-in")
    assert open_session(tmp_path).read_text() == "session sign-in"
    assert not session.is_symlink()
    assert account.read_text() == "first sign-in"


def test_failed_account_switch_preserves_the_previous_link(tmp_path, account, monkeypatch):
    session = open_session(tmp_path)
    selected = tmp_path / "new" / "auth.json"
    selected.parent.mkdir()
    selected.write_text("new sign-in")
    monkeypatch.setenv("CODEX_HOME", str(selected.parent))

    symlink = os.symlink

    def refuse(source, *args, **kwargs):
        if os.fspath(source) == str(selected):
            raise PermissionError(13, "Permission denied")
        return symlink(source, *args, **kwargs)

    monkeypatch.setattr(os, "symlink", refuse)
    with pytest.raises(agent_runtime.AgentError, match="Could not share your Codex sign-in"):
        open_session(tmp_path)
    assert session.samefile(account)
    assert selected.read_text() == "new sign-in"


@windows
def test_missing_developer_mode_is_explained_without_a_hard_link(tmp_path, account, monkeypatch):
    def refuse(source, target, *args, **kwargs):
        raise OSError(22, "A required privilege is not held by the client", str(source), 1314, str(target))

    monkeypatch.setattr(os, "symlink", refuse)
    with pytest.raises(agent_runtime.AgentError, match="Turn on Developer Mode in Windows Settings"):
        open_session(tmp_path)
    assert account.stat().st_nlink == 1
    assert not list((tmp_path / "session" / "codex").glob("auth*"))
