# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: tests/_cloud_leg_egress_guard; tests/scripts/test_cloud_leg.py
# class: A
"""The harness side of the cloud-leg egress guard: the environment a ``cloud-leg.sh`` test runs under, and the check
of what the guard logged. The guard itself is ``tests/_cloud_leg_egress_guard/sitecustomize.py``."""
from __future__ import annotations

import subprocess
from pathlib import Path

GUARD_DIR = Path(__file__).resolve().parent / "_cloud_leg_egress_guard"
EDGE_VERSION_URL = "https://api.conexus-nexus.com/version"
#: Programs a real run would use to reach the network and that a Python guard cannot see; each is a logging shim.
SHIMMED = ("uv", "curl", "wget", "nc")


def _shim_dir(tmp_path: Path) -> Path:
    shims = tmp_path / "egress-shims"
    shims.mkdir(exist_ok=True)
    for name in SHIMMED:
        p = shims / name
        p.write_text(f'#!/bin/bash\nprintf "shim\\t%s\\n" {name} >> "$NX_TEST_EGRESS_LOG"\n'
                     f'echo "egress guard: {name} is not allowed in a unit test" >&2\nexit 97\n')
        p.chmod(0o755)
    return shims


def guard_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """The variables that put the guard in every Python the leg starts, and the directory of PATH shims."""
    env = {"PYTHONPATH": str(GUARD_DIR), "NX_TEST_EGRESS_LOG": str(tmp_path / "egress.log"),
           "NX_TEST_EDGE_VERSION_URL": EDGE_VERSION_URL, "NX_TEST_EDGE_VERSION_BODY": '{"release_version": "1.0.0"}'}
    return env, _shim_dir(tmp_path)


def check_egress(tmp_path: Path, cp: subprocess.CompletedProcess[str], *, refused_hosts: tuple[str, ...] = (),
                 expect_answered: int = 0) -> None:
    """Assert the guard installed, answered exactly *expect_answered* /version reads, and refused nothing but *refused_hosts*."""
    log = tmp_path / "egress.log"
    lines = log.read_text().splitlines() if log.exists() else []
    assert any(ln.startswith("ready\t") for ln in lines), ("the egress guard never installed", cp.stderr[-600:])
    answered = [ln for ln in lines if ln.startswith("answered\t")]
    assert len(answered) == expect_answered, ("GET /version reads", expect_answered, answered, cp.stderr[-600:])
    refused = [ln for ln in lines if not ln.startswith(("ready\t", "answered\t")) and ln.split("\t", 1)[-1] not in refused_hosts]
    assert refused == [], ("the leg reached for a host that is not loopback", refused, cp.stderr[-600:])
