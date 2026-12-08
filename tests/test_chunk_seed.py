# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tests/_chunk_seed.py`` (RDR-223 P3.1, bead nexus-z0o2p.23): the one place
a test builds a ``nexus.chunks`` row with no manifest row, now that the engine
refuses that write on ``/v1/vectors/upsert-chunks`` from Phase 3 on (``/store-put``
and ``/upsert-reference-only`` are retired and answer 410 Gone).

Real engine substrate (``t2_service_env``). What is pinned here is what every
moved test leans on: the row is physically stored, it has no live owner, it
lands in the tenant the ambient token names and no other, a repeat write merges
metadata, and the vector is the one the caller asked for.

The parity tests at the bottom drive the SAME conflict write through
``upsert-chunks`` and through the helper and compare every non-timestamp column.
Since nexus-z0o2p.24 (P3.2) the route refuses a FIRST write of a chash with no live
manifest row, so the route can no longer be the oracle for what a first write stores.
Both collections are seeded with the helper, the route's copy is given a live owner,
and what is compared is the conflict write: the one thing the route still does to a
chunk, and the half of the helper's contract (text and vector replaced, metadata
merged, ``retention`` reset, ``last_written_at`` restamped) it reproduces. A first
write is pinned against literal expected values instead, and the route's refusal of an
ownerless write is pinned in ``OwnerlessWriteRefusalTest`` (engine) and below.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

import nexus.db.http_vector_client as hvc
from tests._chunk_seed import ambient_tenant, merge_chunk_metadata_direct, seed_chunks_direct
from tests._engine_substrate import ensure_engine, mint_test_tenant

_COLL = "knowledge__chunkseed__bge-base-en-v15-768__v1"


def _chash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _stored_row(tenant: str, chash: str) -> tuple[str, dict, list[float]]:
    """``(chunk_text, metadata, embedding)`` of one stored row, read as the
    substrate superuser: the engine's own reads return neither text nor vector
    for a chunk with no live owner."""
    state = ensure_engine()
    sql = (
        "SELECT json_build_object('t', chunk_text, 'm', metadata, 'e', embedding_768::text) "
        f"FROM nexus.chunks WHERE tenant_id = '{tenant}' AND collection = '{_COLL}' "
        f"AND chash = decode('{chash}', 'hex')"
    )
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-A", "-t", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=60,
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    assert proc.returncode == 0, proc.stderr
    row = json.loads(proc.stdout.strip())
    return row["t"], row["m"], json.loads(row["e"])


def test_seeded_chunk_is_stored_but_has_no_live_owner(t2_service_env: str) -> None:
    text = "chunk seed: stored, ownerless"
    chash = _chash(text)
    seed_chunks_direct(_COLL, [chash], [text], [{"title": "seed"}])

    client = hvc.HttpVectorClient(tenant=t2_service_env)
    assert set(client.existing_ids(_COLL, [chash])) == {chash}, "physically stored"
    # live(c): a chunk with no live manifest row is hidden from content reads.
    assert client.get_collection(_COLL).get(ids=[chash], include=[], sensitivity="include")["ids"] == []
    assert client.get_collection(_COLL).get(ids=[chash], include=["metadatas"], include_non_live=True, sensitivity="include")["ids"] == [chash]


def test_seed_lands_in_the_ambient_tenant_only(t2_service_env: str, monkeypatch: pytest.MonkeyPatch) -> None:
    text = "chunk seed: tenant scoped"
    chash = _chash(text)
    seed_chunks_direct(_COLL, [chash], [text])
    assert ambient_tenant() == t2_service_env

    _tenant_b, token_b = mint_test_tenant(ensure_engine())
    monkeypatch.setenv("NX_SERVICE_TOKEN", token_b)
    # Registration is per-tenant and cached per process by name; a test that
    # switches tenants mid-body clears the cache, as tests/conftest.py does
    # between tests.
    import nexus.corpus as _corpus

    _corpus._REGISTERED_COLLECTIONS.clear()
    _corpus._REGISTERED_COLLECTIONS_SCOPED.clear()
    seed_chunks_direct(_COLL, [_chash("b only")], ["b only"])
    other = hvc.HttpVectorClient(tenant=_tenant_b)
    assert set(other.existing_ids(_COLL, [chash])) == set(), "tenant A's chunk is invisible to tenant B"
    assert set(other.existing_ids(_COLL, [_chash("b only")])) == {_chash("b only")}


