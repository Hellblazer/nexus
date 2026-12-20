# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-o5x5r; src/nexus/ci_push_record.py; src/nexus/commands/ci_cmd.py
# class: U
"""``nx ci record-push --claim-sha256`` (nexus-o5x5r): the Codex push script's commitment lands in the record body, only the hash,
on both the stamped record and the minimal fallback, and the body still fits the template's 1,024 bytes with everything else a
record can carry."""
from __future__ import annotations

import pytest

from tests.test_ci_record_push import _identity, _run, _Store  # noqa: F401 -- _identity is an autouse fixture
from tests.test_ci_record_push_proofs import CHECKS, PROOFS

BODY_CAP = 1024
CODE_SHA256 = "3eb1bd439947eb762998e566ccc2e099c791118b2f40579cc4f7da2b5061b7f9"  # the shared vector (tests/test_ci_push_claim.py)


def test_the_commitment_is_in_the_body_beside_base_and_count(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    result = _run(monkeypatch, store, "--count", "2", "--claim-sha256", CODE_SHA256)
    assert result.exit_code == 0, result.output
    assert store.calls[0]["body"] == {"base": "a" * 40, "n": 2, "claim_sha256": CODE_SHA256}


def test_upper_case_hex_is_written_lower_case(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    assert _run(monkeypatch, store, "--claim-sha256", CODE_SHA256.upper()).exit_code == 0
    assert store.calls[0]["body"]["claim_sha256"] == CODE_SHA256


def test_no_option_means_no_field(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    assert _run(monkeypatch, store).exit_code == 0
    assert "claim_sha256" not in store.calls[0]["body"]


@pytest.mark.parametrize("bad", ["", "abc", CODE_SHA256[:-1], CODE_SHA256 + "0", "g" * 64, "0123456789abcdef0123456789abcdef"])
def test_anything_but_64_hex_digits_is_a_usage_error_and_nothing_is_written(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    store = _Store()
    result = _run(monkeypatch, store, "--claim-sha256", bad)
    assert result.exit_code == 2 and store.calls == [], result.output
    assert "64 hex digits" in result.output


def test_the_minimal_fallback_record_keeps_the_commitment(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store(fail_stamped=1)
    result = _run(monkeypatch, store, "--claim-sha256", CODE_SHA256)
    assert result.exit_code == 0, result.output
    stamped, minimal = store.calls
    assert stamped["body"]["claim_sha256"] == CODE_SHA256 and minimal["body"]["claim_sha256"] == CODE_SHA256


def test_a_record_with_every_other_field_at_its_limit_still_fits_with_the_commitment(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store(fail_stamped=1)
    args = [a for name in CHECKS for a in ("--skip", f"{name}=" + "界" * 3000)]
    result = _run(monkeypatch, store, "--count", "4", "--red-fix", "r" * 900, "--claim-sha256", CODE_SHA256,
                  "--proof-info", PROOFS[0], "--proof-info", "write-seam=aaaaaaaaaaaa,2026-11-22T14:40:00Z,95," + "h" * 300, *args)
    assert result.exit_code == 0, result.output
    for call in store.calls:
        assert len(call["raw_body"].encode("utf-8")) <= BODY_CAP, len(call["raw_body"].encode("utf-8"))
        assert call["body"]["claim_sha256"] == CODE_SHA256, "the commitment is never what is cut"
        assert set(call["body"]["skips"]) == set(CHECKS) and call["body"]["red_fix"]
