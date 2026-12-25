# SPDX-License-Identifier: AGPL-3.0-or-later
"""A process name that is not UTF-8 does not break the ``/proc/<pid>/stat`` readers (nexus-lyfv5).

The name is the second field of ``stat``, raw bytes the process chose, and the kernel cuts it at 15 bytes, which can
cut a multibyte character in half. Both readers decoded the whole file as UTF-8: ``process_state`` raised
``UnicodeDecodeError`` out of ``pid_running``, and the ``/proc`` enumeration left the process out of its listing. The enumeration case is POSIX-only and lives in
``test_proc_enumeration_non_utf8_posix.py``, which the Windows test set leaves out.
"""
from __future__ import annotations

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