def test_reseed_merges_metadata_and_replaces_text(t2_service_env: str) -> None:
    chash = _chash("v1")
    seed_chunks_direct(_COLL, [chash], ["v1"], [{"a": 1, "keep": "x"}])
    seed_chunks_direct(_COLL, [chash], ["v2"], [{"a": 2, "b": 3}])

    text, meta, _vec = _stored_row(t2_service_env, chash)
    assert text == "v2"
    assert (meta["a"], meta["b"], meta["keep"]) == (2, 3, "x"), meta

    # nexus-clfse.2: the seed file refuses a chunk that carries a quarantine-only key (a quarantine is the engine's own work); a test that
    # forges one to probe how the engine reads it goes through the file's nx_seed_invalid_chunks, and the row is stored as given.
    forged = _chash("hand quarantine key")
    seed_chunks_direct(_COLL, [forged], ["forged"], [{"quarantined_at": "2026-01-01T00:00:00Z", "title": "t"}])
    f_text, f_meta, _f_vec = _stored_row(t2_service_env, forged)
    assert f_text == "forged" and f_meta["quarantined_at"] == "2026-01-01T00:00:00Z" and f_meta["title"] == "t"


def test_embed_true_stores_the_engines_own_vector(t2_service_env: str) -> None:
    text = "chunk seed: a real vector"
    chash = _chash(text)
    seed_chunks_direct(_COLL, [chash], [text], embed=True)

    expected = hvc.HttpVectorClient(tenant=t2_service_env).embed_for_collection(_COLL, [text])[0]
    _text, _meta, stored = _stored_row(t2_service_env, chash)
    assert len(stored) == len(expected) == 768
    assert max(abs(a - b) for a, b in zip(stored, expected, strict=True)) < 1e-4
    assert any(abs(x) > 0 for x in stored), "not the zero vector"


def test_default_vector_is_zero_and_explicit_vectors_are_stored_verbatim(t2_service_env: str) -> None:
    zero, given = _chash("zero"), _chash("given")
    vec = [0.5] + [0.0] * 767
    seed_chunks_direct(_COLL, [zero], ["zero"])
    seed_chunks_direct(_COLL, [given], ["given"], embeddings=[vec])
    assert set(_stored_row(t2_service_env, zero)[2]) == {0.0}
    assert _stored_row(t2_service_env, given)[2] == vec


def test_a_malformed_chash_is_refused_before_any_sql() -> None:
    with pytest.raises(ValueError, match="64-char lowercase hex"):
        seed_chunks_direct(_COLL, ["abc"], ["x"], tenant="unused")


# ── parity with the route's CONFLICT write (the route refuses a first one, nexus-z0o2p.24) ──

_ROUTE = "knowledge__chunkseed-route__bge-base-en-v15-768__v1"
_SEED = "knowledge__chunkseed-seed__bge-base-en-v15-768__v1"


def _psql_rows(sql: str) -> list:
    state = ensure_engine()
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-A", "-t", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=60,
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _exec(sql: str) -> None:
    state = ensure_engine()
    proc = subprocess.run(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-1", "-f", "-"],
        input=sql, capture_output=True, text=True, encoding="utf-8", timeout=60,
        env={**os.environ, "PGCLIENTENCODING": "UTF8"},
    )
    assert proc.returncode == 0, proc.stderr


def _dump(tenant: str, collection: str) -> list[dict]:
    """Every column of every row in *collection* except the ones that name the
    collection or carry a wall-clock stamp, ordered by chash."""
    return _psql_rows(
        "SELECT to_jsonb(c) - 'collection' - 'collection_id' - 'created_at' - 'last_written_at' "
        f"FROM nexus.chunks c WHERE tenant_id = '{tenant}' AND collection = '{collection}' "
        "ORDER BY chash"
    )


def _last_written(tenant: str, collection: str, chash: str):
    [row] = _psql_rows(
        f"SELECT to_jsonb(c.last_written_at) FROM nexus.chunks c WHERE tenant_id = '{tenant}' "
        f"AND collection = '{collection}' AND chash = decode('{chash}', 'hex')"
    )
    return row


def _vec(x: float) -> list[float]:
    return [x] + [0.0] * 767


def _seed_both(ids, docs, metas, vecs) -> None:
    """The same FIRST write into both collections, by the helper, then a live owner for the
    route's copies (the route accepts only owned chashes)."""
    from tests._catalog_fixture_ops import give_chunks_a_live_owner

    seed_chunks_direct(_ROUTE, ids, docs, metas, embeddings=vecs)
    seed_chunks_direct(_SEED, ids, docs, metas, embeddings=vecs)
    give_chunks_a_live_owner(_ROUTE, list(dict.fromkeys(ids)))


