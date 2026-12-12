"""Install a Linux portable ZIP's application menu entry for the current user."""

import argparse
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def exec_value(path):
    # Desktop Entry Exec quoting is applied after the general string unescaping.
    escaped = "".join("\\" + c if c in '\\"$`' else c for c in str(path))
    return '"' + escaped.replace("\\", "\\\\").replace("%", "%%") + '"'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove", action="store_true", help="Remove this copy's menu entry.")
    args = parser.parse_args()
    app = Path(__file__).resolve().parent
    xdg = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not xdg.is_absolute():
        xdg = Path.home() / ".local/share"
    menu = xdg / "applications/dev.chaathans.Chaathans.desktop"
    if any(ord(c) < 32 for c in str(app)):
        parser.error("Move the extracted app to a path without control characters.")
    target = app / "Chaathans"
    icon = str(app / "chaathans.png").replace("\\", "\\\\")
    text = (app / "chaathans.desktop").read_text(encoding="utf-8")
    text = text.replace("Exec=/usr/bin/chaathans\n", "Exec=/usr/bin/env -- " + exec_value(target) + "\n")
    text = text.replace("Icon=chaathans\n", "Icon=" + icon + "\n")
    legacy = menu.with_name("chaathans.desktop")
    if legacy.is_file() and not legacy.is_symlink() and legacy.read_text(encoding="utf-8") == text:
        if args.remove or (menu.is_file() and not menu.is_symlink() and menu.read_text(encoding="utf-8") == text):
            legacy.unlink()
        elif not menu.exists() and not menu.is_symlink():
            os.link(legacy, menu)
            legacy.unlink()
    if menu.exists() or menu.is_symlink():
        if menu.is_symlink() or menu.read_text(encoding="utf-8") != text:
            parser.error(f"Another installation owns {menu}. Remove that entry first.")
        if args.remove:
            menu.unlink()
            print(f"Removed {menu}")
        return
    if args.remove:
        return
    if not os.access(target, os.X_OK) or not (app / "chaathans.png").is_file():
        parser.error("Run the script beside the extracted Chaathans executable and icon.")
    menu.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    # Publish a fully written entry without replacing a concurrent registration.
    with NamedTemporaryFile(dir=menu.parent) as temporary:
        temporary.write(text.encode("utf-8"))
        temporary.flush()
        os.chmod(temporary.name, 0o644)
        os.link(temporary.name, menu)
    print(f"Installed {menu}")


if __name__ == "__main__":
    main()
