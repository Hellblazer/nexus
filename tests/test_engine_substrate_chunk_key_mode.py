# SPDX-License-Identifier: AGPL-3.0-or-later
"""The substrate's chunk-key check mode pin (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66).

The engine parses an unset or BLANK ``NX_CHUNK_KEY_CHECK_MODE`` as log-only; the substrate pins
``enforce``, the posture the local launch ships, so every substrate-backed test sees the typed 422
``chunk_metadata_key_refused``. A caller environment that carries the variable EMPTY must count as
unset, exactly as the local launcher treats it (the twin of ``test_engine_substrate_ownerless_mode``).

    NX_TEST_T2_SUBSTRATE=none uv run pytest tests/test_engine_substrate_chunk_key_mode.py -q
"""
from __future__ import annotations

import pytest

from tests._engine_substrate import _pin_chunk_key_check_mode

_ENV = "NX_CHUNK_KEY_CHECK_MODE"


def test_an_absent_value_is_pinned_to_enforce() -> None:
    env: dict[str, str] = {}
    _pin_chunk_key_check_mode(env)
    assert env[_ENV] == "enforce"


@pytest.mark.parametrize("blank", ["", " ", "   ", "\t", " \n "])
def test_a_blank_value_counts_as_unset_and_is_pinned_to_enforce(blank: str) -> None:
    env = {_ENV: blank}
    _pin_chunk_key_check_mode(env)
    assert env[_ENV] == "enforce", repr(blank)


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