def _conflict_both(tenant: str, ids, docs, metas, vecs) -> None:
    """The same CONFLICT write through the route and through the helper."""
    hvc.HttpVectorClient(tenant=tenant).upsert_chunks(_ROUTE, list(ids), list(docs), list(metas), embeddings=vecs)
    seed_chunks_direct(_SEED, ids, docs, metas, embeddings=vecs)


def test_helper_rows_equal_the_routes_on_a_conflict_write(t2_service_env: str) -> None:
    # Metadata keys are the two CHUNK keys: the engine refuses any other (RDR-236 Phase 4 Step 2c, enforce mode).
    a, b = _chash("parity a"), _chash("parity b")
    _seed_both([a, b], ["parity a v1", "parity b v1"],
               [{"chunk_text_hash": "ha", "embedding_model": "keep-model"}, {}], [_vec(0.5), _vec(0.25)])
    first = _dump(t2_service_env, _SEED)
    assert first == _dump(t2_service_env, _ROUTE), "the seed is the same in both"
    # A first write is pinned against literals, since the route cannot be the oracle for it any more.
    row_a = [r for r in first if r["chunk_text"] == "parity a v1"][0]
    assert row_a["metadata"] == {"chunk_text_hash": "ha", "embedding_model": "keep-model"}
    assert row_a["retention"] == "full"

    # Conflict on `a`: text and vector replaced, metadata merged, `b` untouched.
    _conflict_both(t2_service_env, [a], ["parity a v2"], [{"chunk_text_hash": "ha2"}], [_vec(0.75)])
    second = _dump(t2_service_env, _ROUTE)
    assert second != first, "non-vacuity: the conflict write changed something"
    assert second == _dump(t2_service_env, _SEED), "conflict write"
    [row_a] = [r for r in second if r["chunk_text"] == "parity a v2"]
    assert row_a["metadata"] == {"chunk_text_hash": "ha2", "embedding_model": "keep-model"}


def test_duplicate_ids_in_one_call_collapse_first_wins_like_the_route(t2_service_env: str) -> None:
    a = _chash("dup a")
    _seed_both([a], ["dup seed"], [{}], [_vec(0.5)])
    _conflict_both(t2_service_env, [a, a], ["dup first", "dup second"], [{"embedding_model": "w1"}, {"embedding_model": "w2"}], [_vec(0.5), _vec(0.25)])
    seeded = _dump(t2_service_env, _SEED)
    assert seeded == _dump(t2_service_env, _ROUTE)
    assert [r["chunk_text"] for r in seeded] == ["dup first"]
    assert seeded[0]["metadata"] == {"embedding_model": "w1"}


def test_a_reseed_restamps_last_written_at_like_the_route(t2_service_env: str) -> None:
    a = _chash("stamp a")
    _seed_both([a], ["stamp v1"], [{}], [_vec(0.5)])
    before = (_last_written(t2_service_env, _ROUTE, a), _last_written(t2_service_env, _SEED, a))
    _conflict_both(t2_service_env, [a], ["stamp v2"], [{}], [_vec(0.5)])
    after = (_last_written(t2_service_env, _ROUTE, a), _last_written(t2_service_env, _SEED, a))
    assert after[0] > before[0], "route restamps (the reference behavior)"
    assert after[1] > before[1], "helper restamps"


def test_a_conflict_resets_retention_to_full_like_the_route(t2_service_env: str) -> None:
    a = _chash("retention a")
    _seed_both([a], ["retention v1"], [{}], [_vec(0.5)])
    for coll in (_ROUTE, _SEED):
        _exec(
            "UPDATE nexus.chunks SET retention = 'reference-only', chunk_text = NULL "
            f"WHERE tenant_id = '{t2_service_env}' AND collection = '{coll}' "
            f"AND chash = decode('{a}', 'hex')"
        )
    assert _dump(t2_service_env, _SEED)[0]["retention"] == "reference-only", "non-vacuity"
    _conflict_both(t2_service_env, [a], ["retention v2"], [{}], [_vec(0.5)])
    route_row, seed_row = _dump(t2_service_env, _ROUTE), _dump(t2_service_env, _SEED)
    assert seed_row == route_row
    assert seed_row[0]["retention"] == "full"


