# SPDX-License-Identifier: AGPL-3.0-or-later
"""macOS ``KERN_PROCARGS2``: one process's arguments and environment as they were at exec, through ``sysctl``.

Linux reads ``/proc/<pid>/cmdline`` and ``environ``, and Windows asks the kernel
(:mod:`nexus._install.winproc_core`). ``ps`` on macOS offers only the joined command line, in which an argument that
holds a space cannot be told from two. Both reads work only for a process of the same user. Stdlib only; moved from
``daemon/service_registry.py`` (nexus-fban1), which imports the environment half back.
"""
from __future__ import annotations

import struct
from typing import Any

#: Upper bound on a KERN_PROCARGS2 block we will allocate for (macOS ARG_MAX is
#: 1 MiB; anything far past that is not a real exec block).
_MAX_PROCARGS2_BYTES: int = 8 * 1024 * 1024


def _split_procargs2(data: bytes) -> tuple[list[bytes], bytes] | None:
    """``(argv, the bytes after it)`` of a ``KERN_PROCARGS2`` block, or ``None``.

    Layout: ``int32 argc`` (host order), the exec path and its NUL, NUL
    padding, ``argc`` NUL-terminated argv strings, then the environment
    strings, each NUL-terminated.

    nexus-wnbba: the padding rounds the exec path and its NUL up to a multiple
    of 8 bytes, so argv[0] starts at ``4 + roundup(len(path) + 1, 8)``
    (measured on Darwin 27 arm64, 2026-10-21: exec paths of 14 to 30 bytes,
    argv[0] empty and not). Skipping NULs instead swallows an empty argv[0],
    which is itself one NUL, and reads every later string one place off. When
    the bytes up to that offset are not all NUL (a block that does not follow
    the rule), the parse falls back to skipping the NUL run.

    Every length is checked before it is used. ``None`` for fewer than 4
    bytes, a negative ``argc``, an exec path with no terminator, or fewer than
    ``argc`` argv strings (``argc`` too big, or a block truncated inside argv).
    """
    if len(data) < 4:
        return None
    try:
        (argc,) = struct.unpack_from("i", data, 0)
    except struct.error:
        return None
    if argc < 0:
        return None
    pos = data.find(b"\x00", 4)
    if pos < 0:
        return None  # no exec-path terminator
    path_with_nul = pos + 1 - 4
    argv_start = 4 + -(-path_with_nul // 8) * 8
    if argv_start <= len(data) and not data[pos:argv_start].strip(b"\x00"):
        pos = argv_start  # the kernel's padding rule: an empty argv[0] stays an argv string
    else:
        while pos < len(data) and data[pos] == 0:
            pos += 1  # a block off the rule: skip the NUL run after the exec path
    argv: list[bytes] = []
    for _ in range(argc):
        end = data.find(b"\x00", pos)
        if end < 0:
            return None  # fewer argv strings than argc claims
        argv.append(data[pos:end])
        pos = end + 1
    return argv, data[pos:]


def parse_procargs2_environment(data: bytes) -> list[bytes] | None:
    """The environment entries of a macOS ``KERN_PROCARGS2`` block, or
    ``None`` when the block is not internally consistent (nexus-oacd3).

    A pure function over bytes so every platform's tests exercise it. ``None``
    (never ``[]`` and never a slice of the wrong region) for a block whose argv
    does not parse (:func:`_split_procargs2`) and for an environment region
    whose last entry is unterminated (a truncated read). A block with an empty
    environment is a clean ``[]``.
    """
    split = _split_procargs2(data)
    if split is None:
        return None
    rest = split[1]
    if rest and not rest.endswith(b"\x00"):
        return None  # last environment entry cut off
    return [part for part in rest.split(b"\x00") if part]


def _load_libc() -> Any:
    """The process's libc through ctypes; a seam so a test can stand in a libc
    that lacks ``sysctl`` without patching ``ctypes`` process-wide."""
    import ctypes  # noqa: PLC0415 — deferred: only the macOS branch needs it

    return ctypes.CDLL(None, use_errno=True)


def _procargs2_block(pid: int) -> bytes | None:
    """``KERN_PROCARGS2`` for *pid*, or ``None`` when the sysctl refuses (a process of another user, or gone) or
    reports an implausible size."""
    import ctypes  # noqa: PLC0415 — deferred: only the macOS branch needs it

    libc = _load_libc()
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2, pid
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
        return None
    if size.value < 4 or size.value > _MAX_PROCARGS2_BYTES:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return None
    return buf.raw[: min(size.value, len(buf))]


def darwin_procargs_environment(pid: int) -> list[bytes] | None:
    """The environment entries of *pid*, or ``None``. A libc without ``sysctl`` raises ``AttributeError``."""
    block = _procargs2_block(pid)
    return None if block is None else parse_procargs2_environment(block)


def darwin_argv(pid: int) -> list[str] | None:
    """The argv of *pid*, each argument whole, or ``None`` when it cannot be read. Never raises."""
    try:
        block = _procargs2_block(pid)
    except (OSError, ValueError, AttributeError, OverflowError):
        return None
    split = None if block is None else _split_procargs2(block)
    return None if split is None else [part.decode("utf-8", "replace") for part in split[0]]
