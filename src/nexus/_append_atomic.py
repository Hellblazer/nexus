# SPDX-License-Identifier: AGPL-3.0-or-later
"""Append to a shared log so concurrent writers never overwrite each other.

:func:`open_append_atomic` is the one place that knows the difference between POSIX and
Windows. On POSIX ``O_APPEND`` makes the kernel place each ``write`` at the end of the file.
On Windows it does not: CPython's ``os.open(..., O_APPEND)`` goes through the UCRT, which
appends by seeking to the end and then making a separate ``WriteFile``. Two writers that
read the same end offset write at the same place and the later write overwrites the
earlier one. Measured on qwent (Windows, Python 3.13.13): 40 threads each making 50
open/write/close appends lost 353 to 381 of 2000 lines, and six processes writing 200
lines each through the lease-events writer kept 985 of 1200.

Here Windows opens the file through ``CreateFileW`` with ``FILE_APPEND_DATA`` access and no
``FILE_WRITE_DATA``. A handle with only that right has no file pointer to race on: the
kernel places every write at the current end of the file. ``msvcrt.open_osfhandle(h, 0)``
turns the handle into a descriptor in binary mode with no CRT seek, so a line ends in LF.

THE BOUND. This relies on the file system serialising writes that extend a file. Local NTFS
and the POSIX local file systems do. A network file system (SMB, NFS) may not, and a log on
one can still lose or tear lines. A writer that needs more than that wants a lock.

Callers write one line per ``os.write`` call so each line lands whole.

Stdlib only, ctypes imported where used. Two places cannot import nexus and carry a
stdlib-only mirror of the Windows branch, each naming this module as the canonical one:
``nexus/_install/gc_core.py`` (it runs at install time with nexus absent) and
``conexus/hooks/scripts/_append_atomic.py`` (the plugin's hook scripts, which have no nexus
dependency; ``routing/_lib.py``, ``stop_wake_guard.py``, ``compact_checkpoint.py``,
``_audience.py`` and ``version_lockstep_action.py`` append through it).
Change the three together: the Windows test set (``tests/test_append_atomic.py`` in
``.github/workflows/windows-pg-bundle-rehearsal.yml``) runs the Windows branch of this
function and of both mirrors from several processes, and is what catches one drifting.
"""
from __future__ import annotations

import os
import sys

__all__ = ["open_append_atomic"]

#: Windows CreateFileW arguments for an append-only handle (winnt.h, fileapi.h).
_FILE_APPEND_DATA = 0x0004
_FILE_SHARE_READ_WRITE_DELETE = 0x0001 | 0x0002 | 0x0004
_CREATE_NEW = 1
_OPEN_ALWAYS = 4
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80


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
    path: str | os.PathLike[str], *, create: bool, mode: int, exclusive: bool = True,
) -> int:
    """A write-only descriptor on *path* whose every ``os.write`` lands whole at the end of the file.

    ``create=False`` opens an existing file and raises ``FileNotFoundError`` when there is none.
    ``create=True`` creates the file with *mode* (ignored on Windows, where mode bits mean
    little, and by the umask on POSIX) and, while ``exclusive`` is true, raises
    ``FileExistsError`` when it is already there: a caller that races to create the file
    catches that and calls again with ``create=False``. ``exclusive=False`` with
    ``create=True`` opens the file if it is there and creates it if not, in one call.

    On POSIX the flags are ``O_WRONLY | O_APPEND`` plus ``O_CREAT`` (and ``O_EXCL`` when
    exclusive) when creating. On Windows see the module docstring; the descriptor is
    binary, and the bound stated there applies: local NTFS and POSIX local file systems
    serialise the appends, SMB and NFS may not.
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
    disposition = (_CREATE_NEW if exclusive else _OPEN_ALWAYS) if create else _OPEN_EXISTING
    handle = create_file(os.fspath(path), _FILE_APPEND_DATA, _FILE_SHARE_READ_WRITE_DELETE, None,
                         disposition, _FILE_ATTRIBUTE_NORMAL, None)
    if handle is None or handle == invalid:
        raise win_error(get_last_error())  # ERROR_FILE_EXISTS becomes FileExistsError
    try:
        return msvcrt.open_osfhandle(handle, 0)  # binary, and no CRT seek: the kernel does the append
    except BaseException:
        close_handle(handle)
        raise
