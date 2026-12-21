# SPDX-License-Identifier: AGPL-3.0-or-later
"""The client snippets cloud_leg.ROUTE_MAP runs to exercise wire-ledger routes, kept beside it to hold
cloud_leg.py under its file-size cap. Placeholders (@label@, @identity@) are filled by cloud_leg."""

BY_AUTHOR = r"""
import json
from nexus.mcp.catalog import catalog_search
print(catalog_search(author="@label@"))
"""

TUPLE_ACK = r"""
from nexus.db.t2.http_tuple_store import HttpTupleStore
# RDR-252 (nexus-igea9): /v1/tuples/ack now refuses a reply that claims from=engine on board/ci; the probe acks a
# claim of the seat's own mailbox row, the path every client ack takes.
store = HttpTupleStore()
store.out("mailbox/@identity@", {"to": "@identity@"}, {"from": "@identity@", "kind": "cloudleg"}, "@label@ ack probe",
          nonce="@label@-ack")
claimed = store.in_("mailbox/@identity@", {"to": "@identity@"}, claimant="@identity@", lease_s=60)
assert claimed is not None, "the probe row was not claimable"
print(store.ack(claimed[1], "@identity@"))
"""

MAILBOX_PEEK = r"""
import os
from pathlib import Path
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.identity import token_contract
from nexus.identity.token_file import read_token_file
# RDR-268 Step 3 (nexus-c6t9v.1.8): the owner-only read of the caller's own mailbox, with the identity token the leg's
# seat holds. The probe sends X-Nexus-Identity-Token itself, so it runs on a tree whose client does not send it on this
# route yet. The owner sees its own references (never a body); a body that names a mailbox, the only way a caller could
# aim the read at another identity, is refused 400 (the route reads the token's own mailbox and takes only `since`).
store = HttpTupleStore()
store.out("mailbox/@identity@", {"to": "@identity@"}, {"from": "@identity@", "kind": "cloudleg"}, "@label@ peek probe",
          nonce="@label@-peek")
record = read_token_file(Path(os.environ["NX_IDENTITY_TOKEN"]))
assert record is not None and record.token, "the leg's seat holds no identity token"
headers = {**store._auth_headers(), **token_contract.headers(record.token)}
url = store._base_url + "/v1/tuples/mailbox_peek"
read = store._client.request("POST", url, headers=headers, json={})
assert read.status_code == 200, (read.status_code, read.text[:200])
refs = read.json()["messages"]
assert refs and all(set(r) == {"id", "created_at", "from", "sender_session"} for r in refs), refs
aimed = store._client.request("POST", url, headers=headers, json={"subspace": "mailbox/i1"})
assert aimed.status_code == 400, aimed.status_code
print("peek", len(refs), "own references; subspace in the body refused 400")
"""

FOR_TUPLE = r"""
from nexus.commands.catalog import _get_catalog
# RDR-229 P1.4: collection_for reads the next version from the for_tuple row. Its owner is a tumbler (the client
# derives the owner segment from it and raises before any request on a subject name), so the probe names owner
# 1.9999, which no tenant registers: the route answers 404 and the client falls back to v1, a read either way.
print(_get_catalog().collection_for("knowledge", "1.9999", "voyage-context-3"))
"""

URI_SEGMENTS = r"""
import json
from nexus.commands.catalog import _get_catalog
# RDR-229 P1.2: the residue pre-flight's one engine read (counts only, never a walk).
print(json.dumps(_get_catalog().uri_segment_census(limit=10), default=str)[:400])
"""

COMPLETION_COUNTS = r"""
import json
from nexus.catalog.engine_reads.rdr229_completion_counts import read_rdr229_completion_counts
from nexus.commands.catalog import _get_catalog
# RDR-229 P3.1 review N2: the caller's own completion counts (the doctor's RDR-229 rows), never another tenant's.
print(json.dumps(read_rdr229_completion_counts(_get_catalog()), default=str)[:400])
"""

LOCATORS = r"""
import json
from nexus.commands.catalog import _get_catalog
print(json.dumps(_get_catalog().sensitive_locators(limit=10), default=str)[:400])
"""

COLLECTION_UPSERT = r"""
from nexus.commands.catalog import _get_catalog
from nexus.corpus import t3_collection_name
from nexus.db import make_t3
# RDR-229 P2.5 D1: re-register the probe collection the store-put step writes to (the same name store put
# resolves, for_write=True), so the upsert route is driven and nothing new is left behind. RDR-229 P3.8: a
# registration states its four attributes and derives nothing from the name, so they are the row's own.
cat = _get_catalog()
name = t3_collection_name("cloud-leg-probe", t3=make_t3(), for_write=True)
row = cat.get_collection(name)
if row is None:
    raise SystemExit(f"{name} is not registered: the store-put step has not run")
cat.register_collection(name, content_type=row["content_type"], owner_id=row["owner_id"],
                        embedding_model=row["embedding_model"], model_version=row["model_version"])
print(name)
"""
COLLECTIONS_LIST = r"""
from nexus.commands.catalog import _get_catalog
# RDR-229 P3.5a: list and get rows carry collection_id (an int, or None from an older engine).
rows = _get_catalog().list_collections()
print(len(rows), sorted({type(r.get("collection_id")).__name__ for r in rows}))
"""
COLLECTIONS_GET = r"""
from nexus.commands.catalog import _get_catalog
from nexus.corpus import t3_collection_name
from nexus.db import make_t3
# RDR-229 P3.5a: the probe collection's own row, with its collection_id.
name = t3_collection_name("cloud-leg-probe", t3=make_t3(), for_write=True)
row = _get_catalog().get_collection(name)
print(name, None if row is None else row.get("collection_id"))
"""
IMPORT_COLLECTION_REFUSES_AN_ID = r"""
import httpx
from nexus.commands.catalog import _get_catalog
from nexus.corpus import t3_collection_name
from nexus.db import make_t3
# RDR-229 P3.8: no client calls this route (the engine's own import path does), so the probe drives the one change the
# client side can see, and it cannot write: the probe collection's own complete row (an import never overwrites, so an
# engine without the refusal skips it) plus a collection_id, which this engine refuses 400 naming the field.
cat = _get_catalog()
name = t3_collection_name("cloud-leg-probe", t3=make_t3(), for_write=True)
row = cat.get_collection(name)
if row is None:
    raise SystemExit(f"{name} is not registered: the store-put step has not run")
body = {k: row[k] for k in ("name", "content_type", "owner_id", "embedding_model", "model_version")}
try:
    cat._post("/import/collection", {**body, "collection_id": 1})
except httpx.HTTPStatusError as exc:
    assert exc.response.status_code == 400, f"a collection_id body answered {exc.response.status_code}, not 400"
    assert "collection_id" in exc.response.text, f"the 400 does not name collection_id: {exc.response.text[:200]}"
    print("collection_id refused 400")
else:
    raise SystemExit("a collection_id body was accepted: the engine does not refuse a client-supplied id")
"""
PRUNE_PROJECTION = r"""
import httpx
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
# RDR-229 P2.4: a destructive route, probed so that it cannot delete. What makes it safe is the NAME: nothing is
# registered under it, so no source collection matches whatever the mode or the floor (a raw cosine can be negative,
# so the floor alone would prove nothing). A healthy route answers {"removed": 0}.
store = HttpTaxonomyStore()
name = "@label@-prune-probe"
print(store.prune_projection_below(name, 0.0))
# The second half proves the body field `match` crosses the edge and reaches the handler: an engine that reads it
# refuses an unknown value with 400. An engine that drops the field would answer 200 and fail the probe.
try:
    store._post("/assignments/prune_projection",
                {"source_collection_prefix": name, "min_similarity": 0.0, "match": "bogus"}, idempotent=False)
except httpx.HTTPStatusError as exc:
    assert exc.response.status_code == 400, f"match=bogus answered {exc.response.status_code}, not 400"
    print("match=bogus refused 400")
else:
    raise SystemExit("match=bogus was accepted: the engine ignores the match field, or the edge strips it")
"""

