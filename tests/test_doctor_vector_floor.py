# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-p2m1x.35: ``nx doctor``'s vector-service probe under the engine's boot floor.

While the engine serves migration-only (a background data move after an upgrade) every ``/v1/vectors`` route answers 503
``boot_floor``. The service is up and says why it refuses: that is a warning with the engine's own words, not the fatal
``HTTP 503`` row that turned the release dry run red. Any other 503, or any other failure, stays fatal. The transport is faked at
``_get``; no engine runs.
"""
from __future__ import annotations

import pytest

from nexus.collection_errors import boot_floor_outlook, boot_floor_waits
from nexus.db.engine_errors.vector_errors import VectorServiceError
from nexus.health import _check_vector_service

_LABEL = "Vector service (/v1/vectors)"


def _refuse(monkeypatch, exc: Exception) -> None:
    def get(*_a, **_k):
        raise exc

    monkeypatch.setattr("nexus.db.http_vector_client._get", get)


def _floor_503(missing: list[str]) -> VectorServiceError:
    body = {"error": "service is serving migration-only", "reason": "boot_floor", "missing": missing}
    return VectorServiceError("HTTP 503: boot_floor", code=503, reason="boot_floor", engine_body=body)


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("missing", [["name_key_drop_move"], ["gate3_latch"], ["gate3_latch", "name_key_drop_move"], ["restart"]])
def test_a_boot_floor_503_is_a_warning_with_the_engines_words(monkeypatch, missing) -> None:
    _refuse(monkeypatch, _floor_503(missing))
    row = _check_vector_service()
    assert row.label == _LABEL
    assert row.ok is False and row.warn is True and row.fatal is False, row
    detail = _flat(row.detail)
    assert "serving migration-only" in detail, detail
    assert boot_floor_waits(missing) in detail, "the cause, in the one wording table's words"
    assert _flat(boot_floor_outlook(missing, "cli")) in detail, "the hours/minutes/restart sentence for that cause"
    for name in missing:
        assert name not in detail or name in boot_floor_waits(missing), "no raw condition name the table does not word"
    assert "HTTP 503" not in detail


def test_a_boot_floor_503_with_no_missing_list_is_still_the_floor(monkeypatch) -> None:
    body = {"error": "migration-only", "reason": "boot_floor"}
    _refuse(monkeypatch, VectorServiceError("HTTP 503", code=503, reason="boot_floor", engine_body=body))
    row = _check_vector_service()
    assert row.warn is True and row.fatal is False and "serving migration-only" in row.detail


@pytest.mark.parametrize(
    "exc",
    [
        VectorServiceError("HTTP 503: unavailable", code=503, engine_body={"error": "db down", "reason": "database_unavailable"}),
        VectorServiceError("HTTP 503: unavailable", code=503, engine_body=None),
        VectorServiceError("HTTP 503: unavailable", code=503, engine_body={"error": "edge"}),
        VectorServiceError("HTTP 502: bad gateway", code=502, engine_body={"reason": "boot_floor", "missing": ["gate3_latch"]}),
    ],
    ids=["other-reason", "no-body", "no-reason", "not-503"],
)
def test_any_other_http_failure_stays_fatal(monkeypatch, exc) -> None:
    _refuse(monkeypatch, exc)
    row = _check_vector_service()
    assert row.ok is False and row.fatal is True and row.warn is False, row
    assert f"HTTP {exc.code}" in row.detail


def test_an_unreachable_service_stays_fatal(monkeypatch) -> None:
    _refuse(monkeypatch, VectorServiceError("connection refused", code=None))
    row = _check_vector_service()
    assert row.fatal is True and row.warn is False and "not reachable" in row.detail
