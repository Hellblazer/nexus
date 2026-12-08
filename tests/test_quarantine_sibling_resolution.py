# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client's quarantine expiry and re-reference look under more than the sibling the catalog row names today
(nexus-wbfpw.58, RDR-192 Phase 3 critique S3; T2 ``nexus/review-wbfpw55-56-critique``).

The client names the sibling it MOVES into from the origin's catalog row (``quarantine_collection_name``).
The row is mutable: catalog-044-3 rewrote ``owner_id`` on repo collections after chunks had been moved, so the
name derived today is not the name a chunk was moved under yesterday. A client-moved chunk carries no
``quarantined_by`` tag, so the engine's own expiry (vectors-026) skips it, and the client is the only expirer.

Two callers (nexus-wbfpw.58 round 2): ``nx index repo`` (``indexer._prune_collection_serverside``) and ``nx t3 gc``
(``t3._expire_client_quarantine``). Both ask the engine in the first page of a drain (``resolve_siblings``, read under
a statement bound), share the answer, and reach a sibling stranded under ANY name, one lookup per collection per run.

There is no scan (nexus-6bk7i). The dry-run ``quarantine-restore`` probe ``nx t3 gc`` used against an engine from
before nexus-wbfpw.64 is gone, because every supported engine (v0.1.163 and later) has the field. A first page that
answers neither key is therefore a defect, not an old engine: both callers go on with the TWO derived names (the
row-derived name and ``quarantine-<origin name>``, the reaper's) and warn, and ``nx t3 gc``, which reports what it
did, also exits 1 saying the sibling list is unknown. A sibling under a third name waits for an engine that answers.

The real-engine tests run an engine that answers as it is and one that answers neither key through ``_FieldlessDb``,
which drops the field on the way out.

The real-engine tests build the shape (move under the pre-rewrite name, rewrite the row, run the pass) and
assert on the sibling's contents. Both pre-rewrite owners are covered: one whose sibling name equals the
reaper's own name for the origin (reachable by name alone, by both callers) and one that equals neither the
reaper's name nor today's (reachable only through what the engine resolves from the chunks'
``origin_collection`` tag, so only by ``nx t3 gc``).
"""
from __future__ import annotations

import hashlib
import inspect
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

import nexus.catalog.chunk_quarantine as cq
from nexus.db.http_vector_client import VectorServiceError

ORIGIN_SUFFIX = "__bge-base-en-v15-768__v1"
REWRITTEN_OWNER = "rewritten-1-9"
PROBE_PATH = "/v1/vectors/gc/quarantine-restore"


def _row(owner: str, model: str = "bge-base-en-v15-768") -> dict:
    return {"content_type": "code", "owner_id": owner, "embedding_model": model}


def _long_ago() -> str:
    return (datetime.now(UTC) - timedelta(days=100)).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── real engine ──────────────────────────────────────────────────────────────

#: (case id, owner the catalog row held when the client MOVED the chunks, whether ``nx index repo``'s two names
#: reach the sibling). "name-owner" is the owner in the origin's own name, so the sibling is the reaper's name;
#: "legacy-owner" is neither the reaper's name nor the one derived after the rewrite.
PRE_REWRITE_OWNERS = [("name-owner", None, True), ("legacy-owner", "legacy-owner", False)]


class _Scenario:
    """A repo collection whose orphans a client moved under its pre-rewrite sibling name, then whose catalog
    row's ``owner_id`` was rewritten (the catalog-044-3 shape). ``sibling`` names the collection the move goes
    into instead of the row-derived one (two origins sharing one sibling); ``n_orphans`` sizes the orphan set."""

    def __init__(
        self, cat, db, monkeypatch, case: str, pre_owner: str | None,
        *, n_orphans: int = 4, sibling: str | None = None,
    ) -> None:
        import nexus.mcp_infra as mcp_infra
        from tests._chunk_seed import seed_chunks_direct
        from tests._reapable_age import age_chunks_past_grace

        self.cat, self.db = cat, db
        self.slug = f"gcq-s3-{case}"
        self.coll = f"code__{self.slug}{ORIGIN_SUFFIX}"
        self.owner = cat.register_owner(self.slug, "curator")
        self.orphans = [hashlib.sha256(f"{self.coll}:orphan:{i}".encode()).hexdigest() for i in range(n_orphans)]
        self.live = [hashlib.sha256(f"{self.coll}:live:{i}".encode()).hexdigest() for i in range(2)]
        chashes = self.live + self.orphans
        seed_chunks_direct(
            self.coll, ids=chashes,
            documents=[f"def gcq_s3_{i}(): return {i}\n" for i in range(len(chashes))],
            metadatas=[{"chunk_text_hash": h, "title": f"gcq_s3_{i}.py:1-1"} for i, h in enumerate(chashes)],
        )
        age_chunks_past_grace(self.coll)
        for i, chash in enumerate(self.live):
            tumbler = str(cat.register(
                self.owner, f"gcq_s3_live_{i}.py", content_type="code",
                file_path=f"/tmp/{self.coll}/gcq_s3_live_{i}.py", physical_collection=self.coll, chunk_count=1,
            ))
            cat.write_manifest(tumbler, [{"chash": chash, "position": 0}], collection=self.coll)

        # The catalog row the client reads, as it was when the client moved the chunks...
        self._rows = {self.coll: _row(pre_owner or self.slug)}
        real = mcp_infra.get_collection_row
        monkeypatch.setattr(
            mcp_infra, "get_collection_row",
            lambda name, **kw: self._rows[name] if name in self._rows else real(name, **kw),
        )
        self.moved_into = sibling or cq.quarantine_collection_name(self.coll)
        moved = cq.quarantine_orphans_serverside(db, self.coll, self.moved_into, _long_ago())
        assert moved is not None and moved[0] == len(self.orphans), moved
        assert set(self.orphans) <= self.ids(self.moved_into), "setup: the orphans moved under the pre-rewrite name"

        # ...and after catalog-044-3 rewrote its owner_id.
        self._rows[self.coll] = _row(REWRITTEN_OWNER)
        self.derived_now = cq.quarantine_collection_name(self.coll)
        # Non-vacuity: the row-derived name no longer reaches where the chunks are.
        assert self.derived_now != self.moved_into

    @property
    def reaper_name(self) -> str:
        return f"quarantine-{self.coll}"

    def add_orphans(self, n: int, *, into: str) -> list[str]:
        """*n* more orphans, aged past the grace window and moved by the client into *into*."""
        from tests._chunk_seed import seed_chunks_direct
        from tests._reapable_age import age_chunks_past_grace

        more = [hashlib.sha256(f"{self.coll}:extra:{into}:{i}".encode()).hexdigest() for i in range(n)]
        seed_chunks_direct(
            self.coll, ids=more, documents=[f"def gcq_s3_extra_{h[:8]}(): return 1\n" for h in more],
            metadatas=[{"chunk_text_hash": h, "title": f"extra_{h[:6]}.py:1-1"} for h in more],
        )
        age_chunks_past_grace(self.coll)
        moved = cq.quarantine_orphans_serverside(self.db, self.coll, into, _long_ago())
        assert moved is not None and moved[0] == n, moved
        return more

    def ids(self, collection: str) -> set[str]:
        try:
            return set(self.db.get_collection(collection).get_all_metadata(include_non_live=True)["ids"])
        except Exception:  # noqa: BLE001 — a sibling that was never registered holds nothing
            return set()

    def reference(self, chashes: list[str]) -> None:
        """A heal re-writes *chashes* into the origin and gives each a manifest row again."""
        from tests._chunk_seed import seed_chunks_direct

        seed_chunks_direct(
            self.coll, ids=chashes,
            documents=[f"def gcq_s3_healed_{h[:6]}(): return 0\n" for h in chashes],
            metadatas=[{"chunk_text_hash": h, "title": f"healed_{h[:6]}.py:1-1"} for h in chashes],
        )
        for i, chash in enumerate(chashes):
            tumbler = str(self.cat.register(
                self.owner, f"gcq_s3_healed_{i}.py", content_type="code",
                file_path=f"/tmp/{self.coll}/gcq_s3_healed_{i}.py", physical_collection=self.coll, chunk_count=1,
            ))
            self.cat.write_manifest(tumbler, [{"chash": chash, "position": 0}], collection=self.coll)


@pytest.fixture
def engine(t2_service_env):
    import nexus.db.http_vector_client as hvc
    from tests._catalog_fixture_ops import ActiveCatalog

    return ActiveCatalog(), hvc.HttpVectorClient(tenant=t2_service_env)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every engine path the client POSTs to, recorded as the real call goes through."""
    import nexus.db.http_vector_client as hvc

    paths: list[str] = []
    real_post = hvc._post

    def recording_post(path, body, **kw):
        paths.append(path)
        return real_post(path, body, **kw)

    monkeypatch.setattr(hvc, "_post", recording_post)
    return paths


class _FieldlessDb:
    """The real client against an engine whose two bounded routes answer neither ``quarantine_collections`` nor
    ``sibling_resolution``: it never sees ``resolve_siblings`` (the call drops it). No supported engine does this
    (v0.1.163 and later answer one of the two); the double stands for a defect on the wire or in the engine.
    Everything else is the real handle."""

    def __init__(self, db) -> None:
        self._db = db

    def __getattr__(self, name):
        return getattr(self._db, name)

    def gc_restore_rereferenced_bounded(self, quarantine, origin, row_limit, *, resolve_siblings=False):
        return self._db.gc_restore_rereferenced_bounded(quarantine, origin, row_limit)

    def gc_expire_quarantine_bounded(self, *args, resolve_siblings=False, **kwargs):
        return self._db.gc_expire_quarantine_bounded(*args, **kwargs)


ENGINE_KINDS = ["resolves", "fieldless"]


def _as_engine(db, kind: str):
    return db if kind == "resolves" else _FieldlessDb(db)


def _gc(db, s: _Scenario) -> None:
    """``nx t3 gc``'s expiry step, as the verb calls it (the row-derived name)."""
    from nexus.commands.t3 import _expire_client_quarantine

    _expire_client_quarantine(db, s.coll, s.derived_now, moved=0)


def _mine(s: _Scenario) -> set[str]:
    """This scenario's chunks still in the sibling it moved them into. A row-derived sibling name depends on the owner
    and the model, not the collection, so two scenarios of one case share it and each must read only its own rows."""
    return s.ids(s.moved_into) & set(s.orphans)


# The three tests below run BOTH engine kinds inside one test body, on scenarios of their own in the one provisioned
# tenant, instead of parametrizing over the kind: every parametrized real-engine test provisions another tenant, and
# the storage-touch provisioned-tenant ceiling has no room left.

@pytest.mark.parametrize(("case", "pre_owner", "index_reaches"), PRE_REWRITE_OWNERS)
def test_index_repo_expiry_reaches_the_reaper_named_sibling_and_nx_t3_gc_reaches_the_rest(
    engine, monkeypatch: pytest.MonkeyPatch, wire: list[str], capsys: pytest.CaptureFixture[str],
    case: str, pre_owner: str | None, index_reaches: bool,
) -> None:
    from click.exceptions import Exit

    from nexus.indexer import _prune_deleted_files

    cat, real = engine
    for engine_kind in ENGINE_KINDS:
        wire.clear()
        s = _Scenario(cat, real, monkeypatch, f"{case}-{engine_kind}", pre_owner)
        db = _as_engine(real, engine_kind)

        _prune_deleted_files(s.coll, "docs__gcq-s3-unused", db, catalog=cat)

        assert PROBE_PATH not in wire, f"an index-path prune sent the engine probe: {wire}"
        if index_reaches or engine_kind == "resolves":
            assert _mine(s) == set(), (
                f"[{engine_kind}] the index path reaches this sibling "
                f"({'by name' if index_reaches else 'through what the engine resolved'}); "
                f"still in {s.moved_into}: {_mine(s)}"
            )
        else:
            assert _mine(s) == set(s.orphans), (
                f"[{engine_kind}] against an engine that names no siblings a sibling under a third name is "
                "NOT reached by the index path"
            )
            capsys.readouterr()
            with pytest.raises(Exit):
                _gc(db, s)
            assert _mine(s) == set(s.orphans), "nx t3 gc has no scan either: the third-name sibling stays"
            assert "did not name" in capsys.readouterr().err
            assert PROBE_PATH not in wire, "nx t3 gc sent the engine probe"
        assert s.ids(s.coll) == set(s.live), "expiry touches nothing the origin holds"


@pytest.mark.parametrize(("case", "pre_owner", "index_reaches"), PRE_REWRITE_OWNERS)
def test_index_repo_rereference_reaches_every_sibling_the_engine_resolves_else_the_two_derived_names(
    engine, monkeypatch: pytest.MonkeyPatch, wire: list[str], capsys: pytest.CaptureFixture[str],
    case: str, pre_owner: str | None, index_reaches: bool,
) -> None:
    from click.exceptions import Exit

    from nexus.indexer import _prune_deleted_files

    cat, real = engine
    for engine_kind in ENGINE_KINDS:
        wire.clear()
        s = _Scenario(cat, real, monkeypatch, f"rr-{case}-{engine_kind}", pre_owner)
        db = _as_engine(real, engine_kind)
        healed, still_orphan = s.orphans[:2], s.orphans[2:]
        s.reference(healed)
        # Recent, so expiry cannot be what empties the sibling: only the re-reference restore can remove these two.
        assert _mine(s) == set(s.orphans)
        monkeypatch.setenv("NX_GC_QUARANTINE_DAYS", "3650")

        _prune_deleted_files(s.coll, "docs__gcq-s3-unused", db, catalog=cat)

        assert PROBE_PATH not in wire
        if index_reaches or engine_kind == "resolves":
            assert _mine(s) == set(still_orphan), (
                f"[{engine_kind}] a chunk the manifest references again must leave the sibling; "
                f"left in {s.moved_into}: {_mine(s)}"
            )
            assert set(healed) <= s.ids(s.coll)
        else:
            # Against an engine that names no siblings re-reference uses the two derived names, so a third-name
            # sibling keeps the healed chunks hidden, and nx t3 gc cannot find that sibling either.
            assert _mine(s) == set(s.orphans)
            monkeypatch.delenv("NX_GC_QUARANTINE_DAYS")
            capsys.readouterr()
            with pytest.raises(Exit):
                _gc(db, s)
            assert _mine(s) == set(s.orphans), "no scan reaches the third-name sibling"
            assert "did not name" in capsys.readouterr().err
            assert PROBE_PATH not in wire


@pytest.mark.parametrize(("case", "pre_owner", "index_reaches"), PRE_REWRITE_OWNERS)
def test_nx_t3_gc_expiry_reaches_chunks_moved_under_the_pre_rewrite_name(
    engine, monkeypatch: pytest.MonkeyPatch, wire: list[str], capsys: pytest.CaptureFixture[str],
    case: str, pre_owner: str | None, index_reaches: bool,
) -> None:
    """Both call sites in ``nx t3 gc`` (the nothing-to-move run and the post-move run) hand
    ``_expire_client_quarantine`` the row-derived name, which is what this passes. An engine that resolves siblings
    answers them in the expiry's first page, and the verb reaches the sibling under any name. An engine that names
    none (a defect: see the module docstring) leaves the two derived names, which reach the sibling only when it is
    the reaper-named one; the verb expires what it can reach, then exits 1 saying it did not name the siblings."""
    from click.exceptions import Exit

    cat, real = engine
    for engine_kind in ENGINE_KINDS:
        wire.clear()
        s = _Scenario(cat, real, monkeypatch, f"gc-{case}-{engine_kind}", pre_owner)

        if engine_kind == "resolves":
            _gc(real, s)
            assert _mine(s) == set()
        else:
            with pytest.raises(Exit):
                _gc(_as_engine(real, engine_kind), s)
            assert _mine(s) == (set() if index_reaches else set(s.orphans)), (engine_kind, case)
        captured = capsys.readouterr()
        if engine_kind == "resolves" or index_reaches:
            assert s.moved_into in captured.out and f"{len(s.orphans)} expired" in captured.out, captured.out
        if engine_kind != "resolves":
            assert "did not name" in captured.err, captured.err
        assert PROBE_PATH not in wire, (engine_kind, wire)


def test_a_shared_sibling_never_loses_another_origins_tagged_rows(
    engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Two origins, one sibling (what the row rule gave a slug collection and its conformant twin), plus a row
    with no ``origin_collection`` tag. The engine reads a row's origin from its tag, so:

    * a row tagged for ANOTHER origin is never expired by, or restored into, this one (asserted for both the
      re-reference restore and the expiry, through ``nx index repo``'s pass and ``nx t3 gc``'s);
    * a row with NO tag belongs to no origin once gate 3 has latched (RDR-229 P3.7, vectors-086): the expiry
      leaves a row with no ``origin_collection_id`` key alone, so it leaks instead of being deleted by whichever
      origin expires first. Before the latch the engine read ``COALESCE(tag, <the origin being processed>)``
      and the first origin to expire took it; a fresh store latches in its first process (P4.0), so that is
      the engine this test runs against. The client's own move always tags (the move statement writes the tag),
      so an untagged row exists only if something else wrote it; it is not a state the client produces.
    """
    from nexus.indexer import _prune_deleted_files
    from tests._chunk_seed import seed_chunks_direct

    cat, db = engine
    s1 = _Scenario(cat, db, monkeypatch, "xo1", None)
    s2 = _Scenario(cat, db, monkeypatch, "xo2", None, sibling=s1.moved_into)
    shared = s1.moved_into
    assert s2.moved_into == shared and shared == s1.reaper_name
    untagged = hashlib.sha256(b"gcq-s3-untagged").hexdigest()
    seed_chunks_direct(
        shared, ids=[untagged], documents=["def gcq_s3_untagged(): return 9\n"],
        metadatas=[{"title": "untagged.py:1-1", "quarantined_at": _long_ago()}],
    )
    both = set(s1.orphans) | set(s2.orphans)
    assert s1.ids(shared) == both | {untagged}, "setup: one sibling holds both origins' rows and an untagged one"

    # Re-reference: s1's manifest references a chash that sits in the shared sibling tagged for s2.
    foreign = s2.orphans[0]
    s1.reference([foreign])
    monkeypatch.setenv("NX_GC_QUARANTINE_DAYS", "3650")
    _prune_deleted_files(s1.coll, "docs__gcq-s3-unused", db, catalog=cat)
    assert s1.ids(shared) == both | {untagged}, "restore into s1 took nothing tagged for another origin"
    assert foreign not in s2.ids(s2.coll)

    # Expiry from s1 (nx t3 gc: derived name, reaper name, and what the engine resolves).
    monkeypatch.delenv("NX_GC_QUARANTINE_DAYS")
    capsys.readouterr()
    _gc(db, s1)
    assert s1.ids(shared) == set(s2.orphans) | {untagged}, (
        "s1's expiry takes s1's own four and leaves every row tagged for s2 and the untagged row "
        f"(no origin_collection_id key, so no origin's to delete after the latch); left: {s1.ids(shared)}"
    )
    assert f"{len(s1.orphans)} expired" in capsys.readouterr().out

    # s2's expiry then takes its own, and the untagged row still leaks.
    _gc(db, s2)
    assert s1.ids(shared) == {untagged}


def test_a_bulk_aged_quarantine_expires_through_nx_t3_gc_with_no_force(
    engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The client's expiry of rows already past the restore window carries no fraction floor (nexus-wbfpw.74,
    Sam 2026-10-03), matching the engine's own expiry: the engine function already keeps every chash the
    origin's manifest still references, so a floor only wedged every bulk quarantine (one burst ages out as
    ~100% of the sibling's client rows). A legacy-owner sibling of 110 unreferenced rows, all of the sibling's
    client rows, expires with no NX_GC_FORCE; a different sibling's small expiry is reported as before."""
    monkeypatch.delenv("NX_GC_FORCE", raising=False)
    monkeypatch.delenv("NX_GC_FLOOR_FRACTION", raising=False)
    cat, db = engine
    s = _Scenario(cat, db, monkeypatch, "floor", "legacy-owner", n_orphans=110)
    legacy = s.moved_into
    small = s.add_orphans(3, into=s.reaper_name)
    assert legacy != s.reaper_name and len(s.ids(legacy)) == 110

    _gc(db, s)

    out = capsys.readouterr().out
    legacy_line = next(line for line in out.splitlines() if f"Client expiry of {legacy} " in line)
    small_line = next(line for line in out.splitlines() if f"Client expiry of {s.reaper_name} " in line)
    assert "110 expired, 0 refused" in legacy_line and "kept" not in legacy_line
    assert "3 expired, 0 refused" in small_line and "kept" not in small_line
    assert "FLOOR" not in out and "FORCE" not in out, out
    assert s.ids(legacy) == set(), "the bulk sibling expired every row"
    assert s.ids(s.reaper_name) == set(), f"the small sibling expired its {len(small)} rows"
    assert s.ids(s.coll) == set(s.live), "expiry touches nothing the origin holds"


def test_a_bulk_aged_quarantine_keeps_what_the_manifest_references_through_nx_t3_gc(
    engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """No floor does not mean no protection: the 5 rows a heal re-referenced stay, and the line says they were
    kept because the manifest references them, never because of a floor."""
    monkeypatch.delenv("NX_GC_FORCE", raising=False)
    cat, db = engine
    s = _Scenario(cat, db, monkeypatch, "bulk-ref-gc", "legacy-owner", n_orphans=110)
    healed = s.orphans[:5]
    s.reference(healed)

    _gc(db, s)

    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if f"Client expiry of {s.moved_into} " in ln)
    assert "105 expired, 5 refused (kept: the manifest references them again)" in line, line
    assert "FLOOR" not in out and "FORCE" not in out, out
    assert s.ids(s.moved_into) == set(healed)


def test_a_bulk_aged_quarantine_expires_through_the_index_gc_pass_with_no_force(
    engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same, through ``nx index repo``'s GC pass (``_prune_deleted_files``): 110 unreferenced rows past the
    restore window, 100% of the sibling's client rows, expire. The pass restores the 5 rows the manifest
    references again before it expires, so those leave the sibling by restore, not by deletion."""
    from nexus.indexer import _prune_deleted_files

    monkeypatch.delenv("NX_GC_FORCE", raising=False)
    monkeypatch.delenv("NX_GC_FLOOR_FRACTION", raising=False)
    cat, db = engine
    s = _Scenario(cat, db, monkeypatch, "bulk-ref-idx", None, n_orphans=110)
    healed = s.orphans[:5]
    s.reference(healed)
    assert s.ids(s.moved_into) == set(s.orphans)
    _prune_deleted_files(s.coll, "docs__gcq-s3-unused", db, catalog=cat)

    assert s.ids(s.moved_into) == set(), "110 aged rows left the sibling with no NX_GC_FORCE"
    assert s.ids(s.coll) == set(s.live) | set(healed), "the 5 referenced rows are in the origin, the rest are gone"


# ── where the engine cannot answer ───────────────────────────────────────────

ORIGIN = f"code__nexus-1-1{ORIGIN_SUFFIX}"
REAPER_NAME = f"quarantine-{ORIGIN}"
ROW_NAME = f"quarantine-code__{REWRITTEN_OWNER}{ORIGIN_SUFFIX}"
THIRD = "quarantine-code__legacy__x__v1"


@pytest.fixture
def rewritten_row(monkeypatch: pytest.MonkeyPatch) -> None:
    import nexus.mcp_infra as mcp_infra

    monkeypatch.setattr(mcp_infra, "get_collection_row", lambda name, **kw: _row(REWRITTEN_OWNER))


def test_the_derived_names_are_the_row_derived_sibling_then_the_reapers(rewritten_row) -> None:
    assert cq.resolve_quarantine_siblings(ORIGIN) == [ROW_NAME, REAPER_NAME]


def test_an_explicit_primary_leads_the_set(rewritten_row) -> None:
    assert cq.resolve_quarantine_siblings(ORIGIN, primary="quarantine-x") == ["quarantine-x", REAPER_NAME]
    assert cq.resolve_quarantine_siblings(ORIGIN, primary=REAPER_NAME) == [REAPER_NAME], "listed once"


def test_there_is_no_engine_probe_left_to_ask_for() -> None:
    """nexus-6bk7i: the dry-run probe went with the engines that needed it; nothing can ask for it by flag."""
    assert list(inspect.signature(cq.resolve_quarantine_siblings).parameters) == ["origin_name", "primary"]
    assert "probe_fallback" not in inspect.signature(cq.siblings_after_first_page).parameters
    assert not hasattr(cq, "_SIBLING_PROBE_SINCE") and not hasattr(cq, "_SIBLING_PROBE_AFTER_CHASH")


def test_the_engine_floor_still_carries_sibling_resolution() -> None:
    """The probe's deletion rests on every supported engine answering ``quarantine_collections`` or
    ``sibling_resolution`` (nexus-wbfpw.64, engine-service-v0.1.163). Lowering the floor below that brings back
    engines whose answer reads as ``SiblingResolution`` "unanswered" with no fallback (nexus-6bk7i)."""
    from nexus.engine_version import REQUIRED_ENGINE_VERSION

    assert REQUIRED_ENGINE_VERSION >= (0, 1, 163)


def test_expiry_runs_over_every_sibling_and_sums_the_counts() -> None:
    seen: list[str] = []

    class Db:
        def gc_expire_quarantine(self, quarantine, origin, cutoff, fraction, minimum, force):
            seen.append(quarantine)
            return {"expired": 2, "refused": 1}

    assert cq.expire_quarantine_across_serverside(
        Db(), ["quarantine-a", "quarantine-b"], ORIGIN, "2026-01-01T00:00:00Z",
    ) == (4, 2)
    assert seen == ["quarantine-a", "quarantine-b"]


def test_expiry_with_no_route_is_none_not_zero() -> None:
    assert cq.expire_quarantine_across_serverside(
        object(), ["quarantine-a"], ORIGIN, "2026-01-01T00:00:00Z",
    ) is None


def test_restore_runs_over_every_sibling_and_sums_the_counts() -> None:
    seen: list[str] = []

    class Db:
        def gc_restore_rereferenced_bounded(self, quarantine, origin, row_limit, *, resolve_siblings=False):
            seen.append(quarantine)
            return {"restored": 3, "remaining": 0}

    assert cq.restore_rereferenced_across_serverside(Db(), ["quarantine-a", "quarantine-b"], ORIGIN) == 6
    assert seen == ["quarantine-a", "quarantine-b"]
    assert cq.restore_rereferenced_across_serverside(object(), ["quarantine-a"], ORIGIN) is None
    assert cq.restore_rereferenced_across_serverside(object(), [], ORIGIN) == 0


# ── the index path: names only, extras are best-effort ───────────────────────

class _IndexDb:
    """A T3 handle with every route ``_prune_collection_serverside`` drives, answering as an engine that has the
    sibling field does (the reaper's name). ``fail`` names the (route, sibling) pairs that answer an engine error;
    the sibling probe fails the test if it is ever called."""

    def __init__(self, fail: frozenset[tuple[str, str]] = frozenset(), error: type[Exception] | None = None) -> None:
        self.fail, self.calls, self.error = fail, [], error

    def _hit(self, route: str, sibling: str) -> None:
        self.calls.append((route, sibling))
        if (route, sibling) in self.fail:
            if self.error is not None:
                raise self.error(f"{route} {sibling} timed out")
            raise VectorServiceError(f"{route} {sibling} refused", code=500)

    def gc_quarantine_restore(self, *a, **kw):
        raise AssertionError("an index-path prune must not send the sibling probe")

    def gc_restore_rereferenced_bounded(self, quarantine, origin, row_limit, *, resolve_siblings=False):
        self._hit("restore", quarantine)
        base = {"restored": 1, "remaining": 0}
        # An engine answers the siblings in the page that asks: the reaper's name, registered.
        return {**base, "quarantine_collections": [REAPER_NAME]} if resolve_siblings else base

    def gc_quarantine_orphans_bounded(self, origin, quarantine, at, sample, row_limit, **floor):
        # nexus-wbfpw.52: the real client takes the optional floor fields; this engine ignores them (no echo).
        self._hit("move", quarantine)
        return {"moved": 2, "sample": [], "remaining": 0}

    def gc_expire_quarantine_bounded(
        self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True, resolve_siblings=False,
    ):
        # RDR-222 Amendment A1: the real client's bounded, keyed expiry (what the indexer's prune drives).
        self._hit("expire", quarantine)
        base = {"expired": 3, "refused": None, "more": False, "row_limit": row_limit, "floor_refused": False}
        return {**base, "quarantine_collections": [REAPER_NAME]} if resolve_siblings else base


class _LegacyIndexDb(_IndexDb):
    """A client object with the unbounded expiry only: the capability fallback, reachable by a double alone."""

    gc_expire_quarantine_bounded = None

    def gc_expire_quarantine(self, quarantine, origin, cutoff, fraction, minimum, force):
        self._hit("expire", quarantine)
        return {"expired": 3, "refused": 0}


def _prune(db: _IndexDb, primary: str = ROW_NAME) -> bool:
    from nexus.indexer import _prune_collection_serverside

    return _prune_collection_serverside(db, ORIGIN, primary, "2026-01-01T00:00:00Z")


def test_an_index_path_prune_uses_the_two_names_and_sends_no_probe(rewritten_row) -> None:
    db = _IndexDb()

    assert _prune(db) is True

    assert db.calls == [
        ("restore", ROW_NAME), ("restore", REAPER_NAME),
        ("move", ROW_NAME),
        ("expire", ROW_NAME), ("expire", REAPER_NAME),
    ]


def test_a_failing_extra_sibling_never_costs_the_move_or_the_primary(rewritten_row) -> None:
    db = _IndexDb(fail=frozenset({("restore", REAPER_NAME), ("expire", REAPER_NAME)}))

    with patch.object(cq, "_log") as log:
        assert _prune(db) is True

    assert ("move", ROW_NAME) in db.calls and ("expire", ROW_NAME) in db.calls
    assert _failed_siblings(log) == {
        "quarantine_sibling_restore_failed": REAPER_NAME, "gc_expire_bounded_page_failed": REAPER_NAME,
    }


def _failed_siblings(log) -> dict[str, str]:
    """event -> the sibling it names. The restore wrapper logs ``sibling=``; the bounded expiry loop logs
    ``quarantine_collection=`` (it never raises a page outcome, so it is the one that names the failure)."""
    return {
        c.args[0]: c.kwargs.get("sibling") or c.kwargs.get("quarantine_collection")
        for c in log.warning.call_args_list
    }


@pytest.mark.parametrize("error", [TimeoutError, ConnectionError])
def test_an_extra_sibling_transport_failure_never_costs_the_move_or_the_primary(
    rewritten_row, error: type[Exception],
) -> None:
    db = _IndexDb(fail=frozenset({("restore", REAPER_NAME), ("expire", REAPER_NAME)}), error=error)

    with patch.object(cq, "_log") as log:
        assert _prune(db) is True

    assert ("move", ROW_NAME) in db.calls and ("expire", ROW_NAME) in db.calls
    assert _failed_siblings(log) == {
        "quarantine_sibling_restore_failed": REAPER_NAME, "gc_expire_bounded_page_failed": REAPER_NAME,
    }


def test_a_primary_expiry_failure_no_longer_raises_or_costs_the_siblings_after_it(rewritten_row) -> None:
    """RDR-222 Amendment A1: the bounded expiry loop never raises a page outcome, the first page's included,
    so a failing primary sibling is a warning and the next sibling's expiry still runs. (Before the bounded
    loop the primary's failure propagated to ``_prune_deleted_files``, which skipped the collection's remaining
    siblings; the unbounded fallback below still does.)"""
    for error in (TimeoutError, None):
        db = _IndexDb(fail=frozenset({("expire", ROW_NAME)}), error=error)
        with patch.object(cq, "_log") as log:
            result = cq.expire_quarantine_across_serverside(
                db, [ROW_NAME, REAPER_NAME], ORIGIN, "2026-01-01T00:00:00Z", best_effort=True,
            )
        assert result == (3, None), "only the second sibling expired; the failed one's refused is unknown"
        assert db.calls == [("expire", ROW_NAME), ("expire", REAPER_NAME)]
        assert _failed_siblings(log) == {"gc_expire_bounded_page_failed": ROW_NAME}


def test_a_client_with_only_the_unbounded_expiry_still_raises_on_a_primary_failure(rewritten_row) -> None:
    """The capability fallback keeps today's behaviour: the primary's failure propagates."""
    with pytest.raises(TimeoutError):
        cq.expire_quarantine_across_serverside(
            _LegacyIndexDb(fail=frozenset({("expire", ROW_NAME)}), error=TimeoutError), [ROW_NAME, REAPER_NAME],
            ORIGIN, "2026-01-01T00:00:00Z", best_effort=True,
        )
    with pytest.raises(VectorServiceError):
        _prune(_LegacyIndexDb(fail=frozenset({("expire", ROW_NAME)})))


def test_a_failing_primary_restore_still_raises(rewritten_row) -> None:
    """Restore is unchanged by the bounded expiry: the primary's failure propagates
    (``_prune_deleted_files`` logs and goes on)."""
    with pytest.raises(VectorServiceError):
        _prune(_IndexDb(fail=frozenset({("restore", ROW_NAME)})))


class _ScriptedExpiryDb:
    """``gc_expire_quarantine_bounded`` answers per sibling from a script: a list of pages (a dict is returned,
    an exception instance raised), consumed in order."""

    def __init__(self, scripts: dict[str, list]) -> None:
        self.scripts, self.calls = scripts, []

    def gc_expire_quarantine_bounded(
        self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True, resolve_siblings=False,
    ):
        self.calls.append(quarantine)
        entry = self.scripts[quarantine].pop(0)
        if isinstance(entry, BaseException):
            raise entry
        return entry


def _page(expired: int, *, more: bool, refused: int | None = None) -> dict:
    return {"expired": expired, "refused": refused, "more": more, "row_limit": 100, "floor_refused": False}


def test_three_siblings_best_effort_still_reaches_the_third_when_one_page_outcome_is_unknown(rewritten_row) -> None:
    """The first sibling fails on its second page with an ``http.client.IncompleteRead`` (an HTTPException that
    is not an OSError, the shape of a body lost after an unsettled poll) and the second sibling answers a 500.
    Neither may cut the third short (the indexer's outer handler would skip it), and the call returns."""
    import http.client

    db = _ScriptedExpiryDb({
        "a": [_page(100, more=True), http.client.IncompleteRead(b"x")],
        "b": [VectorServiceError("engine error", code=500)],
        "c": [_page(5, more=False)],
    })
    with patch.object(cq, "_log") as log:
        result = cq.expire_quarantine_across_serverside(
            db, ["a", "b", "c"], ORIGIN, "2026-01-01T00:00:00Z", best_effort=True,
        )
    assert db.calls == ["a", "a", "b", "c"]
    assert result == (105, None), "100 + 0 + 5 expired; no sibling's refused is known"
    assert [c.args[0] for c in log.warning.call_args_list] == ["gc_expire_bounded_page_failed"] * 2


def test_across_sums_the_known_refused_counts_and_is_none_when_none_is_known(rewritten_row) -> None:
    mixed = _ScriptedExpiryDb({
        "a": [VectorServiceError("engine error", code=500)],
        "b": [_page(2, more=False, refused=3)],
        "c": [_page(1, more=False, refused=4)],
    })
    assert cq.expire_quarantine_across_serverside(mixed, ["a", "b", "c"], ORIGIN, "2026-01-01T00:00:00Z") == (3, 7)
    none_known = _ScriptedExpiryDb({"a": [_page(2, more=False)], "b": [_page(1, more=False)]})
    assert cq.expire_quarantine_across_serverside(none_known, ["a", "b"], ORIGIN, "2026-01-01T00:00:00Z") == (3, None)


# ── nx t3 gc: one line per sibling, and what earlier siblings did survives a later failure ──

class _GcDb:
    """A bounded handle answering one page per sibling; the first page that asks carries the siblings."""

    def __init__(self, siblings: list[str], expire: dict[str, dict | Exception]) -> None:
        self.siblings, self.expire = siblings, expire

    def gc_expire_quarantine_bounded(
        self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True, resolve_siblings=False,
    ):
        reply = self.expire.get(quarantine, {"expired": 0, "refused": 0})
        if isinstance(reply, Exception):
            raise reply
        page = {**reply, "more": False, "row_limit": row_limit, "floor_refused": False}
        if resolve_siblings:
            page["quarantine_collections"] = list(self.siblings)
        return page


def test_nx_t3_gc_prints_each_sibling_it_tried_with_its_own_outcome(
    rewritten_row, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nexus.commands.t3 import _expire_client_quarantine

    monkeypatch.delenv("NX_GC_FORCE", raising=False)
    db = _GcDb([REAPER_NAME, THIRD], {
        REAPER_NAME: {"expired": 4, "refused": 2},
        THIRD: {"expired": 0, "refused": 120},
    })

    _expire_client_quarantine(db, ORIGIN, ROW_NAME, moved=0)

    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("  Client expiry of")]
    assert [ln.split()[3] for ln in lines] == [ROW_NAME, REAPER_NAME, THIRD]
    assert "0 expired, 0 refused" in lines[0] and "kept" not in lines[0]
    assert "4 expired, 2 refused (kept: the manifest references them again)" in lines[1]
    assert "0 expired, 120 refused (kept: the manifest references them again)" in lines[2]
    assert not any("FLOOR" in ln or "FORCE" in ln for ln in lines)


def test_a_failure_on_a_later_sibling_still_reports_what_the_earlier_ones_expired(
    rewritten_row, capsys: pytest.CaptureFixture[str],
) -> None:
    from click.exceptions import Exit

    from nexus.commands.t3 import _expire_client_quarantine

    db = _GcDb([REAPER_NAME, THIRD], {REAPER_NAME: {"expired": 4, "refused": 0},
                                      THIRD: VectorServiceError("engine went away", code=500)})

    with pytest.raises(Exit):
        _expire_client_quarantine(db, ORIGIN, ROW_NAME, moved=7)

    cap = capsys.readouterr()
    assert "4 expired, 0 refused" in cap.out
    assert "the move succeeded (7 chunk(s) quarantined)" in cap.err
    assert f"expiry of {THIRD} FAILED" in cap.err
    assert f"Already expired before it: 0 from {ROW_NAME}, 4 from {REAPER_NAME}." in cap.err


def test_a_handle_with_no_expire_route_says_so_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    from nexus.commands.t3 import _expire_client_quarantine

    _expire_client_quarantine(object(), ORIGIN, ROW_NAME, moved=0)

    cap = capsys.readouterr()
    assert "did NOT run" in cap.err and "gc_expire_quarantine" in cap.err and cap.out == ""


# ── nx t3 gc with the bounded, keyed expiry (RDR-222 Amendment A1, nexus-1579m) ──

class _BoundedGcDb:
    """A handle whose expiry is the bounded method; ``expire`` maps a sibling to its pages (a dict is returned,
    an exception instance raised). Records every call's ``count_refused``."""

    def __init__(self, siblings: list[str], expire: dict[str, list], *, answers=lambda names: {"quarantine_collections": list(names)}) -> None:
        self.siblings, self.expire, self.calls, self.answers = siblings, expire, [], answers

    def gc_expire_quarantine(self, *a):
        raise AssertionError("the bounded method is present: the unbounded call must not be used")

    def gc_expire_quarantine_bounded(
        self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True, resolve_siblings=False,
    ):
        self.calls.append((quarantine, count_refused))
        entry = self.expire[quarantine].pop(0)
        if isinstance(entry, BaseException):
            raise entry
        if resolve_siblings and self.answers is not None:  # the engine answers the siblings in the page that asks
            return {**entry, **self.answers(self.siblings)}
        return entry


def _run_t3_expiry(db, capsys, *, moved: int = 0):
    from click.exceptions import Exit

    from nexus.commands.t3 import _expire_client_quarantine

    try:
        _expire_client_quarantine(db, ORIGIN, ROW_NAME, moved=moved)
    except Exit as exc:
        return exc.exit_code, capsys.readouterr()
    return 0, capsys.readouterr()


def test_nx_t3_gc_runs_on_a_handle_that_has_only_the_bounded_expiry_method(rewritten_row, capsys) -> None:
    """The capability gate considers the bounded method too: a handle with no unbounded
    `gc_expire_quarantine` must not be told its expiry "did NOT run"."""

    class BoundedOnly:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def gc_expire_quarantine_bounded(
            self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True, resolve_siblings=False,
        ):
            self.calls.append(quarantine)
            return {**_page(3, more=False, refused=0), "quarantine_collections": []}

    db = BoundedOnly()
    code, cap = _run_t3_expiry(db, capsys)
    assert code == 0 and db.calls, "the expiry ran"
    assert "did NOT run" not in cap.err
    assert "3 expired, 0 refused" in cap.out


def test_nx_t3_gc_expires_strictly_and_asks_for_the_refused_count(rewritten_row, capsys) -> None:
    db = _BoundedGcDb([REAPER_NAME], {
        ROW_NAME: [_page(100, more=True, refused=2), _page(4, more=False, refused=2)],
        REAPER_NAME: [_page(0, more=False, refused=0)],
    })
    code, cap = _run_t3_expiry(db, capsys)
    assert code == 0
    assert db.calls == [(ROW_NAME, True), (ROW_NAME, False), (REAPER_NAME, True)]
    assert "104 expired, 2 refused (kept: the manifest references them again)" in cap.out


def test_nx_t3_gc_says_at_least_for_an_incomplete_count_and_unknown_for_a_missing_refused(
    rewritten_row, capsys,
) -> None:
    lost = {"committed_unknown_counts": True}
    db = _BoundedGcDb([REAPER_NAME], {
        ROW_NAME: [_page(5, more=True, refused=None), lost, _page(4, more=False, refused=None)],
        REAPER_NAME: [_page(1, more=False, refused=None)],
    })
    code, cap = _run_t3_expiry(db, capsys)
    assert code == 0
    lines = [ln for ln in cap.out.splitlines() if ln.startswith("  Client expiry of")]
    assert "at least 9 expired, refused unknown" in lines[0]
    assert "1 expired, refused unknown" in lines[1] and "at least" not in lines[1]


def test_nx_t3_gc_expires_the_derived_names_and_exits_1_when_the_engine_names_no_siblings(
    rewritten_row, capsys,
) -> None:
    """nexus-6bk7i: an answer with neither key is a defect (every supported engine answers one), not an old engine,
    and there is no scan to fall back to. The verb expires what the two derived names reach, sends no probe, and
    says the sibling list is unknown in an exit 1, so a gc that cannot say what it skipped is not read as done."""
    db = _BoundedGcDb(
        [THIRD], {ROW_NAME: [_page(2, more=False, refused=0)], REAPER_NAME: [_page(3, more=False, refused=0)]},
        answers=lambda names: {},
    )
    db.gc_quarantine_restore = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("the dry-run probe was sent"))

    code, cap = _run_t3_expiry(db, capsys)

    assert code == 1
    assert [c[0] for c in db.calls] == [ROW_NAME, REAPER_NAME], "the derived names, nothing the engine did not name"
    assert "2 expired, 0 refused" in cap.out and "3 expired, 0 refused" in cap.out
    assert "did not name" in cap.err and "neither quarantine_collections nor sibling_resolution" in cap.err
    assert "Re-run this verb" in cap.err


def test_nx_t3_gc_exits_1_when_the_first_pages_answer_was_lost(rewritten_row, capsys) -> None:
    """The first page committed but its answer (siblings included) was lost: the siblings are unknown, so the verb
    goes on with the derived names and exits 1 to be re-run, and says why."""
    lost = {"committed_unknown_counts": True}
    db = _BoundedGcDb([THIRD], {
        ROW_NAME: [lost, _page(1, more=False, refused=0)], REAPER_NAME: [_page(1, more=False, refused=0)],
    })

    code, cap = _run_t3_expiry(db, capsys)

    assert code == 1
    assert [c[0] for c in db.calls] == [ROW_NAME, ROW_NAME, REAPER_NAME]
    assert "answer was lost" in cap.err and "Re-run this verb" in cap.err


def test_nx_t3_gc_on_a_resolved_empty_list_is_clean_and_visits_only_the_first_sibling(rewritten_row, capsys) -> None:
    """An engine that answers ``quarantine_collections: []`` has looked and found none: exit 0, no warning."""
    db = _BoundedGcDb([], {ROW_NAME: [_page(2, more=False, refused=0)]})

    code, cap = _run_t3_expiry(db, capsys)

    assert code == 0 and [c[0] for c in db.calls] == [ROW_NAME]
    assert "did not name" not in cap.err


def test_nx_t3_gc_exits_1_on_a_drain_that_stopped_and_names_the_request_key_of_the_unknown_page(
    rewritten_row, capsys,
) -> None:
    unsettled = VectorServiceError("HTTP 504", code=504)
    unsettled.add_note("request 33333333-3333-4333-8333-333333333333: outcome unknown (the status polls kept failing)")
    db = _BoundedGcDb([], {ROW_NAME: [_page(100, more=True, refused=0), unsettled]})
    code, cap = _run_t3_expiry(db, capsys, moved=7)
    assert code == 1
    assert "the move succeeded (7 chunk(s) quarantined)" in cap.err
    assert f"expiry of {ROW_NAME} FAILED" in cap.err
    assert "page failed" in cap.err and "100 row(s) expired" in cap.err and "1 page(s)" in cap.err
    assert "33333333-3333-4333-8333-333333333333" in cap.err
    assert "Re-run this verb" in cap.err


def test_nx_t3_gc_exits_1_on_a_bare_os_error_or_an_http_client_error_and_says_the_move_stands(
    rewritten_row, capsys,
) -> None:
    import http.client

    for error in (TimeoutError("timed out"), http.client.IncompleteRead(b"x")):
        db = _BoundedGcDb([], {ROW_NAME: [error]})
        code, cap = _run_t3_expiry(db, capsys, moved=3)
        assert code == 1, type(error).__name__
        assert "the move succeeded (3 chunk(s) quarantined)" in cap.err
        assert f"expiry of {ROW_NAME} FAILED" in cap.err


def test_nx_t3_gc_names_the_key_note_of_a_first_page_error_too(rewritten_row, capsys) -> None:
    unsettled = TimeoutError("timed out")
    unsettled.add_note("request 44444444-4444-4444-8444-444444444444: outcome unknown (no ledger)")
    code, cap = _run_t3_expiry(_BoundedGcDb([], {ROW_NAME: [unsettled]}), capsys)
    assert code == 1 and "44444444-4444-4444-8444-444444444444" in cap.err


# ── nexus-wbfpw.64: the engine answers the siblings in the first page of a drain ─────────────────────────────

class TestSiblingResolutionRead:
    """``SiblingResolution.read``: which answer means what, never inferred from a version."""

    def test_a_list_is_resolved_and_keeps_only_names(self) -> None:
        r = cq.SiblingResolution()
        r.read({"restored": 0, "remaining": 0, "quarantine_collections": [REAPER_NAME, 7, THIRD]})
        assert (r.status, r.names) == ("resolved", [REAPER_NAME, THIRD])

    def test_an_empty_list_is_resolved_with_no_sibling(self) -> None:
        r = cq.SiblingResolution()
        r.read({"expired": 0, "quarantine_collections": []})
        assert (r.status, r.names) == ("resolved", [])

    def test_a_timed_out_lookup_is_not_an_empty_list(self) -> None:
        r = cq.SiblingResolution()
        r.read({"expired": 0, "sibling_resolution": "timed_out"})
        assert (r.status, r.names) == ("timed_out", [])

    @pytest.mark.parametrize("answer", [{"restored": 1, "remaining": 0}, {}, None, [], "x"])
    def test_neither_key_is_unanswered_not_an_old_engine(self, answer) -> None:
        r = cq.SiblingResolution()
        r.read(answer)
        assert (r.status, r.names) == ("unanswered", [])

    def test_a_page_whose_answer_was_lost_is_unknown_and_is_asked_again(self) -> None:
        r = cq.SiblingResolution()
        r.read({"committed_unknown_counts": True})
        assert r.status == "unknown" and r.wants_asking()
        assert cq.SiblingResolution().wants_asking()
        for settled in ("resolved", "timed_out", "unanswered"):
            assert not cq.SiblingResolution(status=settled).wants_asking()


class _ResolvingIndexDb(_IndexDb):
    """An engine with nexus-wbfpw.64: the first restore (or expire) page that asks is answered with ``names``."""

    def __init__(self, names, **kw) -> None:
        super().__init__(**kw)
        self.names, self.asked = names, []

    def _answer(self, route, sibling, resolve_siblings, base):
        if resolve_siblings:
            self.asked.append((route, sibling))
            if self.names == "timed_out":
                return {**base, "sibling_resolution": "timed_out"}
            if self.names is None:
                return base
            return {**base, "quarantine_collections": list(self.names)}
        return base

    def gc_restore_rereferenced_bounded(self, quarantine, origin, row_limit, *, resolve_siblings=False):
        base = super().gc_restore_rereferenced_bounded(quarantine, origin, row_limit)
        return self._answer("restore", quarantine, resolve_siblings, base)

    def gc_expire_quarantine_bounded(
        self, quarantine, origin, cutoff, fraction, minimum, force, row_limit, *, count_refused=True,
        resolve_siblings=False,
    ):
        base = super().gc_expire_quarantine_bounded(
            quarantine, origin, cutoff, fraction, minimum, force, row_limit, count_refused=count_refused,
        )
        return self._answer("expire", quarantine, resolve_siblings, base)


def test_the_index_path_asks_once_and_goes_on_with_the_siblings_the_engine_names(rewritten_row) -> None:
    """The first restore page asks, the expiry reuses the answer, the reaper's name is not guessed (the engine did not
    list it, so it is not registered), and the dry-run probe is never sent."""
    db = _ResolvingIndexDb([THIRD])

    assert _prune(db) is True

    assert db.calls == [
        ("restore", ROW_NAME), ("restore", THIRD),
        ("move", ROW_NAME),
        ("expire", ROW_NAME), ("expire", THIRD),
    ]
    assert db.asked == [("restore", ROW_NAME)], "one lookup per collection per run"


def test_an_engine_that_lists_the_reaper_name_has_it_visited_once(rewritten_row) -> None:
    db = _ResolvingIndexDb([REAPER_NAME, THIRD, ROW_NAME])

    assert _prune(db) is True

    assert db.calls == [
        ("restore", ROW_NAME), ("restore", REAPER_NAME), ("restore", THIRD),
        ("move", ROW_NAME),
        ("expire", ROW_NAME), ("expire", REAPER_NAME), ("expire", THIRD),
    ]


def test_a_timed_out_lookup_keeps_the_derived_names_sends_no_probe_and_says_so(rewritten_row) -> None:
    db = _ResolvingIndexDb("timed_out")

    with patch.object(cq, "_log") as log:
        assert _prune(db) is True

    assert db.calls == [
        ("restore", ROW_NAME), ("restore", REAPER_NAME),
        ("move", ROW_NAME),
        ("expire", ROW_NAME), ("expire", REAPER_NAME),
    ]
    assert db.asked == [("restore", ROW_NAME)]
    assert [c.args[0] for c in log.warning.call_args_list] == ["quarantine_sibling_resolution_timed_out"]


def test_an_extra_sibling_the_engine_names_is_best_effort_like_the_derived_extras(rewritten_row) -> None:
    db = _ResolvingIndexDb([THIRD], fail=frozenset({("restore", THIRD), ("expire", THIRD)}))

    with patch.object(cq, "_log") as log:
        assert _prune(db) is True

    assert ("move", ROW_NAME) in db.calls and ("expire", ROW_NAME) in db.calls
    assert _failed_siblings(log) == {"quarantine_sibling_restore_failed": THIRD, "gc_expire_bounded_page_failed": THIRD}


def test_a_first_page_that_fails_leaves_the_question_open_for_the_next_call(rewritten_row) -> None:
    """A failing first sibling raises (it always did); nothing was learned, so the shared resolution still asks."""
    res = cq.SiblingResolution()
    db = _ResolvingIndexDb([THIRD], fail=frozenset({("restore", ROW_NAME)}))
    with pytest.raises(VectorServiceError):
        cq.restore_rereferenced_across_serverside(db, [ROW_NAME, REAPER_NAME], ORIGIN, best_effort=True, resolution=res)
    assert res.status == "unasked" and res.names == [], "the page raised before it answered"


def test_a_resolution_already_resolved_is_used_without_asking_again(rewritten_row) -> None:
    res = cq.SiblingResolution(status="resolved", names=[THIRD])
    db = _ResolvingIndexDb([REAPER_NAME])

    assert cq.expire_quarantine_across_serverside(
        db, [ROW_NAME, REAPER_NAME], ORIGIN, "2026-01-01T00:00:00Z", best_effort=True, resolution=res,
    ) == (6, None)

    assert db.calls == [("expire", ROW_NAME), ("expire", THIRD)]
    assert db.asked == []


@pytest.mark.parametrize(
    ("status", "expect", "warning"),
    [
        ("resolved", [ROW_NAME, THIRD], None),
        ("unanswered", [ROW_NAME, REAPER_NAME], "quarantine_sibling_resolution_unanswered"),
        ("timed_out", [ROW_NAME, REAPER_NAME], "quarantine_sibling_resolution_timed_out"),
        ("unknown", [ROW_NAME, REAPER_NAME], None),
        ("unasked", [ROW_NAME, REAPER_NAME], None),
    ],
)
def test_the_siblings_after_the_first_page(rewritten_row, status, expect, warning) -> None:
    """The engine's list when it gave one, else the two derived names; nothing is sent to find more (the handle
    here has no route at all, so a probe would fail the test)."""
    res = cq.SiblingResolution(status=status, names=[THIRD] if status == "resolved" else [])
    with patch.object(cq, "_log") as log:
        found = cq.siblings_after_first_page(object(), ORIGIN, ROW_NAME, res)
    assert found == expect
    assert [c.args[0] for c in log.warning.call_args_list] == ([warning] if warning else [])


def test_an_index_path_prune_against_an_engine_that_names_no_siblings_uses_the_two_names_and_warns(rewritten_row) -> None:
    """The restore's first page asks and gets neither key: the derived names stand, the engine is asked once (the
    expiry does not re-ask a settled ``unanswered``), and the defect is warned once."""
    db = _ResolvingIndexDb(None)

    with patch.object(cq, "_log") as log:
        assert _prune(db) is True

    assert db.calls == [
        ("restore", ROW_NAME), ("restore", REAPER_NAME),
        ("move", ROW_NAME),
        ("expire", ROW_NAME), ("expire", REAPER_NAME),
    ]
    assert db.asked == [("restore", ROW_NAME)]
    assert [c.args[0] for c in log.warning.call_args_list] == ["quarantine_sibling_resolution_unanswered"]