GC_QUARANTINE_ORPHANS = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# RDR-229 P3.5a: the gc moves answer a registry row a retiring verb holds as a typed 503 rename_busy. A move cannot be
# probed on a real collection, so this one is probed so that it cannot move anything: the NAME is registered nowhere,
# and the engine reads the origin's registry row before it runs the move, so it refuses with a typed 4xx and no
# chunk is touched. An engine without the route answers a bare 404, which carries no reason and fails the probe.
try:
    make_t3().gc_quarantine_orphans("@label@-gc-probe", "quarantine-@label@-gc-probe", "2026-01-01T00:00:00Z")
except VectorServiceError as exc:
    assert exc.code in (400, 404, 409, 422) and exc.reason, f"gc quarantine-orphans answered {exc.code} with no typed reason: {exc}"
    print("quarantine-orphans refused", exc.code, exc.reason)
else:
    raise SystemExit("gc quarantine-orphans accepted a collection nothing registers")
"""

GC_QUARANTINE_RESTORE = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# RDR-229 P3.5a: as GC_QUARANTINE_ORPHANS, for the restore (which keeps its own 503, quarantine_restore_busy): a dry run
# for an origin nothing registers, refused before any sibling is looked at, so it cannot move or write anything.
try:
    make_t3().gc_quarantine_restore("@label@-gc-probe", chashes=["00" * 32], dry_run=True)
except VectorServiceError as exc:
    assert exc.code in (400, 404, 409, 422) and exc.reason, f"gc quarantine-restore answered {exc.code} with no typed reason: {exc}"
    print("quarantine-restore refused", exc.code, exc.reason)
else:
    raise SystemExit("gc quarantine-restore accepted an origin nothing registers")
"""

GC_RESTORE_REREFERENCED = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# RDR-229 P3.5a: as GC_QUARANTINE_ORPHANS, for restore-rereferenced: an origin nothing registers, refused when the engine
# reads its registry row, before any chunk is looked at.
try:
    make_t3().gc_restore_rereferenced("quarantine-@label@-gc-probe", "@label@-gc-probe")
except VectorServiceError as exc:
    assert exc.code in (400, 404, 409, 422) and exc.reason, f"gc restore-rereferenced answered {exc.code} with no typed reason: {exc}"
    print("restore-rereferenced refused", exc.code, exc.reason)
else:
    raise SystemExit("gc restore-rereferenced accepted an origin nothing registers")
"""

GC_EXPIRE_QUARANTINE = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# RDR-229 P3.5a: as GC_QUARANTINE_ORPHANS, for expire-quarantine (which deletes quarantine rows): an origin nothing registers,
# refused when the engine reads its registry row, before any quarantine row is looked at.
try:
    make_t3().gc_expire_quarantine("quarantine-@label@-gc-probe", "@label@-gc-probe", "2026-01-01T00:00:00Z", 1.0, 100, False)
except VectorServiceError as exc:
    assert exc.code in (400, 404, 409, 422) and exc.reason, f"gc expire-quarantine answered {exc.code} with no typed reason: {exc}"
    print("expire-quarantine refused", exc.code, exc.reason)
else:
    raise SystemExit("gc expire-quarantine accepted an origin nothing registers")
"""

#: Prepended to the probes that print a refusal's answer. `_reason_of` is the strict `reason` key of an engine error body (None when
#: it has none): every assertion reads it. `_shown` is what a probe PRINTS: the reason, else the body's `error` text cut to 48 characters (a
#: label-rule or topic-check 400 carries `error` and no `reason`), else the bare status.
_REASON_OF = r"""
def _reason_of(exc):
    try:
        body = exc.response.json()
    except ValueError:
        return None
    return body.get("reason") if isinstance(body, dict) else None

def _shown(exc):
    reason = _reason_of(exc)
    if reason:
        return "reason " + str(reason)
    try:
        error = exc.response.json().get("error")
    except (ValueError, AttributeError):
        error = None
    return "error " + repr(str(error)[:48]) if error else "no reason or error in the body"
"""

