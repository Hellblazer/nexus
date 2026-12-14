# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The project and the .mcpb bundle bound scikit-build below 1.0 in uv's build environments (nexus-880).

uv.lock records opencv-python as an sdist only (the override that excludes it
leaves no wheel in the lock). A relock against an existing lock that holds it
that way (a version bump, ``uv lock``, the release's lock refresh) builds the
locked sdist to read its metadata; a fresh lock reads the wheels' metadata and
builds nothing. The sdist's build backend requires scikit-build unbounded, and
scikit-build 1.0.0 removed ``skbuild.cmaker.CMaker``: a cold cache failed with
``AttributeError`` in ``get_requires_for_build_wheel``. The .mcpb bundle
persists its own uv.lock, so its next relock is exposed the same way.

The behaviour needs the network (a build), so this pins the three places the
bound lives: the root pyproject's ``[tool.uv]`` table, the lock's ``[manifest]``
(uv records ``build-constraints`` there, and a lock that was not regenerated
after the table changed is out of date, which ``uv sync --locked`` refuses),
and the bundle's ``[tool.uv]`` table.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.requirements import Requirement

_REPO = Path(__file__).resolve().parents[1]


def _scikit_build(requirements: list[str]) -> Requirement:
    found = [r for r in map(Requirement, requirements) if r.name == "scikit-build"]
    assert len(found) == 1, f"expected one scikit-build bound, found {len(found)}: {requirements}"
    return found[0]


def _assert_bounded_below_one(req: Requirement) -> None:
    assert req.specifier.contains("0.18.1"), f"{req} excludes the 0.x line the build backend works with"
    assert not req.specifier.contains("1.0.0"), f"{req} admits scikit-build 1.0.0, which removed CMaker"


def test_pyproject_bounds_scikit_build_below_one() -> None:
    uv = tomllib.loads((_REPO / "pyproject.toml").read_text())["tool"]["uv"]
    _assert_bounded_below_one(_scikit_build(uv["build-constraint-dependencies"]))


def test_bundle_pyproject_bounds_scikit_build_below_one() -> None:
    uv = tomllib.loads((_REPO / "mcpb" / "pyproject.toml").read_text())["tool"]["uv"]
    _assert_bounded_below_one(_scikit_build(uv["build-constraint-dependencies"]))


def test_lock_manifest_carries_the_same_build_constraint() -> None:
    manifest = tomllib.loads((_REPO / "uv.lock").read_text())["manifest"]
    entries = [c for c in manifest["build-constraints"] if c["name"] == "scikit-build"]
    assert len(entries) == 1, f"expected one scikit-build build-constraint in the lock manifest: {entries}"
    assert entries[0]["specifier"] == "<1"
