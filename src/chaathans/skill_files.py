"""Stage companion files from an imported skill in its private session folder."""

import os
import stat
from pathlib import Path

from . import acp_workspace, windows_source


# Skill packages can ship templates, fonts and other resources alongside SKILL.md.
ASSET_TYPES = frozenset(
    ".pdf .svg .png .jpg .jpeg .webp .gif .ico .avif .woff .woff2 .otf .ttf "
    ".pptx .docx .xlsx .odt .odp .ods .csv .tsv .jsonl .jinja .j2 .ps1 .bash".split()
)


def _stage(reader, target, info):
    opened = os.fstat(reader.fileno())
    if (
        not stat.S_ISREG(opened.st_mode)
        or opened.st_nlink != 1
        or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino)
    ):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tail = ""
    with target.open("xb") as writer:
        while chunk := reader.read(64 * 1024):
            text = tail + chunk.decode("latin1")
            if acp_workspace.SECRET.search(text):
                break
            writer.write(chunk)
            tail = text[-512:]
        else:
            # Native skill tools can execute a script directly if its author marked it executable.
            target.chmod(0o500 if opened.st_mode & stat.S_IXUSR else 0o400)
            return
    target.unlink()


def copy_companions(source, destination):
    root = Path(source).resolve(strict=True)
    if not root.is_dir() or root == Path.home().resolve() or root == Path(root.anchor):
        raise ValueError("Choose a skill folder.")
    if destination.resolve().is_relative_to(root):
        raise ValueError("The session directory must be outside the imported skill folder.")
    windows = os.name == "nt"
    walker = os.walk(root) if windows else os.fwalk(root, follow_symlinks=False)
    for directory, dirs, names, *handles in walker:
        folder = Path(directory)
        dirs[:] = [
            name for name in dirs
            if acp_workspace.permitted(name)
            and not (windows and windows_source.reparse((folder / name).lstat()))
        ]
        for name in names:
            path = folder / name
            relative = path.relative_to(root)
            if relative == Path("SKILL.md") or not acp_workspace.permitted(name):
                continue
            if path.suffix.lower() not in ASSET_TYPES and not acp_workspace.source_path(relative.as_posix()):
                continue
            info = path.lstat() if windows else os.stat(name, dir_fd=handles[0], follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or windows_source.reparse(info):
                continue
            if windows:
                with windows_source.open_source(path) as reader:
                    if windows_source.final_handle_path(reader.fileno()) == path:
                        _stage(reader, destination / relative, info)
            else:
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(name, flags, dir_fd=handles[0]), "rb") as reader:
                    _stage(reader, destination / relative, info)