TELEMETRY_RENAME = _REASON_OF + r"""
import httpx
from nexus.commands.catalog import _get_catalog
from nexus.corpus import t3_collection_name
from nexus.db import make_t3
from nexus.db.http_engine_status import fetch_engine_status
from nexus.db.t2.http_telemetry_store import HttpTelemetryStore
# nexus-n3hhc: the telemetry rename judges its target with the label rule. This runs against the production engine at
# release time, where a data write is Sam's alone, so the probe proves before it renames that nothing is recorded under
# its labels, and refuses to run otherwise (linda's condition). The minted-form target goes first: the label rule runs before
# the rename guard, so it is a 400 in every gate state, with either table untouched.
# The legal pair must answer the SAME in every gate state, because the leg fails a status the cloud returns and the local engine
# does not. Before gate 3 latches the rename is the name path (200, every count 0 here). Once it has latched the engine
# answers a per-store rename 409 rename_not_in_registry unless the registry already moved the label (RenameGuard.requireRegistryRenamed,
# wire ledger 0434c01e91). So the probe moves the label in the registry first, on a collection of its own, and renames the same pair in
# the history tables: 200 with zero counts either way. The collection is registered by NAME on a dedicated tuple (owner 1.9997, beside
# 1.9998 and 1.9999) so it is registered once, every run reuses it, and it is renamed back in a finally: a latched engine refuses a
# minted-form rename target, so a nameless row could not be undone. The registry rename posts the route with no content type or owner,
# so the row keeps its tuple (the client's rename derives an owner from the new label and would move it).
cat = _get_catalog()
store = HttpTelemetryStore()
home = t3_collection_name("cloud-leg-probe", t3=make_t3(), for_write=True)
row = cat.get_collection(home)
if row is None:
    raise SystemExit(f"{home} is not registered: the store-put step has not run")
a, b = "cloudleg-tel-probe-a", "cloudleg-tel-probe-b"
for label in (a, b):
    search_rows = int(store.query_collection_stats(label, days=36500).get("row_count") or 0)
    hooks = store.list_hook_failures(days=0, limit=1)
    if hooks["total"] > 10000:
        raise SystemExit(f"refusing: {hooks['total']} hook_failures rows is too many to prove none is under {label!r}")
    hook_rows = sum(1 for r in store.list_hook_failures(days=0, limit=max(hooks["total"], 1))["rows"]
                    if r.get("collection") == label)
    if search_rows or hook_rows:
        raise SystemExit(f"refusing: {search_rows} search and {hook_rows} hook rows are recorded under {label!r}")
print("no rows under the probe labels")
# The latch state is read before anything is sent, and printed first, so a long reason after it cannot push it past the
# 200 characters the step's record keeps. One retry: an unreadable status is not yet a verdict.
status = fetch_engine_status(timeout=20.0) or fetch_engine_status(timeout=20.0) or {}
completion = status.get("rdr229_completion")
latched = completion.get("gate3_latched") if isinstance(completion, dict) else None
if latched is None:
    raise SystemExit("the gate 3 latch state is unreadable (GET /v1/status carries no rdr229_completion.gate3_latched): the probe cannot say which regime it covered")
print(f"result: gate3_latched={latched}")
try:
    store.rename_collection(old=a, new="c42")
except httpx.HTTPStatusError as exc:
    print("result: minted target answered", exc.response.status_code, _shown(exc))
    assert exc.response.status_code == 400, f"a minted-form target answered {exc.response.status_code}, not 400"
    print("minted target refused 400")
else:
    raise SystemExit("a minted-form target was accepted: the engine does not judge the telemetry rename target")
def live(name):
    found = cat.get_collection(name)
    return found is not None and not found.get("superseded_by")
def rename_in_registry(old, new):
    cat._post("/collections/rename", {"old_name": old, "new_name": new}, idempotent=False)
if not live(a):
    if live(b):   # an earlier run stopped between its rename and its undo
        rename_in_registry(b, a)
    else:
        cat.register_collection(a, content_type=row["content_type"], owner_id="1.9997",
                                embedding_model=row["embedding_model"], model_version=row["model_version"])
rename_in_registry(a, b)
try:
    try:
        moved = store.rename_collection(old=a, new=b)
    except httpx.HTTPStatusError as exc:
        print("result: legal rename answered", exc.response.status_code, _shown(exc))
        raise SystemExit(f"the legal rename answered {exc.response.status_code} after the registry rename, not 200")
    assert all(v == 0 for v in moved.values()), f"the probe's legal rename moved rows: {moved}"
    print("result: legal rename answered 200", moved)
finally:
    if live(b):
        rename_in_registry(b, a)
"""

CHASH_RENAME_REFUSAL = r"""
import httpx
from nexus.db.t2.http_chash_index import HttpChashIndex
# nexus-n3hhc's class: the chash rename judges its target with the label rule before any row moves. Refusal only: the
# probe proves its per-run source holds no chash row, then sends a minted-form target, which must be refused with 400.
store = HttpChashIndex()
source = "@label@-chash-probe"
if store.count_for_collection(source):
    raise SystemExit(f"refusing: chash rows are recorded under {source!r}")
# Post the route directly: HttpChashIndex.rename_collection wraps the POST in write_with_registration_retry(new), which first
# registers the target, and the engine refuses to register a minted-form label (400 at collections/upsert), so the rename
# route itself would never be sent.
try:
    store._post("/v1/chash/rename_collection", {"old": source, "new": "c42"})
except httpx.HTTPStatusError as exc:
    assert exc.response.url.path.endswith("/v1/chash/rename_collection"), f"refused by {exc.response.url.path}, not the rename route"
    assert exc.response.status_code == 400, f"a minted-form target answered {exc.response.status_code}, not 400"
    print("chash minted target refused 400")
else:
    raise SystemExit("a minted-form target was accepted: the engine does not judge the chash rename target")
"""

TAXONOMY_RENAME_REFUSAL = r"""
import httpx
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
# nexus-n3hhc's class: the taxonomy rename judges its target with the label rule before any row moves. Refusal only:
# the probe proves its per-run source holds no topic, then sends a minted-form target, which must be refused with 400.
store = HttpTaxonomyStore()
source = "@label@-tax-probe"
if store.get_topics_for_collection(source):
    raise SystemExit(f"refusing: topics are recorded under {source!r}")
# Post the route directly: HttpTaxonomyStore.rename_collection wraps the POST in write_with_registration_retry(new), which first
# registers the target, and the engine refuses to register a minted-form label (400 at collections/upsert), so the rename
# route itself would never be sent.
try:
    store._post("/rename_collection", {"old": source, "new": "c42"})
except httpx.HTTPStatusError as exc:
    assert exc.response.url.path.endswith("/v1/taxonomy/rename_collection"), f"refused by {exc.response.url.path}, not the rename route"
    assert exc.response.status_code == 400, f"a minted-form target answered {exc.response.status_code}, not 400"
    print("taxonomy minted target refused 400")
else:
    raise SystemExit("a minted-form target was accepted: the engine does not judge the taxonomy rename target")
"""

PERSIST_SPLIT_REFUSAL = _REASON_OF + r"""
import httpx
from nexus.commands.catalog import _get_catalog
from nexus.corpus import t3_collection_name
from nexus.db import make_t3
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
# RDR-229 P3.5a (nexus-p2m1x.23): persist_split answers 400 for a topic that is not a topic of the named collection, before any row moves
# (an engine without the check lets the split act on the topic whatever collection the request names, so it answers 200 and fails this
# probe). Both collections are registered, so the refusal that answers is the topic check and not the registry's 404/422: the probe's own
# collection (the one the store-put step registered) is named, and the topic belongs to a second collection the probe registers under the
# run label and removes the topic of again. The split carries no child specs and is refused before it reads them.
cat = _get_catalog()
store = HttpTaxonomyStore()
home = t3_collection_name("cloud-leg-probe", t3=make_t3(), for_write=True)
row = cat.get_collection(home)
if row is None:
    raise SystemExit(f"{home} is not registered: the store-put step has not run")
# A second live collection on the home row's tuple is refused 409 (LiveTupleConflict), so `other` takes an owner no tenant registers (1.9998,
# beside FOR_TUPLE's 1.9999). A different model_version would not do: the store steps resolve the probe collection by its content type,
# owner and model and take the newest version, so a higher one would capture their deletes. `other` is registered WITHOUT a name, so the
# engine adopts the tuple's live row or mints one and answers its label: a named one would stay live on a persistent tenant and every
# later run's differently named registration would clash with it.
other = cat.register_collection(None, content_type=row["content_type"], owner_id="1.9998",
                                embedding_model=row["embedding_model"], model_version=row["model_version"]).label
ids = store.persist_discovered_topics(other, [{"label": "split-probe", "doc_ids": []}])
if not ids:
    raise SystemExit(f"no topic was filed under {other}: the probe has nothing of another collection to split")
try:
    store.persist_split({"topic_id": ids[0], "collection_name": home, "child_specs": []})
except httpx.HTTPStatusError as exc:
    print("result: persist_split answered", exc.response.status_code, _shown(exc))
    assert exc.response.status_code == 400, f"persist_split of another collection's topic answered {exc.response.status_code}, not 400"
    print("persist_split refused 400")
else:
    raise SystemExit("persist_split acted on a topic of another collection: the engine does not check the topic's collection")
finally:
    store.delete_topic(ids[0])
"""

