#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.1; scripts/stage0_checks.py,scripts/push_check_gate.py
# class: A
"""The hand-over from stage 0 to the push gate (nexus-zzbtl.1, the residual of plan-audit round 1).

One push must not run the same light check twice. ``scripts/stage0_checks.py`` runs the light legs of ``scripts/push_check_gate.py``
(file-size, changelog, context-budget, ruff, wire-ledger) first and writes what each did here, one JSON file keyed by the tip's tree
id and the remote base it was judged against. The gate reads the file and skips a leg that is green for the same tree and the same
base. A file for another tree or base, a missing file and an unreadable one hand over nothing: the gate then runs everything, as it
did before stage 0 existed.

Stdlib only: the gate imports this module, and it must load wherever the gate does.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

VERSION = 1
#: The gate legs stage 0 owns. The gate's other legs (changelog-coverage, cloud-leg, plugin-ledger, pg-cluster and the proofs) stay the gate's.
HANDOVER_LEGS = ("file-size", "changelog", "context-budget", "ruff", "wire-ledger")
#: Files older than this are removed from the directory on a write: one file per pushed tree would otherwise pile up.
KEEP_SECONDS = 3 * 24 * 3600


def load(path: Path | None, tree: str, base: str) -> dict:
    """The file's content when it is for this *tree* and *base* (both full ids), else ``{}``."""
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("version") != VERSION or data.get("tree") != tree or data.get("base") != base:
        return {}
    return data if isinstance(data.get("legs"), dict) else {}


def green(path: Path | None, tree: str, base: str, names: tuple[str, ...] | None = None) -> dict[str, dict]:
    """The legs that ran green for this tree and base (``ok`` true), with their particulars; *names* narrows them."""
    legs = load(path, tree, base).get("legs", {})
    return {n: v for n, v in legs.items() if isinstance(v, dict) and v.get("ok") is True and (names is None or n in names)}


def clean(path: Path | None, tree: str, base: str) -> bool:
    """Whether the checkout had no change beyond the tip when the file was written (a leg that reads the working tree is reusable only then)."""
    return load(path, tree, base).get("clean") is True


def write(path: Path, tree: str, base: str, legs: dict[str, dict], *, clean: bool) -> None:
    """Write the file atomically; remove stale siblings. Never raises: a hand-over that cannot be written costs the gate a rerun, no more."""
    path = Path(path)
    body = {"version": VERSION, "tree": tree, "base": base, "clean": clean, "written": time.time(), "legs": legs}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
        cutoff = time.time() - KEEP_SECONDS
        for sibling in path.parent.glob("*.json"):
            if sibling != path and sibling.stat().st_mtime < cutoff:
                sibling.unlink(missing_ok=True)
    except OSError:
        pass
