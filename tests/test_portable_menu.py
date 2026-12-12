import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


DESKTOP = Path(__file__).resolve().parents[1] / "desktop"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="The XDG menu is shipped in the Linux package")


def portable(folder):
    folder.mkdir()
    for name in ("chaathans.desktop", "chaathans.png"):
        shutil.copy(DESKTOP / "assets" / name, folder)
    shutil.copy(DESKTOP / "scripts/portable-menu.py", folder)
    binary = folder / "Chaathans"
    binary.touch(mode=0o755)
    return folder / "portable-menu.py"


def test_install_and_remove_only_this_extracted_copys_menu(tmp_path):
    xdg = tmp_path / "xdg data"
    env = {**os.environ, "XDG_DATA_HOME": str(xdg)}
    path = portable(tmp_path / 'Working 20% "$ tests')
    second = portable(tmp_path / "another copy")
    menu = xdg / "applications/dev.chaathans.Chaathans.desktop"

    def run(script, *arguments):
        return subprocess.run([sys.executable, script, *arguments], capture_output=True, text=True, env=env)

    assert run(path).returncode == 0
    content = menu.read_text()
    old_menu = menu.with_name("chaathans.desktop")
    menu.rename(old_menu)
    assert run(path).returncode == 0
    assert menu.read_text() == content and not old_menu.exists()
    assert '20%% ' in content and 'Icon=' + str(path.parent / "chaathans.png") in content
    if validator := shutil.which("desktop-file-validate"):
        subprocess.run([validator, menu], check=True)
    assert run(path).returncode == 0
    assert run(second).returncode != 0
    assert run(second, "--remove").returncode != 0
    assert menu.read_text() == content
    assert run(path, "--remove").returncode == 0
    assert not menu.exists()
    assert run(path, "--remove").returncode == 0
    menu.symlink_to(path)
    assert run(path).returncode != 0
    assert menu.is_symlink() and path.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Exercises the native freedesktop launcher")
def test_glib_launches_executable_from_registered_entry(tmp_path, monkeypatch):
    import ctypes
    import ctypes.util
    import time

    library = ctypes.util.find_library("gio-2.0")
    if not library:
        pytest.skip("GIO is unavailable")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    marker = tmp_path / "marker"
    monkeypatch.setenv("CHAATHANS_MENU_TEST_RECEIPT", str(marker))
    script = portable(tmp_path / '20% "quoted" `executable` $path')
    target = script.parent / "Chaathans"
    target.write_text('#!/bin/sh\nprintf launch > "$CHAATHANS_MENU_TEST_RECEIPT"\n')
    subprocess.run([sys.executable, script], check=True)
    gio = ctypes.CDLL(library)
    gio.g_desktop_app_info_new_from_filename.argtypes = [ctypes.c_char_p]
    gio.g_desktop_app_info_new_from_filename.restype = ctypes.c_void_p
    gio.g_app_info_launch.argtypes = [ctypes.c_void_p] * 4
    gio.g_object_unref.argtypes = [ctypes.c_void_p]
    app = gio.g_desktop_app_info_new_from_filename(os.fsencode(tmp_path / "xdg/applications/dev.chaathans.Chaathans.desktop"))
    assert app
    try:
        assert gio.g_app_info_launch(app, None, None, None)
    finally:
        gio.g_object_unref(app)
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.read_text() == "launch"
