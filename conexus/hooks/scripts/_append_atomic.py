#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Append to a shared log so concurrent hooks never overwrite each other. Stdlib only, no ``nexus`` import.

A stdlib-only copy of ``nexus._append_atomic.open_append_atomic``, which is the CANONICAL helper: read its docstring for the
measurements, the Windows mechanism and the bound (local file systems only; SMB and NFS may not serialise appends). A hook
script runs with no ``nexus`` importable, so it cannot import that module and carries this one beside it, the way
``_endpoint_resolve.py`` carries the endpoint rules. Change the copies together: ``src/nexus/_append_atomic.py`` (canonical),
this file, ``nexus/_install/gc_core.py`` (its ``_open_append``). ``tests/test_append_atomic.py`` drives the Windows branch of
each from several processes and is what catches one drifting.

In short: POSIX is ``O_APPEND``. On Windows the CRT's ``O_APPEND`` seeks to the end and then makes a separate ``WriteFile``, so
two hooks that append at the same moment overwrite each other's line (six processes lost 20 to 30 percent of their lines on
qwent). Here Windows opens the file through ``CreateFileW`` with ``FILE_APPEND_DATA`` access only, which leaves the handle no
file pointer to race on, and ``msvcrt.open_osfhandle(h, 0)`` makes it a binary descriptor: a line ends in LF alone.

Callers write one line per ``os.write`` call so each line lands whole.
"""
from __future__ import annotations

import os
import sys

__all__ = ["open_append_atomic"]


#: The kernel32 pieces the Windows branch needs, built on the first Windows call and reused: a
#: ``WinDLL`` load and the argtypes/restype assignments cost per call, and a hook process makes
#: several. Stays None on POSIX, which never imports ctypes. Holds (win_error, get_last_error,
#: create_file, close_handle, invalid_handle_value). Two threads racing the first call build it
#: twice and store equivalent tuples.
_WIN32_API: "tuple | None" = None


def _win32_api() -> tuple:
    global _WIN32_API
    if _WIN32_API is None:
        import ctypes  # noqa: PLC0415 -- Windows only
        from ctypes import wintypes  # noqa: PLC0415 -- Windows only

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        create_file.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        _WIN32_API = (ctypes.WinError, ctypes.get_last_error, create_file, close_handle,
                      wintypes.HANDLE(-1).value)
    return _WIN32_API


def open_append_atomic(
    path: "str | os.PathLike[str]", *, create: bool, mode: int, exclusive: bool = True,
) -> int:
    """A write-only descriptor on *path* whose every ``os.write`` lands whole at the end of the file.

    Same contract as ``nexus._append_atomic.open_append_atomic``. ``create=False`` opens an existing file and raises
    ``FileNotFoundError`` when there is none. ``create=True`` creates it with *mode* (ignored on Windows, and by the umask on
    POSIX); while ``exclusive`` is true it raises ``FileExistsError`` when the file is there, and ``exclusive=False`` opens the
    file if it is there and creates it if not, in one call.
    """
    if sys.platform != "win32":
        flags = os.O_WRONLY | os.O_APPEND
        if not create:
            return os.open(path, flags)
        if exclusive:
            flags |= os.O_EXCL
        return os.open(path, flags | os.O_CREAT, mode)
    import msvcrt  # noqa: PLC0415 -- Windows only

    win_error, get_last_error, create_file, close_handle, invalid = _win32_api()
    # FILE_APPEND_DATA, share read|write|delete, then CREATE_NEW / OPEN_ALWAYS / OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    disposition = (1 if exclusive else 4) if create else 3
    handle = create_file(os.fspath(path), 0x0004, 0x0007, None, disposition, 0x80, None)
    if handle is None or handle == invalid:
        raise win_error(get_last_error())  # ERROR_FILE_EXISTS becomes FileExistsError
    try:
        return msvcrt.open_osfhandle(handle, 0)  # binary, and no CRT seek: the kernel does the append
    except BaseException:
        close_handle(handle)
        raise
