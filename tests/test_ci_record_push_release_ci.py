# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl.11: ``nx ci record-push --release-ci TEXT`` puts the release-PR CI count line a develop push saw in the record body
as ``release_ci``, so a later decision to hold such pushes has data (report mode, owner release). The body stays under the
template's 1024 bytes and keeps the red-fix reason room.
"""
from __future__ import annotations

import pytest

from tests.test_ci_record_push import _identity, _run, _Store  # noqa: F401 -- _identity is an autouse fixture

LINE = "release-PR CI: 1 release PRs, 4 runs examined, 0 in flight"


def test_a_release_ci_line_is_in_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    result = _run(monkeypatch, store, "--release-ci", LINE)
    assert result.exit_code == 0, result.output
    assert store.calls[0]["body"]["release_ci"] == LINE


def test_no_release_ci_means_no_field(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    assert _run(monkeypatch, store).exit_code == 0
    assert "release_ci" not in store.calls[0]["body"]


def test_a_blank_or_multiline_release_ci_is_one_clean_line_or_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    assert _run(monkeypatch, store, "--release-ci", "  \n ").exit_code == 0
    assert "release_ci" not in store.calls[0]["body"]
    store = _Store()
    assert _run(monkeypatch, store, "--release-ci", "a\nb\x1b[0m" + "x" * 500).exit_code == 0
    shown = store.calls[0]["body"]["release_ci"]
    assert "\n" not in shown and "\x1b" not in shown and len(shown) <= 120


def test_the_release_ci_line_leaves_the_red_fix_reason_room_and_survives_the_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store(fail_stamped=1)
    result = _run(monkeypatch, store, "--count", "4", "--red-fix", "r" * 900, "--release-ci", LINE * 4)
    assert result.exit_code == 0, result.output
    for call in store.calls:
        assert len(call["raw_body"].encode("utf-8")) <= 1024
        assert call["body"]["release_ci"] and call["body"]["red_fix"]
