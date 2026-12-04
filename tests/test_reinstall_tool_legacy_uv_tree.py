# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The checkout install path registers a legacy ``uv tool install conexus`` tree in the GC ledger (nexus-hibpr).

A behaviour test of ``scripts/reinstall-tool.sh``: it runs the real script against a stand-in ``uv``. It moved out of
``test_install_source_wiring_pins.py`` when RDR-258 Phase 6 rewrote that file's pin into this test; it skips on
Windows because the script is bash and Windows installs through ``install.ps1``.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform == "win32", reason="scripts/reinstall-tool.sh is bash; Windows has install.ps1")
def test_reinstall_tool_registers_the_legacy_tree(tmp_path: Path) -> None:
    """The checkout install path must put a legacy ``uv tool install conexus`` tree in the GC ledger, or every
    checkout-driven box never converges (nexus-hibpr). Run the real script against a stand-in ``uv`` in a scratch
    HOME: the stand-in builds a real empty venv, records a ``conexus`` distribution with its ``nx`` console script,
    and reports a ``uv tool dir`` that holds a legacy ``conexus/bin``. The script says it registered that tree, and
    the GC pass that ends it then finds the ``gen-legacy-uv-tool`` ledger entry and reaps it (nothing holds it)."""
    legacy = tmp_path / "uvtools" / "conexus"
    (legacy / "bin").mkdir(parents=True)
    source = tmp_path / "src"
    source.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    uv = bindir / "uv"
    uv.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        f'  venv) for last; do :; done; exec "{sys.executable}" -m venv --without-pip "$last";;\n'
        f'  tool) [ "$2" = dir ] && echo "{tmp_path / "uvtools"}"; exit 0;;\n'
        '  pip) [ "$2" = install ] || exit 0\n'
        '       py=""; while [ $# -gt 0 ]; do [ "$1" = --python ] && py="$2"; shift; done\n'
        '       [ -n "$py" ] || exit 0\n'
        '       for sp in "$(dirname "$py")"/../lib/python*/site-packages; do\n'
        '         mkdir -p "$sp/conexus-1.0.dist-info"\n'
        "         printf 'Metadata-Version: 2.1\\nName: conexus\\nVersion: 1.0\\n' > \"$sp/conexus-1.0.dist-info/METADATA\"\n"
        "         printf '[console_scripts]\\nnx = nexus.cli:main\\n' > \"$sp/conexus-1.0.dist-info/entry_points.txt\"\n"
        "       done;;\n"
        "esac\n"
        "exit 0\n"
    )
    uv.chmod(0o755)
    env = {
        "PATH": f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(tmp_path / "home"),
        "NX_TOOLS_DIR": str(tmp_path / "tools"), "NX_BIN_DIR": str(tmp_path / "binout"),
    }
    done = subprocess.run(
        ["bash", str(_REPO / "scripts" / "reinstall-tool.sh"), str(source)],
        capture_output=True, text=True, env=env, check=False, timeout=180,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    out = done.stdout + done.stderr
    assert f"Registered the legacy uv tree for reap once nothing runs from it: {legacy}" in out, out
    assert "gen-legacy-uv-tool" in out, "the GC pass never saw the registered ledger entry\n" + out
