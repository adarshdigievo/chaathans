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
@pytest.mark.parametrize("profile_exists", [True, False])
def test_reopening_a_session_waits_for_the_selected_sign_in(tmp_path, account, monkeypatch, profile_exists):
    open_session(tmp_path)
    selected = tmp_path / "new" / "auth.json"
    if profile_exists:
        selected.parent.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(selected.parent))
    session = open_session(tmp_path)
    assert session.is_symlink() and not session.exists()
    if not profile_exists:
        selected.parent.mkdir()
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


@pytest.mark.parametrize("alias", ["symlink", "parent"])
def test_session_directory_alias_does_not_replace_its_own_link(tmp_path, account, monkeypatch, alias):
    session = open_session(tmp_path)
    selected = session.parent / ".." / session.parent.name
    if alias == "symlink":
        selected = tmp_path / "alias"
        selected.symlink_to(session.parent, target_is_directory=True)
    monkeypatch.setenv("CODEX_HOME", str(selected))
    assert open_session(tmp_path).samefile(account)
    assert session.read_text() == "first sign-in"


@pytest.mark.parametrize("indirect", [False, True])
def test_profile_link_through_session_keeps_working(tmp_path, account, monkeypatch, indirect):
    session = open_session(tmp_path)
    profile = tmp_path / "selected"
    profile.mkdir()
    target = profile / "auth.json"
    if indirect:
        target.symlink_to("forward")
        target = profile / "forward"
    target.symlink_to(os.path.relpath(session, profile))
    monkeypatch.setenv("CODEX_HOME", str(profile))
    assert open_session(tmp_path).samefile(account)
    assert (profile / "auth.json").read_text() == "first sign-in"


@pytest.mark.skipif(os.name == "nt", reason="Unix sessions can link to a pending sign-in.")
def test_profile_link_to_missing_session_does_not_create_a_loop(tmp_path, account, monkeypatch):
    session = open_session(tmp_path)
    session.unlink()
    profile = tmp_path / "selected"
    profile.mkdir()
    target = profile / "auth.json"
    target.symlink_to(session)
    monkeypatch.setenv("CODEX_HOME", str(profile))
    assert not open_session(tmp_path).is_symlink()
    session.write_text("new sign-in")
    assert target.read_text() == "new sign-in"


@pytest.mark.skipif(os.name == "nt", reason="Windows requires a readable account file.")
def test_circular_profile_leaves_the_working_link_intact(tmp_path, account, monkeypatch):
    session = open_session(tmp_path)
    profile = tmp_path / "selected"
    profile.mkdir()
    (profile / "auth.json").symlink_to("forward")
    (profile / "forward").symlink_to("auth.json")
    monkeypatch.setenv("CODEX_HOME", str(profile))
    with pytest.raises(agent_runtime.AgentError, match="link loop"):
        open_session(tmp_path)
    assert session.samefile(account)


@pytest.mark.skipif(os.name == "nt", reason="Windows checks current file identity.")
def test_independent_profile_link_can_change_its_target(tmp_path, account, monkeypatch):
    session = open_session(tmp_path)
    other = tmp_path / "selected" / "auth.json"
    other.parent.mkdir()
    other.symlink_to(account)
    monkeypatch.setenv("CODEX_HOME", str(other.parent))
    assert open_session(tmp_path).samefile(account)
    other.unlink()
    other.write_text("second sign-in")
    assert session.read_text() == "second sign-in"
    assert account.read_text() == "first sign-in"


@pytest.mark.skipif(os.name == "nt", reason="Unix checks the stored link target.")
def test_unreadable_link_stops_the_switch_cleanly(tmp_path, account, monkeypatch):
    session = open_session(tmp_path)
    readlink = os.readlink

    def unavailable(path, *args, **kwargs):
        if os.fspath(path) == str(session):
            raise FileNotFoundError(2, "Link disappeared")
        return readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", unavailable)
    with pytest.raises(agent_runtime.AgentError, match="Could not share your Codex sign-in"):
        agent_runtime.share_codex_sign_in(session.parent)
    assert session.samefile(account)


@pytest.mark.parametrize("operation", ["symlink", "replace"])
def test_failed_account_switch_preserves_the_previous_link(tmp_path, account, monkeypatch, operation):
    session = open_session(tmp_path)
    selected = tmp_path / "new" / "auth.json"
    selected.parent.mkdir()
    selected.write_text("new sign-in")
    monkeypatch.setenv("CODEX_HOME", str(selected.parent))

    original = getattr(os, operation)
    before = set(session.parent.iterdir())

    def refuse(source, target, *args, **kwargs):
        if os.fspath(source) == str(selected) or os.fspath(target) == str(session):
            raise PermissionError(13, "Permission denied")
        return original(source, target, *args, **kwargs)

    monkeypatch.setattr(os, operation, refuse)
    with pytest.raises(agent_runtime.AgentError, match="Could not share your Codex sign-in"):
        open_session(tmp_path)
    assert session.samefile(account)
    assert set(session.parent.iterdir()) == before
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