PURGE_TRASH_DRY_RUN = r"""
from nexus.commands import catalog as _cat_cmd
# RDR-229 P3.5a (nexus-p2m1x.23): POST /v1/catalog/purge-trash reads the registry rows of the collections its aged tombstones
# reach (FOR KEY SHARE) before a REAL purge deletes. This probe cannot reach that wait: it is the engine's read-only preview (dry_run
# true: nothing is deleted and no registry row is read or locked), kept because a real purge in a cloud tenant is not a probe. It proves
# the route is mapped and answers its counts; the registry read is the engine tests' (SweepAndPurgeRegistryFirstTest and the trash purge test).
result = _cat_cmd._get_catalog_writer().purge_trash(older_than_days=36500, dry_run=True)
assert isinstance(result, dict) and result.get("dry_run") is True, f"purge-trash dry run answered {result!r}"
print("purge-trash dry run answered", sorted(result))
"""

#: The rename routes that judge their target with the label rule (nexus-n3hhc and its class): route -> (step name, the
#: probe, the line it must print). cloud_leg.ROUTE_MAP builds one Step from each.
LABEL_RULE_RENAME_PROBES: dict[str, tuple[str, str, str]] = {
    "POST /v1/telemetry/rename_collection": ("route-telemetry-rename", TELEMETRY_RENAME, "minted target refused 400"),
    "POST /v1/chash/rename_collection": ("route-chash-rename-refusal", CHASH_RENAME_REFUSAL,
                                         "chash minted target refused 400"),
    "POST /v1/taxonomy/rename_collection": ("route-taxonomy-rename-refusal", TAXONOMY_RENAME_REFUSAL,
                                            "taxonomy minted target refused 400"),
}

ENGINE_STATUS = r"""
from nexus.db.http_engine_status import fetch_engine_status
# RDR-229 P3.1 (nexus-p2m1x.17): the boot-time completion check reports in an optional top-level key of this
# body, `rdr229_completion`. The key is absent until the engine's first read, so the probe asserts the route
# answers a JSON object and names the key only when it is there; fetch_engine_status returns None on any failure.
status = fetch_engine_status(timeout=20.0)
assert isinstance(status, dict), "GET /v1/status did not answer a JSON object"
completion = status.get("rdr229_completion")
assert completion is None or isinstance(completion, dict), "rdr229_completion is not an object"
print("status keys:", len(status), "rdr229_completion:", "present" if completion is not None else "absent")
# RDR-229 P3.8: /v1/status names collection_tuple_index_present (absent on an older engine; the doctor reads it).
index = status.get("collection_tuple_index_present")
assert index is None or isinstance(index, bool), "collection_tuple_index_present is not a boolean"
print("collection_tuple_index_present:", "absent" if index is None else index)
# RDR-229 P3.12: /v1/status names live_label_index_present (absent on an older engine or when its probe could not run;
# the doctor reads an absent key as "not checked", never false).
label_index = status.get("live_label_index_present")
assert label_index is None or isinstance(label_index, bool), "live_label_index_present is not a boolean"
print("live_label_index_present:", "absent" if label_index is None else label_index)
# 8.7.1: /v1/status names reown_move_completed_at (an ISO instant; absent on an older engine, while the move is open, or when its read could not run).
reown = status.get("reown_move_completed_at")
assert reown is None or isinstance(reown, str), "reown_move_completed_at is not a string"
print("reown_move_completed_at:", "absent" if reown is None else reown)
"""

IMPORT_MARKER = r"""
from nexus.backup import cloud_import
# RDR-229 P3.11 (nexus-p2m1x.31): GET /v1/tenant/import-marker answers the caller's own tenant's restore marker
# (None when nothing was restored). After a relabelling restore it carries `collections_relabelled` (a list) and
# `collections_relabelled_count` (an int); both are absent on an older engine. Read-only, nothing is written.
client = cloud_import.connect()
try:
    marker = client.read_marker()
    assert marker is None or isinstance(marker, dict), "the import marker is neither absent nor an object"
    if isinstance(marker, dict):
        relabelled = marker.get("collections_relabelled")
        assert relabelled is None or isinstance(relabelled, list), "collections_relabelled is not a list"
        count = marker.get("collections_relabelled_count")
        assert count is None or isinstance(count, int), "collections_relabelled_count is not an int"
    print("import marker:", "absent" if marker is None else "present")
finally:
    for name in ("close_http", "close_all"):
        close = getattr(client, name, None)
        if callable(close):
            close()
            break
"""

DOC_REGISTER_UNREGISTERED = r"""
from nexus.commands.catalog import _get_catalog
from nexus.registration_retry import unregistered_collection_name
# RDR-229 P3.1 (nexus-p2m1x.17): POST /v1/catalog/doc/register answers 422 `unregistered_collection` for a document
# whose physical_collection has no registry row in the caller's tenant, and writes nothing. The probe names a
# collection nothing registers (the run label makes the name unique), under the "knowledge" curator owner the note
# puts use (an idempotent upsert), so the refusal that answers is the collection's and not the owner's. This
# process never cached the name, so the client's one retry (which re-registers a name it cached) does not fire.
cat = _get_catalog()
owner = cat.curator_owner_tumbler_by_name("knowledge") or cat.register_owner("knowledge", "curator")
name = "@label@-docreg-probe"
try:
    cat.register(owner, "@label@ doc register probe", content_type="knowledge", physical_collection=name)
except Exception as exc:  # noqa: BLE001 - narrowed below to the one typed refusal
    assert unregistered_collection_name(exc) == name, f"not the typed unregistered_collection 422: {exc!r}"
    print("doc/register refused the unregistered collection with 422")
else:
    raise SystemExit("doc/register accepted a document under an unregistered collection: the engine does not refuse it")
"""

