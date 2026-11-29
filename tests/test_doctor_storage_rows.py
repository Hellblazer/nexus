# SPDX-License-Identifier: AGPL-3.0-or-later
"""nx doctor's storage rows (nexus-6np86): database total, WAL and free space, from the engine's operator-only
``GET /v1/admin/storage``. The body is the shape ``StorageRouteTest`` pins on the engine side; the bodies here are the
sample that test prints, with one thing changed per case.

The warning is the free-space row alone: usable space under 10% of the filesystem or under 5 GiB. A figure the engine
cannot give (WAL without ``pg_monitor``, free space with the engine off the database host) is said plainly and never
warns; an engine without the route (404) is "not available on this engine", never an error.
"""
from __future__ import annotations

import copy
import inspect

import httpx
import pytest

import nexus.health as health
from nexus.db.t2.http_token_store import TokenAdminAuthError
from nexus.storage_health import (
    LABEL,
    LABEL_DATABASES,
    LABEL_FREE,
    LABEL_WAL,
    LOW_BYTES,
    LOW_FRACTION,
    check_storage,
)

GiB = 1024**3

_BODY = {
    "read_at": "2026-11-29T10:00:00Z",
    "databases": [
        {"name": "nexus", "size_bytes": 12 * GiB, "current": True},
        {"name": "postgres", "size_bytes": 8 * 1024**2, "current": False},
    ],
    "relations": {
        "available": True, "limit": 20, "schemas": ["nexus", "t1"],
        "rows": [
            {"schema": "nexus", "name": "chunks_abc", "kind": "table",
             "table_bytes": 4 * GiB, "index_bytes": 3 * GiB, "total_bytes": 9 * GiB},
        ],
    },
    "wal": {"available": True, "bytes": 48 * 1024**2, "segments": 3},
    "free_space": {"available": True, "exact": True, "path": "/var/lib/postgresql/16/main",
                   "total_bytes": 100 * GiB, "usable_bytes": 40 * GiB, "free_bytes": 42 * GiB},
}


def _body(**changes) -> dict:
    body = copy.deepcopy(_BODY)
    body.update(changes)
    return body


def _rows(body) -> dict:
    out = check_storage(lambda: body)
    return {r.label: r for r in out}


def _plain(r) -> bool:
    return r.ok is True and not r.warn and not r.fatal


# ── a readable body: three rows ───────────────────────────────────────────────


def test_a_readable_body_gives_the_three_rows_in_order_and_green() -> None:
    out = check_storage(lambda: _BODY)
    assert [r.label for r in out] == [LABEL_DATABASES, LABEL_WAL, LABEL_FREE]
    assert all(_plain(r) for r in out)


def test_the_databases_row_gives_the_total_the_current_database_and_the_largest_relation() -> None:
    r = _rows(_BODY)[LABEL_DATABASES]
    assert "2 databases, 12.0 GiB in all" in r.detail
    assert "nexus: 12.0 GiB" in r.detail
    assert "largest relation nexus.chunks_abc 9.0 GiB (3.0 GiB of it indexes)" in r.detail


def test_the_databases_row_says_when_relation_sizes_were_not_readable() -> None:
    r = _rows(_body(relations={"available": False, "reason": "a lock outlasted its bound"}))[LABEL_DATABASES]
    assert _plain(r) and "relation sizes not available: a lock outlasted its bound" in r.detail


def test_the_wal_row_gives_the_size_and_segments() -> None:
    assert _rows(_BODY)[LABEL_WAL].detail == "48.0 MiB in 3 segments"


def test_wal_without_pg_monitor_is_said_plainly_and_does_not_warn() -> None:
    wal = {"available": False, "reason": "WAL size (pg_ls_waldir) needs the pg_monitor role"}
    r = _rows(_body(wal=wal))[LABEL_WAL]
    assert _plain(r) and r.detail.startswith("not available: ") and "pg_monitor" in r.detail


def test_the_free_space_row_gives_usable_total_percentage_and_path() -> None:
    r = _rows(_BODY)[LABEL_FREE]
    assert r.detail == "40.0 GiB usable of 100.0 GiB (40.0% free) on /var/lib/postgresql/16/main"


def test_free_space_unavailable_is_said_plainly_and_does_not_warn() -> None:
    free = {"available": False, "reason": "the data directory /d is not visible to the engine process", "path": "/d"}
    r = _rows(_body(free_space=free))[LABEL_FREE]
    assert _plain(r) and r.detail.startswith("not available: ") and "not visible to the engine process" in r.detail


# ── the low-headroom warning ──────────────────────────────────────────────────


def _free(total: int, usable: int) -> dict:
    return {"available": True, "exact": True, "path": "/d", "total_bytes": total, "usable_bytes": usable,
            "free_bytes": usable}


def test_the_default_threshold_is_ten_percent_or_five_gib() -> None:
    assert LOW_FRACTION == 0.10 and LOW_BYTES == 5 * GiB


