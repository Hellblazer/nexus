# SPDX-License-Identifier: AGPL-3.0-or-later
"""The substrate's chunk-key check mode pin (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66).

The engine parses an unset or BLANK ``NX_CHUNK_KEY_CHECK_MODE`` as log-only; the substrate pins
``log-only`` explicitly, the posture the local launch ships (0.1.205 / 8.5.10 run log-only everywhere, and
tests that seed legacy-shaped rows through a checked route keep working). Enforce is opt-in: an explicit value in the
caller's environment wins. A caller environment that carries the variable EMPTY must count as unset,
exactly as the local launcher treats it.

    NX_TEST_T2_SUBSTRATE=none uv run pytest tests/test_engine_substrate_chunk_key_mode.py -q
"""
from __future__ import annotations

import pytest

from tests._engine_substrate import _pin_chunk_key_check_mode

_ENV = "NX_CHUNK_KEY_CHECK_MODE"


def test_an_absent_value_is_pinned_to_log_only() -> None:
    env: dict[str, str] = {}
    _pin_chunk_key_check_mode(env)
    assert env[_ENV] == "log-only"


@pytest.mark.parametrize("blank", ["", " ", "   ", "\t", " \n "])
def test_a_blank_value_counts_as_unset_and_is_pinned_to_log_only(blank: str) -> None:
    env = {_ENV: blank}
    _pin_chunk_key_check_mode(env)
    assert env[_ENV] == "log-only", repr(blank)


@pytest.mark.parametrize("explicit", ["log-only", "enforce", "LOG-ONLY"])
def test_an_explicit_value_wins(explicit: str) -> None:
    env = {_ENV: explicit}
    _pin_chunk_key_check_mode(env)
    assert env[_ENV] == explicit


def test_the_boot_path_goes_through_the_pin() -> None:
    """The pin only protects the suite if ``_boot`` calls it, not a hand-copied ``setdefault``."""
    import inspect

    from tests import _engine_substrate

    src = inspect.getsource(_engine_substrate._boot)
    assert "_pin_chunk_key_check_mode(env)" in src
    assert 'setdefault("NX_CHUNK_KEY_CHECK_MODE"' not in src
