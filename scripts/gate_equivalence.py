#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.16; service,scripts/upgrade_boot_writes.py,tests/e2e/cloud-leg.sh
# class: A
"""Report which gate inputs differ between a green run and a candidate (nexus-zzbtl.16).

    python3 scripts/gate_equivalence.py --leg engine-3h <green-commit-or-tree> HEAD

Report mode, owner release. EQUIVALENT and DIFFERS both exit 0. Read the
verdict, never the exit status, to reuse evidence. UNVERIFIED exits 2.
This compares Git inputs only. The caller still needs a complete green run
of the same leg with the same external inputs: the host's PostgreSQL and
pgvector, the JDK, uv and Python, the published clients 3h upgrades from, and
the leg's start and options. Nothing here checks those.

Engine legs only. A docs-readers or write-seam proof is judged by the push
gate's own rules (scripts/push_check_gate.py: the docs-readers patch-id carry
of Sam's 2026-12-16 ruling, the write-seam exact tree), never by this script.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from native_trip_wire_svc import INPUT_PREFIXES as NATIVE_INPUTS

# Files, directories (trailing slash) and filename prefixes (trailing *).
_BUILD: tuple[str, ...] = ("service/", "scripts/build-gate-jar.sh", "scripts/mvnw-leased.sh",
                           "scripts/lib/", "src/nexus/engine_version.py")
_ENV: tuple[str, ...] = ("pyproject.toml", "uv.lock", "constraints.txt", "overrides.txt")
_WHEEL: tuple[str, ...] = (*_ENV, "src/", "conexus/plans/", "conexus/daemon/", "dt/scripts/", "README.md", "LICENSE")
_SUBSTRATE: tuple[str, ...] = ("tests/_*", "tests/db/_*", "tests/fixtures/")
_JAVA: tuple[str, ...] = (
    "service/", ".github/workflows/service-ci.yml", ".github/actions/", "tests/quarantine.toml", "tests/_quarantine_registry.py",
    "scripts/lib/", "scripts/quarantine_report.py", "scripts/ddl_ratchet.py", "scripts/native_jar_listing.py",
    "scripts/assert_integration_group_ran.py", "scripts/assert_rehearsal_ran.py", "scripts/assert_rerank_inference_ran.py",
    "scripts/assert_bge_gates_ran.py",
)
# 3h boots this checkout's client (uv run --project REPO nx daemon service
# start, nx doctor) and the seed imports nexus.db and nexus.catalog, so the
# whole wheel is an input, not just the engine build.
_BOOT: tuple[str, ...] = (*_BUILD, *_WHEEL, "scripts/upgrade_boot_writes.py", "scripts/upgrade_boot_seed.py")
_ROUTES: tuple[str, ...] = (
    *_BUILD, *_WHEEL, *_SUBSTRATE, "tests/e2e/cloud-leg.sh", "tests/e2e/lib/cloud_leg*", "tests/e2e/lib/python.sh",
    "tests/e2e/lib/candidate_sandbox*", "tests/e2e/lib/engine_holder.py", "scripts/check_wire_contract_pairing.py",
    "docs/wire-contract-pending.md",
)
_INPUTS: dict[str, tuple[str, ...]] = {
    "engine-java": _JAVA,
    "engine-native": NATIVE_INPUTS,
    "engine-3h": _BOOT,
    "engine-3j": _ROUTES,
    "engine": (*_JAVA, *NATIVE_INPUTS, *_BOOT, *_ROUTES),
}


class Unverified(Exception):
    """No usable comparison (including an empty input set)."""


@dataclass(frozen=True)
class Comparison:
    leg: str
    before: str
    after: str
    examined: int
    changed: tuple[str, ...]

    def report(self) -> str:
        verdict = "DIFFERS" if self.changed else "EQUIVALENT"
        paths = " ".join(json.dumps(path) for path in self.changed)
        return (f"{verdict} {self.leg} from={self.before[:12]} to={self.after[:12]} "
                f"examined={self.examined} changed={len(self.changed)} {paths}").rstrip()


def _git(repo: Path, *args: str) -> bytes:
    env = os.environ.copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX"):
        env.pop(key, None)
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args], env=env, capture_output=True)
    if result.returncode:
        raise Unverified(f"git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def _inputs(repo: Path, rev: str, paths: tuple[str, ...]) -> tuple[str, dict[bytes, bytes]]:
    tree = _git(repo, "rev-parse", "--verify", "--end-of-options", f"{rev}^{{tree}}").decode("ascii").strip()
    # ls-tree emits mode, type and full object ID. Comparing by raw path
    # preserves renames out of scope, mode changes and unusual filenames.
    entries = _git(repo, "ls-tree", "-rz", "--full-tree", tree)
    exact = {p.encode() for p in paths if not p.endswith(("/", "*"))}
    prefixes = tuple(p.removesuffix("*").encode() for p in paths if p.endswith(("/", "*")))
    files = {}
    for entry in entries.split(b"\0"):
        if entry:
            identity, path = entry.split(b"\t", 1)
            if path in exact or path.startswith(prefixes):
                files[path] = identity
    return tree, files


def compare(repo: Path, leg: str, before: str, after: str) -> Comparison:
    """Compare endpoint trees, irrespective of ancestry or intervening changes."""
    if not (paths := _INPUTS.get(leg)):
        raise Unverified(f"unknown leg or empty input set: {leg}")
    base, old = _inputs(repo, before, paths)
    tip, new = _inputs(repo, after, paths)
    names = old.keys() | new.keys()
    # A surviving driver alone must never prove a missing subject.
    if not any(name.startswith(b"service/") for name in names):
        raise Unverified(f"empty service/ input set for {leg}")
    changed = tuple(os.fsdecode(name) for name in sorted(names) if old.get(name) != new.get(name))
    return Comparison(leg, base, tip, len(names), changed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leg", choices=sorted(_INPUTS), required=True)
    parser.add_argument("before", help="tree or commit of the complete green run")
    parser.add_argument("after", nargs="?", default="HEAD", help="candidate tree or commit (default HEAD)")
    args = parser.parse_args(argv)
    try:
        sys.stdout.write(compare(Path.cwd(), args.leg, args.before, args.after).report() + "\n")
    except Unverified as exc:
        sys.stderr.write(f"UNVERIFIED {args.leg}: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