# RDR-271 (nexus-1gdv0.4.6): `chosen` on /get and /resolve. Each probe first reads a title no row has with chosen=true,
# which shows only that the value is accepted: a miss counts nothing, so no stored counter moves. Then it sends
# chosen=maybe: an engine that reads the parameter refuses it 400 before any lookup; one that ignores it, or an edge
# that strips it, answers a miss and fails the probe. Counting itself is not probed here (MemoryChosenCountTest does).
MEMORY_GET_CHOSEN = r"""
import httpx
from nexus.db.t2.http_memory_store import HttpMemoryStore
store, title = HttpMemoryStore(), "cloudleg-absent-@label@"
row = store.get(project="threads", title=title, chosen=True)
assert row is None, "a title no row has answered a row"
for params in ({"project": "threads", "title": title}, {"id": "0"}):
    try:
        store._get("/v1/memory/get", params={**params, "chosen": "maybe"})
    except httpx.HTTPStatusError as exc:
        assert exc.response.status_code == 400, f"chosen=maybe answered {exc.response.status_code}, not 400: {params}"
        assert "chosen" in exc.response.text, f"the 400 does not name chosen: {exc.response.text[:200]}"
    else:
        raise SystemExit(f"chosen=maybe was accepted on /get: the parameter is not read: {params}")
print("memory get chosen absent:", row)
"""

MEMORY_RESOLVE_CHOSEN = r"""
import httpx
from nexus.db.t2.http_memory_store import HttpMemoryStore
store, title = HttpMemoryStore(), "cloudleg-absent-@label@"
entry, candidates = store.resolve_title("threads", title, chosen=True)
assert entry is None and candidates == [], "a title no row has resolved"
try:
    store._get("/v1/memory/resolve", params={"project": "threads", "title": title, "chosen": "maybe"})
except httpx.HTTPStatusError as exc:
    assert exc.response.status_code == 400, f"chosen=maybe answered {exc.response.status_code}, not 400"
    assert "chosen" in exc.response.text, f"the 400 does not name chosen: {exc.response.text[:200]}"
else:
    raise SystemExit("chosen=maybe was accepted on /resolve: the parameter is not read")
print("memory resolve chosen absent:", entry, len(candidates))
"""

#: RDR-229 P3.5a: the gc routes' registry-row wait answers 503 rename_busy (quarantine-restore keeps quarantine_restore_busy);
#: route -> (step name, snippet, stdout the probe prints). Each is probed by a name nothing registers, so it cannot move anything.
GC_PROBES = {
    "POST /v1/vectors/gc/quarantine-orphans": ("route-gc-quarantine-orphans", GC_QUARANTINE_ORPHANS, "quarantine-orphans refused"),
    "POST /v1/vectors/gc/quarantine-restore": ("route-gc-quarantine-restore", GC_QUARANTINE_RESTORE, "quarantine-restore refused"),
    "POST /v1/vectors/gc/restore-rereferenced": ("route-gc-restore-rereferenced", GC_RESTORE_REREFERENCED, "restore-rereferenced refused"),
    "POST /v1/vectors/gc/expire-quarantine": ("route-gc-expire-quarantine", GC_EXPIRE_QUARANTINE, "expire-quarantine refused"),
}

#: RDR-229 rows 15 and 16 (nexus-p2m1x.22): the retiring verbs, asked by collection_id, read and lock that id in their own
#: transaction. A retiring verb cannot be probed on a real collection, so each is asked about an id no tenant's row has: the
#: route boundary answers 404 unknown_collection_id naming it, and nothing is read by label, retired or deleted. An engine
#: without the id selector refuses the body for its missing label, with no such reason, and fails the probe.
_RETIRING_BY_ID = r"""
import httpx
from nexus.commands.catalog import _get_catalog
probe_id = 999_999_999_999_999_999   # the largest 18-digit id: the engine refuses a longer one with 400, and no sequence reaches this one
try:
    _get_catalog()._post("@path@", {"collection_id": probe_id, @extra@}, idempotent=False)
except httpx.HTTPStatusError as exc:
    body = exc.response.text
    assert exc.response.status_code == 404 and "unknown_collection_id" in body and str(probe_id) in body, (
        f"@verb@ by an unregistered collection_id answered {exc.response.status_code}: {body[:200]}")
    print("@verb@ by id refused 404 unknown_collection_id")
else:
    raise SystemExit("@verb@ accepted a collection_id no row has")
"""


def _retiring_probe(verb: str, path: str, extra: str) -> tuple[str, str, str]:
    code = _RETIRING_BY_ID.replace("@path@", path).replace("@extra@", extra).replace("@verb@", verb)
    return (f"route-collections-{verb}-by-id", code, f"{verb} by id refused 404 unknown_collection_id")


RETIRING_BY_ID_PROBES: dict[str, tuple[str, str, str]] = {
    "POST /v1/catalog/collections/supersede": _retiring_probe("supersede", "/collections/supersede",
                                                              '"superseded_by": "@label@-supersede-probe"'),
    "POST /v1/catalog/collections/rename": _retiring_probe("rename", "/collections/rename",
                                                           '"new_name": "@label@-rename-probe"'),
    "POST /v1/catalog/collections/delete": _retiring_probe("delete", "/collections/delete", ""),
}

#: RDR-229 P3.5c (nexus-p2m1x.25): the move routes name a tumbler or an owner and no collection, so no collection_id can be
#: sent to them and the 404 unknown_collection_id of a by-id route is not reachable from a request. What a probe can send is a
#: DRY RUN (a rolled-back transaction, whatever the answer) naming a document or an owner this tenant has none of. The engine
#: reads that row after it has taken the registry locks and before any write, and refuses 409 `{"error": <message>}` (a
#: MergeRefused, no `reason` key) naming the tumbler. The probe asserts that exact body, so an engine without the route (a bare
#: 404) or one that moved something (a 200) fails it. Owner 1.9999 is the one FOR_TUPLE already uses: no tenant registers it.
_MOVE_REFUSAL = r"""
import httpx
from nexus.catalog.engine_writes.move import @call@
from nexus.commands.catalog import _get_catalog
try:
    @call@(_get_catalog(), @args@, dry_run=True)
except httpx.HTTPStatusError as exc:
    body = exc.response.json()
    expected = {"error": "@message@"}
    assert exc.response.status_code == 409 and body == expected, (
        f"@verb@ move of @named@ (a @what@ this tenant has none of) answered {exc.response.status_code} {exc.response.text[:200]}, not 409 {expected}")
    print("@verb@ move dry run refused 409 naming @named@")
else:
    raise SystemExit("@verb@ move accepted @named@, which this tenant has none of")
"""

_MOVE_ABSENT_DOCUMENT = "document not found (absent, trashed, or not visible to this tenant): 1.9999.1"
_MOVE_ABSENT_OWNER = "owner not found (absent or not visible to this tenant): 1.9999"


def _move_probe(verb: str, call: str, args: str, message: str, what: str, named: str) -> tuple[str, str, str]:
    code = (_MOVE_REFUSAL.replace("@call@", call).replace("@args@", args).replace("@message@", message)
            .replace("@verb@", verb).replace("@what@", what).replace("@named@", named))
    return (f"route-{verb}-move-dry-run-refusal", code, f"{verb} move dry run refused 409 naming {named}")


