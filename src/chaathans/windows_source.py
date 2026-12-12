"""Bounded source excerpts on hosts without POSIX directory file descriptors."""

import ctypes
import os
import stat
from pathlib import Path

from . import acp_workspace


def reparse(info):
    return bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ) or stat.S_ISLNK(info.st_mode)


def open_source(path):
    if os.name != "nt":
        return path.open("rb")
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    # FILE_FLAG_OPEN_REPARSE_POINT prevents a late replacement of the final
    # path component from redirecting our read to its target.
    handle = create(str(path), 0x80000000, 7, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    return os.fdopen(fd, "rb")


def final_handle_path(fd):
    """Resolve the open handle, which remains bound to the same file during the read."""
    import msvcrt
    from ctypes import wintypes

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    query.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    query.restype = wintypes.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    count = query(msvcrt.get_osfhandle(fd), buf, len(buf), 0)
    if not 0 < count < len(buf):
        raise OSError("Cannot confirm the path of this file handle.")
    value = buf.value
    if value.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + value[8:])
    return Path(value.removeprefix("\\\\?\\"))


def snapshot(project, handle_path=final_handle_path, *, max_files=5000, max_bytes=acp_workspace.MAX_SNAPSHOT, paths=None,
             review=False, committed=False):
    root = Path(project).absolute()
    if reparse(root.lstat()) or not root.is_dir():
        raise RuntimeError("Choose an ordinary project folder.")
    root = root.resolve(strict=True)
    if root == Path.home().resolve() or root == Path(root.anchor):
        raise RuntimeError("Choose an ordinary project folder.")
    path_allowed = acp_workspace.pr_review_source.repository_path if committed else acp_workspace.source_path
    pending = [root]
    selected = acp_workspace.selected_directories(paths)
    visited = 0
    files = {}
    max_files = min(max_files, 5000)
    maximum = min(max_bytes, acp_workspace.MAX_SNAPSHOT)
    while pending and visited < 5000 and maximum > 0 and len(files) < max_files:
        directory = pending.pop()
        visited += 1
        try:
            if reparse(directory.lstat()) or directory.resolve(strict=True) != directory:
                continue
            children = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        directories = []
        for path in children:
            relative = path.relative_to(root)
            if len(relative.parts) > 24 or not path_allowed(relative.as_posix()):
                continue
            name = relative.as_posix()
            if paths is not None and name not in paths and name not in selected:
                continue
            try:
                info = path.lstat()
                if reparse(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if selected is None or name in selected:
                        directories.append(path)
                    continue
                allowed = min(acp_workspace.MAX_FILE, maximum)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or paths is not None and name not in paths
                    or info.st_nlink != 1
                    or info.st_size > allowed
                    or not path_allowed(name)
                ):
                    continue
                with open_source(path) as reader:
                    opened = os.fstat(reader.fileno())
                    if (
                        reparse(opened)
                        or not stat.S_ISREG(opened.st_mode)
                        or opened.st_nlink != 1
                        or (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino)
                        or handle_path(reader.fileno()) != path
                    ):
                        continue
                    raw = reader.read(allowed + 1)
                if len(raw) > allowed:
                    continue
                item = acp_workspace.pr_review_source.tree_record(name, raw) if committed else acp_workspace.pr_review_source.record(name, raw)[0]
                if item is None:
                    continue
            except (OSError, UnicodeError, ValueError):
                continue
            files[name] = item
            maximum -= len(raw)
            if maximum <= 0 or len(files) >= max_files:
                break
        pending.extend(reversed(directories))
    return files