def test_the_route_refuses_a_first_write_that_the_helper_makes(t2_service_env: str) -> None:
    """The reason the helper exists: the same write the helper stores is a 422 on the route
    (RDR-223 P3.2), naming the combined routes, and stores nothing."""
    from nexus.db.engine_reasons import OWNERLESS_CHUNK_WRITE_REASON

    a = _chash("refused first write")
    seed_chunks_direct(_SEED, [a], ["registers the collection"], embeddings=[_vec(0.5)])
    ghost = _chash("route first write")
    with pytest.raises(hvc.VectorServiceError) as raised:
        hvc.HttpVectorClient(tenant=t2_service_env).upsert_chunks(
            _SEED, [ghost], ["no owner yet"], [{}], embeddings=[_vec(0.5)],
        )
    assert raised.value.code == 422
    assert raised.value.reason == OWNERLESS_CHUNK_WRITE_REASON
    assert "/v1/catalog/manifest/write_many" in str(raised.value)
    assert [r["chunk_text"] for r in _dump(t2_service_env, _SEED)] == ["registers the collection"]


@pytest.mark.parametrize("width", [384, 1024])
def test_a_vector_of_the_wrong_width_is_refused_and_writes_nothing(t2_service_env: str, width: int) -> None:
    a = _chash(f"dim {width}")
    with pytest.raises(ValueError, match=f"width {width}.*routes to 768"):
        seed_chunks_direct(_SEED, [a], ["x"], embeddings=[[0.5] * width])
    assert _dump(t2_service_env, _SEED) == []


def test_an_explicit_tenant_must_be_the_ambient_one(t2_service_env: str) -> None:
    with pytest.raises(ValueError, match="NX_SERVICE_TOKEN is bound to"):
        seed_chunks_direct(_SEED, [_chash("t")], ["x"], tenant="not-" + t2_service_env)
    seed_chunks_direct(_SEED, [_chash("t")], ["x"], tenant=t2_service_env)


def test_merge_chunk_metadata_direct_explicit_tenant_must_be_the_ambient_one(t2_service_env: str) -> None:
    chash = _chash("merge tenant")
    seed_chunks_direct(_COLL, [chash], ["merge tenant"])
    with pytest.raises(ValueError, match="NX_SERVICE_TOKEN is bound to"):
        merge_chunk_metadata_direct(_COLL, [chash], [{"k": 1}], tenant="not-" + t2_service_env)
    assert "k" not in _stored_row(t2_service_env, chash)[1], "a refused call writes nothing"
    merge_chunk_metadata_direct(_COLL, [chash], [{"k": 1}], tenant=t2_service_env)
    assert _stored_row(t2_service_env, chash)[1]["k"] == 1


def test_merge_chunk_metadata_direct_merges_and_leaves_text_vector_and_clock_alone(t2_service_env: str) -> None:
    """The route's update-metadata contract (stored || incoming, nothing else touched), without its key check
    (RDR-236 Phase 4 Step 2c): the row keeps its text, its vector and its ``last_written_at``."""
    text = "chunk seed: merge metadata"
    chash = _chash(text)
    seed_chunks_direct(_COLL, [chash], [text], [{"a": 1, "keep": "x"}], embeddings=[_vec(0.25)])
    before = _last_written(t2_service_env, _COLL, chash)

    merge_chunk_metadata_direct(_COLL, [chash], [{"a": 2, "legacy_key": "v", "none": None}])

    stored_text, meta, vec = _stored_row(t2_service_env, chash)
    assert stored_text == text and vec == _vec(0.25)
    assert (meta["a"], meta["keep"], meta["legacy_key"], meta["none"]) == (2, "x", "v", None), meta
    assert _last_written(t2_service_env, _COLL, chash) == before


def test_merge_chunk_metadata_direct_refuses_an_id_with_no_row(t2_service_env: str) -> None:
    seed_chunks_direct(_COLL, [_chash("present")], ["present"])
    with pytest.raises(RuntimeError, match="a row is missing"):
        merge_chunk_metadata_direct(_COLL, [_chash("present"), _chash("absent")], [{"k": 1}, {"k": 2}])



# ── a seed that deadlocks with a manifest write is retried, as the engine's chunk writers are ──

_DEADLOCK_COLL = "knowledge__chunkseed-deadlock__bge-base-en-v15-768__v1"
_HOLDER_APP = "nx-seed-deadlock-holder"
#: The advisory lock the holder takes once it holds the higher row (an arbitrary id this test owns).
_HOLDER_SIGNAL: int = 740_291_155