@pytest.mark.parametrize(
    ("total", "usable", "warns"),
    [
        (100 * GiB, 4 * GiB, True),             # under 5 GiB (and under 10%)
        (100 * GiB, 9 * GiB, True),             # over 5 GiB, under 10%
        (20 * GiB, 4 * GiB, True),              # under 5 GiB though over 10%: 20%
        (100 * GiB, 5 * GiB, True),             # 5% of the volume: under 10%
        (100 * GiB, 10 * GiB, False),           # exactly 10% and over 5 GiB: no warning
        (100 * GiB, 40 * GiB, False),
        (30 * GiB, 5 * GiB, False),             # exactly 5 GiB, 16.7%: no warning
        (30 * GiB, 5 * GiB - 1, True),          # one byte under 5 GiB
    ],
)
def test_the_free_space_row_warns_under_ten_percent_or_five_gib(total: int, usable: int, warns: bool) -> None:
    r = _rows(_body(free_space=_free(total, usable)))[LABEL_FREE]
    assert r.warn is warns and r.ok is (not warns)
    assert not r.fatal
    if warns:
        assert "under 10% of the filesystem or 5.0 GiB" in r.detail
        assert r.fix_suggestions


def test_only_the_free_space_row_ever_warns() -> None:
    rows = _rows(_body(free_space=_free(100 * GiB, GiB)))
    assert rows[LABEL_FREE].warn is True
    assert _plain(rows[LABEL_DATABASES]) and _plain(rows[LABEL_WAL])


# ── a route that cannot be read: one row, never a warning ─────────────────────


def _is_not_available(r, text: str) -> bool:
    return r.label == LABEL and r.ok is True and not r.warn and not r.fatal and text in r.detail


def test_an_engine_without_the_route_is_not_available_on_this_engine() -> None:
    (r,) = check_storage(lambda: None)
    assert _is_not_available(r, "not available on this engine") and "404" in r.detail


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_credential_names_the_operator_token_and_does_not_warn(status: int) -> None:
    def refuse():
        req = httpx.Request("GET", "http://127.0.0.1:9/v1/admin/storage")
        raise TokenAdminAuthError(["refused"], request=req, response=httpx.Response(status, request=req))

    (r,) = check_storage(refuse)
    assert _is_not_available(r, "not available with this credential")
    assert f"answered {status}" in r.detail and "operator (root) token" in r.detail


@pytest.mark.parametrize("exc", [httpx.ConnectError("down"), OSError("no route"), RuntimeError("no service"),
                                 ValueError("not an object"), KeyError("odd")])
def test_an_engine_that_cannot_be_reached_is_not_applicable(exc: Exception) -> None:
    def fail():
        raise exc

    (r,) = check_storage(fail)
    assert _is_not_available(r, "not applicable") and type(exc).__name__ in r.detail


# ── a body that is present and unreadable warns ───────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        {},
        _body(databases="many"),
        _body(wal=None),
        _body(free_space=[]),
        _body(databases=[{"name": "nexus", "size_bytes": "big", "current": True}]),
        _body(databases=[{"name": "nexus", "size_bytes": True, "current": True}]),
        _body(databases=["nexus"]),
    ],
)
def test_a_body_that_cannot_be_read_warns_and_is_never_a_clean_row(body: dict) -> None:
    (r,) = check_storage(lambda: body)
    assert r.label == LABEL and r.warn is True and r.ok is False
    assert "could not be read" in r.detail and r.fix_suggestions


@pytest.mark.parametrize("free", [_free(0, 0), {**_free(100 * GiB, 1), "usable_bytes": "x"}, {**_free(100 * GiB, 1), "total_bytes": -1}])
def test_free_space_figures_that_are_not_byte_counts_warn(free: dict) -> None:
    r = _rows(_body(free_space=free))[LABEL_FREE]
    assert r.warn is True and "not byte counts" in r.detail


def test_a_wal_size_that_is_not_a_count_warns_and_is_not_read_as_zero() -> None:
    r = _rows(_body(wal={"available": True, "bytes": "lots", "segments": 3}))[LABEL_WAL]
    assert r.warn is True and "not a byte count" in r.detail


# ── the wiring ────────────────────────────────────────────────────────────────


def test_the_sweep_names_the_check_so_a_crash_in_it_is_one_row_not_a_failed_run() -> None:
    src = inspect.getsource(health)
    assert '_step("_check_storage"' in src


def test_the_default_fetch_reads_the_route_through_the_token_admin_client(monkeypatch: pytest.MonkeyPatch) -> None:
    class Store:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def admin_storage(self):
            return _BODY

    monkeypatch.setattr("nexus.db.t2.http_token_store.HttpTokenStore", Store)
    assert [r.label for r in check_storage()] == [LABEL_DATABASES, LABEL_WAL, LABEL_FREE]


def test_a_missing_service_is_not_applicable_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_service(*a, **kw):
        raise RuntimeError("no service is running")

    monkeypatch.setattr("nexus.db.t2.http_token_store.HttpTokenStore", no_service)
    (r,) = check_storage()
    assert _is_not_available(r, "not applicable")