MOVE_ROUTE_PROBES: dict[str, tuple[str, str, str]] = {
    "POST /v1/catalog/documents/move": _move_probe(
        "documents", "post_document_move",
        '"1.9999.1", new_source_uri="file:///cloud-leg-probe/@label@.pdf", new_file_path="/cloud-leg-probe/@label@.pdf"',
        _MOVE_ABSENT_DOCUMENT, "document", "1.9999.1"),
    "POST /v1/catalog/owners/move": _move_probe(
        "owners", "post_owner_move",
        '"1.9999", new_root="/cloud-leg-probe/@label@", new_repo_hash="@label@-move-probe"',
        _MOVE_ABSENT_OWNER, "owner", "1.9999"),
}


TOPIC_DELETE_MISSING = r"""
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
# RDR-229 P3.5a (nexus-p2m1x.23): topics/delete answers 404 for a topic that is gone or filed under another collection by the time it deletes
# (the client reads a 404 as "no such topic" and returns None). A topic id nothing holds: it deletes and moves nothing.
answer = HttpTaxonomyStore().delete_topic(2**62)
assert answer is None, f"delete of a topic nothing holds answered {answer!r}, not a missing topic"
print("topics/delete of a missing topic answered 404")
"""

TOPIC_MERGE_MISSING = r"""
from nexus.db.t2.http_taxonomy_store import HttpTaxonomyStore
# RDR-229 P3.5a (nexus-p2m1x.23): as TOPIC_DELETE_MISSING, for topics/merge of two topic ids nothing holds.
answer = HttpTaxonomyStore().merge_topics(2**62, 2**62 - 1)
assert answer is None, f"merge of topics nothing holds answered {answer!r}, not a missing topic"
print("topics/merge of a missing topic answered 404")
"""

_MOVE_REFUSAL = r"""
import httpx
from nexus.commands.catalog import _get_catalog
# RDR-229 P3.5a (nexus-p2m1x.23): the move routes now read the registry rows of the collections they write in before the latch; a dry run of a
# document or owner nothing holds reaches the route and answers its existing 409 (a missing document or owner), changing nothing.
try:
    _get_catalog().@call@
except httpx.HTTPStatusError as exc:
    assert exc.response.status_code == 409, f"@verb@ of nothing answered {exc.response.status_code}: {exc.response.text[:200]}"
    print("@verb@ of nothing refused 409")
else:
    raise SystemExit("@verb@ of nothing was accepted")
"""

MOVE_DOCUMENT_REFUSAL = (_MOVE_REFUSAL.replace("@verb@", "documents/move").replace(
    "@call@", 'move_document("1.999999.999999", new_source_uri="file:///nx-probe/none", new_file_path="/nx-probe/none", dry_run=True)'))
MOVE_OWNER_REFUSAL = (_MOVE_REFUSAL.replace("@verb@", "owners/move").replace(
    "@call@", 'move_owner("1.999999", new_root="/nx-probe/none", new_repo_hash="0000000000000000", dry_run=True)'))

#: RDR-229 P3.5a row 14 (nexus-p2m1x.23): the ledger lines of the taxonomy split's 400, the topic delete's and merge's 404, and the trash purge's
#: registry read; route -> (step name, snippet, stdout the probe prints). The split probe files a topic under a second collection it registers and
#: removes the topic again; the delete and merge probes name topics nothing holds; the purge-trash probe is a read-only preview and cannot reach the
#: registry wait of a real purge (see its comment).
ROW14_PROBES = {
    "POST /v1/taxonomy/topics/persist_split": ("route-taxonomy-persist-split", PERSIST_SPLIT_REFUSAL, "persist_split refused 400"),
    "POST /v1/taxonomy/topics/delete": ("route-taxonomy-topic-delete-missing", TOPIC_DELETE_MISSING, "topics/delete of a missing topic answered 404"),
    "POST /v1/taxonomy/topics/merge": ("route-taxonomy-topic-merge-missing", TOPIC_MERGE_MISSING, "topics/merge of a missing topic answered 404"),
    "POST /v1/catalog/purge-trash": ("route-purge-trash-dry-run", PURGE_TRASH_DRY_RUN, "purge-trash dry run answered"),
    "POST /v1/catalog/documents/move": ("route-documents-move-refusal", MOVE_DOCUMENT_REFUSAL, "documents/move of nothing refused 409"),
    "POST /v1/catalog/owners/move": ("route-owners-move-refusal", MOVE_OWNER_REFUSAL, "owners/move of nothing refused 409"),
}

_REEMBED_REFUSAL = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# RDR-229 R7 (nexus-p2m1x.25): the re-embed routes answer a different 409 value for a retired source. The probe names a source nothing registers, so
# the handler refuses it before it writes anything: ReembedHandler#start reads the job table (keptTombstonedJobOf), then resolve() lists the
# lock-state jobs and reads the source's registry row, and answers 404 when it has none; no job row, lock or registration is written before that.
# A managed engine (no NX_ENGINE_LOCAL) refuses every re-embed route with the 503 of its local-mode gate, before the handler's own reads, and a local
# engine with no embedder with the one that follows: each is an exact body, and none starts or plans anything.
name = "@label@-reembed-probe"
local_gate = ("re-embed jobs run only on a local engine: this engine was not started with NX_ENGINE_LOCAL=1 (local mode)",
              "re-embed jobs need an embedder and this engine has none")
try:
    make_t3().@call@(name)
except VectorServiceError as exc:
    body = exc.engine_body
    if exc.code == 404:
        assert body == {"error": f"source collection {name} is not registered"}, f"@verb@ of an unregistered source answered 404 with {body!r}"
    elif exc.code == 503:
        assert isinstance(body, dict) and set(body) == {"error"} and body["error"] in local_gate, f"@verb@ answered 503 with {body!r}"
    else:
        raise SystemExit(f"@verb@ of an unregistered source answered {exc.code}: {body!r}")
    print("reembed @verb@ of an unregistered source refused", exc.code)
else:
    raise SystemExit("reembed @verb@ of an unregistered source was accepted")
"""

REEMBED_PLAN_REFUSAL = _REEMBED_REFUSAL.replace("@call@", "reembed_plan").replace("@verb@", "plan")
REEMBED_JOBS_REFUSAL = _REEMBED_REFUSAL.replace("@call@", "reembed_start").replace("@verb@", "jobs")

REEMBED_STATUS = r"""
from nexus.db import make_t3
from nexus.db.http_vector_client import VectorServiceError
# 8.7.1 (nexus-p2m1x.35): GET /v1/vectors/reembed/status names a deleted source by the label its job recorded (`source_label`, a string, sent only for such a
# source). Read-only. A managed engine (no NX_ENGINE_LOCAL) refuses every re-embed route with the 503 of its local-mode gate and a local engine with no embedder
# with the one that follows: each is an exact body, and the route was still exercised; a local engine answers the tenant's job list.
local_gate = ("re-embed jobs run only on a local engine: this engine was not started with NX_ENGINE_LOCAL=1 (local mode)",
              "re-embed jobs need an embedder and this engine has none")
try:
    jobs = make_t3().reembed_status()
