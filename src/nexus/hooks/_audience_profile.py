# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Windows profile folder from the known-folder API, moved out of ``_audience.py`` (RDR-265, nexus-9hs8z.6).

``_audience.py`` is at its line cap. Its ``_windows_profile_dir`` imports this module inside the function, so a path-loaded
copy of ``_audience.py`` with no sibling on ``sys.path`` still imports. This file is the same bytes in the plugin
(``conexus/hooks/scripts``) and in ``nexus`` (``src/nexus/hooks``); ``tests/hooks/test_audience_parity.py`` pins that.
"""
from __future__ import annotations


def windows_profile_dir() -> "str | None":
    """The profile folder from the known-folder API (``FOLDERID_Profile``)."""
    import ctypes  # noqa: PLC0415 -- Windows only; a POSIX hook never pays for it
    from ctypes import wintypes  # noqa: PLC0415 -- same

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8),
        ]

    folderid = _GUID(
        0x5E6C858F, 0x0E22, 0x4760,
        (ctypes.c_ubyte * 8)(0x9A, 0xFE, 0xEA, 0x33, 0x17, 0xB6, 0x71, 0x73),
    )
    path = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)  # type: ignore[attr-defined]
    ole32 = ctypes.WinDLL("ole32")  # type: ignore[attr-defined]
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    if shell32.SHGetKnownFolderPath(ctypes.byref(folderid), 0, None, ctypes.byref(path)) != 0:
        return None
    try:
        return path.value
    finally:
        ole32.CoTaskMemFree(path)
