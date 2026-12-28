"""Start a Windows usage probe only after its process tree is owned."""

import ctypes as ct
import sys
from ctypes.wintypes import BOOL, DWORD, HANDLE
from contextlib import ExitStack, contextmanager

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100


class BasicLimits(ct.Structure):
    _fields_ = [
        ("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", DWORD),
        ("min_working_set", ct.c_size_t), ("max_working_set", ct.c_size_t),
        ("active_processes", DWORD), ("affinity", ct.c_size_t), ("priority", DWORD), ("scheduling", DWORD),
    ]


class ExtendedLimits(ct.Structure):
    _fields_ = [("basic", BasicLimits), ("io_counters", ct.c_uint64 * 6), ("memory_limits", ct.c_size_t * 4)]


kernel = ct.WinDLL("kernel32", use_last_error=True)


def function(name, result, *args):
    call = getattr(kernel, name)
    call.restype, call.argtypes = result, args
    return call


create_job = function("CreateJobObjectW", HANDLE, ct.c_void_p, ct.c_wchar_p)
set_limits = function("SetInformationJobObject", BOOL, HANDLE, DWORD, ct.c_void_p, DWORD)
assign = function("AssignProcessToJobObject", BOOL, HANDLE, HANDLE)
open_process = function("OpenProcess", HANDLE, DWORD, BOOL, DWORD)
close = function("CloseHandle", BOOL, HANDLE)


open_directory = function("CreateFileW", HANDLE, ct.c_wchar_p, DWORD, DWORD, ct.c_void_p, DWORD, DWORD, HANDLE)
set_file_info = function("SetFileInformationByHandle", BOOL, HANDLE, DWORD, ct.c_void_p, DWORD)
DELETE = 0x10000
FILE_READ_ATTRIBUTES = 0x80
FILE_SHARE_READ_WRITE = 3
OPEN_EXISTING = 3
FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_DISPOSITION_INFO = 4


@contextmanager
def pinned_directory(path):
    """Deny renames until the verified probe has been emptied and removed."""
    import msvcrt
    import os

    handle = open_directory(str(path), DELETE | FILE_READ_ATTRIBUTES, FILE_SHARE_READ_WRITE,
                            None, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, None)
    if handle == ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)
    except OSError:
        close(handle)
        raise
    try:
        yield os.fstat(fd)
        # Delete only the exact open directory, and only if it is empty.
        delete = ct.c_ubyte(1)
        if not set_file_info(handle, FILE_DISPOSITION_INFO, ct.byref(delete), ct.sizeof(delete)):
            raise ct.WinError(ct.get_last_error())
    finally:
        os.close(fd)


def gated_command(argv):
    # A suspended process would survive a host crash before job assignment.
    # Instead, a small isolated launcher waits for one byte on the host pipe.
    # EOF before assignment exits without running the reader. Read exactly
    # one byte without buffering any of the following Codex JSON-RPC input.
    launcher = """
import os, subprocess, sys
if os.read(0, 1) == b'!':
    sys.exit(subprocess.call(sys.argv[1:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr,
                             creationflags=subprocess.CREATE_NO_WINDOW))
"""
    # A Windows venv redirector can spawn Python before we assign its
    # PID to the job. Start the interpreter itself for this stdlib helper.
    interpreter = getattr(sys, "_base_executable", None) or sys.executable
    return [interpreter, "-I", "-S", "-c", launcher, *argv]


def start(pid):
    """Return the job handle. Closing it stops even children of an exited wrapper."""
    job = create_job(None, None)
    if not job:
        raise ct.WinError(ct.get_last_error())
    try:
        limits = ExtendedLimits()
        limits.basic.flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_limits(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ct.byref(limits), ct.sizeof(limits)):
            raise ct.WinError(ct.get_last_error())
        with ExitStack() as handles:
            process = open_process(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
            if not process:
                raise ct.WinError(ct.get_last_error())
            handles.callback(close, process)
            if not assign(job, process):
                raise ct.WinError(ct.get_last_error())
        return job
    except BaseException:
        close(job)
        raise
