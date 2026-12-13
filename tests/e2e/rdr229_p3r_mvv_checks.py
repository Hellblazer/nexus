# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P3.R (nexus-p2m1x.39): the Minimum Viable Validation, post-Phase 3 half, checks 1 to 7 and their guard.

Driven by ``tests/e2e/rdr229-p3r-mvv.sh`` and by nothing else: the file is not named ``test_*.py``, so no default or
integration run collects it, and it refuses to run without ``P3R_RESULTS`` and ``P3R_GUARD_RESULTS`` (the gate's two
results files). The gate script builds the stamped service jar and runs the two tests below on the hermetic engine
substrate (``t2_service_env``: a throwaway PG and the jar of this checkout, a minted tenant, never production).

The RDR's text (Minimum Viable Validation, last sentence): "After Phase 3, the same fixture is renamed and searched:
the rename touches one registry row, its chunks and per-collection index are unchanged, and ``store_put`` to a new
subject registers a collection with a minted label that ``nx search --corpus <subject>`` finds." One named check per
clause:

1. the fixture is renamed (the CLI rename verb): the engine took the one-row path, so the registry row keeps its
   ``collection_id`` under the new label and no row is left under the old one, and the row's owner is reset from the new
   name (a column of the same row)
2. the renamed fixture is searched: ``nx search --corpus <new label>`` finds its chunks, and the old label finds none
3. the rename touches one registry row: of the tenant's registry rows, exactly the fixture's changed (xmin, name)
4. its chunks are unchanged: the chunk and manifest rows are the same rows (same xmin, same name, same id)
5. its per-collection index is unchanged: the engine's own ``pci_`` index on the collection's id is the same index
   (same oid, same relfilenode, same definition), and its predicate names the collection's current registry id
6. a put to a new subject registers a collection with a minted label: ``c<id>``, ``label == "c" + id``,
   registered by attributes with the engine's model, whose chunks carry that model
7. ``nx search --corpus knowledge__<subject>`` finds it, the minted label being no part of the argument (the RDR names
   this form: the bare ``<subject>`` is a label prefix by design, ``resolve_corpus`` stage 3b, and never resolved a subject)

The fixture is Phase 2's: one collection named ``knowledge__<name owner>__voyage-context-3__v1`` whose row says another
owner and the engine's own model (registered, then its owner corrected by the seed file's function), plus a control
collection, so a rename that rewrites more than one registry row shows.

CHECK 5 AND THE ENGINE'S OWN INDEX. The gate boots the engine as develop does: the tenant pool off (the pool is what
turns the builder off, ``tests/_engine_substrate.py``), ``NX_SEARCH_PCI=1``, ``NX_SEARCH_PCI_BUILD_MIN_ROWS=1`` and the
60 s sweep (its lowest). The fixture waits for the builder to make the collection's ``pci_<hash>`` index on
``WHERE collection_id = <id>``, the only index the engine's drop and rebuild code touches (``PciBuilderSession``,
``PciCatalog.indexNameById``). That index's oid, relfilenode and definition are taken before the rename and after it, and
its predicate must name the registry row's current id, so a name-path rename (a new id, the old index stranded on the old
one) and a rebuild each go red.

THE GUARD. A gate that cannot go red proves nothing, so the second test builds a second fixture, renames it, runs each
check green, then breaks the one property each check judges and demands that check go red: a registry row touched, a
chunk row rewritten, the index dropped and rebuilt (the fixture mutated, as a name-path rename would leave it), and for
the checks that read a label or a pattern the expectation mutated. No product code is changed. The guard records
``{n, mutation, green_before, status}`` where ``status`` is ``RED`` only when the check raised a FAIL; a check that went
red for a gate fault (``_GateError``) or stayed green is ``NOT_RED`` and the gate exits 2.

Each check records ``{n, name, status, evidence, error}`` to ``$P3R_RESULTS`` (one JSON line) whatever happens in it. A
check that examined nothing fails (non-vacuity): ``examined`` must be positive.

