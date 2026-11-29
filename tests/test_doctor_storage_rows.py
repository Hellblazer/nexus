# SPDX-License-Identifier: AGPL-3.0-or-later
"""nx doctor's storage rows (nexus-6np86): database total, WAL and free space, from the engine's operator-only
``GET /v1/admin/storage``. The body is the shape ``StorageRouteTest`` pins on the engine side; the bodies here are the
sample that test prints, with one thing changed per case.

The warning is the free-space row alone: usable space under a floor computed from the same body, 2 x (the largest
relation's index bytes + the WAL bytes) and never under 1 GiB (Sam's 2x ruling for the P3.4 peak). A figure the engine
cannot give (WAL without ``pg_monitor``, free space with no ``NX_PG_DATA_DIR``) is said plainly and never warns; an
engine without the route (404) is "not available on this engine", never an error. The route is read on every sweep in
local mode and, in cloud mode, only under ``--verbose``; a 403 (a tenant's token) gives no row by default and, under
``--verbose``, one row saying the storage view needs the operator (root) token.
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
    FLOOR_FACTOR,
    MIN_FLOOR_BYTES,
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


def test_the_free_space_row_gives_usable_total_percentage_path_and_the_floor() -> None:
    r = _rows(_BODY)[LABEL_FREE]
    assert r.detail == ("40.0 GiB usable of 100.0 GiB (40.0% free) on /var/lib/postgresql/16/main; floor 6.1 GiB "
                        "(2 x (3.0 GiB of the largest index + 48.0 MiB of WAL))")


def test_free_space_unavailable_is_said_plainly_and_does_not_warn() -> None:
    free = {"available": False, "reason": "NX_PG_DATA_DIR is unset: the engine is not told where the data directory is"}
    r = _rows(_body(free_space=free))[LABEL_FREE]
    assert _plain(r) and r.detail.startswith("not available: ") and "NX_PG_DATA_DIR is unset" in r.detail


def test_a_databases_read_that_failed_is_said_plainly_and_does_not_warn() -> None:
    r = _rows(_body(databases=[], databases_reason="a lock outlasted the 2000 ms bound"))[LABEL_DATABASES]
    assert _plain(r) and r.detail == "not available: a lock outlasted the 2000 ms bound"


# ── the low-headroom warning: 2 x (largest relation's indexes + WAL), at least 1 GiB ──────────────────────────


def _free(total: int, usable: int, **extra) -> dict:
    return {"available": True, "exact": True, "path": "/d", "total_bytes": total, "usable_bytes": usable,
            "free_bytes": usable, **extra}


def _relations(index_bytes: int) -> dict:
    return {"available": True, "limit": 20, "schemas": ["nexus", "t1"],
            "rows": [{"schema": "nexus", "name": "chunks_abc", "kind": "table",
                      "table_bytes": 4 * GiB, "index_bytes": index_bytes, "total_bytes": 4 * GiB + index_bytes}]}


def _wal(n: int) -> dict:
    return {"available": True, "bytes": n, "segments": max(1, n // (16 * 1024**2))}


def test_the_floor_uses_the_largest_index_of_any_listed_relation_not_the_top_relations() -> None:
    # the table that is biggest in total (9 GiB, 3 GiB of indexes) is not the one with the biggest index
    relations = _relations(3 * GiB)
    relations["rows"].append({"schema": "nexus", "name": "topics_idx_heavy", "kind": "table",
                              "table_bytes": GiB, "index_bytes": 5 * GiB, "total_bytes": 6 * GiB})
    r = _rows(_body(free_space=_free(100 * GiB, 5 * GiB), relations=relations, wal=_wal(0)))[LABEL_FREE]
    assert r.warn is True
    assert "under the floor of 10.0 GiB (2 x (5.0 GiB of the largest index + 0 B of WAL))" in r.detail


def test_a_wal_volume_that_could_not_be_read_keeps_the_data_volumes_figure_and_says_so_without_warning() -> None:
    reason = "the filesystem of /d/pg_wal could not be read: IOException"
    r = _rows(_body(free_space=_free(100 * GiB, 40 * GiB, wal_volume_reason=reason), relations=_relations(3 * GiB),
                    wal=_wal(48 * 1024**2)))[LABEL_FREE]
    assert _plain(r)
    assert "40.0 GiB usable of 100.0 GiB (40.0% free) on /d" in r.detail
    assert f"WAL volume not available: {reason}" in r.detail


def test_the_floor_is_twice_the_peak_with_a_one_gib_minimum() -> None:
    assert FLOOR_FACTOR == 2 and MIN_FLOOR_BYTES == GiB


@pytest.mark.parametrize(
    ("index", "wal", "usable", "warns"),
    [
        # the P3.4 shape: 2.8 GB of index + 1.5 GB of WAL, floor 2 x 4.3 = 8.6 GB
        (int(2.8 * GiB), int(1.5 * GiB), 8 * GiB, True),
        (int(2.8 * GiB), int(1.5 * GiB), 9 * GiB, False),
        (3 * GiB, 0, 6 * GiB - 1, True),         # one byte under 2 x 3 GiB
        (3 * GiB, 0, 6 * GiB, False),            # exactly the floor passes
        (100 * 1024**2, 16 * 1024**2, GiB - 1, True),     # tiny peak: the 1 GiB minimum holds
        (100 * 1024**2, 16 * 1024**2, GiB, False),
        (0, 0, 2 * GiB, False),
    ],
)
def test_the_free_space_row_warns_under_twice_index_plus_wal(index: int, wal: int, usable: int, warns: bool) -> None:
    r = _rows(_body(free_space=_free(1000 * GiB, usable), relations=_relations(index), wal=_wal(wal)))[LABEL_FREE]
    assert r.warn is warns and r.ok is (not warns)
    assert not r.fatal
    assert "floor" in r.detail
    if warns:
        assert "under the floor of" in r.detail
        assert r.fix_suggestions


def test_a_large_disk_with_lots_free_in_percent_is_not_a_warning_on_percent_alone() -> None:
    # 4% free of a 2 TB volume is 80 GiB: the old 10% rule warned, the floor (6.1 GiB here) does not
    r = _rows(_body(free_space=_free(2000 * GiB, 80 * GiB)))[LABEL_FREE]
    assert _plain(r)


def test_the_row_shows_the_example_in_words() -> None:
    r = _rows(_body(free_space=_free(100 * GiB, 5 * GiB), relations=_relations(3 * GiB), wal=_wal(int(1.4 * GiB))))[LABEL_FREE]
    assert r.warn is True
    assert ("5.0 GiB usable of 100.0 GiB (5.0% free) on /d: under the floor of 8.8 GiB "
            "(2 x (3.0 GiB of the largest index + 1.4 GiB of WAL))") == r.detail


def test_with_wal_unavailable_the_floor_is_twice_the_index_bytes_and_the_row_says_so() -> None:
    wal = {"available": False, "reason": "needs pg_monitor"}
    r = _rows(_body(free_space=_free(100 * GiB, 5 * GiB), relations=_relations(3 * GiB), wal=wal))[LABEL_FREE]
    assert r.warn is True
    assert "under the floor of 6.0 GiB (2 x (3.0 GiB of the largest index), WAL size not available)" in r.detail


def test_with_relations_unavailable_the_floor_is_twice_the_wal_and_the_row_says_so() -> None:
    rel = {"available": False, "reason": "a lock outlasted its bound"}
    r = _rows(_body(free_space=_free(100 * GiB, 3 * GiB), relations=rel, wal=_wal(2 * GiB)))[LABEL_FREE]
    assert r.warn is True
    assert "under the floor of 4.0 GiB (2 x (2.0 GiB of WAL), relation sizes not available)" in r.detail


def test_with_neither_the_floor_is_the_minimum_and_the_row_says_so() -> None:
    rel = {"available": False, "reason": "a lock"}
    wal = {"available": False, "reason": "no pg_monitor"}
    r = _rows(_body(free_space=_free(100 * GiB, GiB // 2), relations=rel, wal=wal))[LABEL_FREE]
    assert r.warn is True
    assert "the 1.0 GiB minimum, because the sizes it is computed from are not available" in r.detail


def test_usable_above_total_is_impossible_and_warns() -> None:
    r = _rows(_body(free_space=_free(10 * GiB, 20 * GiB)))[LABEL_FREE]
    assert r.warn is True and r.ok is False
    assert "greater than the filesystem's total" in r.detail
    assert any("NX_PG_DATA_DIR" in f for f in r.fix_suggestions)


def test_a_wal_volume_on_its_own_filesystem_is_held_to_twice_the_wal_and_the_data_volume_to_twice_the_index() -> None:
    volume = {"path": "/wal", "total_bytes": 50 * GiB, "usable_bytes": 2 * GiB, "free_bytes": 2 * GiB}
    # data volume: 2 x 3 GiB = 6 GiB floor, 40 GiB usable: fine. WAL volume: 2 x 1.5 GiB = 3 GiB floor, 2 GiB usable: low.
    r = _rows(_body(free_space=_free(100 * GiB, 40 * GiB, wal_volume=volume), relations=_relations(3 * GiB),
                    wal=_wal(int(1.5 * GiB))))[LABEL_FREE]
    assert r.warn is True
    assert "floor 6.0 GiB (2 x (3.0 GiB of the largest index))" in r.detail, "WAL is not added to the data volume"
    assert "WAL volume /wal: 2.0 GiB usable of 50.0 GiB: under the floor of 3.0 GiB (2 x (1.5 GiB of WAL))" in r.detail
    ok = _rows(_body(free_space=_free(100 * GiB, 40 * GiB, wal_volume={**volume, "usable_bytes": 20 * GiB}),
                     relations=_relations(3 * GiB), wal=_wal(int(1.5 * GiB))))[LABEL_FREE]
    assert _plain(ok) and "WAL volume /wal: 20.0 GiB usable of 50.0 GiB; floor 3.0 GiB" in ok.detail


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


def _refuse(status: int):
    def refuse():
        req = httpx.Request("GET", "http://127.0.0.1:9/v1/admin/storage")
        raise TokenAdminAuthError(["refused"], request=req, response=httpx.Response(status, request=req))

    return refuse


def test_an_unaccepted_credential_names_the_operator_token_and_does_not_warn() -> None:
    (r,) = check_storage(_refuse(401))
    assert _is_not_available(r, "not available with this credential")
    assert "answered 401" in r.detail and "operator (root) token" in r.detail


def test_a_credential_the_route_refuses_gives_no_row_in_the_default_sweep() -> None:
    # 403: a tenant token. A tenant cannot act on "set the root token", so the default sweep has nothing to say.
    assert check_storage(_refuse(403)) == []
    assert check_storage(_refuse(403), local=False, verbose=False) == []


def test_a_credential_the_route_refuses_gets_one_row_under_verbose_saying_it_needs_the_operator_token() -> None:
    for local in (True, False):
        (r,) = check_storage(_refuse(403), local=local, verbose=True)
        assert _is_not_available(r, "not available with this credential"), local
        assert "answered 403" in r.detail and "operator (root) token" in r.detail, local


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


def test_the_sweep_passes_the_mode_and_verbose_to_the_check() -> None:
    src = inspect.getsource(health)
    assert "_check_storage(local=_local, verbose=verbose)" in src


def _spy():
    calls: list[int] = []

    def fetch():
        calls.append(1)
        return _BODY

    return calls, fetch


def test_local_mode_reads_the_route_on_the_default_sweep() -> None:
    calls, fetch = _spy()
    assert [r.label for r in check_storage(fetch, local=True, verbose=False)] == [LABEL_DATABASES, LABEL_WAL, LABEL_FREE]
    assert calls == [1]


def test_cloud_mode_reads_nothing_without_verbose_and_gives_no_row() -> None:
    calls, fetch = _spy()
    assert check_storage(fetch, local=False, verbose=False) == []
    assert calls == [], "the default cloud sweep must not call the operator route"


def test_cloud_mode_under_verbose_reads_the_route() -> None:
    calls, fetch = _spy()
    assert [r.label for r in check_storage(fetch, local=False, verbose=True)] == [LABEL_DATABASES, LABEL_WAL, LABEL_FREE]
    assert calls == [1]


def test_the_sweep_in_cloud_mode_makes_no_storage_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """``run_health_checks`` is called for real with every other check stepped over: the storage step is handed the mode."""
    seen: list[tuple[bool, bool]] = []

    def stepper(_progress):
        def step(name, fn):
            return list(fn()) if name == "_check_storage" else []
        return step

    def fake_check(*, local: bool, verbose: bool):
        seen.append((local, verbose))
        return []

    monkeypatch.setattr(health, "_row_stepper", stepper)
    monkeypatch.setattr(health, "_check_storage", fake_check)
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: False)
    health.run_health_checks(engine_status=None, verbose=False)
    health.run_health_checks(engine_status=None, verbose=True)
    assert seen == [(False, False), (False, True)]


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
