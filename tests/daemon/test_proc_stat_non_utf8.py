# SPDX-License-Identifier: AGPL-3.0-or-later
"""A process name that is not UTF-8 does not break the ``/proc/<pid>/stat`` readers (nexus-lyfv5).

The name is the second field of ``stat``, raw bytes the process chose, and the kernel cuts it at 15 bytes, which can
cut a multibyte character in half. Both readers decoded the whole file as UTF-8: ``process_state`` raised
``UnicodeDecodeError`` out of ``pid_running``, and the ``/proc`` enumeration left the process out of its listing.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.daemon import service_registry

#: ``café`` cut after the first byte of its ``é``.
_CUT_NAME = b"caf\xc3"


def _proc_root(tmp_path: Path, state: bytes) -> Path:
    (tmp_path / "uptime").write_text("500.00 1000.00\n", encoding="utf-8")
    proc = tmp_path / "1234"
    proc.mkdir()
    (proc / "stat").write_bytes(b"1234 (" + _CUT_NAME + b") " + state + b" " + b" ".join([b"0"] * 48) + b"\n")
    (proc / "cmdline").write_bytes(b"nx\x00daemon\x00")
    return tmp_path


@pytest.mark.parametrize("state", ["S", "Z"])
def test_the_state_of_a_process_with_a_name_that_is_not_utf8(tmp_path: Path, state: str) -> None:
    with patch("nexus.daemon.service_registry.PROCFS_ROOT", _proc_root(tmp_path, state.encode())):
        assert service_registry.process_state(1234, platform="linux") == state


@pytest.mark.skipif(sys.platform == "win32", reason="the /proc enumeration reads os.sysconf, which Windows lacks")
def test_the_enumeration_lists_a_process_with_a_name_that_is_not_utf8(tmp_path: Path) -> None:
    with patch("nexus.daemon.service_registry.PROCFS_ROOT", _proc_root(tmp_path, b"S")):
        assert [(pid, command) for pid, _age, command in service_registry._procfs_enumerate()] == [(1234, "nx daemon")]