except VectorServiceError as exc:
    body = exc.engine_body
    assert exc.code == 503 and isinstance(body, dict) and set(body) == {"error"} and body["error"] in local_gate, f"reembed status answered {exc.code} with {body!r}"
    print("reembed status refused", exc.code)
else:
    for job in jobs:
        label = job.get("source_label")
        assert label is None or isinstance(label, str), f"source_label is not a string: {label!r}"
    print("reembed status answered", len(jobs), "job(s)")
"""

#: RDR-229 R7 (nexus-p2m1x.25): the ledger line of the re-embed refusals; the jobs probe can only reach a refusal, since its source is registered nowhere.
REEMBED_PROBES = {
    "POST /v1/vectors/reembed/plan": ("route-reembed-plan-unregistered", REEMBED_PLAN_REFUSAL, "reembed plan of an unregistered source refused"),
    "POST /v1/vectors/reembed/jobs": ("route-reembed-jobs-unregistered", REEMBED_JOBS_REFUSAL, "reembed jobs of an unregistered source refused"),
    # 8.7.1 (nexus-p2m1x.35): the job rows' `source_label`.
    "GET /v1/vectors/reembed/status": ("route-reembed-status", REEMBED_STATUS, "reembed status"),
}

ADMIN_STORAGE = r"""
from nexus.db.t2.http_token_store import HttpTokenStore, TokenAdminAuthError
# nexus-6np86: GET /v1/admin/storage is operator-only (the root token). The cloud leg's credential may be a tenant's, which
# the route refuses with a 403: that still exercised the route (the client called it, the engine answered), so a refusal
# is a pass and the body is checked only when the credential is the operator's. Read-only, nothing is written.
with HttpTokenStore() as store:
    try:
        body = store.admin_storage()
    except TokenAdminAuthError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        assert status in (401, 403), f"admin storage refused with {status}"
        print("admin storage refused for this credential:", status)
    else:
        assert isinstance(body, dict), "GET /v1/admin/storage did not answer a JSON object"
        for key in ("databases", "relations", "wal", "free_space"):
            assert key in body, f"admin storage body has no {key!r}"
        print("admin storage keys:", sorted(body))
"""

CHUNKS_LEAVES = r"""
from nexus.db.t2.http_token_store import HttpTokenStore, TokenAdminAuthError
# nexus-enew7: GET /v1/admin/chunks-leaves is operator-only (the root token) and carries the canary_indexes list the doctor's
# held-canary read uses. The cloud leg's credential may be a tenant's, which the route refuses: a refusal still exercised the
# route, so it is a pass and the body is checked only for the operator's. Read-only, nothing is written.
with HttpTokenStore() as store:
    try:
        body = store.chunks_leaves()
    except TokenAdminAuthError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        assert status in (401, 403), f"chunks-leaves refused with {status}"
        print("chunks leaves refused for this credential:", status)
    else:
        assert isinstance(body, dict), "GET /v1/admin/chunks-leaves did not answer a JSON object"
        assert "leaves" in body, "chunks leaves body has no 'leaves'"
        canary = body.get("canary_indexes", [])
        assert isinstance(canary, list), "canary_indexes is not a list"
        print("chunks leaves keys:", sorted(body))
"""


# The core steps' identity bind and end (moved here from cloud_leg.py, which is at its size cap).
IDENTITY_BIND = r"""
import json, os, socket, time, uuid
from nexus import config
from nexus.identity import token_contract
from nexus.identity.bind_client import IdentityClient, evidence_body
from nexus.identity.delegated import delegated_token_path
from nexus.identity.token_file import TokenFile, identity_dir, write_token_file
c = IdentityClient.from_config()
now = int(time.time() * 1000)
host = socket.gethostname()
view = c.create_ephemeral(display_name="@label@", created_by="session",
                          evidence=evidence_body(session_id=str(uuid.uuid4()), host=host, pid=os.getpid(), started_at=now))
tok, life = token_contract.token_from_response(view)
path = delegated_token_path(identity_dir(config.nexus_config_dir()), view["id"])
write_token_file(path, TokenFile(identity=view["id"], generation=int(view["generation"]), token=tok,
                                 expires_at=token_contract.expires_at(life), session_id=None, pid=os.getpid(),
                                 started_at=now, proc_start=None, host=host, registry_dir=None))
print(json.dumps({"identity": view["id"], "token_file": str(path), "generation": int(view["generation"])}))
"""

IDENTITY_END = r"""
import json
from nexus.identity.bind_client import IdentityClient
print(json.dumps(IdentityClient.from_config().bind("@identity@", "end", int("@generation@"))))
"""


#: nexus-hczdo.2.1 (RDR-253, Sam 2026-12-08): the data credential's `gone`. The probe sends the bound session's own token with a verdict
#: for an identity that does not exist, so it records nothing: an engine that admits the route answers 404 `unknown_identity`, and one that
#: does not answers a data credential 403 `forbidden` (the tenant credential, which drops the token, answers 404 on either engine).
IDENTITY_GONE_PROBE = r"""
import json, os
from pathlib import Path
from nexus.identity.bind_client import IdentityApiError, IdentityClient
from nexus.identity.token_file import read_token_file
token = read_token_file(Path(os.environ["NX_IDENTITY_TOKEN"]))
try:
    IdentityClient.from_config().gone("i999999999999", 1, {"host": "cloud-leg-probe", "pid": 1, "started_at": 1}, token=token)
    print(json.dumps({"status": 200}))
except IdentityApiError as exc:
    print(json.dumps({"status": exc.status, "code": exc.code}))
"""

#: nexus-gs54o: the data credential's seat rename, probed with the session's own token on a name no seat holds, so the
#: engine answers 404 unknown_name and renames nothing.
IDENTITY_RENAME_PROBE = r"""
import json, os
from pathlib import Path
from nexus.identity.bind_client import IdentityApiError, IdentityClient
from nexus.identity.token_file import read_token_file
token = read_token_file(Path(os.environ["NX_IDENTITY_TOKEN"]))
try:
    IdentityClient.from_config().rename("cloud-leg-no-such-seat", "cloud-leg-probe", token=token)
    print(json.dumps({"status": 200}))
except IdentityApiError as exc:
    print(json.dumps({"status": exc.status, "code": exc.code}))
