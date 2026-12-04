# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run release.yml's ``Pack .mcpb Desktop Extension`` step in a scratch checkout.

The step is the release's whole .mcpb build: stage the lock, run the resolve gate, ``mcpb pack``, check the archive.
This runs its own ``run:`` body (the real stager, the real bundle, the real ``unzip`` check) with ``npm`` stubbed,
the resolve gate replaced by a stand-in that records its arguments and exits as told, and ``mcpb pack`` replaced by
a stand-in that zips the bundle the way its ignore file says, so a test asserts what the step produces and when it
stops. Used by tests/test_mcpb_constraints.py and tests/test_mcpb_resolve_gate.py.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests._workflow_steps import find_step, load_workflow, run_step

REPO_ROOT = Path(__file__).resolve().parent.parent
MCPB = REPO_ROOT / "mcpb"
STAGER = REPO_ROOT / "scripts" / "stage_mcpb_constraints.py"
RELEASE_CONSTRAINTS = REPO_ROOT / "src" / "nexus" / "_install" / "constraints.txt"

_FAKE_MCPB = """\
import fnmatch, pathlib, sys, zipfile

# A stand-in for `mcpb pack <dir> <out>`: zip <dir> minus what its .mcpbignore names (a glob, or a directory name
# ending in "/"; .gitignore is not read, which is the behaviour the real packer documents).
src, out = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
rules = [l.strip() for l in (src / ".mcpbignore").read_text().splitlines() if l.strip() and not l.startswith("#")]

def ignored(rel):
    for rule in rules:
        name = rule.rstrip("/")
        if any(fnmatch.fnmatch(part, name) for part in rel.parts) or fnmatch.fnmatch(rel.as_posix(), name):
            return True
    return False

with zipfile.ZipFile(out, "w") as z:
    for f in sorted(src.rglob("*")):
        rel = f.relative_to(src)
        if f.is_file() and f != out and not ignored(rel):
            z.write(f, rel.as_posix())
"""


def _release_pack_step() -> dict:
    (job,) = [j for j in load_workflow("release.yml")["jobs"].values()
              if any("Pack .mcpb Desktop Extension" in s.get("name", "") for s in j["steps"])]
    step = find_step(job, "Pack .mcpb Desktop Extension")
    return {**step, "run": "set -e\n" + step["run"]}  # a runner's default shell is `bash -e {0}`


def _pack_release(tmp_path: Path, extra_ignore: str = "") -> tuple[subprocess.CompletedProcess[str], Path]:
    """release.yml's own pack step, run in a scratch checkout (the real stager, the real bundle, the real ``unzip``
    check) with ``npm`` and the resolve gate stubbed out and ``mcpb pack`` replaced by a stand-in that zips the
    bundle the way its ignore file says. ``extra_ignore`` is appended to the bundle's ``.mcpbignore``. Returns the
    step's result and the checkout root it ran in."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(STAGER, root / "scripts" / STAGER.name)
    (root / "scripts" / "check_mcpb_resolve.py").write_text("")  # its own tests: tests/test_mcpb_resolve_gate.py
    (root / "src" / "nexus" / "_install").mkdir(parents=True)
    shutil.copy2(RELEASE_CONSTRAINTS, root / "src" / "nexus" / "_install" / "constraints.txt")
    shutil.copytree(MCPB, root / "mcpb", ignore=shutil.ignore_patterns("constraints.txt", ".venv", "__pycache__"))
    with (root / "mcpb" / ".mcpbignore").open("a", encoding="utf-8") as f:
        f.write(extra_ignore)
    (root / "dist").mkdir()
    (root / "dist" / "conexus-9.9.9-py3-none-any.whl").write_bytes(b"")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "npm").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "mcpb.py").write_text(_FAKE_MCPB)
    (stubs / "mcpb").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stubs / "mcpb.py"}" "$@"\n')
    (stubs / "python3").symlink_to(sys.executable)
    for name in ("npm", "mcpb"):
        (stubs / name).chmod(0o755)
    env = {"PATH": f"{stubs}{os.pathsep}/usr/bin{os.pathsep}/bin", "RELEASE_VERSION": "9.9.9", "HOME": str(tmp_path)}
    return run_step(_release_pack_step(), cwd=root, env=env), root

#: The resolve gate's stand-in: it writes the arguments it was called with beside the checkout's bundle and exits as
#: ``gate-exit`` says (a file, so the step's own shell decides what to do with the code).
_FAKE_GATE = """\
import json, pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
(root / "gate-argv.json").write_text(json.dumps({"argv": sys.argv[1:], "staged": (root / "mcpb" / "constraints.txt").is_file()}))
sys.exit(int((root / "gate-exit").read_text()) if (root / "gate-exit").exists() else 0)
"""

RELEASE_JOB_STEP = "Pack .mcpb Desktop Extension"


def release_job() -> dict:
    """The one release.yml job that packs the .mcpb."""
    (job,) = [j for j in load_workflow("release.yml")["jobs"].values()
              if any(RELEASE_JOB_STEP in s.get("name", "") for s in j["steps"])]
    return job


def release_pack_step() -> dict:
    step = find_step(release_job(), RELEASE_JOB_STEP)
    return {**step, "run": "set -e\n" + step["run"]}  # a runner's default shell is `bash -e {0}`


def pack_release(tmp_path: Path, extra_ignore: str = "", gate_exit: int = 0) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the pack step in a scratch checkout. ``extra_ignore`` is appended to the bundle's ``.mcpbignore`` and
    ``gate_exit`` is the resolve gate stand-in's exit code. Returns the step's result and the checkout root."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    shutil.copy2(STAGER, root / "scripts" / STAGER.name)
    (root / "scripts" / "check_mcpb_resolve.py").write_text(_FAKE_GATE)  # the real gate: tests/test_mcpb_resolve_gate.py
    (root / "gate-exit").write_text(str(gate_exit))
    (root / "src" / "nexus" / "_install").mkdir(parents=True)
    shutil.copy2(RELEASE_CONSTRAINTS, root / "src" / "nexus" / "_install" / "constraints.txt")
    shutil.copytree(MCPB, root / "mcpb", ignore=shutil.ignore_patterns("constraints.txt", ".venv", "__pycache__"))
    with (root / "mcpb" / ".mcpbignore").open("a", encoding="utf-8") as f:
        f.write(extra_ignore)
    (root / "dist").mkdir()
    (root / "dist" / "conexus-9.9.9-py3-none-any.whl").write_bytes(b"")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "npm").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "mcpb.py").write_text(_FAKE_MCPB)
    (stubs / "mcpb").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{stubs / "mcpb.py"}" "$@"\n')
    (stubs / "python3").symlink_to(sys.executable)
    for name in ("npm", "mcpb"):
        (stubs / name).chmod(0o755)
    env = {"PATH": f"{stubs}{os.pathsep}/usr/bin{os.pathsep}/bin", "RELEASE_VERSION": "9.9.9", "HOME": str(tmp_path)}
    return run_step(release_pack_step(), cwd=root, env=env), root
