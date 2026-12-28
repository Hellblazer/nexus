# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Single source of truth for the engine-service dependency version (nexus-b6qlf).

ONE-ENGINE MODEL (nexus-cfgo9, 2026-07-15, after the 14h GH #1402 delivery
failure): a conexus release has ONE engine dependency — the exact version it
was built and tested against. This is NOT a "minimum" or "floor" that older
engines might still limp along under; it is a required dependency, installed
like any other, on EVERY box, via EVERY install path (fresh ``nx init`` AND
convergence on an existing box's upgrade — see
:mod:`nexus.upgrade_finish`'s ``converge_engine``). A version mismatch on a
local install is a convergence step (install the dependency, restart the
service), never a user-facing refusal. The ONE place a ``>=`` "floor"
comparison legitimately survives is the cloud/managed handshake
(:mod:`nexus.db.managed_endpoint`): the client cannot install the managed
service's engine, and the managed deployment legitimately runs ahead of any
given client release between PyPI cuts, so "deployed >= tested-with" is the
right check there — nowhere else.

Prior to nexus-b6qlf this module's value was hand-maintained as TWO
independent constants that could silently drift apart:
``guided_upgrade.REQUIRED_RELEASE_VERSION`` (the native/local floor,
actively bumped alongside RDR work) and ``managed_endpoint.MIN_MANAGED_
RELEASE_VERSION`` (the managed-cloud floor, introduced 2026-06-24 at
``(0, 1, 8)`` and never bumped again). Both currently gate the identical
``release_version`` field on the same ``GET /version`` handshake — there was
never a topology reason for two numbers, only an accident of two modules
independently owning "their" constant. This module unifies both into one
pinned dependency version plus one parser; bumping it once moves the
requirement everywhere — and, since nexus-cfgo9, converges every existing
local install to match rather than merely raising a refusal threshold.

**Leaf module contract**: this file MUST NOT import anything from the
``nexus`` package (stdlib only). Both ``nexus.db.managed_endpoint`` and
``nexus.upgrade_ladder.provisioning`` (the version-pin's home since the
RDR-155 P4b P0e rehome out of ``nexus.migration.guided_upgrade``) import
from here, and those two packages have no dependency relationship with each
other — a leaf module is what lets both import the shared floor without
introducing a ``db`` <-> ``upgrade_ladder`` circular-import risk. Enforced by ``tests/test_engine_version.py::
test_module_is_stdlib_only_leaf`` (AST-walks this file's imports) and by the
release-checklist grep gate over this file for any intra-package import
statement, which must report nothing.
"""
from __future__ import annotations

#: THE engine-service release this conexus build was made and tested
#: against — the one engine dependency, pinned on the dedicated
#: ``release_version`` field of the unauthenticated ``GET /version``
#: handshake (RDR-002 contract; conexus PR #78). NOT ``app_version`` — that
#: field is the JAR's frozen Maven coordinate ``1.0-SNAPSHOT`` and is a
#: structural no-op to gate on (any build clears it).
#:
#: This is a DEPENDENCY VERSION, not a compatibility minimum: every local
#: (native/service-mode) install is expected to converge to exactly this
#: version, via fresh ``nx init`` (which installs it directly) or via
#: convergence on an existing box (:func:`nexus.upgrade_finish.converge_engine`,
#: run automatically post-upgrade and as the ``nx doctor`` backstop). Only
#: the managed-cloud handshake (:mod:`nexus.db.managed_endpoint`) still reads
#: this as a floor (``deployed >= this``), because a client cannot install
#: the cloud's engine and the cloud legitimately runs ahead of any one
#: client release.
#:
#: History: (0,1,5) -> (0,1,8) for nexus-x2g1z (2026-06-24, the managed-cloud
#: probe's introduction). -> (0,1,34) for 6.5.0: the client hard-requires
#: catalog-012 (graph-hop `where` — pre-012 engines silently ignore the key,
#: the H2 version-skew failure class) and catalog-013-1b (pre-1b engines fail
#: boot VALIDATE on tenants with legacy 64-char chash rows — the nexus-1wjmq
#: incident). -> (0,1,39) for nexus-rn3wo.1 (2026-07-12): T1 scratch now
#: defaults to the PG-backed service with no Chroma fallback, and every
#: engine before v0.1.38 has a native-image reflection-registration gap that
#: 500s on every T1 get/search/list (nexus-opr9m) — an engine below this no
#: longer degrades, it silently breaks a hard default. Bump this ONE
#: constant to move the dependency for every client path (native
#: guided-upgrade handoff, the managed-cloud probe, the automated
#: convergence pass, AND — since 2026-07-12 —
#: ``nexus.daemon.binary_install.PINNED_SERVICE_TAG``, the exact tag a fresh
#: local install downloads, which is now DERIVED from this constant rather
#: than independently hand-typed) — there is no second knob to remember.
#:
#: WHEN TO BUMP (refined 2026-07-14, per Hal): not only when the client
#: hard-requires new engine features — ALSO when the engine release carries
#: user-facing FIXES the client release will advertise. For local
#: service-mode installs this dependency/pin is the ONLY fix-delivery
#: vehicle: the engine on a local box moves via PINNED_SERVICE_TAG (fresh
#: installs) or convergence (existing installs — see nexus-cfgo9). A release
#: whose changelog claims an engine-side fix without moving this dependency
#: ships a broken promise to every local install and pins fresh installs to
#: the still-broken engine.
#:
#: -> (0,1,41) for the 2026-07-13 release-gate
#: arc: service-mode remediation consent audit hard-requires the consents
#: table (telemetry-002, v0.1.40+); retention markers + range where-operators
#: hard-require v0.1.41; and conexus declared tags <=0.1.40 invalid rollback
#: targets after the A6 view-era grants changeset (engine-rollback-floor-0141).
#: -> (0,1,42) 2026-07-14: catalog-015 FTS filename-token fix (nexus-8gue1,
#: the GH #1397 search blindness) + indexed_at repair provenance
#: (nexus-p5qk8) live in the engine — the fix-delivery rule above, applied.
#: -> (0,1,44) 2026-07-16: GET /v1/telemetry/tier_writes/query (nexus-59wjj)
#: — the 6.11.0 tier-status / doctor / session-end read parity hard-depends
#: on the route; deployed + cloud-gated 2026-07-16 (recall 12/12, hybrid
#: p95 1920ms < 2376 bound). One-engine-per-release: ship what was tested.
#: -> (0,1,47) 2026-07-18: RDR-186 SQLite retirement hard-depends on the
#: full /v1 trio — /v1/remap (v0.1.45, chash_remap facts + live-membership
#: convergence, nexus-146xx.4/.5), /v1/ladder (v0.1.46, completion ledger,
#: .12), /v1/pipeline (v0.1.47, the streaming-PDF buffer, .16). The client
#: has NO local fallback for any of them (pipeline.db/ladder.db deleted),
#: so a client at this release against an older engine cannot index PDFs
#: or record ladder completions — the floor IS the fix-delivery vehicle.
#: -> (0,1,49) 2026-07-19: the RDR-180 cohort. The client's chash cutover
#: (64-hex producers, bytea serving, guided land-then-transform, rekey rung)
#: hard-depends on the cohort schema (27+1 rdr180 changesets) and the
#: /v1/remap/rekey + staging endpoints; and v0.1.49 carries
#: rdr180-16-analyze-rewritten-tables, the BUG-0148 stale-planner-stats
#: product fix — a boot that applies the ALTER TYPE rewrite un-ANALYZEd
#: degrades sparse-gate hybrid search to zero rows with every health probe
#: green (conexus-xpg7). Deployed + per-query-diff cloud-gated 2026-07-19
#: (parity 104/113 == baseline, recall AC3 12/12, xpg7 probes 3/3 J=1.0).
#: -> (0,1,51) 2026-07-21: the RDR-187 conformance tail. v0.1.50 carries the
#: chash_index DROP migration prerequisites; v0.1.51 delivers the 339xv/
#: kmd5b/b878d fixes (planner blind-spot on just-written rows) and validated
#: every octet CHECK on the conformance arc close ([21020]). Deployed to
#: api.conexus-nexus.com + cloud-gated GREEN 2026-07-21. One-engine-per-
#: release: v0.1.51 is the exact engine this release was tested with.
#: -> (0,1,52) 2026-07-22: RDR-188 server-side rerank. The client's search
#: repoint (P2, rerank fused into the /v1/vectors/* handlers, client
#: Voyage reranker deleted) hard-depends on the engine-side rerank
#: envelope {results, rerank_degraded, rerank_model|rerank_error}; the
#: floor is the fix-delivery vehicle for local service-mode installs.
#: v0.1.52 also carries catalog-016 (TOCTOU dupe backstop; 016-0
#: tombstoned the live 201-dupe class at deploy — 403 rows/276 uris,
#: proportional to the known population — and 016-1's unique index
#: proves no live dupe survived). Deployed to api.conexus-nexus.com +
#: per-query-diff cloud-gated GREEN 2026-07-23Z (parity 106/113 ==
#: baseline with zero per-query regressions, recall AC-3 identical,
#: reranker=rerank-2.5 active with zero degrade events, T2 [21062]).
#: -> (0,1,56) 2026-07-25: ONE-ENGINE-IDENTITY bump, not a feature dependency.
#: v0.1.53-.56 were cut, gated and deployed while this constant sat at
#: (0,1,52), so four tags of engine work reached NO local-mode install —
#: cloud users get whatever conexus deployed, local installs get ONLY what
#: this constant names. Carries: v0.1.53 the P2-J chroma-trio + ingest-cloud
#: deletion (RDR-155 P4b) and the chash-410 recut; v0.1.55 the manifest
#: count guard (nexus-ir6eh, partial-truncation defense), /livez and
#: /version off the pool (nexus-hubc0), /links/orphaned; v0.1.56 the
#: nexus-asaod fix — an RLS row refusal on /import/* is a caller-resolvable
#: 409, not an opaque 500, without leaking that the id exists under another
#: tenant. Gates: --shakeout PASSED, published-artifact --acquire PASSED
#: 11/11 on a bare box (/version == the tag, store/index/search, doctor
#: clean), deployed to api.conexus-nexus.com and cloud-gated GREEN
#: 2026-07-25 (recall@20 12/12 local==cloud, hybrid parity 113/105 zero
#: per-query regressions, p95 1873ms < v0.1.55's 1886ms). Deploy verified
#: independently via `nx service probe` before this bump; record-deploy
#: written [21141]. Bumped AFTER the deploy on purpose — bumping first makes
#: every cloud client refuse the managed service as below-identity (GH #1402
#: inverted). Detection for the gap that let this drift: nexus-6igii.
#: -> (0,1,57) 2026-07-27: the T2/catalog read-correctness cohort. Four engine
#: defects, all of them silent-wrong-answer rather than error, all found while
#: porting the test suite onto the engine substrate (nexus-aqbrk):
#: memory FTS could not find a word INSIDE a dotted title, so every
#: .md-suffixed T2 note was unfindable by title fragment (nexus-22r1f,
#: 73fdd124); memory and catalog search did not fold Latin-1 diacritics, so
#: 'resume' missed 'résumé' where the SQLite baseline matched (c52068bb,
#: 0bd62f93); tombstoned documents stayed visible to 21 catalog LIST reads
#: (nexus-23wlw, 12614bdb); and graph traversal ignored include_heuristic, so
#: the implements-heuristic flood was back on by default (nexus-ybj1b,
#: 12614bdb). The floor IS the fix-delivery vehicle: cloud users already have
#: these, local-mode installs get ONLY what this constant names.
#: Gates: deployed to api.conexus-nexus.com (digest sha256:eeab1cad..., cosign
#: KMS verified at redeploy), STEP-6 GREEN — parity 105/113 BYTE-IDENTICAL to
#: the v0.1.56 baseline with zero per-query regressions, recall AC-3 12/12
#: local==cloud with zero vacuous legs. STEP-6 structurally CANNOT see this
#: release's behaviour change (its legs read chunks_{384,768,1024}; these
#: changesets touch nexus.memory and nexus.catalog_documents), so conexus wrote
#: a separate read-only probe: 11/11 PASS live, including the Latin-1 boundary
#: (Cyrillic 'Тодор' UNCHANGED — the fold is a 1:1 translate() matching FTS5's
#: remove_diacritics=1 exactly, NOT unaccent, which is absent from every
#: shipped PG bundle and over-folds). record-deploy written and verified
#: against the live /version before this bump; relay T2 [21164].
#: NOT in this tag, so do not assume them from the floor: analyze-002
#: (the BUG-0148 ANALYZE invariant, 308522b3) and the staging-4 rollback-split
#: fix (c13d0c84) both landed AFTER the cut.
#: -> (0,1,58) 2026-07-28: the nexus-onjvy write-only-surface cohort, plus the
#: two changesets the v0.1.57 note above flagged as deliberately absent.
#: THREE READ ROUTES for data the engine already wrote and no route returned:
#: GET /v1/telemetry/hook_failures/list (the failure log existed only as
#: /record + /trim, so the thing that surfaces SILENT hook failures could be
#: written and never inspected); POST /v1/taxonomy/assignments/details
#: (similarity / assigned_at / source_collection were written by assign and
#: projected by nothing, so an operator could not ask how confident an
#: assignment was); and /hubs now returns max_last_discover_at,
#: never_discovered_count and is_stale, so detect_hubs(warn_stale=) stops being
#: accepted-and-silently-dropped. No DDL — every column already existed.
#: Also carries analyze-002 (307 changesets now, up from 206), which conexus
#: confirmed working on deploy: both rewritten tables came back FRESH with no
#: hand-run ANALYZE, where v0.1.57 needed one as nexus_admin.
#: A TIMESTAMP WIRE FIX rides along and is worth knowing about: these reads
#: emit UTC ISO-8601 with explicit seconds via each repository's UTC_SECOND
#: formatter. OffsetDateTime.toString() renders in the JVM's LOCAL offset and
#: elides zero seconds, so the same instant crossed as "2026-04-08T17:00-07:00"
#: on one host and "...T00:00:00Z" on another — either property breaks a client
#: that compares these as strings, which the retired SQLite oracle did.
#: Gates: full engine suite 1475/0/0 twice consecutively; CANDIDATE SHAKEOUT
#: PASSED pre-tag (native build + verb matrix + zero 5xx under load); ACQUIRE
#: GATE PASSED 12/12 on the PUBLISHED, cosign-verified bytes; deployed to
#: api.conexus-nexus.com (digest sha256:dea44148..., cosign KMS + spdxjson
#: attestation verified at redeploy). record-deploy written and verified
#: against the live /version before this bump [21219 relay chain].
#: ONE THING NOT ESTABLISHED, so nobody infers it from the floor: v0.1.58's
#: STEP-6 parity moved 105 -> 104 and that is CORPUS DRIFT (+1,514 chunks,
#: +34 documents between captures), NOT this release. An ekn9n topic-boost
#: attribution was floated across the bus and WITHDRAWN by both sides:
#: apply_topic_boost is Python-client-only and absent from the engine, so it
#: cannot execute on the /v1/vectors/* path STEP-6 measures. See nexus-j46lz.
#: ── v0.1.59 (2026-07-31) — the 7.0.0 catalog defect set ──────────────────────
#: Carries nexus-mqd6t (tombstone filters across every manifest-rooted read:
#: chashesForCollection, docsForChashes, getManifest, getManifestMany,
#: resolveChash's doc_id attribution, two PgVectorRepository siblings — plus the
#: non-resurrection rule), nexus-e4gel (chunk_count re-derivation, guarded so an
#: incidental update cannot zero a positive count against an EMPTY manifest —
#: that disagreement is the GH #1371 damage signature reconcile classifies on),
#: nexus-s4e1n (the co_discovered_by link-merge fold), nexus-tz1cx (a real
#: metadata.doc_id lookup route), nexus-ekaxn (alias following on /show and
#: updateDocument) and nexus-jqvzk (the gc_audit surface).
#: nexus-9ssih was deliberately HELD OUT: its 400 would have broken every
#: already-installed client, since nothing client-side caught it. Its client
#: half shipped first (bc175f29-adjacent, a62649ef) and the engine half rides
#: the NEXT tag.
#: SCHEMA: exactly TWO new changesets, catalog-018-1/-2 (orders 517/518),
#: creating nexus.gc_audit + indexes + RLS. 207 -> 209. A NEW table, so no
#: existing table rewritten (no stale-planner-stats exposure) and no executed
#: changeset mutated (no Liquibase checksum risk) — conexus called it the safest
#: deploy shape they have taken; rollback to 0.1.58 is a plain image revert.
#: Gates: engine suite 1517/0; deployed to api.conexus-nexus.com (digest
#: sha256:ba7a0a18..., cosign KMS + spdxjson attestation verified, on-host
#: cosign verify PASS at redeploy); STEP-6 parity BYTE-IDENTICAL to the v0.1.58
#: baseline (113 evaluated / 104 passed / p50_jaccard 1.0, zero per-query
#: regressions), recall AC-3 12/12 local == cloud with zero vacuous legs,
#: latency margins the widest recorded, corpus drift NONE (41 collections,
#: drifted=false — the check built after the v0.1.58 mis-attribution, running
#: live for the first time). Relay [21293].
#: AND THE ONE THAT MATTERS MOST: nexus-bwulw's CLOUD CLIENT-PATH GATE, written
#: as EXPECTED RED, now PASSES all four legs from a real cloud-mode box against
#: the live public edge — /version fields come through (voyage threshold gating
#: ON, dimension-orphan tooling live), /health honors the ez5.1 contract for
#: bearers, the embedding_mode probe resolves, the read path round-trips.
#: conexus's own STEP-6 probes the engine DIRECTLY and structurally cannot see
#: the client path; it was green throughout the period those three features were
#: dead on arrival for cloud boxes.
#: HONEST LIMIT on that evidence, as reported: their run's exit code was
#: swallowed by a shell redirect, so the PASS is the script's literal sentinel
#: line rather than a captured 0. The script defines them as equivalent; the
#: numeric code was not verified and is not being claimed.
#:
#: ── v0.1.60 (2026-08-01) ──────────────────────────────────────────────────
#: THAT HONEST LIMIT IS NOW RESOLVED: conexus reports the client-path gate at
#: TRUE EXIT 0, all four legs, on this deploy. The caveat above stands as the
#: record of what v0.1.59's evidence actually was; it no longer applies.
#: CONTENT — ten service/ commits, and TWO of them were P0s found by REVIEW,
#: not by CI, both in the same file within one week:
#:   nexus-v6za0  rename onto a POPULATED supersede tombstone silently merged
#:                two collections across two vector spaces. Third attempt at
#:                one guard; liveness and identity were both proxies for the
#:                property that mattered, and both shipped or nearly shipped
#:                behind green suites. It now MEASURES emptiness.
#:   nexus-upg3s  that fix's OWN regression — converging by identity blanked
#:                repo_root/repo_hash/description when the payload omitted
#:                them. repo_root anchors deriveSourceUri, so it re-tumbles
#:                already-registered files (the nexus-3e4s class). 24 green
#:                tests missed it: the fixture created its owner WITHOUT the
#:                fields the bug destroyed.
#:   nexus-kjjab  a rotated NX_SERVICE_TOKEN raised an unhandled 23505 on the
#:                AUTH BOOTSTRAP path and hard-aborted boot, HTTP never
#:                binding. Plus the nexus-0ehwe arbiter class (pbawi/jq53b/
#:                z3ssg) and the rename/supersede chain.
#: SCHEMA: boot Liquibase applied 5 changesets, ALL GRANT-CLASS — no table
#: rewritten, so the RDR-180 stale-planner-stats trap did not apply.
#: Gates: native build trip-wire GREEN pre-tag (this set adds four new classes,
#: and GraalVM reachability fails only in the release build, i.e. AFTER the
#: tag); local full mvn suite on a tree verified BYTE-IDENTICAL to the tag
#: target; STEP-6 exit 0 with parity 104/113 IDENTICAL to the v0.1.59 baseline
#: and ZERO per-query jaccard movement; recall 12/12 local == cloud, no vacuous
#: legs; hybrid p95 1950.8ms against a 2376ms bound.
#: Deployed digest sha256:2b97cdd7...; live /version independently confirmed
#: UNAUTHENTICATED from this box (release_version 0.1.60, embedding_mode
#: voyage) — i.e. client-visibly, not merely engine-direct. Relay [21320],
#: reply [21321].
#: NOT EXERCISED: no token rotation was performed on this deploy, so kjjab's
#: ordering hazard was not tested in production. Rotation is safe from here
#: because the host now runs 0.1.60; it was NOT safe before it.
#:
#: -> (0,1,62) 2026-08-02 (nexus-koms3): engine-service-v0.1.62 deployed +
#: cloud-gated (STEP-6 full green, nexus-bwulw client-path gate TRUE EXIT 0
#: both sides, sweep clean checked=65 healed=0 — nexus-0ehwe closing
#: evidence, T2 [21359]). Deploy-before-floor-bump satisfied;
#: check_engine_release_floor exits clean, no paired-mode ack needed this
#: once. This bump also flips the nexus-308ph smoke-leg discriminator test
#: (tests/test_engine_version.py TestSmokeLegDiscriminatorDoesNotOutliveIts
#: Power) from its pre-fence green to requiring build_ref in
#: tests/e2e/local-service-gate.sh — landed in the same change as this bump.
#:
#: -> (0,1,65) 2026-08-04 (7.2.0 paired release): engine-service-v0.1.63
#: (tagged @7e3e8f55; carries dcf77fb7 tombstone filter + purge-trash route,
#: 897d5c29 store-get engine half, c24eac96 register created-vs-matched),
#: v0.1.64 (@9b3c89ad, purge-trash interval-parity fix —
#: production re-execute purged 61/61, census 0), and v0.1.65 (@17721b49,
#: dead-set liveness predicates — live EXPLAIN on the real tenant: 153ms ->
#: 0.7ms per hybrid query, ~200x; get/list 27ms fixed tax removed) were each
#: published + acquire-gated + DEPLOYED + edge-gated with record-deploy
#: written during the 2026-08-03/04 session (session-4 handoff). Cloud is
#: serving 0.1.65, so this bump is deploy-first (strictly safer than
#: deploy-at-tag-push): check_engine_release_floor needed no --paired-deploy
#: flag, the pin-currency red was the only gate failure. The client halves
#: (purge-trash + store-get verbs) ship in 7.2.0 alongside this pin.
#: -> (0,1,67) 2026-08-07 (7.3.0 release): engine-service-v0.1.66
#: (tagged @1afef1dc; carries f55435eb begin-many index-run fence route
#: [vw594 F1], dbd2cb46 chash-conformance report route [du2dw],
#: 355372e8 owner deactivate/reactivate [cw262], a155de19 nx_answer_runs
#: query [eho3u]) and v0.1.67 (@f96f75f0; 12-way parallel CCE embed
#: fan-out with bit-identical vectors + Equal-Jitter retries [9okyk],
#: EmbedderRouter/Main shutdown-lifecycle fixes) were each published +
#: acquire-gated + DEPLOYED + edge-gated with record-deploy written
#: (conexus relays T2 [21504]/[21576]: step-6 exit 0, client-path 4/4
#: legs). Cloud is serving 0.1.67, so this bump is deploy-first; the
#: client halves (owners --census/--execute, answer-runs, manifest-verify
#: --list, chash-conformance doctor check, CLI store-path fencing) ship
#: in 7.3.0 alongside this pin. This bump also retires the nexus-8hpad
#: fresh-install-mvv ALLOWLIST_REGEX entries (both engine halves now live
#: at the pinned floor) — enforced by
#: Test8hpadAllowlistDoesNotOutliveItsTrigger.
#: -> (0,1,68) 2026-08-07 (7.4.0 paired release): engine-service-v0.1.68
#: (nexus-lns3o engine half, dc87dd3c: POST
#: /v1/taxonomy/assignments/assign_from_chashes — server-side
#: compute-and-persist topic assignment from just-upserted chunk chashes,
#: eliminating the client's per-flush ~3MB embedding re-download). Published
#: + acquire-gated + deployed + edge-gated ahead of this bump (paired-release
#: choreography: engine tag cut first, client floor bump + route switch ride
#: the SAME client release, deploy fires at client-tag push). The client
#: half (nexus-yu9w5) switches taxonomy_assign_batch_hook to the route and
#: deletes the client-side compute_assignments/persist_assignments dance the
#: route replaces for THIS call site — no fallback, an engine below this
#: floor 404s and the hook fails loud via the RDR-172 tripwire.
#: BUMPED TO (0, 1, 71) — v0.1.70 is a SKIPPED version. It was cut,
#: published and fully gated, but a defect found after the cut
#: (nexus-syfes: gc_quarantine_orphans registered the quarantine sibling
#: even on a zero-orphan pass, leaving a permanently-orphaned
#: catalog_collections projection row that failed the release shakedown's
#: collections-drift gate) meant no release ever pinned it. catalog-024
#: fixes it via CREATE OR REPLACE over the untouched catalog-023.
#: v0.1.71 gates on this tree: engine suite 1974/0/0 (1 skipped),
#: run.sh --shakeout CANDIDATE SHAKEOUT PASSED, and
#: run.sh --acquire ACQUIRE GATE PASSED against the published bytes.
#: BUMPED TO (0, 1, 83) — conexus 7.12.0, paired release (2026-08-19). The
#: engine half of RDR-195 (nexus-kmtlp: token-aware Voyage sub-batch
#: planner, typed TOO_MANY_TOKENS_IN_BATCH -> adaptive halving, 422 with
#: structured detail instead of a bare 500, per-sub-request instrumentation)
#: plus grants-nexus-diag.xml. Gates on the tagged tree 119f6441b: engine
#: suite 2151/0/0, run.sh --shakeout CANDIDATE SHAKEOUT PASSED, run.sh
#: --candidate-migration REHEARSAL PASSED (floor v0.1.82 populated store,
#: delta=1, invariants exact), the published-client write leg PASSED (7.11.0
#: client), RDR-195 MVV PASSED (laravel/framework, 0 TOO_MANY_TOKENS, 0 429).
#: The client half (byte-aware upsert paging, 422 detail surfaced) rides THIS
#: release; an engine below this floor answers the oversize case with a
#: bare 500, which is the defect this release fixes.
#: BUMPED TO (0, 1, 84) — conexus 7.13.0, paired release (2026-08-20). The
#: engine half of RDR-194 (nexus-tk070: the full FK-census arc, 11
#: changesets — taxonomy-014 tenant-scoped FK repoints + topics UNIQUE,
#: migration-002 DROP of dead migration_jobs, memory-003/plans-003
#: ttl -> ttl_days + CHECK + boundary-400, telemetry-006 frecency
#: 0=permanent retired, fk-005 deliberately-loose-edge comments). Gates on
#: the tagged tree d385a373c: engine suite 2193/0/0 (tree-identity with the
#: mvn-green p6b commit), --shakeout CANDIDATE SHAKEOUT PASSED,
#: --candidate-migration PASSED (floor v0.1.83 populated store, delta=11,
#: invariants EXACT), the published-client write leg PASSED (7.12.0 client),
#: post-publish --acquire PASSED. DEPLOYED and cloud-gated 2026-08-20
#: BEFORE this release cut (STEP-6 PASS first-run zero advisories; every
#: migration NOTICE exact-matched the cc5/cc6 measured populations;
#: cloud-count-3 deploy-window verify ZERO). The client halves (memory_put
#: ttl contract, frecency $gt:0 predicate + write-path rejection) ride THIS
#: release per the wire-contract ledger entries f2d979113/6a7ff9915; an
#: engine below this floor lacks the ttl_days schema those clients bind.
#: Schema note: v0.1.84's renames are forward-only — a v0.1.83 image cannot
#: write against the walked schema.
#: ->(0,1,91) 2026-08-30 for 7.24.0 (nexus-zu9ln, paired): hygiene-001-not-null
#: (13 changesets: identity columns NOT NULL, orphan aspect rows and dead plans
#: deleted at the walk, plan_ttl_sweep) + nexus-4tosp stall events. NOT
#: additive: the engine 400s a blank doc_id at aspects upsert/enqueue, 409s a
#: NULL plan verb, and the aspects census route is gone; this client raises
#: before the wire and no longer has the census verb. v0.1.90 was burned on a
#: stale native-smoke.sh probe and ships to nobody. PITR fork-walk CLEAN,
#: every NOTICE count matched; --acquire PASSED on the published bytes.
#: ->(0,1,92) 2026-08-31 for 7.25.0 (nexus-ogccs, paired, all-[additive]):
#: OnnxModelPaths resolves the ONNX model root NX_ONNX_MODEL_DIR -> HOME ->
#: passwd user.home and the supervisor pins the root in the spawn env, so a
#: HOME-override box no longer green-inits then crashes the engine; plus
#: truthful schema_migration_complete counts (nexus-x0s52:
#: new_changesets/reexecuted_changesets/pending_at_start; applied_changesets
#: deliberately gone). Zero Liquibase changesets in the delta — no fork walk;
#: the [additive] ledger entry authorizes deploying BEFORE the client tag.
#: ->(0,1,94) 2026-09-02 for 7.27.0 (paired, all-[additive]); succeeds the
#: (0,1,93) pin that shipped with 7.26.0. Payload: VoyageRetryLoop
#: consolidation carrying the nexus-4ktfm ef_search floor and nexus-99r7y
#: request-scoped 429 budget semantics (nexus-1vpal), telemetry `since`
#: strict parsing — a malformed filter now 400s instead of degrading to a
#: silent `since now()` empty set (nexus-spbay), and the engine half of the
#: opt-in any-lexeme plan-search fallback (nexus-vi8fp). Zero Liquibase
#: changesets in the delta, so no PITR fork walk; both wire-ledger entries
#: lead with [additive], so the engine was tagged, deployed and cloud-gated
#: GREEN before this client tag (nexus-1emxn choreography (a)) — no refusal
#: window can open.
#: ->(0,1,95) 2026-09-03: fix-delivery rule — the engine carries the
#: topics.doc_count trigger lock-mode fix (nexus-6n51g: FOR NO KEY UPDATE
#: instead of FOR UPDATE, closing the deadlock that exhausted the
#: DeadlockRetry belt in production on 2026-09-02 with 14 HTTP 500s on
#: assign_from_chashes) and AWT out of the native image (nexus-223oj).
#: Local-mode installs receive engine fixes ONLY via this pin, so a
#: production deadlock fix moves the floor. Deployed and cloud-gated
#: BEFORE this bump: redeploy Success 01:53:49Z, STEP-6 green
#: (gate-report-20260903T021408Z-v011.json, parity 113/113 zero movement),
#: cloud-client-path gate 4/4, and the fix verified in production by the
#: forced-precondition probe going 20/20 40P01 on v0.1.94 -> 0/20 on
#: v0.1.95. One Liquibase changeset pair, so the PITR fork walk WAS run
#: (fork census == live census row-for-row) rather than skipped.
#: ->(0,1,108) 2026-09-07: paired with conexus 7.36.0. The engine delta over
#: v0.1.107 is additive only: POST /v1/catalog/restore and GET
#: /v1/catalog/trash (nexus-dkymw), the t3 gc alive-set keeping tombstoned
#: documents' chunks until purge_trash reclaims the row (nexus-dkymw,
#: superseding nexus-mqd6t for that one read), the opt-in
#: tombstone_protected_count field on /manifest/chashes (nexus-zewg3), and
#: the schema-qualified SET CONSTRAINTS in deferManifestChunkFk (nexus-cbo4a,
#: surfaced by deleting every role-level search_path in the test tree). No
#: Liquibase changesets in the delta, so no PITR fork walk; the one wire-ledger
#: entry leads with [additive], so the engine is deployed before this client
#: tag (nexus-1emxn choreography (a)). Local-mode installs get the restore
#: verb and the tombstone protection ONLY through this pin.
#: ->(0,1,114) 2026-09-11: paired with conexus 7.41.0 (RDR-205 tuple space).
#: The engine delta over v0.1.113 is additive only: the `/v1/tuples` route
#: family (`out`, `rd`, `rdp`, `in`, `inp`, `ack`, `nack`, `registry`,
#: `subspace_list`, `subspace_stats`), its own tables (`nexus.tuples`,
#: `nexus.tuple_claim_log`, `nexus.tuple_tenants`), and a second scheduled
#: sweep task. No existing route, request field or response field changed
#: shape. Two Liquibase changesets (tuples-001-baseline.xml,
#: tuples-002-sweep-indexes.xml; seven changesets total), so the PITR fork
#: walk WAS run (437->444, delta 7, live boot identical). The wire-ledger
#: entry (`36ab3504d`, bead nexus-em75s.14) leads with [additive], so the
#: engine was tagged (a2801dfc9), deployed and cloud-gated GREEN BEFORE
#: this client tag (nexus-1emxn choreography (a)): live 2026-09-11 01:47Z,
#: STEP-6 gate-report-20260911T014803Z-v011.json exit 0 (parity 113/113,
#: recall@20 12/12, hybrid p95 1753ms/bound 2646, search p95 781ms/bound
#: 969), cloud-client-path-gate green including the new tuple-space leg.
#: Local-mode installs get the tuple-space route ONLY through this pin.
#: ->(0,1,116) 2026-09-12: paired with conexus 7.43.0 (RDR-169 reference-only
#: chunks). The engine delta over v0.1.115 is additive only: two NEW routes
#: (`POST /v1/vectors/upsert-reference-only`, `POST /v1/vectors/resolve`) and
#: a `retention` output column appended to all 21 search + combined-query
#: functions. No existing route, request field or response field changed
#: shape, so an older client never sees the new field. (The engine also maps
#: every search row BY NAME rather than positionally, which is what keeps a
#: Postgres backend orphaned by a container swap from reading the re-created
#: functions wrongly -- the only cross-version concurrency this deployment
#: actually has, since the swap removes the old container before the new one
#: migrates and binds.) Five Liquibase changesets (vectors-014-1,
#: vectors-014-2, vectors-015-1, vectors-016-1, vectors-016-2), so the PITR
#: fork walk WAS run against production: 445->450, delta 5 exact, zero rows
#: moved (chunks 439,851 before and after), pg_relation_size identical, the
#: biconditional CHECK convalidated. The biconditional was deliberately split
#: into ADD CONSTRAINT ... NOT VALID plus a guarded VALIDATE so the walk never
#: took ACCESS EXCLUSIVE for a full scan of 440k rows. All three wire-ledger
#: entries (nexus-zw2em, nexus-4k1vz, nexus-aphki) lead with [additive], so
#: the engine was tagged, deployed and cloud-gated BEFORE this client tag
#: (nexus-1emxn choreography (a)). Local-mode installs get the reference-only
#: retention model and the resolve route ONLY through this pin.
#: ->(0,1,117) 2026-09-13: paired with conexus 7.44.0 (RDR-206 claim renewal
#: and reply-in-ack; nexus-904y8 /version uptime fields). Engine delta over
#: v0.1.116 is additive only: one NEW route (`POST /v1/tuples/renew`), an
#: optional `reply` object on `/v1/tuples/ack` with `reply_id` on every ack
#: response, and two `/version` fields the managed edge trims. No Liquibase
#: changeset (the cloud walk replayed only runAlways changesets, 450 before
#: and after). Both wire-ledger entries (nexus-904y8, nexus-h61dl.12) lead with
#: [additive], so the engine was tagged (2a56d164f), --acquire gated and
#: deployed with STEP-6 green (gate-report-20260913T015915Z-v011.json) BEFORE
#: this client tag (nexus-1emxn choreography (a)); cloud-client-path-gate leg H
#: probed renew and ack-with-reply through the edge, 7/7. Local-mode installs
#: get renew and reply-in-ack ONLY through this pin.
#: ->(0,1,118) 2026-09-14: paired with conexus 7.45.0 (RDR-205 amendment:
#: tuple size limits, nexus-r7xao; acked tuple bodies cleared, nexus-8zoyp;
#: optional commit/t2_ref/verify ledger dims, nexus-d9k5h). NOT additive: the
#: engine now refuses a tuple body over 4096 bytes and oversized keys, dims,
#: subspaces and identifiers with the new TooLarge (413), so the deploy relay
#: was ARMED with conexus before this client tag
#: (nexus-1emxn choreography
#: (b)). Five new changesets (tuples-003-1..4, tuples-004-1); the PITR fork
#: walk ran those 5 plus the 12 runAlways changesets. The engine logs
#: reexecuted_changesets=25 on that walk because production carries 13
#: historical duplicate changelog rows (nexus-jl08t, fixed after this tag).
#: Local-mode installs get the size limits ONLY through this pin.
#: ->(0,1,119) 2026-09-14: RDR-208 Phase 1 engine half (nexus-galkv.17), rides
#: the R2 client release carrying RDR-208 Phase 2. Payload since v0.1.118:
#: nexus-4a8pn, nexus-jl08t (schema_changeset_count now counts DISTINCT
#: changeset identities rather than raw rows — the production-duplicate-row
#: fix the v0.1.118 note above named as pending), nexus-f7dwp (the mechanized
#: DATA EFFECT lint backfill — every existing data-effecting changeset now
#: carries a checksum-neutral DATA EFFECT comment line, catalog-002-hygiene.xml
#: included), nexus-y4dmz, nexus-ky9ps (vectors-017 collection-scoped
#: tombstone filter). Both wire-ledger entries lead with [additive] (dd0a5f92b),
#: so the deploy fired BEFORE this client tag (nexus-1emxn choreography (a)) —
#: tagged b013eddc635e, LIVE 2026-09-14T17:44:03Z (digest
#: sha256:faf3c24d9f39..., cosign+attest verified), STEP-6/PITR-fork-walk
#: green. Five new changesets (taxonomy-017-1/-2, vectors-017-1/-2/-3); no
#: data-effecting changesets in this delta. Local-mode installs get the
#: schema_changeset_count fix and the collection-scoped tombstone filter
#: ONLY through this pin. Ship record: T2
#: nexus/engine-service-v0.1.119-ship-2026-09-14.
#: ->(0,1,120) 2026-09-15: RDR-207 Phase 1 engine half (nexus-l3yuc.1 to .5),
#: paired with conexus 7.47.0, which carries RDR-207 Phases 2 and 3. memory-004
#: adds quarantined_at and rolled_up_at to nexus.memory and the
#: nexus.memory_summaries table; POST /v1/memory/expire quarantines instead of
#: deleting (deleted_ids stays, always empty; quarantined_ids added), and the
#: reap, restore, quarantined and summaries routes are new. Both wire-ledger
#: entries lead with [additive], so the deploy fired BEFORE this client tag
#: (nexus-1emxn choreography (a)): tagged a9551ee21292, deployed 2026-09-15
#: with the tracker recorded by conexus (gate report 20260915T115535Z). Three
#: new changesets (memory-004-1..3); no data-effecting changesets in this delta
#: (scripts/list_data_effects.py). Local-mode installs get
#: quarantine-instead-of-delete ONLY through this pin.
#:
#: 7.49.0 pairs with engine-service-v0.1.125 (tagged d0af27152, engine tree
#: 33ac72e02): the taxonomy assign transaction is bounded in statement time
#: and lock wait with one lock-timeout retry (nexus-r0vkh), the bounded
#: quarantine sweep's statement bound is set Java-side and the route refuses
#: a present non-positive row_limit (nexus-a6mon review fixes). The three
#: tags between (v0.1.122 re-home, v0.1.123 resolver predicate, v0.1.124
#: bounded sweep with changeset catalog-037-1) ride along; no /version field
#: changed. The one both-halves commit (33ac72e02) is [additive], so the
#: engine deployed BEFORE this client tag (nexus-1emxn choreography (a)).
#:
#: 7.50.0 pairs with engine-service-v0.1.126 (tagged 636fc5591, engine tree
#: 169388ec9): both collection-list routes take a validated exact-match
#: lifecycle_state filter, default unchanged (nexus-bc7ps engine half). No
#: changeset, no /version field change. The one both-halves commit is
#: [additive], so the engine deployed BEFORE this client tag again.
#:
#: 7.51.0 pairs with engine-service-v0.1.127 (tagged 2026-09-17 12:11Z on
#: 51097d1b2, release run 35219690479 promoted 12:40:25Z with 21 assets):
#: RDR-211 tuple templates (board/queue/lock), the release claim operation
#: (POST /v1/tuples/release), park-slot stats (GET /v1/tuples/park_stats),
#: multiplexed wait (POST /v1/tuples/wait), and the MaxLiveRowsExceeded 429
#: typed error on POST /v1/tuples/out (epic nexus-rplay, beads
#: nexus-rplay.2/.3/.4/.5/.6/.7). All four wire-ledger entries lead with
#: [additive], so the engine deployed 12:46:32Z BEFORE this client tag, edge
#: live from 12:47:07Z (STEP-6 gate report
#: gate-report-20260917T124809Z-v011.json green, recall 12/12, parity pass).
#:
#: 7.52.0 pairs with engine-service-v0.1.128 (tagged 2026-09-17 on 95b69ef60):
#: the announce-stamp extension to POST /v1/tuples/wait (nexus-vsipz, RDR-213
#: engine half, changeset tuples-006-announce-columns) and
#: PipelineRepository.clearOrphanWal's same-transaction counter zeroing
#: (nexus-33q80, no changeset). Both wire-ledger entries lead with
#: [additive], so the engine deploys BEFORE this client tag (nexus-1emxn
#: choreography (a)).
#:
#: 7.64.0 pairs with engine-service-v0.1.137 (tagged 2026-09-28 on 896b11b61):
#: RDR-192 Step 5 live(c) reads (nexus-wbfpw.10, NOT additive: old clients
#: lose sight of unowned chunks, so the deploy is armed with conexus and
#: flips only after this client tag, the live(c) census and the gate-xr789
#: re-seed), catalog-040 aspects_enabled (nexus-l46pu), catalog-041 bulk
#: file_path lookup (nexus-1vc0n), catalog-042/043 bounded and live-safe
#: restore (nexus-e8h5x, nexus-brxnp), the raced-embed counter (nexus-ulrjq).
#: v0.1.135 and v0.1.136 were tagged on the way and never deploy.
#:
#: 7.65.0 pairs with engine-service-v0.1.138 (tagged 2026-09-28 on 2f5859bb5):
#: GET /v1/memory/list takes a limit and reports matching_total, so the
#: SubagentStart T2 prefix scan lists only the rows it renders (nexus-xn9ut).
#: No changeset. The wire ledger carries no Unshipped entry and the change is
#: additive, so the engine deploys BEFORE this client tag (nexus-1emxn
#: choreography (a)).
#:
#: 7.66.0 pairs with engine-service-v0.1.140 (tagged 2026-09-29 on 3cb2fcf5e):
#: rename carries the new name's owner and rewrites notes' chroma:// URIs
#: (nexus-sis0m.3), rename tombstones leave both routing views (nexus-4w07i),
#: POST /v1/catalog/manifest/chash_positions (nexus-opxwd), and the mac-arm64
#: binary pinned to minos 14.0 (nexus-280ei). v0.1.139 (37a27d340) differs
#: only by lacking that pin and was never published: its mac leg linked minos
#: 27.0 on hellmini and the ABI gate refused it. No changeset; all three wire
#: entries are additive, so the engine deploys BEFORE this client tag.
#:
#: 7.69.0 pairs with engine-service-v0.1.145 (tagged 2026-10-03 on adfd8386d):
#: collection delete takes the origin's quarantine rows with it and rename
#: retags them, keep_quarantine on reindex, audited quarantine-* delete
#: (nexus-wbfpw.71, producer half of nexus-wbfpw.68), the reaper's backfill
#: gate passes an empty tenant and reaper.last_pass gains tenants_empty
#: (nexus-wbfpw.73). It also carries v0.1.144 (tagged 2026-10-02 on
#: 0b577b989, deployed to the cloud on its own): manifest-write deadlock
#: retry (nexus-wbfpw.66), reaper_pass_failed on a tenant-list failure
#: (nexus-wbfpw.67), the reaper's per-origin count (nexus-wbfpw.53) and the
#: test-only engine half of nexus-wbfpw.58. No changeset; all three wire
#: entries are [additive], so the engine deploys BEFORE this client tag
#: (nexus-1emxn choreography (a)). 7.67.0 and 7.68.0 paired with
#: v0.1.142 and v0.1.143 and added no line here.
#:
#: 7.71.0 pairs with engine-service-v0.1.146 (tagged 2026-10-04 on
#: 2b85b3357, deployed 19:02Z): vectors-027 route-level fraction floor on
#: gc/quarantine-orphans (nexus-wbfpw.52), vectors-028 the reaper also
#: expires client-moved knowledge quarantine (nexus-wbfpw.75), vectors-029
#: the hybrid text-gate probe reaches the GIN indexes under FORCE RLS behind
#: a guarded owner-read policy, the boot isolation check and
#: /v1/status chunks_tenant_isolation_intact (nexus-wbfpw.48). All wire
#: entries [additive]; the engine deployed BEFORE this client tag.
#:
#: 7.72.0 pairs with engine-service-v0.1.149 (tagged 2026-10-06 on
#: bd11d1cd3), the first engine with windows-x64 engine and PG bundle
#: assets (RDR-224, nexus-f9bgu.42/.43). Since v0.1.147: the cardinality
#: router (nexus-tu8wp.6), the PG socket read bound (nexus-u9zkn), the
#: OrtInitGate break and ORT temp sweep (nexus-f9bgu.8/.11). No
#: changesets; the engine deploys BEFORE this client tag.
#:
#: 7.73.0 pairs with engine-service-v0.1.150 (tagged 2026-10-07 on
#: c857a33e1), the RDR-225 engine: nexus.chunks and nexus.taxonomy_centroids
#: partitioned by embedding model then tenant (vectors-030-1, one
#: transaction, irreversible on a local install) and the model and tenant
#: predicates in every search family (vectors-031) (nexus-3wh8d). All seven
#: wire entries are [additive]; the engine deploys BEFORE this client tag.
#:
#: 7.74.0 pairs with engine-service-v0.1.151 (tagged 2026-10-07 on
#: da58bf11a): the default hnsw.ef_search serving floor rises from 200 to
#: 600 so recall holds on the RDR-225 per-leaf HNSW graphs (nexus-3wh8d.31).
#: No changesets, no wire entries; deployed and gated in the cloud
#: (2026-10-07 21:59Z) BEFORE this client tag.
#:
#: 7.74.2 pairs with engine-service-v0.1.152 (tagged 2026-10-08 on
#: fab8c8337), the search-latency engine: search-per-collection returns
#: vectors on request (nexus-92q1p), gzip responses (nexus-tjyzn), a
#: set-based collection_vector_stats and a catalog-only routing listing
#: (vectors-032-1, nexus-mz9jv), an index-probe listCollections
#: (nexus-41sfa) and batched arm settings (nexus-wym0l). All four wire
#: entries are [additive]; the engine deploys BEFORE this client tag.
#:
#: 7.75.0 pairs with engine-service-v0.1.154 (tagged 2026-10-08), which skips the
#: never-pinned v0.1.153 (fan-out at max(1, pool-2), measured no faster in the cloud
#: and reverted in v0.1.154). v0.1.154 carries the optional `rerank_max_candidates`
#: field (nexus-92q1p), length-grouped local bge embedding (nexus-qlveu) and the
#: fan-out defaults back at max(1, pool/2). All wire entries are [additive]; the
#: engine deploys BEFORE this client tag.
#:
#: 7.76.0 pairs with engine-service-v0.1.156 (tagged 2026-10-09 on f391a1a6c,
#: deployed and gated 11:05Z), which skips v0.1.155 (router default T=60000,
#: measured ~1 s slower live and superseded). v0.1.156 carries the optional
#: `content_chars` field (nexus-tao37), the cardinality router default 30000
#: (nexus-nqsa7), stale changelog-lock recovery (nexus-8sph2) and the per-arm
#: phase log (RDR-226 Phase 0). The one wire entry is [additive]; the engine
#: deploys BEFORE this client tag.
#:
#: 7.77.0 pairs with engine-service-v0.1.159 (tagged 2026-10-10 on abc96883c,
#: deployed and gated 17:34Z), which skips v0.1.157 and v0.1.158: both were
#: deployed to the managed service and never pinned. v0.1.159 carries RDR-227
#: (ef_search 1000 for a single collection with no index of its own, from
#: v0.1.157; per-collection partial HNSW indexes with their builder, reconciler
#: and the `per_collection_indexes` status object, from v0.1.158), the batched
#: `POST /v1/taxonomy/topics/by_ids` route (nexus-w032x) and the cardinality
#: router default 20000 (nexus-43ulx.35). No changeset. Both wire entries are
#: [additive]; the engine deploys BEFORE this client tag.
#:
#: 7.77.1 pairs with engine-service-v0.1.160 (tagged 2026-10-11 on c0697df9a).
#: v0.1.160 carries three fixes: a stop that arrives during a model load
#: outlasting the stop wait leaves through libc `_exit` instead of crashing
#: (nexus-y6aj0), ONNX intra-op threads follow a CPU limit (nexus-qe5y2), and
#: a response sent with a large request body unread says `Connection: close`
#: (nexus-632u4). No changeset, no wire entry, no new `/version` field.
#:
#: 7.83.0 pairs with engine-service-v0.1.162 (tagged on 47e23a841). No client
#: release pinned v0.1.161 (cloud ran it), so local installs move from v0.1.160
#: (which already carried the RDR-225 walk, vectors-030 to -032) and apply
#: vectors-033 to vectors-036: the request ledger (RDR-222), leaf autovacuum,
#: the bounded quarantine expiry and the drop of the retired pre-walk tables
#: (IRREVERSIBLE). The
#: store-put route answers 410 (nexus-nt76j, the one [not-additive] wire
#: entry), so the engine deploys paired with this client tag.
#:
#: 7.85.0 pairs with engine-service-v0.1.164 (tagged 2026-10-23 on 80612cd9f,
#: deployed and gated 10:32Z, before this client tag: every wire entry is
#: [additive], nexus-avjrb on conexus's rename census). v0.1.164 carries the
#: RDR-210 Phase 6 re-embed engine (job tables vectors-037, runner, control,
#: plan and status routes, cutover), the engine plan/start refusing a target
#: model it cannot serve (nexus-q6t89), the rename without the cross_model
#: branch (nexus-avjrb) and memory-005-1 (a partial index on nexus.memory).
#:
#: 7.90.0 pairs with engine-service-v0.1.171 (tagged 2026-10-30 on a8566dce3,
#: published with 36 assets, --acquire PASSED; deployed to the managed service
#: before this client tag, every wire entry being [additive]; cut bead
#: nexus-rd7ba). The pin moves two engine tags: v0.1.170 (b45e2b543, deployed
#: 2026-10-30 08:40Z, cut bead nexus-dxxwt) adds the reads the RDR-235 default
#: (NX_ASPECT_QUEUE=tuples, nexus-lnwn1) depends on: the read-only
#: ``GET /v1/aspects/queue/list_waiting`` (6a75d1a03, the read the
#: ``aspect-queue-tuples`` rung moved the table's waiting rows with; a 404 on an
#: older engine, where the rung reported not applicable; the route and the rung
#: are both retired, nexus-hbnml, and the engine drains a kept table itself) and the census
#: ``delayed`` and ``oldest_claimable_created_at`` keys (7470725e0, the doctor
#: stall signal for the ``aspects`` queue). v0.1.171 adds the RDR-236 Phase 3
#: manifest_search path (a positive ``where`` on manifest-answered keys runs
#: inside the search, nexus-p89h4, nexus-6pfgb.25/.39) and RDR-232's
#: ``chash_allow`` document confinement on the vector search routes
#: (nexus-jypmj). No data-effecting changeset (vectors-040/041 replace
#: functions with rollback blocks). The pin rises so a local install converges
#: to an engine that answers all of these.
#:
#: 7.94.0 pairs with engine-service-v0.1.175 (tagged 2026-11-02 on 05afaab5f,
#: published with 36 assets, --acquire PASSED; cut bead nexus-wgj5h). It
#: carries the T1 engine half (session-idle sweep, the agent_dispatches
#: routes and table, telemetry-018), RDR-239's additive registry doc and
#: census template fields, and the GatedTokenizer shutdown fix
#: (nexus-89lp5). The pin rises so a local install converges to it.
#: 0.1.178 (conexus 7.95.0, nexus-b6h2q): pairs with engine-service-v0.1.178
#: (tagged on 8096a1451), which carries the engine halves this release's client
#: halves need: RDR-238 Phase 1's replace-quarantine (0.1.176), the rename
#: model-token 409 (nexus-ucagi), the claim-first aspects fence (nexus-eyynd), the
#: PG17 / BYPASSRLS boot refusals (0.1.177), and the section-label fillable count
#: (nexus-l4hds), the chunk-keys admin routes (nexus-6pfgb.43) and the
#: quarantine-restore chunk-key filter (nexus-l003p).
#: 0.1.179 (conexus 7.95.1): pairs with engine-service-v0.1.179 (tagged
#: 2026-11-05 on 1986726b9). Text-only engine changes since v0.1.178: the
#: re-embed refusal's restart remedy (nexus-pplwc), the PG17 / BYPASSRLS / pooler
#: boot-refusal messages, the grants-004 RAISE text and the tuple templates' doc
#: links (nexus-z7ddd). No wire change; the pin rises so the release's source
#: tree and its pinned engine tag agree.
#: 0.1.180 (conexus 7.96.0): pairs with engine-service-v0.1.180. It carries the
#: engine halves of RDR-243 Phase 1 (nexus-rfvyy): the catalog-047 schema
#: (catalog_documents.sensitive and the catalog_sensitivity_changes audit
#: table), the audited POST /v1/catalog/sensitivity, the sensitive field on
#: document and chash_positions JSON, catalog_sensitivity_supported on GET
#: /version, and the one-way write rules (upsert, import, register, merge and
#: tombstone inheritance). It also carries the root-names-the-target chunk-key
#: sweep with its gc_audit rows (nexus-6pfgb.43). The client refuses --sensitive
#: against an older engine, so the pin rises with it.
#: 0.1.181 (conexus 7.97.0): pairs with engine-service-v0.1.181 (tagged on
#: 4be9eeaa4). It carries RDR-230 Phase 1 (nexus-4lnn1): the per-collection
#: index anchor, the canary query ring (vectors-054), the recall canary and the
#: maintenance counts on /v1/status with canary_indexes on GET
#: /v1/admin/chunks-leaves; and the aspect-queue table retirement (aspects-005,
#: nexus-hbnml), which removes the /v1/aspects/queue/* routes this client no
#: longer calls. Not additive (888057c40), so the pin rises with it and the
#: deploy pairs with this release.
#: 0.1.182 (conexus 7.98.0): pairs with engine-service-v0.1.182 (tagged on
#: ebc9d82f0). It carries RDR-243 Phase 2 and the Phase 3 engine half: the
#: vector sensitivity exclude filter (vectors-055,
#: vector_sensitivity_exclude_supported) and the rerank exclusion of sensitive
#: text (rerank_sensitive_exclusion_supported). SENSITIVITY_EXCLUDE_MIN_ENGINE_VERSION
#: is 0.1.182, so the pin rises with it. The eleven wire-ledger entries this
#: release ships are all additive.
#: 0.1.194 (conexus 8.3.0): pairs with engine-service-v0.1.194 (tagged on
#: 0efb33d7e, live since 2026-11-16 07:13Z, STEP-6 green). It carries 0.1.192's
#: export page wall, shared lexical probe, frecency drop and RDR-230 Phase 2;
#: 0.1.193's canary fixes; and 0.1.194's orphan-race fix (vectors-061), the
#: replace that keeps unchanged rows, the anchor v2 relfilenode and red_unfixed
#: hold, and the pgvector 0.8.7 bundle. Already deployed, so this release is
#: not a paired one.
#: 0.1.195 (conexus 8.4.0): pairs with engine-service-v0.1.195 (tagged on
#: abeaea229). It carries RDR-246's background data moves (the data_moves
#: registry, the DataMoveWorker, the ddl_utils/dml_utils install at boot, its
#: native Liquibase reflection metadata), RDR-167 Phase 1's correlation id,
#: request_failed line and log-sink escaping, and RDR-134's topic coverage.
#: Paired: the cloud deploy follows the client tag.
#: 0.1.205 (conexus 8.5.10): pairs with engine-service-v0.1.205. It carries
#: RDR-236 Phase 4 Step 2c, the chunk-metadata key allowlist (nexus-6pfgb.66):
#: log-only by default on managed and local launches, enforce opt-in by
#: NX_CHUNK_KEY_CHECK_MODE. Not additive (abdbfc579a), so the pin rises with it
#: and the deploy pairs with this release.
#: 0.1.206 (conexus 8.5.12): pairs with engine-service-v0.1.206. It carries the
#: additive operator route GET /v1/admin/storage (nexus-6np86), the engine half
#: of the Storage rows in nx doctor. Additive (3e702d6c26): the pin rises with it,
#: and the deploy pairs with this release at the tag push.
#: 0.1.208 (conexus 8.7.0): pairs with engine-service-v0.1.208. It carries
#: RDR-229 Phase 4: P4.0's boot floor (the 503 boot_floor answer and the
#: GET /v1/status boot_floor field, not additive), R7's typed refusal of a
#: label-addressed read of a retired collection with no live successor (409
#: reason retired_no_successor, not additive), P4.1's registry-row wire and
#: id-not-null changesets, P4.2's drop of legacy_grandfathered (catalog-054-1),
#: P4.3's re-embed model_version field (REEMBED_MODEL_VERSION_MIN_ENGINE_VERSION
#: is 0.1.208), the board-read token scope (service-tokens-008), and RDR-253's
#: retirement of the directory/<name> tuple template and the session
#: address_kind (not additive; client floor 8.6.0). Paired: the cloud deploy
#: waits on the non-additive entries, so conexus confirms a staged redeploy
#: before the client tag.
#: 0.1.209 (conexus 8.7.1): pairs with engine-service-v0.1.209. It carries
#: RDR-229 P4.1 steps 4 and 5 with their holds lifted (the name-key drops and
#: label reuse, vectors-095; not additive), the label-reuse guard, the p41
#: status block and reown_move_completed_at on GET /v1/status, source_label on
#: re-embed job responses, the RDR-253 gone-scope amendment (nexus-hczdo.2.1),
#: RDR-264's board write notices (nexus-mm7xj) and the boot-floor first-sample
#: fix behind nx doctor's gate3_latch mark. Paired: the cloud deploy waits on
#: the non-additive step-5 entry, so conexus confirms a staged redeploy before
#: the client tag.
#: 0.1.211 (conexus 8.8.0): pairs with engine-service-v0.1.211, which also carries the
#: 0.1.210 engine work. Its release run's bundle canary measured 3160 migration DDL
#: statements, the ceiling in tests/ddl_ceiling.toml.
#: 0.1.215 (conexus 8.10.8): the GH #1716 local-rerank deadline and lexical-extras cap.
#: 0.1.216 (conexus 8.10.10): the chosen-read count on T2 memory rows (RDR-271) and tags on the
#: T1 scratch search (nexus-k5dzn). Its bundle canary measured 3174 migration DDL statements, as on 0.1.215.
#: 0.1.217 (conexus 8.10.11, unpaired cut, live in cloud since 2026-12-22): the own-seat rename for a
#: data credential (nexus-gs54o), refused mail to unknown identities (nexus-7zu1h), Codex push claims
#: (nexus-o5x5r), owner-ack episodes (nexus-gpuil), lexical sizing (nexus-beikx) and the per-collection
#: HNSW build shape (nexus-w47y6.1). Its bundle canary measured 3174 on both bundles.
#: 1.0.2 (conexus 8.11.0, paired cut with engine-service-v1.0.2, the qualified PostgreSQL 17 and 19 bundles):
#: the verified-continuation restarts (nexus-7t5q1) ship in this client with this engine identity. The engine
#: known findings for this release are listed in the 8.11.0 CHANGELOG section.
#: 1.0.3 (conexus 8.11.0, paired cut with engine-service-v1.0.3, re-pinned before the client tag): the autovacuum
#: fix (nexus-e2mid), no changeset. 1.0.2 is still the PostgreSQL 17 bundle source (``pg_bundle_source.PG17_SOURCE_TAG``),
#: because 1.0.3 publishes only the PostgreSQL 19 default. Its bundle canary measured 3176 migration DDL statements.
#: 1.0.4 (conexus 8.12.0, the PG17 to 19 local migration, RDR-272): PG19 shared lock-slot counting for the
#: migration walk (nexus-3rc7t.33) and identity retention for released and lapsed ephemerals (nexus-fban1), no
#: changeset. 1.0.2 stays the PostgreSQL 17 bundle source. Its bundle canary measured 3176 migration DDL statements.
REQUIRED_ENGINE_VERSION: tuple[int, int, int] = (1, 0, 4)

#: nexus-5uoxu: the first engine version whose telemetry trim honors the
#: ``dry_run`` field (the 3-arg ``trimSearchTelemetry`` overload, re-landed
#: with the revert-of-cba38ea41). Below this, an engine silently DROPS the
#: unknown field and the "preview" DELETES — so the client refuses
#: ``--trim-telemetry --dry-run`` against any serving engine older than
#: this, independent of REQUIRED_ENGINE_VERSION (which tracks the release
#: pairing, not this feature's floor — and at re-land time REQUIRED was
#: (0,1,80), the exact engine that deletes on preview, so it CANNOT serve
#: as this floor; substantive-critic 2026-08-19 prescription checked and
#: declined on that ground). Set to the next tag after v0.1.80, the newest
#: tag cut WITHOUT the overload; engine-service-v0.1.81 is cut from the
#: SAME tree this constant lands in (same session, Sam-authorized), so the
#: value is a real tag, not a standing guess — any later tag is >= it.
TRIM_DRY_RUN_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 81)

#: nexus-6konb.15 (RDR-213 MVV finding L1, T2 ``nexus_rdr/6konb15-mvv-
#: 2026-09-25``): the first engine version whose ``POST /v1/tuples/wait``
#: stamps ``announce_count`` on every row it returns (bead nexus-vsipz,
#: changeset ``tuples-006-announce-columns``). Below this, the engine
#: answers ``/wait`` but silently ignores the ``announce`` fields --
#: :meth:`nexus.mcp.channel.ChannelWaiter._engine_ignores_announce` only
#: catches it once a row actually arrives, so a mailbox that stays empty
#: leaves the waiter reporting "alive" for as long as it stays empty
#: (measured: 16+ minutes against engine-service-v0.1.127 with nothing
#: sent). ``ChannelWaiter.run()`` checks this floor against the engine's
#: own ``/version`` identity once, before the first wait, purely so a
#: known-below-floor engine never gets to report alive at all; a probe
#: that cannot resolve a version (unreachable, or a blank/dev release on
#: a checkout jar) changes nothing and leaves the row-based fallback as
#: the floor. Independent of :data:`REQUIRED_ENGINE_VERSION` for the same
#: reason :data:`TRIM_DRY_RUN_MIN_ENGINE_VERSION` above is: this names a
#: FEATURE floor on whatever engine is actually SERVING right now, which
#: on a local install can lag the pinned dependency until convergence
#: runs (``nx daemon restart-stale``).
CHANNEL_ANNOUNCE_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 128)

#: nexus-6konb.15: the first engine version that echoes
#: ``announce.subscriber`` on a board result (bead nexus-q82tk, the
#: per-subscriber board stamp in ``nexus.tuple_deliveries``) -- see
#: :meth:`nexus.mcp.channel.ChannelWaiter._engine_ignores_subscriber`.
#: Same at-start check and same rationale as
#: :data:`CHANNEL_ANNOUNCE_MIN_ENGINE_VERSION` above.
CHANNEL_SUBSCRIBER_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 129)

#: RDR-210 Phase 3 Step 1 (nexus-wypwq): the first engine tag that can boot DUAL (bge and Voyage
#: together) and reads ``NX_EMBED_PROFILE``. ``engine-service-v0.1.161`` carries the router
#: (nexus-uaovy), the profile seed (nexus-qhclj) and the profile-chosen reranker (nexus-un7vj);
#: the P2.7 comment and ledger commit (nexus-c0mwl) is an ancestor of the tag. The supervisor
#: reads the spawned binary's install receipt and, at or above this version, passes the Voyage key
#: whatever ``local.embed_model`` says; below it, or with no readable receipt, the nexus-r5f3c rule
#: stands, because against an older engine a key flips it Voyage-only.
#:
#: Not a feature floor on the serving engine like the constants above: it keys the SPAWN decision,
#: and ``REQUIRED_ENGINE_VERSION`` must not be below it (a test pins that), since the relaxation is
#: safe only in the client release whose pin names a dual engine. That constant is also the managed
#: floor, so the tag is deployed to the cloud engine before such a release ships.
DUAL_EMBEDDER_FIRST_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 161)

#: RDR-231 (nexus-bivz3.13, critique Significant 4): the first engine version that can hold a note
#: whose ``source_uri`` is ``nx-note://`` (the engine half of the note source-URI scheme change).
#: Below it, the client refuses every NOTE write -- MCP ``store_put``, ``nx store put``, ``nx memory
#: promote``, the recovery-bundle import and the exporter's ``import_collection`` -- before the catalog
#: register and the T3 write (:func:`nexus.db.serving_engine_version.require_note_uri_engine`).
#: Aspect and highlight upserts and the reads are NOT covered: an aspect/highlight upsert has no
#: unique key on ``source_uri`` (the backfill leaves ``nx-note://`` rows as they are and they join the
#: note once it is backfilled), and a read writes nothing.
#:
#: Independent of :data:`REQUIRED_ENGINE_VERSION` for the same reason
#: :data:`CHANNEL_ANNOUNCE_MIN_ENGINE_VERSION` is: it names a FEATURE floor on the engine that is
#: actually SERVING, which on a local install lags the pinned dependency until convergence runs
#: (``nx daemon restart-stale``), and on the managed engine until it is upgraded. A probe that
#: resolves NO version (a dev or blank jar reports none; an unreachable engine) does not refuse: it
#: logs one warning per process. The protection is therefore best-effort, and the backfill guard is
#: the backstop. This is the corrected form of RDR-231 Critical Assumption 2, whose "true by
#: construction" holds only when the check fires.
#:
#: ``(0, 0, 0)`` would mean UNSET (the guard inert: no probe, no refusal). Set to
#: engine-service-v0.1.167, the tag that carries note-uri-001-1 (nexus-bivz3.20; v0.1.166 was tagged but never published, its mac-arm64 leg having failed on an already-pruned JDK). Every script that stamps the gate jar stamps ``max(REQUIRED_ENGINE_VERSION,
#: NOTE_URI_MIN_ENGINE_VERSION)``, so a develop install pinned to an older engine refuses note writes
#: until the engine tag, and the gate jar itself is never refused.
NOTE_URI_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 167)

#: The first engine that carries RDR-243 Phase 2's ``sensitivity=exclude`` (Liquibase ``vectors-055``,
#: ``vector_sensitivity_exclude_supported`` on ``GET /version``; nexus-rfvyy.7.3, .7.4). A phase 2 client
#: refuses every ``sensitivity="exclude"`` read (every search step of ``nx_answer`` and of an llm_bound
#: child) against an older engine, so a release must not pin one: ``scripts/check_engine_release_floor.py``
#: fails ``--ledger-only`` and the tag-time forms when :data:`REQUIRED_ENGINE_VERSION` is below this. It is a
#: release gate only; at run time the client reads the capability flag, never this number. On develop it
#: leads the pin until the paired client release (nexus-rfvyy.7.15) bumps the pin to the engine tag
#: (nexus-rfvyy.7.14); set it to that tag when it is cut if the tag is not v0.1.182. ``(0, 0, 0)`` means unset.
SENSITIVITY_EXCLUDE_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 182)

#: The first engine whose ``POST /v1/catalog/doc/resolve_or_register`` accepts ``"sensitive": true`` (engine-service-v0.1.185,
#: Liquibase ``catalog-048-7``; RDR-193 Step 6, nexus-u5m5g.7). The client sends the key when a sensitive titled
#: ``nx store put`` or a sensitive curator register mints a row; an older engine (v0.1.184 and below) answers that
#: request 400 (``'sensitive' is not supported by resolve_or_register yet``), so the client raises
#: ``CatalogReconcileError(reason="engine_too_old")`` naming this floor
#: (:meth:`nexus.catalog.reconcile_client.ReconcileClient.resolve_or_register`). Only the sensitive call needs it. A release
#: must not pin an older engine (``scripts/check_engine_release_floor.py`` fails ``--ledger-only`` and the tag-time forms
#: while :data:`REQUIRED_ENGINE_VERSION` is below it), and every script that stamps the gate jar stamps the max of the
#: pin and this floor, so the gate jar is never refused. On develop it leads the pin until the release commit moves
#: the pin to v0.1.185. ``(0, 0, 0)`` means unset.
RESOLVE_SENSITIVE_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 185)

#: The first engine that answers the RDR-241 Phase 2 catalog routes (``GET /v1/catalog/docs/by-author``, ``/docs/by-meta``,
#: ``/docs/by-scheme`` and ``/sensitive/locators``, each advertised by its ``catalog_*_supported`` flag on ``GET /version``;
#: nexus-uwggq.2.3-.2.5, .1.5). The client switches that read them (MCP catalog_search by author, operator dispatch's
#: file-tool deny rules, ``nx catalog list --meta``, ``nx catalog gc``, ``nx doctor --check-references``) never walk the
#: catalog in their place: on an older engine they answer an error naming the route, and operator dispatch drops Read,
#: Grep and Glob. So a release must not pin an older engine (``scripts/check_engine_release_floor.py`` fails
#: ``--ledger-only`` and the tag-time forms while :data:`REQUIRED_ENGINE_VERSION` is below it). Provisional at 0.1.197
#: until Sam cuts the engine release that carries the routes (nexus-uwggq.2.11); set it to that tag if the number
#: differs. On develop it leads the pin until that release commit moves the pin. ``(0, 0, 0)`` means unset.
CATALOG_PHASE2_ROUTES_MIN_ENGINE_VERSION: tuple[int, int, int] = (0, 1, 197)


def parse_engine_version(raw: str | None) -> tuple[int, int, int] | None:
    """Parse ``X.Y.Z`` (optional leading ``v``/``V``) to a tuple, else ``None``.

    Fail-closed by construction: a blank, ``SNAPSHOT``/``dev``-qualified, or
    otherwise unparseable value returns ``None`` so the caller refuses. Trailing
    pre-release/build qualifiers (``-rc1``, ``+meta``) and a non-3-segment
    version (``0.1``, ``1.2.3.4``) are rejected rather than silently accepted
    — a dev/malformed identity is by definition not a comparable release.
    """
    if not raw:
        return None
    s = raw.strip()
    if not s:
        return None
    if s[:1] in ("v", "V"):
        s = s[1:]
    lower = s.lower()
    if "snapshot" in lower or "dev" in lower:
        return None
    parts = s.split(".")
    if len(parts) != 3:
        return None
    try:
        major, minor, patch = (int(p) for p in parts)
    except ValueError:
        return None
    if major < 0 or minor < 0 or patch < 0:
        return None
    return (major, minor, patch)