def test_a_seed_that_deadlocks_with_a_manifest_fk_check_is_retried(t2_service_env: str, tmp_path: Path) -> None:
    """CI run 47634426350 (develop 860e9637b1): the indexer's thread pool wrote two
    byte-identical files; copy 2's seed (``seed_chunks_direct``) and copy 1's manifest INSERT
    (engine, ``fk_catalog_chunks_chunk``) deadlocked on the three shared chunk rows, and
    Postgres chose the seed, which had no retry. The seed's conflict arm sets
    ``collection_id`` (and ``collection`` once gate 3 holds), columns of a unique key, so it
    locks each row FOR UPDATE, in chash order; the FK check locks FOR KEY SHARE in manifest
    order. The engine runs both of its writers of these rows under ``DeadlockRetry``.

    The holder below plays the manifest write: FOR KEY SHARE (the RI check's lock) on the
    higher chash, waits until the seed is blocked on it, then asks for the lower chash, which
    the seed already holds. The holder's deadlock check is set to wait 30 s, so the seed's
    fires first and the seed is the victim; it must retry and land."""
    state = ensure_engine()
    tenant = ambient_tenant()
    lo, hi = sorted(_chash(f"deadlock seed {i}") for i in range(2))
    seed_chunks_direct(_DEADLOCK_COLL, [lo, hi], ["deadlock seed lo", "deadlock seed hi"])

    def _row(chash: str) -> str:
        return (f"SELECT 1 FROM nexus.chunks WHERE tenant_id = '{tenant}' AND collection = '{_DEADLOCK_COLL}' "
                f"AND chash = decode('{chash}', 'hex') FOR KEY SHARE;\n")

    holder_sql = (
        # The holder's own deadlock check waits 30 s, so the seed's (the server's default) always runs first:
        # the detecting backend is the victim, and the victim must be the seed.
        "BEGIN;\nSET LOCAL deadlock_timeout = '30s';\n" + _row(hi)
        # Signals "the higher row is held" through pg_locks, which the test reads by lock id, not by query text.
        + f"SELECT pg_advisory_xact_lock({_HOLDER_SIGNAL});\n"
        + "DO $$ BEGIN\n"
          "  FOR i IN 1..800 LOOP\n"
          "    IF EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'transactionid' AND NOT granted\n"
          "               AND transactionid = pg_current_xact_id()::text::xid) THEN RETURN; END IF;\n"
          "    PERFORM pg_sleep(0.025);\n"
          "  END LOOP;\n"
          "  RAISE EXCEPTION 'no seed came to wait on the held row';\n"
          "END $$;\n"
        + _row(lo) + "COMMIT;\n"
    )
    # The script goes in a file, not a pipe: stdin is closed from the start, so communicate() has nothing to flush.
    script = tmp_path / "holder.sql"
    script.write_text(holder_sql, encoding="utf-8")
    holder = subprocess.Popen(
        [str(Path(state["pg_bin"]) / "psql"), "-h", "127.0.0.1", "-p", str(state["pg_port"]),
         "-U", state["pg_user"], "-d", state["pg_dbname"], "-v", "ON_ERROR_STOP=1", "-q", "-f", str(script)],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        env={**os.environ, "PGCLIENTENCODING": "UTF8", "PGAPPNAME": _HOLDER_APP},
    )
    try:
        # The holder holds the higher row once its signal lock is granted; wait for that, bounded by the clock.
        deadline = time.monotonic() + 60
        while _psql_rows("SELECT to_jsonb(count(*)) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                         f"AND ((classid::bigint << 32) | objid::bigint) = {_HOLDER_SIGNAL}") == [0]:
            if holder.poll() is not None:
                pytest.fail(f"the holder exited before it held the row: {holder.stderr.read() if holder.stderr else ''}")
            if time.monotonic() > deadline:
                pytest.fail("the holder never held the higher row")
            time.sleep(0.05)

        seed_chunks_direct(_DEADLOCK_COLL, [lo, hi], ["deadlock seed lo", "deadlock seed hi"],
                           [{"title": "second"}, {"title": "second"}])
    finally:
        _out, err = holder.communicate(timeout=60)
    assert holder.returncode == 0, err
    assert _stored_row_in(tenant, _DEADLOCK_COLL, lo)["title"] == "second"
    assert _stored_row_in(tenant, _DEADLOCK_COLL, hi)["title"] == "second"


def _stored_row_in(tenant: str, collection: str, chash: str) -> dict:
    [meta] = _psql_rows(
        f"SELECT metadata FROM nexus.chunks WHERE tenant_id = '{tenant}' AND collection = '{collection}' "
        f"AND chash = decode('{chash}', 'hex')"
    )
    return meta
