# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The project bounds scikit-build below 1.0 in uv's build environments (nexus-880).

uv.lock records opencv-python as an sdist only (the override that excludes it
leaves no wheel in the lock), so any re-resolution (a version bump, ``uv lock``,
the release's lock refresh) builds that sdist to read its metadata. Its build
backend requires scikit-build unbounded, and scikit-build 1.0.0 removed
``skbuild.cmaker.CMaker``: a cold cache failed with ``AttributeError`` in
``get_requires_for_build_wheel`` and no release could relock.

The behaviour needs the network (a build), so this pins the two places the
bound lives: pyproject's ``[tool.uv]`` table and the lock's ``[manifest]``
(uv records ``build-constraints`` there, so ``uv sync --locked`` refuses a
lock that was not regenerated after the table changed).
"""
from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.requirements import Requirement

_REPO = Path(__file__).resolve().parents[1]


def _bound(requirements: list[str]) -> Requirement:
    (req,) = [r for r in map(Requirement, requirements) if r.name == "scikit-build"]
    return req


def test_pyproject_bounds_scikit_build_below_one() -> None:
    uv = tomllib.loads((_REPO / "pyproject.toml").read_text())["tool"]["uv"]
    req = _bound(uv["build-constraint-dependencies"])
    assert req.specifier.contains("0.18.1")
    assert not req.specifier.contains("1.0.0")


def test_lock_manifest_carries_the_same_build_constraint() -> None:
    manifest = tomllib.loads((_REPO / "uv.lock").read_text())["manifest"]
    (entry,) = [c for c in manifest["build-constraints"] if c["name"] == "scikit-build"]
    assert entry["specifier"] == "<1"
