# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``/proc`` enumeration lists a process whose name is not UTF-8 (nexus-lyfv5).

POSIX-only: the enumeration reads ``os.sysconf``, which Windows lacks, so the whole module skips on win32 and the
Windows test set leaves it out (``.github/workflows/windows-pg-bundle-rehearsal.yml``). The state reader's case,
which runs everywhere, is in ``test_proc_stat_non_utf8.py``.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.daemon import service_registry

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the /proc enumeration reads os.sysconf, which Windows lacks")

#: ``café`` cut after the first byte of its ``é``.
_CUT_NAME = b"caf\xc3"


def _proc_root(tmp_path: Path) -> Path:
    (tmp_path / "uptime").write_text("500.00 1000.00\n", encoding="utf-8")
    proc = tmp_path / "1234"
    proc.mkdir()
    (proc / "stat").write_bytes(b"1234 (" + _CUT_NAME + b") S " + b" ".join([b"0"] * 48) + b"\n")
    (proc / "cmdline").write_bytes(b"nx\x00daemon\x00")
    return tmp_path


def test_the_enumeration_lists_a_process_with_a_name_that_is_not_utf8(tmp_path: Path) -> None:
    with patch("nexus.daemon.service_registry.PROCFS_ROOT", _proc_root(tmp_path)):
        assert [(pid, command) for pid, _age, command in service_registry._procfs_enumerate()] == [(1234, "nx daemon")]