"""


#: RDR-229 R7 (nexus-p2m1x.25): the 27 read routes that refuse a label-addressed read of a retired collection with no live successor. The leg
#: cannot make that tombstone (it would delete a collection's successor in the cloud), so the probe is the one request it CAN send to each route: a
#: read that names a label no registry row has. The route boundary must let that through to the handler (the guard refuses only a retired label), so
#: the probe asserts the route answers, is not a 405, and carries neither retired reason. A route that names several collections takes the
#: label in `collections` (a list), as CollectionRouteCensus.many() sends it; the others take `collection`, `source_collection` for chunk_grounded. A refusal for the right cause (a retired label) is
#: pinned by RetiredLabelReadersTest, the engine's own gate. Each entry is (verb, path, collection field, extra payload or query).
_R7_READS: tuple[tuple[str, str, str, dict[str, object]], ...] = (
    ("POST", "/v1/vectors/search", "collections", {"query": "r7"}),
    ("POST", "/v1/vectors/query", "collections", {"query": "r7"}),
    ("POST", "/v1/vectors/search-per-collection", "collections", {"query": "r7", "limit": 5, "per_collection_k": 5}),
    ("POST", "/v1/vectors/hybrid-search", "collections", {"query": "r7"}),
    ("POST", "/v1/vectors/search-metadata-scoped", "collections", {"query": "r7"}),
    ("POST", "/v1/vectors/search-topic-scoped", "collection", {"query": "r7", "topic": "r7"}),
    ("POST", "/v1/vectors/search-graph-hop", "collections", {"query": "r7", "seeds": ["1.1.1"]}),
    ("POST", "/v1/vectors/search-aspect-scoped", "collections", {"query": "r7"}),
    ("POST", "/v1/vectors/get", "collection", {}),
    ("POST", "/v1/vectors/get-all-metadata", "collection", {}),
    ("POST", "/v1/vectors/store-get", "collection", {}),
    ("POST", "/v1/vectors/get-embeddings", "collection", {}),
    ("POST", "/v1/vectors/store-list", "collection", {}),
    ("GET", "/v1/taxonomy/topics", "collection", {}),
    ("GET", "/v1/taxonomy/topics/unreviewed", "collection", {}),
    ("GET", "/v1/taxonomy/topics/resolve", "collection", {"label": "r7"}),
    ("GET", "/v1/taxonomy/top_topics", "collection", {}),
    ("GET", "/v1/taxonomy/chunk_grounded", "source_collection", {"doc_id": "0" * 63 + "1"}),
    ("GET", "/v1/taxonomy/audit", "collection", {}),
    ("GET", "/v1/taxonomy/rebuild/old_state", "collection", {}),
    ("POST", "/v1/taxonomy/assignments/cross-preview", "collection", {"chashes": ["0" * 63 + "1"]}),
    ("POST", "/v1/taxonomy/assignments/unassigned", "collection", {}),
    ("POST", "/v1/taxonomy/centroids/query", "collection", {"embedding": [0.1]}),
    ("GET", "/v1/taxonomy/centroids/by_collection", "collection", {}),
    ("GET", "/v1/aspects/get", "collection", {"source_path": "r7.md"}),
    ("GET", "/v1/aspects/list_by_collection", "collection", {}),
    ("GET", "/v1/catalog/resolve_span", "collection", {"span_chash": "0" * 63 + "1"}),
)

_R7_READ = r"""
import httpx
from nexus.commands.catalog import _get_catalog
from nexus.db.t2._refreshable_client import RefreshableHttpStoreMixin as _Wire
retired = {"collection_superseded", "retired_no_successor"}
cat = _get_catalog()
label = "@label@-r7-read-probe"
fields = {"@field@": [label] if "@field@" == "collections" else label, **@extra@}
try:
    if "@verb@" == "POST":
        _Wire._post(cat, "@path@", fields, idempotent=False, mutates=False)
    else:
        _Wire._get(cat, "@path@", params=fields)
except httpx.HTTPStatusError as exc:
    status = exc.response.status_code
    try:
        body = exc.response.json()
    except ValueError:
        body = None
    # an engine that serves the route answers an unknown label with a JSON object (the typed 4xx); a body that is not one is the edge or a
    # route the engine does not have, and is no reading of this route
    assert isinstance(body, dict) and body, f"@verb@ @path@ answered {status} with no JSON object body: {exc.response.text[:200]!r}"
    assert status != 405, f"@verb@ @path@ is not served: 405"
    assert body.get("reason") not in retired, f"@path@ refused a label no row has as retired: {body!r}"
print("@verb@ @path@ reached, no retired refusal")
"""


def _r7_read_probe(verb: str, path: str, field: str, extra: dict[str, object]) -> tuple[str, str, str]:
    code = (_R7_READ.replace("@verb@", verb).replace("@path@", path).replace("@field@", field)
            .replace("@extra@", repr(extra)))
    slug = path.removeprefix("/v1/").replace("/", "-").replace("_", "-")
    return (f"route-retired-label-{slug}", code, f"{verb} {path} reached, no retired refusal")


#: One probe per route, built by the one helper above, keyed as the ledger names the route (backticked `VERB /v1/...`).
R7_READ_PROBES: dict[str, tuple[str, str, str]] = {
    f"{verb} {path}": _r7_read_probe(verb, path, field, extra) for verb, path, field, extra in _R7_READS
}


# RDR-264 (nexus-mm7xj): the board write notices. Each probe is an ordinary client read of the engine's notice subspace or of
# the memory project list; none writes anything, and an empty subspace is a pass (the probe asserts the route answers, not
# that a notice exists).
NOTICE_RD = r"""
from nexus.db.t2.http_tuple_store import HttpTupleStore
rows = HttpTupleStore().rd("notice/memory/threads", {}, n=1, timeout_s=0)
assert isinstance(rows, list), "POST /v1/tuples/rd did not answer a list"
print("notice rd rows:", len(rows))
"""

NOTICE_WAIT = r"""
from nexus.db.t2.http_tuple_store import HttpTupleStore
from nexus.db.t2.records import WaitSpec
results = HttpTupleStore().wait([WaitSpec(subspace="notice/memory/threads", keys_pattern={}, n=1)], timeout_s=0)
assert isinstance(results, list), "POST /v1/tuples/wait did not answer a list"
print("notice wait results:", len(results))
"""

PARK_STATS = r"""
from nexus.db.t2.http_tuple_store import HttpTupleStore
stats = HttpTupleStore().park_stats()
assert stats.max_global >= 0, "park_stats answered no max_global"
print("park stats max_global:", stats.max_global)
"""

MEMORY_LIST = r"""
from nexus.db.t2.http_memory_store import HttpMemoryStore
rows = HttpMemoryStore().list_entries("threads", limit=1)
assert isinstance(rows, list), "GET /v1/memory/list did not answer a list"
print("memory list threads rows:", len(rows))
"""

#: route -> (step name, snippet, stdout the probe prints), keyed as the ledger names the route.
NOTICE_PROBES: dict[str, tuple[str, str, str]] = {
    "POST /v1/tuples/rd": ("route-notice-rd", NOTICE_RD, "notice rd rows:"),
    "POST /v1/tuples/wait": ("route-notice-wait", NOTICE_WAIT, "notice wait results:"),
    "GET /v1/tuples/park_stats": ("route-park-stats", PARK_STATS, "park stats max_global:"),
    "GET /v1/memory/list": ("route-memory-list", MEMORY_LIST, "memory list threads rows:"),
    "GET /v1/memory/get": ("route-memory-get-chosen", MEMORY_GET_CHOSEN, "memory get chosen absent:"),
    "GET /v1/memory/resolve": ("route-memory-resolve-chosen", MEMORY_RESOLVE_CHOSEN, "memory resolve chosen absent:"),
}