A rename to a plain unparseable label (``--force-prefix-change``, the RDR's headline use) is NOT run: the fixture is
renamed to a conformant four-segment name, which the verb's model-token and prefix guards require without the force flag.
The report names the omission.
"""
from __future__ import annotations

import json
import os
import re
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

import pytest
from click.testing import CliRunner

import nexus.mcp_infra as mi
from nexus.cli import main
from nexus.corpus import discard_cached_registration, ensure_collection_registered
from nexus.db.http_vector_client import HttpVectorClient, get_http_vector_client
from tests._chunk_seed import _lit, _pg_state, _psql_superuser, seed_file_include

pytestmark = [pytest.mark.t2_tenant]

#: The model the substrate engine embeds with, and so the only one a registration may hold on it.
ROW_MODEL = "bge-base-en-v15-768"
#: The model the NAME claims: a Voyage one, which this engine cannot embed with.
NAME_MODEL = "voyage-context-3"
NAME_OWNER = "p3rnameowner"
ROW_OWNER = "p3r-row-owner"
QUERY = "p3r mvv unique marker phrase pangolin quokka"
SUBJECT_QUERY = "p3r mvv subject marker phrase axolotl lemur"
MINTED = r"c[0-9]+"
#: How long a fresh install's rename may stay refused (``missing: name_key_drop_move``, about 10 s on an empty store).
RENAME_DEADLINE_S = 300.0
#: How long the fixture waits for the engine's builder to make its per-collection index: the 60 s sweep, the first pass
#: after a start-up jitter of up to 6 s, and the passes the id build waits on (the name-keyed index first, then the id
#: one, each a pass).
INDEX_DEADLINE_S = 600.0
#: The engine posture check 5 needs, set by the gate script (see CHECK 5 AND THE ENGINE'S OWN INDEX).
GATE_POSTURE = {"NX_TEST_TENANT_POOL": "0", "NX_SEARCH_PCI": "1", "NX_SEARCH_PCI_BUILD_MIN_ROWS": "1"}


@pytest.fixture(scope="module", autouse=True)
def _require_gate_driver() -> None:
    """Refuse a bare run before the engine substrate boots: module-scoped, so it runs ahead of ``t2_service_env``."""
    missing = [v for v in ("P3R_RESULTS", "P3R_GUARD_RESULTS") if not os.environ.get(v)]
    missing += [f"{v}={want}" for v, want in GATE_POSTURE.items() if os.environ.get(v) != want]
    if missing:
        pytest.fail(f"{', '.join(missing)} not set: this file is a gate's check module, not a test file; run "
                    "tests/e2e/rdr229-p3r-mvv.sh", pytrace=False)


def _append(var: str, rec: dict[str, Any]) -> None:
    raw = os.environ.get(var, "")
    if not raw:
        raise RuntimeError(f"{var} is not set: run this through tests/e2e/rdr229-p3r-mvv.sh")
    path = Path(raw)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True, default=str) + "\n")


def _record(n: int, name: str, status: str, evidence: dict[str, Any], error: str = "") -> None:
    _append("P3R_RESULTS", {"n": n, "name": name, "status": status, "evidence": evidence, "error": error})


class _GateError(RuntimeError):
    """The gate's own fixture or a dependency is wrong. Recorded as ``ERROR`` (exit 2): it says nothing about the code."""

    def __init__(self, message: str, evidence: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.evidence = evidence or {}


class _CheckFailed(AssertionError):
    """An assertion that carries the evidence gathered before it tripped."""

    def __init__(self, message: str, evidence: dict[str, Any]) -> None:
        super().__init__(message)
        self.evidence = evidence


def _require(cond: bool, message: str, evidence: dict[str, Any]) -> None:
    if not cond:
        raise _CheckFailed(message, evidence)


def _run_check(n: int, name: str, fn: Callable[[], dict[str, Any]]) -> bool:
    """Run one check, record PASS, FAIL or ERROR with its evidence, and say whether it passed. ``examined`` in the
    returned evidence must be a positive count: a check that looked at nothing is a FAIL, not a pass."""
    try:
        evidence = fn()
        examined = evidence.get("examined", 0)
        if not isinstance(examined, int) or examined <= 0:
            raise AssertionError(f"non-vacuity: the check examined {examined!r} items, it must examine at least one")
    except _GateError as exc:
        _record(n, name, "ERROR", exc.evidence, f"GateError: {exc}")
        return False
    except Exception as exc:  # noqa: BLE001 -- a check's failure is its result, recorded; the next check still runs
        detail = getattr(exc, "evidence", {})
        _record(n, name, "FAIL", detail if isinstance(detail, dict) else {}, f"{type(exc).__name__}: {exc}\n"
                + "".join(traceback.format_exception(exc)[-4:]))
        return False
    _record(n, name, "PASS", evidence)
    return True


# ── substrate helpers (the gate's own database) ─────────────────────────────────────────────────────────────


def _sql(sql: str) -> str:
    return _psql_superuser(_pg_state(), sql)


def _rows(sql: str) -> list[list[str]]:
    out = _sql(sql)
    return [line.split("|") for line in out.splitlines()] if out else []


def _registry(tenant: str) -> dict[int, tuple[str, str]]:
    """Every registry row of the tenant: ``collection_id`` to ``(name, xmin)``. A row an UPDATE rewrote has a new xmin."""
    return {int(i): (name, xmin) for i, name, xmin in _rows(
        "SELECT collection_id, name, xmin::text FROM nexus.catalog_collections "
        f"WHERE tenant_id = {_lit(tenant)} ORDER BY collection_id")}


def _registry_row(tenant: str, name: str) -> dict[str, str] | None:
    got = _rows("SELECT collection_id, owner_id, embedding_model, content_type, lifecycle_state FROM nexus.catalog_collections "
                f"WHERE tenant_id = {_lit(tenant)} AND name = {_lit(name)}")
    if not got:
        return None
    i, owner, model, ctype, state = got[0]
    return {"collection_id": i, "owner_id": owner, "embedding_model": model, "content_type": ctype, "lifecycle_state": state}


def _chunk_rows(tenant: str, cid: int) -> list[str]:
    """Each chunk row of the collection by its id: chash, the name it carries, its id and xmin."""
    return ["|".join(r) for r in _rows(
        "SELECT chash, collection, collection_id::text, xmin::text FROM nexus.chunks "
        f"WHERE tenant_id = {_lit(tenant)} AND collection_id = {cid} ORDER BY chash")]


def _manifest_rows(tenant: str, cid: int) -> list[str]:
    """Each manifest row of the collection by its id: the name it carries, its id and xmin."""
    return ["|".join(r) for r in _rows(
        "SELECT collection, collection_id::text, xmin::text FROM nexus.catalog_document_chunks "
        f"WHERE tenant_id = {_lit(tenant)} AND collection_id = {cid} ORDER BY 1, 3")]


def _index_state(index: str) -> list[str]:
    """The index, and the partition indexes beneath it: name, oid, relfilenode and definition. A drop and rebuild changes
    the oid and the file; a stranded one keeps the old predicate."""
    return ["|".join(r) for r in _rows(
        "SELECT c.relname, c.oid::bigint, c.relfilenode::bigint, pg_get_indexdef(c.oid) FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'nexus' AND c.relkind IN ('i', 'I') "
        f"AND (c.relname = {_lit(index)} OR c.oid IN (SELECT i.inhrelid FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhparent "
        f"JOIN pg_namespace pn ON pn.oid = p.relnamespace WHERE pn.nspname = 'nexus' AND p.relname = {_lit(index)})) "
        "ORDER BY c.relname")]


_ID_PREDICATE = re.compile(r"^\(collection_id = '([0-9]{1,19})'::bigint\)$")


def _engine_indexes(cid: int) -> list[str]:
    """The valid ``pci_<hash>`` indexes the engine's builder made on ``WHERE collection_id = <cid>``."""
    predicate = "(collection_id = '" + str(cid) + "'::bigint)"
    return [r[0] for r in _rows(
        "SELECT c.relname FROM pg_index x JOIN pg_class c ON c.oid = x.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'nexus' AND x.indisvalid AND c.relname ~ '^pci_[0-9a-f]{24}$' "
        f"AND pg_get_expr(x.indpred, x.indrelid) = {_lit(predicate)} ORDER BY 1")]


def _index_predicate_id(index: str) -> int | None:
    """The collection id the index's predicate names, or None when it is not ``collection_id = <id>``."""
    got = _rows("SELECT pg_get_expr(x.indpred, x.indrelid) FROM pg_index x JOIN pg_class c ON c.oid = x.indexrelid "
                f"JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'nexus' AND c.relname = {_lit(index)}")
    m = _ID_PREDICATE.match(got[0][0]) if got else None
    return int(m.group(1)) if m else None


def _all_pci_indexes() -> list[str]:
    return ["|".join(r) for r in _rows(
        "SELECT c.relname, x.indisvalid::text, coalesce(pg_get_expr(x.indpred, x.indrelid), '') FROM pg_index x "
        "JOIN pg_class c ON c.oid = x.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'nexus' AND c.relname ~ '^pci_' ORDER BY 1")]


def _wait_engine_index(cid: int) -> str:
    """Wait for the engine's builder to make the collection's id index. A builder that makes none inside the deadline is a
    gate error: the property check 5 judges has nothing to judge."""
    deadline = time.monotonic() + INDEX_DEADLINE_S
    while True:
        found = _engine_indexes(cid)
        if found:
            return found[0]
        if time.monotonic() > deadline:
            raise _GateError(f"the engine built no per-collection index on collection_id = {cid} in {INDEX_DEADLINE_S:.0f} s",
                             {"pci_indexes_seen": _all_pci_indexes()})
        time.sleep(5.0)


def _json_array(output: str) -> list[dict[str, Any]]:
    """The JSON array a ``--json`` verb printed, skipping any log line ahead of it and any text after it."""
    lines = output.splitlines(keepends=True)
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("["))
        value, _end = json.JSONDecoder().raw_decode("".join(lines[start:]))
    except (StopIteration, ValueError) as exc:
        raise _CheckFailed(f"a --json verb printed no JSON array: {output[-300:]!r}", {"cli_tail": output[-300:]}) from exc
    return value


def _md(root: Path, label: str, text: str) -> Path:
    path = root / f"{label}.md"
    path.write_text(f"# {label}\n\n{text}. P3R {label} prose {uuid.uuid4().hex}.\n", encoding="utf-8")
    return path


def _search(corpus: str, query: str) -> tuple[int, list[dict[str, Any]], str]:
    res = CliRunner().invoke(main, ["search", query, "--corpus", corpus, "--json", "-m", "20"])
    try:
        hits = _json_array(res.output) if res.exit_code == 0 else []
    except _CheckFailed:
        hits = []  # an exit 0 that printed no array found nothing; the caller's positive assertion says so by name
    return res.exit_code, hits, res.output[-300:]


# ── the fixture and the rename ──────────────────────────────────────────────────────────────────────────────


def build_fixture(tenant: str, root: Path) -> dict[str, Any]:
    """Phase 2's fixture, indexed, with the index the rename must leave and the snapshots it is judged against."""
    suffix = uuid.uuid4().hex[:6]
    name = f"knowledge__{NAME_OWNER}{suffix}__{NAME_MODEL}__v1"
    control = f"knowledge__p3rctl{suffix}__{ROW_MODEL}__v1"
    new = f"knowledge__p3rrenamed{suffix}__{ROW_MODEL}__v1"
    mi.invalidate_collections_cache()
    ensure_collection_registered(name, kwargs={"content_type": "knowledge", "owner_id": f"{NAME_OWNER}{suffix}",
                                               "embedding_model": ROW_MODEL, "model_version": "v1"})
    ensure_collection_registered(control, kwargs={"content_type": "knowledge", "owner_id": f"p3rctl{suffix}",
                                                  "embedding_model": ROW_MODEL, "model_version": "v1"})
    _sql(seed_file_include() + f"SELECT pg_temp.nx_seed_invalid_collection_owner({_lit(tenant)}, {_lit(name)}, {_lit(ROW_OWNER)});")
    discard_cached_registration(name)
    mi.invalidate_collections_cache()
    runner = CliRunner()
    for col, label in ((name, "fixture-a"), (name, "fixture-b"), (control, "control-a")):
        res = runner.invoke(main, ["index", "md", str(_md(root, f"{label}-{suffix}", QUERY)), "--collection", col])
        if res.exit_code != 0:
            raise _GateError(f"indexing into {col} exited {res.exit_code}: {res.output[-300:]}")
    row = _registry_row(tenant, name)
    if row is None or row["owner_id"] != ROW_OWNER or row["embedding_model"] != ROW_MODEL:
        raise _GateError(f"the fixture row is not the contradictory one the gate needs: {row}")
    cid = int(row["collection_id"])
    index = _wait_engine_index(cid)   # the engine's own per-collection index, made by its builder (see CHECK 5 above)
    ctx: dict[str, Any] = {
        "tenant": tenant, "root": root, "suffix": suffix, "old": name, "control": control, "new": new, "id": cid,
        "id_before": cid, "row_before": row, "index": index, "index_before": _index_state(index),
        "new_owner": f"p3rrenamed{suffix}",
        "registry_before": _registry(tenant), "chunks_before": _chunk_rows(tenant, cid),
        "manifest_before": _manifest_rows(tenant, cid), "search_corpus": new, "label_pattern": MINTED,
        "subject": f"p3r-subject-{suffix}",
    }
    if not (ctx["index_before"] and ctx["chunks_before"] and ctx["manifest_before"] and cid in ctx["registry_before"]
            and _registry_row(tenant, control) is not None):
        raise _GateError("fixture non-vacuity: the fixture has no index, chunk, manifest or registry row to compare",
                         {k: ctx[k] for k in ("index_before", "chunks_before", "manifest_before")})
    ctx["search_subject"] = f"knowledge__{ctx['subject']}"
    return ctx


def rename_fixture(ctx: dict[str, Any]) -> None:
    """The CLI rename verb, as an operator runs it, retried while the engine refuses it for a missing condition
    (a fresh install's name-key drop move runs for about 10 s); the outcome rides in ``ctx['rename']``."""
    deadline = time.monotonic() + RENAME_DEADLINE_S
    attempts = 0
    while True:
        attempts += 1
        # the fixture's snapshots were taken before the wait for the engine's index and the retries: take the ones the rename is
        # judged against again, just before this attempt, so an engine write of its own in between is not read as the rename's
        ctx["registry_before"] = _registry(ctx["tenant"])
        ctx["index_before"] = _index_state(ctx["index"])
        mi.invalidate_collections_cache()
        res = CliRunner().invoke(main, ["collection", "rename", ctx["old"], ctx["new"]])
        refused = res.exit_code != 0 and "service rename refused" in res.output
        if not refused or time.monotonic() > deadline:
            break
        time.sleep(3.0)
    ctx["rename"] = {"exit_code": res.exit_code, "attempts": attempts, "cli_tail": res.output[-400:], "still_refused": refused}
    discard_cached_registration(ctx["old"])
    mi.invalidate_collections_cache()


# ── the checks ──────────────────────────────────────────────────────────────────────────────────────────────


def _renamed(ctx: dict[str, Any], evidence: dict[str, Any]) -> None:
    rename = ctx.get("rename")
    evidence["rename"] = rename
    _require(rename is not None and rename["exit_code"] == 0,
             f"the fixture was not renamed (the rename verb exited {rename and rename['exit_code']}, "
             f"{rename and rename['attempts']} attempts, refused to the end: {rename and rename['still_refused']})", evidence)


def check_renamed(ctx: dict[str, Any]) -> dict[str, Any]:
    """1. The fixture is renamed, and the engine took the one-row path: the row keeps its ``collection_id`` under the new
    label, nothing is left under the old one (no tombstone), a rename keeps the row's model, and the row's owner is the one
    the new name carries (the engine resets it in the same row: the fixture's contradictory owner is consumed)."""
    tenant, old, new = ctx["tenant"], ctx["old"], ctx["new"]
    evidence: dict[str, Any] = {"old": old, "new": new, "id_before": ctx["id_before"]}
    _renamed(ctx, evidence)
    after, left = _registry_row(tenant, new), _registry_row(tenant, old)
    evidence.update(row_after=after, row_left_under_old=left, examined=len(_registry(tenant)),
                    owner_before=ctx["row_before"]["owner_id"], owner_expected=ctx["new_owner"])
    _require(after is not None, f"no registry row under the new label {new!r}", evidence)
    assert after is not None   # narrows the Optional for the type checker; _require has raised
    _require(int(after["collection_id"]) == ctx["id_before"],
             f"the renamed row has id {after['collection_id']}, the collection had {ctx['id_before']}: the name path, not the one-row rename",
             evidence)
    _require(left is None, f"a row is left under the old label {old!r} (a tombstone: the name path)", evidence)
    _require(after["embedding_model"] == ROW_MODEL and after["lifecycle_state"] == "live",
             f"the renamed row is {after}, a rename keeps the model and the state", evidence)
    _require(after["owner_id"] == ctx["new_owner"],
             f"the renamed row's owner is {after['owner_id']!r}, the new name carries {ctx['new_owner']!r}: the engine resets the owner in the one row", evidence)
    return evidence


def check_searched(ctx: dict[str, Any]) -> dict[str, Any]:
    """2. The renamed fixture is searched: ``nx search --corpus <new label>`` finds its chunks, and the old label no longer
    finds any."""
    evidence: dict[str, Any] = {"corpus": ctx["search_corpus"], "old": ctx["old"]}
    _renamed(ctx, evidence)
    rc, hits, tail = _search(ctx["search_corpus"], QUERY)
    evidence.update(search_exit=rc, search_tail=tail, hits_by_collection=_by_col(hits), examined=len(hits))
    _require(rc == 0, f"nx search --corpus {ctx['search_corpus']} exited {rc}: {tail}", evidence)
    _require(bool(hits) and {h.get("collection") for h in hits} == {ctx["new"]},
             f"the search over the new label did not return its chunks alone: {_by_col(hits)}", evidence)
    old_rc, old_hits, _t = _search(ctx["old"], QUERY)
    evidence.update(old_label_exit=old_rc, old_label_hits=len(old_hits))
    _require(not old_hits, f"the old label still finds {len(old_hits)} chunks", evidence)
    return evidence


def _by_col(hits: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for h in hits:
        out[str(h.get("collection"))] = out.get(str(h.get("collection")), 0) + 1
    return out


def check_one_registry_row(ctx: dict[str, Any]) -> dict[str, Any]:
    """3. The rename touches one registry row: of every registry row of the tenant, exactly the fixture's changed (its
    name and xmin), the others (the control among them) kept both, and no row was added or removed."""
    before, after = ctx["registry_before"], _registry(ctx["tenant"])
    changed = sorted(i for i in before if before[i] != after.get(i))
    evidence: dict[str, Any] = {"rows_before": len(before), "rows_after": len(after), "changed_ids": changed,
                                "fixture_id": ctx["id_before"], "examined": len(before)}
    _renamed(ctx, evidence)
    _require(set(before) == set(after), f"registry rows were added or removed: {sorted(set(before) ^ set(after))}", evidence)
    _require(changed == [ctx["id_before"]], f"{len(changed)} registry rows changed ({changed}), only {ctx['id_before']} may", evidence)
    _require(after[ctx["id_before"]][0] == ctx["new"], f"the changed row is named {after[ctx['id_before']][0]!r}, not {ctx['new']!r}", evidence)
    return evidence


def check_chunks_unchanged(ctx: dict[str, Any]) -> dict[str, Any]:
    """4. Its chunks are unchanged: every chunk row and manifest row of the collection is the same row (same hash, same
    name column, same id, same xmin), so a rename rewrote none and the rows follow the id."""
    chunks, manifest = _chunk_rows(ctx["tenant"], ctx["id_before"]), _manifest_rows(ctx["tenant"], ctx["id_before"])
    evidence: dict[str, Any] = {"chunks_before": len(ctx["chunks_before"]), "chunks_after": len(chunks),
                                "manifest_before": len(ctx["manifest_before"]), "manifest_after": len(manifest),
                                "examined": len(ctx["chunks_before"]) + len(ctx["manifest_before"])}
    _renamed(ctx, evidence)
    changed = sorted(set(ctx["chunks_before"]) ^ set(chunks))
    evidence["chunk_rows_changed"] = changed[:6]
    _require(chunks == ctx["chunks_before"], f"{len(changed)} chunk rows differ after the rename (a rewrite changes xmin or the name): {changed[:3]}", evidence)
    changed_m = sorted(set(ctx["manifest_before"]) ^ set(manifest))
    evidence["manifest_rows_changed"] = changed_m[:6]
    _require(manifest == ctx["manifest_before"], f"{len(changed_m)} manifest rows differ after the rename: {changed_m[:3]}", evidence)
    return evidence


def check_index_unchanged(ctx: dict[str, Any]) -> dict[str, Any]:
    """5. Its per-collection index is unchanged: the engine's own ``pci_`` index on the collection's id has the same oid, the
    same file and the same definition, so it was neither dropped nor rebuilt, and its predicate names the id the registry row
    now has, so it was not left on an id the rename retired (the name path gives the new label a new id)."""
    now = _index_state(ctx["index"])
    ident = lambda rows: ["|".join(r.split("|")[:3]) for r in rows]  # noqa: E731 -- name, oid, relfilenode: the identity a rebuild changes
    row = _registry_row(ctx["tenant"], ctx["new"])
    predicate_id = _index_predicate_id(ctx["index"])
    evidence: dict[str, Any] = {"index": ctx["index"], "before": ident(ctx["index_before"]), "after": ident(now),
                                "predicate_id": predicate_id, "registry_id_now": row and int(row["collection_id"]),
                                "predicate": ctx["index_before"][-1].split("|", 3)[3][-80:] if ctx["index_before"] else "",
                                "examined": len(ctx["index_before"])}
    _renamed(ctx, evidence)
    _require(now == ctx["index_before"], f"the per-collection index is not the same index after the rename: {now}", evidence)
    _require(row is not None, f"no registry row under the new label {ctx['new']!r} to compare the index with", evidence)
    assert row is not None
    _require(predicate_id == int(row["collection_id"]),
             f"the index predicate names collection {predicate_id}, the collection's registry id is now {row['collection_id']}: "
             "the index is left on an id the rename retired", evidence)
    return evidence


def check_store_put_mints(ctx: dict[str, Any]) -> dict[str, Any]:
    """6. A put to a new subject registers a collection with a minted label. The subject has no registry row
    before (non-vacuity). After, one row exists for it whose label is ``c<id>`` and equals ``c`` plus its
    ``collection_id``, registered with the engine's model (no name derivation), and its chunk carries that model."""
    from nexus.mcp.core import store_put  # noqa: PLC0415 -- the MCP tool is the surface the RDR names; import after the env is set

    tenant, subject = ctx["tenant"], ctx["subject"]
    evidence: dict[str, Any] = {"subject": subject}
    if _rows(f"SELECT 1 FROM nexus.catalog_collections WHERE tenant_id = {_lit(tenant)} AND owner_id = {_lit(subject)}"):
        raise _GateError(f"fixture non-vacuity: the subject {subject!r} already has a registry row", evidence)
    mi.invalidate_collections_cache()
    with patch("nexus.mcp.core._get_t3", return_value=get_http_vector_client()):
        answer = store_put(content=f"{SUBJECT_QUERY} stored by the p3r gate {uuid.uuid4().hex}", collection=subject, title=f"p3r-{ctx['suffix']}")
    evidence["put_answer"] = answer[:200]
    rows = _rows("SELECT name, collection_id::text, content_type, owner_id, embedding_model, lifecycle_state FROM nexus.catalog_collections "
                 f"WHERE tenant_id = {_lit(tenant)} AND owner_id = {_lit(subject)}")
    evidence.update(rows=rows, examined=len(rows))
    _require(answer.startswith("Stored:"), f"the put did not store: {answer[:200]}", evidence)
    _require(len(rows) == 1, f"the new subject has {len(rows)} registry rows, one is expected", evidence)
    label, cid, ctype, _owner, model, state = rows[0]
    ctx["minted_label"] = label
    _require(re.fullmatch(ctx["label_pattern"], label) is not None, f"the label {label!r} is not of the minted form {ctx['label_pattern']!r}", evidence)
    _require(label == f"c{cid}", f"the label {label!r} is not 'c' + the collection_id {cid}", evidence)
    _require((ctype, model, state) == ("knowledge", ROW_MODEL, "live"), f"the row is registered as {(ctype, model, state)}", evidence)
    _require(label in answer, f"the put's answer does not name the minted collection {label!r}: {answer[:200]}", evidence)
    stamps = HttpVectorClient().get_or_create_collection(label).get(include=["metadatas"], limit=50, sensitivity="include")
    models = sorted({(m or {}).get("embedding_model", "") for m in stamps["metadatas"]})
    evidence["chunk_models"] = models
    _require(models == [ROW_MODEL], f"the chunk metadata carries {models}, the row says {ROW_MODEL}", evidence)
    return evidence


def check_subject_found(ctx: dict[str, Any]) -> dict[str, Any]:
    """7. ``nx search --corpus knowledge__<subject>`` finds the new subject's chunks, though the minted label is no part of
    what was typed: the subject is found through its registry row.

    The typed form is the two-segment ``knowledge__<subject>``, which ``resolve_corpus`` stage 3a reads as a row tuple
    (``<content_type>__<owner>``) and answers from the registry row. The bare ``<subject>`` is a label prefix by design
    (stage 3b, kept by RDR-229 P2.7) and never resolved a subject, before or after Phase 3; the RDR names the two-segment
    form. The bare form's result is recorded as ``bare_subject_hits`` and printed by the report as a NOTE, never asserted."""
    minted = ctx.get("minted_label")
    evidence: dict[str, Any] = {"corpus": ctx["search_subject"], "minted_label": minted}
    if not minted:
        raise _GateError("check 6 left no minted label: this check needs its subject", evidence)
    mi.invalidate_collections_cache()
    rc, hits, tail = _search(ctx["search_subject"], SUBJECT_QUERY)
    evidence.update(search_exit=rc, search_tail=tail, hits_by_collection=_by_col(hits), examined=len(hits))
    _require(rc == 0, f"nx search --corpus {ctx['search_subject']} exited {rc}: {tail}", evidence)
    bare_rc, bare_hits, bare_tail = _search(ctx["subject"], SUBJECT_QUERY)
    evidence.update(bare_subject_search=ctx["subject"], bare_subject_exit=bare_rc, bare_subject_hits=len(bare_hits), bare_subject_tail=bare_tail[-120:])
    _require(bool(hits) and {h.get("collection") for h in hits} == {minted},
             f"the search over the subject did not return the minted collection's chunks alone: {_by_col(hits)}", evidence)
    return evidence


CHECKS: list[tuple[int, str, Callable[[dict[str, Any]], dict[str, Any]]]] = [
    (1, "the fixture is renamed: the registry row keeps its collection_id under the new label", check_renamed),
    (2, "nx search --corpus finds the renamed fixture's chunks", check_searched),
    (3, "the rename touches one registry row", check_one_registry_row),
    (4, "its chunks and manifest rows are unchanged", check_chunks_unchanged),
    (5, "its per-collection index is unchanged", check_index_unchanged),
    (6, "a put to a new subject registers a collection with a minted label", check_store_put_mints),
    (7, "nx search --corpus knowledge__<subject> finds the new subject", check_subject_found),
]


# ── the tests ───────────────────────────────────────────────────────────────────────────────────────────────


def test_rdr229_p3r_mvv_phase3_half(t2_service_env: str, tmp_path: Path) -> None:
    tenant = t2_service_env
    ctx = build_fixture(tenant, tmp_path)
    row = ctx["row_before"]
    _record(0, "fixture", "PASS", {
        "name": ctx["old"], "new": ctx["new"], "row": row, "name_owner": f"{NAME_OWNER}{ctx['suffix']}", "name_model": NAME_MODEL,
        "collection_id": ctx["id"], "chunks": len(ctx["chunks_before"]), "manifest": len(ctx["manifest_before"]),
        "engine_index": ctx["index"], "registry_rows": len(ctx["registry_before"]),
        "tree": os.environ.get("P3R_TREE", ""),
    })
    rename_fixture(ctx)
    passed = [_run_check(n, title, lambda fn=fn: fn(ctx)) for n, title, fn in CHECKS]
    assert all(passed), f"MVV checks failed: {[n for (n, _t, _f), ok in zip(CHECKS, passed, strict=True) if not ok]}"


# ── the guard: each check goes red when the property it judges is broken ────────────────────────────────────


def _mutate_registry_row(ctx: dict[str, Any]) -> str:
    """A rename that rewrote a second registry row: the control's row is rewritten in place (same values, new xmin)."""
    _sql(f"UPDATE nexus.catalog_collections SET name = name WHERE tenant_id = {_lit(ctx['tenant'])} AND name = {_lit(ctx['control'])}")
    return "the control's registry row rewritten in place, as a rename that touched two rows leaves it"


def _mutate_chunks(ctx: dict[str, Any]) -> str:
    """A name-path rename: the collection's chunk rows rewritten in place (same values, new xmin)."""
    _sql(f"UPDATE nexus.chunks SET collection = collection WHERE tenant_id = {_lit(ctx['tenant'])} AND collection_id = {ctx['id']}")
    return "the collection's chunk rows rewritten in place, as a name-path rename rewrites them"


def _mutate_index(ctx: dict[str, Any]) -> str:
    """The engine's index dropped and rebuilt from its own definition (a new oid and file, the same name and predicate), by
    the gate's SQL: what a rename that rebuilt the collection's index would leave."""
    definition = _rows(f"SELECT pg_get_indexdef(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       f"WHERE n.nspname = 'nexus' AND c.relname = {_lit(ctx['index'])}")
    if not definition or not definition[0][0].startswith("CREATE INDEX"):
        raise _GateError(f"cannot read the definition of {ctx['index']} to rebuild it: {definition}")
    _sql(f"DROP INDEX nexus.{ctx['index']}; {definition[0][0]}")
    return "the engine's per-collection index dropped and rebuilt from its own definition"


def _mutate_index_expectation(ctx: dict[str, Any]) -> str:
    """The id the index is compared with is another collection's (the control's), as the registry id of a collection that a
    name-path rename gave a fresh id would differ from the one the index still names."""
    ctx["new"] = ctx["control"]
    return "the registry id the index predicate is compared with is the control's, as after a rename that gave the label a new id"


def _mutate_owner_expectation(ctx: dict[str, Any]) -> str:
    ctx["new_owner"] = ROW_OWNER
    return "the expected owner is the row's pre-rename owner, as a rename that left the owner behind would show"


def _mutate_id_expectation(ctx: dict[str, Any]) -> str:
    ctx["id_before"] += 1
    return "the expected collection_id moved by one (a name-path rename gives the new label a fresh id)"


def _mutate_search_old_label(ctx: dict[str, Any]) -> str:
    ctx["search_corpus"] = ctx["old"]
    return "the search names the old label, which holds no chunks after the rename"


def _mutate_label_pattern(ctx: dict[str, Any]) -> str:
    ctx["label_pattern"] = r"knowledge__.+__v1"
    ctx["subject"] = f"p3r-subject2-{ctx['suffix']}"   # the green run minted the first subject; a second put needs a new one
    return "the expected label is the rendered four-segment form, which is what a pre-Phase 3 client registers"


def _mutate_search_other_subject(ctx: dict[str, Any]) -> str:
    ctx["search_subject"] = f"knowledge__p3r-other-subject-{ctx['suffix']}"
    return "the search names a subject that was never stored"


#: check number: the mutation that breaks its property, and the words of the failure that show the check went red for that
#: reason (a check that went red for another one proves nothing about the property)
MUTATIONS: dict[int, list[tuple[Callable[[dict[str, Any]], str], str]]] = {
    1: [(_mutate_id_expectation, "the name path, not the one-row rename"),
        (_mutate_owner_expectation, "the engine resets the owner in the one row")],
    2: [(_mutate_search_old_label, "did not return its chunks alone")],
    3: [(_mutate_registry_row, "registry rows changed")],
    4: [(_mutate_chunks, "chunk rows differ")],
    # the expectation first: the rebuild changes the index every later run of the check compares with
    5: [(_mutate_index_expectation, "left on an id the rename retired"),
        (_mutate_index, "not the same index")],
    6: [(_mutate_label_pattern, "not of the minted form")],
    7: [(_mutate_search_other_subject, "did not return the minted collection's chunks alone")],
}
#: Checks 1 to 5 judge a state the rename leaves; check 6 adds a registry row, which check 3 would read as a second row, so
#: the guard runs 1 to 5 (green, then mutated) before it runs 6 and 7.
GUARD_ORDER = ((1, 2, 3, 4, 5), (6, 7))


def _attempt(fn: Callable[[], dict[str, Any]]) -> tuple[str, str]:
    """``PASS``, ``FAIL`` (the check's own assertion tripped) or ``ERROR`` (anything else: a gate fault)."""
    try:
        evidence = fn()
        examined = evidence.get("examined", 0)
        if not isinstance(examined, int) or examined <= 0:
            return "FAIL", f"non-vacuity: examined {examined!r}"
        return "PASS", ""
    except AssertionError as exc:
        return "FAIL", f"{type(exc).__name__}: {exc}"[:400]
    except Exception as exc:  # noqa: BLE001 -- a gate fault is not a check going red
        return "ERROR", f"{type(exc).__name__}: {exc}"[:400]


def test_rdr229_p3r_mvv_guard(t2_service_env: str, tmp_path: Path) -> None:
    """A second fixture, renamed. Every check is run green on it, then its one property is broken and the check must go
    red, for the reason its property gives. Checks 1 to 5 go first as a group, then 6 and 7 (see ``GUARD_ORDER``)."""
    tenant = t2_service_env
    root = tmp_path / "guard"
    root.mkdir()
    ctx = build_fixture(tenant, root)
    rename_fixture(ctx)
    by_n = {n: (title, fn) for n, title, fn in CHECKS}
    verdicts: dict[int, str] = {}
    for group in GUARD_ORDER:
        green = {n: _attempt(lambda fn=by_n[n][1]: fn(ctx)) for n in group}
        for n in group:
            title, fn = by_n[n]
            verdicts[n] = "RED"
            for mutation, expect in MUTATIONS[n]:
                mutated = dict(ctx)
                description = mutation(mutated)
                status, error = _attempt(lambda fn=fn, mutated=mutated: fn(mutated))
                red = green[n][0] == "PASS" and status == "FAIL" and expect in error
                verdict = "RED" if red else "NOT_RED"
                verdicts[n] = verdict if verdicts[n] == "RED" else verdicts[n]
                _append("P3R_GUARD_RESULTS", {
                    "n": n, "check": title, "mutation": description, "expected_failure": expect,
                    "green_before": green[n][0] == "PASS", "green_error": green[n][1],
                    "mutated_status": status, "mutated_error": error, "status": verdict,
                })
    not_red = sorted(n for n, v in verdicts.items() if v != "RED")
    assert not not_red, f"these checks did not go red for the reason their mutation gives (green first, then red): {not_red}"
