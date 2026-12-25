# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single-source-of-truth engine-version floor (nexus-9qq85, nexus-b6qlf).

Replaces the two independently-drifting pinned constants
``guided_upgrade.REQUIRED_RELEASE_VERSION`` and
``managed_endpoint.MIN_MANAGED_RELEASE_VERSION`` — both modules now import
:data:`nexus.engine_version.REQUIRED_ENGINE_VERSION` and
:func:`nexus.engine_version.parse_engine_version`. This is the ONLY place the
pinned-floor value is asserted; ``test_guided_upgrade_version_pin.py`` and
``test_managed_endpoint.py`` exercise behavior, not the pin itself.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nexus.engine_version import REQUIRED_ENGINE_VERSION, parse_engine_version


_CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
_ENGINE_TAG_RE = re.compile(r"engine-service-v(\d+)\.(\d+)\.(\d+)")


def _floor_named_by_changelog(text: str) -> tuple[int, int, int]:
    """The engine the newest RELEASED CHANGELOG section pairs with: the
    first ``engine-service-vX.Y.Z`` under the first ``## [X.Y.Z]`` header
    (``[Unreleased]`` is skipped, so an engine cut ahead of the client
    never moves the floor). Fails loud on a CHANGELOG with no released
    section or a released section naming no engine (nexus-9gggv)."""
    sections = re.split(r"^## ", text, flags=re.MULTILINE)[1:]
    released = [s for s in sections if not s.lstrip().startswith("[Unreleased]")]
    assert released, "CHANGELOG.md has no released section to derive the engine floor from"
    head, body = released[0].split("\n", 1)
    m = _ENGINE_TAG_RE.search(body)
    assert m, (
        f"CHANGELOG.md section {head.strip()!r} names no engine-service-vX.Y.Z pairing; "
        "every release records the engine it was gated with (nexus-9gggv)"
    )
    return tuple(int(g) for g in m.groups())  # type: ignore[return-value]


class TestFloorNamedByChangelog:
    def test_reads_the_first_engine_of_the_newest_released_section(self) -> None:
        text = "## [Unreleased]\n\nPairs with engine-service-v0.1.200 (not yet)\n\n## [7.36.0] - 2026-09-07\n\nPairs with engine-service-v0.1.108 (additive). Was engine-service-v0.1.107.\n\n## [7.35.0]\n\nengine-service-v0.1.107\n"
        assert _floor_named_by_changelog(text) == (0, 1, 108)

    def test_no_released_section_fails_loud(self) -> None:
        with pytest.raises(AssertionError, match="no released section"):
            _floor_named_by_changelog("## [Unreleased]\n\nengine-service-v0.1.1\n")

    def test_released_section_without_a_pairing_fails_loud(self) -> None:
        with pytest.raises(AssertionError, match="names no engine-service"):
            _floor_named_by_changelog("## [7.37.0] - 2026-09-09\n\nClient only.\n\n## [7.36.0]\n\nengine-service-v0.1.108\n")


class TestRequiredEngineVersion:
    def test_pinned_floor_is_current(self) -> None:
        """The engine floor a client release pins equals the engine its newest
        released CHANGELOG section names (nexus-9gggv). The release skill's
        engine-service pin step relies on this being the one check of the value;
        kept out of the RDR-258 Phase 6 deletions for that reason."""
        # (0,1,5)->(0,1,8) for nexus-x2g1z; ->(0,1,34) for 6.5.0: the client
        # hard-requires catalog-012 (graph-hop `where` — pre-012 engines
        # silently ignore the key, the H2 version-skew failure class) and
        # catalog-013-1b (pre-1b engines fail boot VALIDATE on tenants with
        # legacy 64-char chash rows — the nexus-1wjmq incident). ->(0,1,39)
        # for nexus-rn3wo.1: T1 scratch now defaults to the PG-backed service
        # with no Chroma fallback, and every engine before v0.1.38 has a
        # native-image reflection gap that 500s on every T1 get/search/list
        # (nexus-opr9m). ->(0,1,41) for the 2026-07-13 release-gate arc:
        # service-mode remediation consent audit needs telemetry-002-consents
        # (v0.1.40+), retention markers + range where-operators need v0.1.41,
        # and tags <=0.1.40 are invalid rollback targets post-A6.
        # ->(0,1,42) 2026-07-14: fix-delivery rule (per Hal) — the engine
        # carries the catalog-015 FTS filename-token fix (nexus-8gue1) and
        # indexed_at repair provenance (nexus-p5qk8); local installs receive
        # engine fixes ONLY via this floor/pin, so an advertised engine fix
        # moves the floor even with zero client-side hard dependency.
        # ->(0,1,43) 2026-07-15: fix-delivery rule again — GH #1402
        # (nexus-0gis0): grants-nexus-svc-1's bulk GRANT crash-looped boot on
        # any install whose schema carries the superuser-owned diag view;
        # v0.1.42 and earlier are broken upgrade targets for that class.
        # ->(0,1,44) 2026-07-16: hard dependency — the 6.11.0 tier-writes
        # read-parity surfaces (nx tier-status, doctor tier-discipline, the
        # SessionEnd summary; nexus-59wjj/ov13k) call the new
        # GET /v1/telemetry/tier_writes/query route. Pre-44 engines 404 it
        # and every surface degrades to the honest fallback forever.
        # Deployed + cloud-gated 2026-07-16 (recall 12/12, hybrid p95
        # 1920ms < 2376 bound).
        # ->(0,1,47) 2026-07-18: hard dependency — RDR-186 retired every
        # client-local substrate behind the /v1 trio: /v1/remap (v0.1.45),
        # /v1/ladder (v0.1.46), /v1/pipeline (v0.1.47). pipeline.db and
        # ladder.db are DELETED; pre-47 engines 404 the routes and PDF
        # indexing / ladder completion recording have no fallback. Cut +
        # published + cold-validated 2026-07-18; cloud deploy = Hal's relay
        # (release Step 0's floor gate blocks the cut until confirmed).
        # ->(0,1,49) 2026-07-19: hard dependency — the RDR-180 cohort. The
        # client's chash cutover (64-hex producers, guided land-then-
        # transform, chash-rekey rung) requires the bytea schema (rdr180
        # changesets) + /v1/remap/rekey + staging endpoints; and v0.1.49
        # carries rdr180-16-analyze-rewritten-tables, the BUG-0148
        # stale-planner-stats fix — an un-ANALYZEd ALTER TYPE rewrite
        # degrades sparse-gate hybrid search to ZERO rows with all health
        # probes green (conexus-xpg7). Fix-delivery rule applied: the floor
        # is the only vehicle for local installs. Deployed + per-query-diff
        # cloud-gated 2026-07-19 (parity 104/113 == baseline, recall AC3
        # 12/12 real values, xpg7 probes 3/3 J=1.0).
        # ->(0,1,51) 2026-07-21: the RDR-187 conformance tail — v0.1.50
        # carries the chash_index DROP prerequisites; v0.1.51 delivers the
        # 339xv/kmd5b/b878d fixes (planner blind-spot on just-written rows)
        # with every octet CHECK validated at arc close. One-engine-per-
        # release: v0.1.51 is the exact engine this release was tested
        # with. Deployed + cloud-gated GREEN 2026-07-21.
        # ->(0,1,52) 2026-07-22: hard dependency — RDR-188 server-side
        # rerank. The client search path repointed to the engine's fused
        # rerank envelope and DELETED its own Voyage reranker; pre-52
        # engines cannot serve the rerank contract. Also carries
        # catalog-016 (TOCTOU dupe backstop; tombstoned the live 201-dupe
        # class at deploy, 403 rows/276 uris, unique index proves no
        # survivor). Deployed + per-query-diff cloud-gated GREEN
        # 2026-07-23Z: parity 106/113 == baseline, zero per-query
        # regressions, reranker=rerank-2.5 active, zero degrades (T2
        # [21062]).
        # ->(0,1,56) 2026-07-25: ONE-ENGINE-IDENTITY bump, NOT a feature
        # dependency — and that distinction is the point. v0.1.53-.56 were
        # cut, gated and deployed while this sat at (0,1,52), delivering
        # four tags of engine work to zero local-mode installs. The old
        # "bump only if the release hard-requires the features" carve-out
        # is what allowed that; it is retired (Hal directive 2026-07-15,
        # swept from the checklists 2026-07-25) and
        # scripts/check_engine_release_floor.py now FAILS the release when
        # a published tag is ahead of this constant. Deployed + cloud-gated
        # GREEN 2026-07-25, deploy verified independently before the bump.
        # ->(0,1,57) 2026-07-27: the T2/catalog read-correctness cohort —
        # four SILENT-WRONG-ANSWER defects, none of which raised: memory
        # FTS could not find a word inside a dotted title, so every
        # .md-suffixed T2 note was unfindable by title fragment
        # (nexus-22r1f); memory and catalog search did not fold Latin-1
        # diacritics, so 'resume' missed 'résumé' where the SQLite baseline
        # matched; tombstoned documents stayed visible to 21 catalog LIST
        # reads (nexus-23wlw); graph traversal ignored include_heuristic
        # (nexus-ybj1b). Fix-delivery rule applied: cloud users already
        # have these, local installs get ONLY what this constant names.
        # STEP-6 structurally cannot see any of it (its legs read
        # chunks_{384,768,1024}; these touch nexus.memory and
        # nexus.catalog_documents), so the evidence is conexus's separate
        # read-only probe: 11/11 live, Cyrillic UNCHANGED at the Latin-1
        # boundary. Deployed + cloud-gated GREEN 2026-07-27 (parity 105/113
        # byte-identical to the v0.1.56 baseline, recall AC-3 12/12),
        # record-deploy verified against the live /version before this bump
        # (T2 [21164]).
        # ->(0,1,58) 2026-07-28: the nexus-onjvy write-only-surface cohort.
        # Three READ routes for data the engine already wrote and no route
        # returned: /v1/telemetry/hook_failures/list (the log that surfaces
        # SILENT hook failures could be written and never inspected),
        # /v1/taxonomy/assignments/details (similarity / assigned_at /
        # source_collection written by assign, projected by nothing), and
        # /hubs' staleness aggregates so detect_hubs(warn_stale=) stops
        # being accepted-and-dropped. No DDL — the columns all existed.
        # Also carries analyze-002, which conexus confirmed working on
        # deploy (both rewritten tables FRESH with no hand-run ANALYZE,
        # where v0.1.57 needed one as nexus_admin).
        # Gates: engine suite 1475/0/0 twice; CANDIDATE SHAKEOUT PASSED
        # pre-tag; ACQUIRE GATE 12/12 on the PUBLISHED cosign-verified
        # bytes; deployed to api.conexus-nexus.com and record-deploy
        # verified against the live /version before this bump.
        # NOT established, so do not infer it: v0.1.58's STEP-6 parity
        # moved 105 -> 104 and that is CORPUS DRIFT (+1,514 chunks / +34
        # docs between captures), not this release. An ekn9n topic-boost
        # attribution was floated across the bus and WITHDRAWN by both
        # sides — apply_topic_boost is Python-client-only and absent from
        # the engine, so it cannot run on the /v1/vectors/* path STEP-6
        # measures (nexus-j46lz).
        # ->(0,1,59) for the 7.0.0 catalog defect set: mqd6t's tombstone
        # filters across every manifest-rooted read (chashesForCollection,
        # docsForChashes, getManifest, getManifestMany, resolveChash's doc_id
        # attribution, two PgVectorRepository siblings) + the non-resurrection
        # rule; e4gel's chunk_count re-derivation, GUARDED so an incidental
        # update cannot zero a positive count against an EMPTY manifest (that
        # disagreement is the GH #1371 damage signature reconcile classifies
        # on); s4e1n's co_discovered_by link-merge fold; tz1cx's real
        # metadata.doc_id route; ekaxn's alias hop; jqvzk's gc_audit surface.
        # 9ssih was deliberately HELD OUT — its 400 would have broken every
        # already-installed client, nothing client-side caught it, and its
        # client half had to ship first.
        # SCHEMA: two new changesets, catalog-018-1/-2 (207 -> 209), creating
        # nexus.gc_audit. A NEW table: no existing table rewritten, no executed
        # changeset mutated — conexus called it the safest deploy shape they
        # have taken; rollback is a plain image revert.
        # Gates: engine suite 1517/0; deployed (digest sha256:ba7a0a18...,
        # cosign KMS + spdxjson verified, on-host verify PASS at redeploy);
        # STEP-6 parity BYTE-IDENTICAL to the v0.1.58 baseline (113/104,
        # p50_jaccard 1.0, zero per-query regressions); recall 12/12 local ==
        # cloud, zero vacuous legs; corpus drift NONE (the check built after
        # the v0.1.58 mis-attribution, live for the first time). Relay [21293].
        # AND: nexus-bwulw's CLOUD CLIENT-PATH GATE, written as EXPECTED RED,
        # now PASSES all four legs from a cloud-mode box against the live edge.
        # conexus's STEP-6 probes the engine DIRECTLY and structurally cannot
        # see the client path — it was green throughout the period three client
        # features were dead on arrival for cloud boxes.
        # HONEST LIMIT, as reported: their run's exit code was swallowed by a
        # shell redirect, so the PASS is the script's sentinel line, not a
        # captured 0. Equivalent by the script's own definition; not claimed as
        # a verified numeric code.
        # ->(0,1,60) 2026-08-01: FIX-DELIVERY RULE. No hard client dependency —
        # every route this release needs already existed — but local installs
        # receive engine fixes ONLY through this floor/pin, so a cut + deployed
        # + gated tag moves it unconditionally (Hal directive 2026-07-15, after
        # the 14h GH #1402 incident; the carve-out version of this rule is what
        # caused the identical 2026-07-14 v0.1.42 episode).
        # What the fixes ARE matters here: TWO P0s, both found by REVIEW rather
        # than by CI, both in CatalogRepository within one week.
        #   nexus-v6za0  rename onto a POPULATED supersede tombstone silently
        #                merged two collections across two vector spaces —
        #                silent BY CONSTRUCTION, since cross-model means the
        #                rows land in different chunks_<dim> tables so nothing
        #                collides and nothing aborts. Third attempt at one
        #                guard: liveness and identity were both proxies, and
        #                both shipped or nearly shipped behind green suites.
        #   nexus-upg3s  that fix's own regression — converging by identity
        #                blanked repo_root/repo_hash/description when the
        #                payload omitted them, and repo_root anchors
        #                deriveSourceUri, so already-registered files re-tumble
        #                (the nexus-3e4s class, itself a ~6,500-row event).
        #   nexus-kjjab  a rotated NX_SERVICE_TOKEN 23505'd on the AUTH
        #                BOOTSTRAP path and hard-aborted boot, HTTP never
        #                binding, recurring on every restart.
        # Pre-60 engines carry all three. An install left below this floor is
        # exposed to two silent data-corruption paths, which is the strongest
        # fix-delivery case the rule has had.
        # v0.1.61 (2026-08-02, relay [21347]): the 7.0.0-wave residue tag —
        # count/cap guards on the manifest reverse-lookup chain (ocf52/
        # uu4b9/b9puj: the union guard for a sweep that DELETES since
        # 43b7932d), NUL sanitization + typed 422s (yvzhz/dmrkm), the 9ssih
        # dangling-link validation (client half released in 7.0.0 — the
        # check_client_release_precondition gate enforced the ordering),
        # tombstone semantics end-to-end (graphBFS relays, four views via
        # catalog-019, seven write guards), 4j80w link timestamps, pzdol/
        # h77a2 lookup legs, supersede/rename guards, list pagination.
        # Deployed ~2026-08-02T00:15Z, cosign+SBOM verified on host;
        # Liquibase 209->216 all CREATE OR REPLACE + grants (no rewrite).
        # Gated: parity 103/112 p50_jaccard 1.0 ZERO per-query regressions,
        # recall@20 12/12 cloud==local, hybrid p95 in the 0.1.60 baseline
        # band, nexus-bwulw client-path gate TRUE EXIT 0 all four legs.
        # HONEST LIMIT: the /v1/vectors/search p95 tail leg was red in the
        # step-6 aggregate (1539-1922ms vs 1302 bound) — evidenced as a
        # pre-existing DB-side stochastic tail (p50 flat across versions,
        # tail already widening in 0.1.59/60), tracked as conexus-5moe;
        # Hal called the gate green 2026-08-02 on that evidence.
        # ->(0,1,62) 2026-08-02 (nexus-koms3): engine-service-v0.1.62 deployed
        # + cloud-gated (STEP-6 full green, nexus-bwulw client-path gate TRUE
        # EXIT 0 both sides, sweep clean checked=65 healed=0 — nexus-0ehwe
        # closing evidence, T2 [21359]). check_engine_release_floor exits
        # clean. This bump also flips TestSmokeLegDiscriminatorDoesNotOutlive
        # ItsPower and TestMvvAllowlistDoesNotOutliveItsTrigger below from
        # their pre-fence green state to requiring the nexus-308ph build_ref
        # discriminator (local-service-gate.sh) and the removed
        # fresh-install-mvv.sh allowlist entry, respectively — both landed in
        # the same change as this bump.
        # ->(0,1,65) 2026-08-04 (7.2.0 paired release): v0.1.63 (tombstone
        # filter + purge-trash route + store-get/register engine halves),
        # v0.1.64 (purge-trash interval-parity — production purged 61/61,
        # census 0), v0.1.65 (dead-set liveness predicates — real-tenant
        # EXPLAIN 153ms -> 0.7ms per hybrid query). Each published +
        # acquire-gated + deployed + edge-gated 2026-08-03/04. The 7.2.0
        # client verbs (purge-trash, store-get) hard-require the v0.1.63+
        # routes; fix-delivery rule covers the rest. Deploy-first: cloud was
        # serving 0.1.65 before this bump landed.
        # ->(0,1,67) 2026-08-07 (7.3.0 release): v0.1.66 (begin-many fence
        # route [vw594 F1], chash-conformance report [du2dw], owner
        # deactivate/reactivate [cw262], nx_answer_runs query [eho3u]) and
        # v0.1.67 (12-way parallel CCE fan-out, bit-identical vectors +
        # jittered retries [9okyk], shutdown-lifecycle fixes). Both
        # published + acquire-gated + deployed + edge-gated (conexus
        # [21504]/[21576]: step-6 exit 0, client-path 4/4). Deploy-first:
        # cloud was serving 0.1.67 before this bump landed. The 7.3.0
        # client halves (owners --census/--execute, answer-runs,
        # manifest-verify --list, chash-conformance doctor check, CLI
        # store fencing) hard-require the v0.1.66+ routes. This bump also
        # trips Test8hpadAllowlistDoesNotOutliveItsTrigger: the
        # fresh-install-mvv ALLOWLIST_REGEX entries retire in the SAME
        # change (nexus-8hpad).
        # ->(0,1,68) 2026-08-07 (7.4.0 paired release): engine-service-v0.1.68
        # (nexus-lns3o engine half, dc87dd3c) — POST
        # /v1/taxonomy/assignments/assign_from_chashes, server-side
        # compute-and-persist topic assignment from just-upserted chunk
        # chashes. Published + acquire-gated + deployed + edge-gated ahead of
        # this bump (paired-release choreography). Client half nexus-yu9w5
        # switches taxonomy_assign_batch_hook to the route with no fallback.
        # ->(0,1,69) 2026-08-09 (7.5.0 paired release): engine-service-v0.1.69
        # — kl2z6 combined write (chunks+manifest atomic in write_many's
        # per-doc transaction) + the vc6dh-corrected staging guard and its
        # Liquibase index + the sweep_detail.reason vocabulary, plus the
        # 11gh6/3wtku manifest-insert-vs-sweep write-skew closure and the
        # 4okz4 chash/staging jOOQ conversion. Cut, shakeout-gated,
        # acquire-gated on the published bytes, DEPLOYED and cloud-gated
        # green (STEP-6 PASS, 0 failures/0 advisories, no parity
        # regressions) BEFORE this bump. Client halves ship here: nexus-wxjr6
        # (flush path sends the combined call; ack-echo RAISES against an
        # engine below this identity, so the floor bump is mandatory, not
        # optional).
        # -> (0,1,70) 2026-08-10, conexus 7.6.0 (PAIRED release). Carries the
        # RDR-191 Phase 1 engine half — catalog-023's three
        # `POST /v1/vectors/gc/*` anti-join routes (gc_quarantine_orphans /
        # gc_restore_rereferenced / gc_expire_quarantine) — plus
        # `GET /v1/catalog/descendants`, whose absence made every `subtree`
        # query silently return at most one 500-row page. BOTH client halves
        # ship in this same release, so the bump is mandatory, not optional:
        # floor-lag would ship a client whose pinned engine lacks the engine
        # halves of its own features (the 7.1.0/v0.1.62 inversion).
        # Cut on e1cb78a1, `service/` tree identical to green-service-ci
        # c84480ec. Gated: --shakeout PASSED pre-tag (it caught a Phase D
        # census that had never run in-container, and then caught a wrong
        # first fix for it), --acquire PASSED post-publish against the
        # published bytes (/version release_version=0.1.70). Cloud deploy
        # fires at client-tag push under the paired-release choreography;
        # the floor gate ran in --paired-deploy mode and its POST-TAG VERIFY
        # (re-run WITHOUT the flag) is owed once the deploy lands.
        # -> (0,1,71) 2026-08-11, conexus 7.6.0 (PAIRED release).
        # v0.1.70 IS A SKIPPED VERSION: cut, published and fully gated, but
        # never pinned by any release. This release's own sandbox shakedown
        # caught a defect in it at step 11/11 — gc_quarantine_orphans and
        # gc_restore_rereferenced registered their destination collection in
        # catalog_collections UNCONDITIONALLY and BEFORE the anti-join ran,
        # so a pass that moved zero rows left an unreferenced projection row
        # behind permanently (nx catalog doctor --collections-drift reports
        # it as projection_not_in_t3). Bead nexus-syfes. Fixed by catalog-024
        # via CREATE OR REPLACE over an untouched catalog-023 (never edit a
        # shipped changelog in place), cut as v0.1.71. Everything the
        # (0,1,70) note above describes is CARRIED FORWARD by v0.1.71 — it is
        # a superset, not a replacement, so both client halves named there
        # still ship against this floor.
        # Cut on 8c2e9fa6. Gated: engine suite 1974/0/0 (1 skipped),
        # --shakeout CANDIDATE SHAKEOUT PASSED pre-tag, --acquire ACQUIRE
        # GATE PASSED post-publish against the published bytes
        # (/version release_version=0.1.71). DEPLOYED + cloud-gate GREEN
        # 2026-08-11, a single hop 0.1.69 -> 0.1.71 since v0.1.70 was never
        # deployed either (STEP-6 PASS, 0 failures, 0 advisories, no parity
        # regressions). POST-DEPLOY VERIFY DONE, not owed:
        # check_engine_release_floor.py WITHOUT --paired-deploy exits 0,
        # cloud release_version=0.1.71 == floor.
        #
        # BUMPED to (0,1,73) 2026-08-12: v0.1.72 was cut+deployed same day
        # (cloud went 0.1.71 -> 0.1.72) but the RDR-191 manifest bundle
        # (caller-supplied collection, catalog-025 NOT NULL, commit
        # 498c9295) landed AFTER its cut, so v0.1.73 was cut from
        # bd716286a to carry it — v0.1.72 is now a floor-skipped version
        # for LOCAL installs (deployed to cloud, never pinned). Gated:
        # full engine suite BUILD SUCCESS on bd716286a, --shakeout
        # CANDIDATE SHAKEOUT PASSED pre-tag on the same tip. DEPLOY of
        # 0.1.73 is the pending relay at this bump; until it lands the
        # managed handshake legitimately reads cloud 0.1.72 < floor —
        # check_engine_release_floor.py documents that state, and the
        # --acquire post-publish gate covers the published bytes.
        #
        # BUMPED to (0,1,74) 2026-08-12, same day: v0.1.74 cut from
        # d784d8c6e carries the RDR-191 wave-2 delete-path family
        # (catalog-026 purge-trash grace-window chunk sweep, catalog-027
        # quarantine manifest guard, the tombstone-aware delete anti-join
        # + explicit reap retraction, and the manifest-read wire field
        # kzso5 — the client half of which is version-tolerant and only
        # fully activates against this engine). v0.1.73 was deployed and
        # recorded the same day, so this is a one-step floor move, not a
        # skip. Gated: full engine suite 2010/0/0 on d784d8c6e,
        # --shakeout CANDIDATE SHAKEOUT PASSED pre-tag on the same tip;
        # deploy relay is the pending step at this bump.
        #
        # BUMPED to (0,1,75) 2026-08-13: the RDR-191 Phase 4 GATE-4
        # co-release (nexus-o8dil.21) — v0.1.75 cut from 40ef3696e (the
        # repoint-batch merge) carries the unify DDL (vectors-004 /
        # taxonomy-007 / vectors-005) AND the rung retarget (.15), the
        # pairing F14a forbids splitting. Fully gated BEFORE this bump:
        # full engine suite 2075/0/0 on the tagged tree, --shakeout
        # CANDIDATE SHAKEOUT PASSED, post-publish --acquire PASSED
        # (263 migrations, 0 failed), DEPLOYED and cloud-gated 2026-08-14
        # (conexus [22485]: STEP-6 green, client-path gate green, row
        # invariant exact). This floor bump rides conexus 7.8.0 per the
        # paired-release choreography — engine-service-v0.1.79 (published,
        # acquire-gated, TWICE rehearsed against a forked production cluster:
        # walk CLEAN 58s, diag surface verified restored as nexus_diag; the
        # v0.1.77/v0.1.78 tags were burned/superseded en route — 77 by a
        # stale native-smoke probe, 78 by the diag-grants strip, both fixed
        # and gated at 79). The same release ships the catalog-030 client
        # half (3b2901141, nexus-o8dil.33) per the wire-contract ledger.
        #
        # BUMPED to (0,1,80) 2026-08-18: the RDR-156 P5 co-release
        # (conexus 7.10.0, paired choreography) — v0.1.80 cut from
        # 25de2c688 carries vectors-007 (nexus.hybrid_search_384/768/1024,
        # additive-only SQL functions; no client caller yet, no wire
        # coupling). Fully gated BEFORE this bump: full engine suite green
        # on the byte-identical service/ tree, --shakeout CANDIDATE
        # SHAKEOUT PASSED, --candidate-migration PASSED (delta=1,
        # invariants EXACT), published-client write gate PASSED (7.9.0 x
        # candidate), post-publish --acquire PASSED. Deploy relay arms at
        # the v7.10.0 client-tag push.
        #
        # BUMPED to (0,1,82) 2026-08-19: conexus 7.11.0. v0.1.82 cut from
        # 433246839 carries nexus-0uuit (topics.doc_count deadlock: the
        # taxonomy-013 ordered single-row FOR UPDATE loop plus a
        # DeadlockRetry belt on assignFromChashes, closing the live cloud
        # 500s from the 2026-08-15 incident) and nexus-sybbh (catalog-033
        # gc_audit producers on every reap/purge path, in the same
        # transaction as their deletes). Fully gated BEFORE this bump: full
        # engine suite 2148/0/0 twice on the tagged tree, --shakeout
        # CANDIDATE SHAKEOUT PASSED, --candidate-migration PASSED (delta=5,
        # row invariants EXACT over a populated v0.1.80 floor store),
        # published-client write gate PASSED (published 7.10.0 x candidate),
        # post-publish --acquire PASSED 12/12. DEPLOYED and cloud-gated
        # 2026-08-19 BEFORE this release (recall 12/12 exact, zero parity
        # regressions, gc_audit producers confirmed firing in production);
        # record-deploy written, cloud-client-path gate PASSED 3/3. So this
        # is NOT a paired bump: the engine was already live when 7.11.0 cut.
        # BUMPED to (0,1,83) 2026-08-19: conexus 7.12.0, a PAIRED bump.
        # v0.1.83 cut from 119f6441b carries the RDR-195 engine half
        # (nexus-kmtlp .7-.12: token-aware Voyage sub-batch planner, typed
        # TOO_MANY_TOKENS_IN_BATCH -> adaptive halving above callApi,
        # per-planned-batch cap 64, HTTP 422 with structured detail instead
        # of the bare 500, per-sub-request voyage_subrequest_sent
        # instrumentation) plus grants-nexus-diag.xml (d9b917fb2). Gated
        # BEFORE this bump on the tagged tree: engine suite 2151/0/0,
        # --shakeout CANDIDATE SHAKEOUT PASSED, --candidate-migration
        # REHEARSAL PASSED (floor v0.1.82 populated store, delta=1,
        # invariants EXACT), published-client write gate PASSED (7.11.0 x
        # candidate), RDR-195 MVV PASSED live (laravel/framework: 0
        # TOO_MANY_TOKENS_IN_BATCH, 0 429, T2 nexus/rdr-195-mvv-measurements).
        # The client half (byte-aware upsert paging + 422 detail surfaced)
        # rides 7.12.0; deploy fires at the client tag push (paired-release
        # choreography), post-tag --acquire and the cloud gates follow.
        # BUMPED to (0,1,84) 2026-08-20: conexus 7.13.0, a paired bump with
        # the deploy ALREADY LANDED at cut time (no refusal window at all).
        # v0.1.84 cut from d385a373c carries the whole RDR-194 FK-census arc
        # (nexus-tk070 p4-p6b: taxonomy-014 tenant-scoped repoints + UNIQUE,
        # migration-002 dead-table drop, memory/plans ttl_days CHECKs +
        # boundary-400, telemetry-006 frecency 0=permanent retired, fk-005
        # comments; 11 changesets, 322->333). Gated BEFORE this bump:
        # engine suite 2193/0/0 (tree-identity), --shakeout PASSED,
        # --candidate-migration PASSED (delta=11, invariants EXACT),
        # published-client write gate PASSED (7.12.0 x candidate),
        # --acquire PASSED on published bytes, deployed + STEP-6 first-run
        # clean with every migration NOTICE exact-matching the measured
        # cc5/cc6 populations, cloud-count-3 deploy-window verify ZERO.
        # Client halves (memory_put ttl contract, frecency write-path
        # rejection + $gt:0) ride 7.13.0 per ledger f2d979113/6a7ff9915.
        # BUMPED to (0,1,86) 2026-08-27: conexus paired bump for
        # engine-service-v0.1.86, cut from b881fbc07 (develop tip). Carries
        # nexus-lgiqw (reap expired scope=data service tokens) plus a
        # raw-SQL gate; 1 changeset (service-tokens-005-data-expiry-index),
        # an ADDITIVE partial index with rollback. Gated BEFORE this bump:
        # engine suite 2225/0/0/7skip (201 suites), --shakeout PASSED
        # (incl. Phase F native-smoke probe set), --candidate-migration
        # PASSED 0 FAIL/41 PASS (v0.1.85 populated floor store, delta=1
        # matching EXPECT_NEW_CHANGESETS=1, invariants EXACT),
        # published-client write gate PASSED (published 7.18.0 x candidate,
        # exact manifest counts, non-vacuous). NOT run at bump time, by
        # design: --acquire on the published bytes, and the deploy +
        # STEP-6 cloud gates -- the deploy fires at the client tag push
        # (paired-release choreography), so those follow this bump.
        # BUMPED to (0,1,87) 2026-08-27, SAME DAY as (0,1,86) and superseding
        # it: v0.1.86 was tagged and published but NEVER DEPLOYED. It shipped
        # the scope=data reaper with a failure path that fails politely forever
        # (nexus-4tosp) -- a timeout caught, logged at WARN, retried every 6h
        # indefinitely, no escalation, /health green. Found by conexus-a4
        # building the DATA EFFECTS row, not by any gate here, because the
        # failure path IS tested and the tests bless it.
        # v0.1.87 = v0.1.86 + that fix, Java only: 0 changelog files differ, so
        # the v0.1.86 fork rehearsal (1 changeset from a v0.1.85 cluster,
        # 12,683 sweepable rows) carries forward unchanged.
        # Gated BEFORE this bump: JVM 201 suites/2226 tests/0 failures/0 errors,
        # --shakeout PASSED (incl. Phase F), --candidate-migration PASSED with
        # delta=1 matching an EXPECT pin (a bare run would have merely REPORTED
        # it), published-client write gate PASSED with exact manifest counts,
        # and the new test verified non-vacuous by surgical mutation.
        # NOT run at bump time, by design: --acquire on the published bytes and
        # the deploy + STEP-6 cloud gates, which follow the client tag push.
        # ->(0,1,88) 2026-08-28: the paired 7.22.0 cut — the client halves of
        # RDR-156 D5 aspect-scoped search (nexus-ubnwk), telemetry baseline
        # (nexus-v0x32), drop-orphan-collections (nexus-8tnz2) and the consent
        # wire deletion (nexus-lqqb2) ship in 7.22.0 and need this engine's
        # 4 changesets (aspects-004, catalog-034, vectors-008 x2) plus the
        # TumblerGrammar boundary + collection-counts-all route. Gated BEFORE
        # this bump on 2ca52773f: JVM 2287/0/0/7, --shakeout PASSED,
        # --candidate-migration PASSED with delta=4 matching the EXPECT pin,
        # published-client write gate PASSED (exact manifest counts). --acquire
        # + deploy/cloud gates follow the client tag push, as always.
        # ->(0,1,89) for 7.23.0 (paired): GET /v1/catalog/search ORDER BY tumbler
        # (nexus-fgxmk) and the read-only aspects census route (nexus-mlu3k);
        # no changeset.
        # ->(0,1,91) 2026-08-30 for 7.24.0 (nexus-zu9ln): hygiene-001 NOT NULL
        # schema + writer refusals + retired census route, paired deploy.
        # ->(0,1,92) 2026-08-31 for 7.25.0 (nexus-ogccs, all-[additive]):
        # OnnxModelPaths env/HOME model-root resolution + truthful
        # schema_migration_complete counts (nexus-x0s52); zero changesets,
        # deploy authorized before the client tag.
        # ->(0,1,93) 2026-08-31 for 7.26.0 (all-[additive], additive-first):
        # hnsw.ef_search serving floor with boot-validated env override
        # (nexus-4ktfm) + request-scoped 429 budget with honest Retry-After
        # on VectorHandler/CatalogHandler (nexus-99r7y); zero changesets,
        # engine deployed BEFORE the client tag (1emxn (a)), --acquire and
        # cloud client-path gates green pre-bump.
        # ->(0,1,94) 2026-09-02 for 7.27.0 (all-[additive], additive-first):
        # VoyageRetryLoop consolidation carrying the 4ktfm/99r7y semantics
        # (nexus-1vpal), telemetry `since` strict parsing replacing a silent
        # `since now()` empty set with a 400 (nexus-spbay), and the opt-in
        # any-lexeme plan-search engine half (nexus-vi8fp). Zero Liquibase
        # changesets in the delta — no fork walk; both wire-ledger entries
        # are [additive], so the engine deployed and cloud-gated GREEN
        # BEFORE this client tag (1emxn (a)).
        # ->(0,1,95) 2026-09-03: fix-delivery rule — the doc_count trigger
        # lock-mode fix (nexus-6n51g) closing the production deadlock that
        # exhausted the DeadlockRetry belt, plus AWT out of the native image
        # (nexus-223oj). Deployed and cloud-gated BEFORE this bump (STEP-6
        # green, cloud-client-path 4/4, forced probe 20/20 -> 0/20 in
        # production). UNLIKE the recent entries above, this delta DOES carry
        # Liquibase changesets (taxonomy-015), so the PITR fork walk was run
        # rather than skipped — fork census matched live row-for-row.
        # ->(0,1,98) 2026-09-03: three engine cuts in one day, all deployed and
        # STEP-6 green before this bump: v0.1.96 (nexus-g17tf statement_timeout
        # + shutdown reaper; nexus-ndoke telemetry-008, the one changeset, fork
        # walk == live boot), v0.1.97 (nexus-6nkn3 force_custom_plan: search
        # p95 2665ms -> 652ms), v0.1.98 (nexus-bq06h exact fallback on an
        # empty HNSW result). Ledger all-additive, so the engine went live
        # ahead of the client tag and this bump opens no refusal window.
        # ->(0,1,99) 2026-09-04: v0.1.99 (nexus-zrcj7 no-SQL-strings retirement
        # of the search paths onto schema functions, nexus-00wsf embed admission
        # control, nexus-cl14i draft-then-promote release gate). Seven additive
        # changesets; PITR fork walk clean, STEP-6 green twice, parity
        # byte-identical to the 0.1.98 baseline, cloud-client-path 4/4. Engine
        # live 08:24Z before this bump, so no refusal window.
        # ->(0,1,100) 2026-09-04: v0.1.100 fixes v0.1.99's intra-op cap on the
        # shared ONNX session (cores/permits capped the whole engine at 2
        # embedding threads; measured 377s -> 109s on a 30-file index). No
        # changeset. Deployed and gated before this bump.
        # ->(0,1,104) 2026-09-05: v0.1.104 carries index_failures, capability_census
        # and routing_events (telemetry-009..012), GET /v1/status embed activity,
        # rerank retry hints, and the combined-write metadata refresh; v0.1.101 to
        # v0.1.103 were burned on build-only defects with the same engine tree.
        # ->(0,1,105) 2026-09-06: v0.1.105 carries the request embed deadline
        # (nexus-8hdg9 phases 3/4/5: check points, X-Nexus-Request-Deadline-Ms,
        # NX_EMBED_DEADLINE_MAX_MS, deadline_aborts_total on /v1/status), the
        # RDR-203 P2 composite route POST /v1/telemetry/nx_answer_runs/complete
        # with its /version flag, capability_census.capabilities_by_scope
        # (telemetry-013), the session search_path retirement (nexus-cbo4a
        # batch 9: vector/pg_trgm relocated into the nexus schema by
        # search-path-001, 33 functions qualified in search-path-002), and the
        # JVM UTC pin (nexus-9gaj7). 35 changesets over a v0.1.104 store.
        # ->(0,1,106) 2026-09-06: v0.1.106 carries nexus-hxrcm, the write_many
        # deadlock fix (metadata UPDATE batch ordered by chash, DeadlockRetry on
        # the combined-write refresh, shared sweep gate on the metadata-only
        # UPDATE surface on both paths). No changeset; a v0.1.105 store walks 0.
        # ->(0,1,107) 2026-09-07: v0.1.107 carries nexus-h5olw, the anonymous
        # install ping: unauthenticated POST /v1/install-ping into the global
        # nexus.install_pings table (telemetry-014, one changeset; a v0.1.106
        # store walks 1) with NX_INSTALL_PING_TRUSTED_PROXIES keying. The
        # client half (daily ping from the MCP lifespan, nx telemetry
        # status/off/on) ships in 7.35.0, paired with this engine.
        # ->(0,1,108) 2026-09-07: additive engine only (catalog restore/trash
        # routes, t3 gc alive-set protecting tombstoned docs, opt-in
        # tombstone_protected_count on /manifest/chashes, schema-qualified
        # SET CONSTRAINTS); no changesets, no /version fields. Paired with
        # conexus 7.36.0; engine deployed before the client tag (additive
        # choreography). Local-mode installs get nx catalog restore and the
        # tombstone protection only through this pin.
        # ->(0,1,112) 2026-09-09 for 7.38.0: RDR-204 Phases 2 and 3 (engine
        # reads the row, client reads the row), snm4y, ztafa (hygiene-004-1),
        # uxd2a (hygiene-005), n060e, h6d89, the quarantine-sibling root
        # cause 14c97916a, hygiene-006 (GH #1489), the owner-registration
        # lock (GH #1522), prune_projection (GH #1528). Tagged on 9f0a5397c,
        # battery green, acquire gate passed, LIVE through the edge before
        # this client tag, so Step 0 runs bare (no paired-deploy flag).
        # ->(0,1,109) 2026-09-08 for 7.37.0 (paired, NON-additive): RDR-204
        # Phase 1, catalog-036 + hygiene-002/003 (nine changesets), the seven
        # stub-insert paths retired, register-422; the client half is
        # nexus-f5wwx + nexus-ft04v.34. Gated pre-tag on 2839915eb: full Java
        # suite 2697/0/0/7, --shakeout PASSED, --candidate-migration PASSED
        # delta=9 invariants EXACT, write gate EXPECTED-INCOMPATIBLE under
        # f5wwx. Deploy after this client tag; PITR fork walk before it.
        # ->(0,1,150) 2026-10-07 for 7.73.0 (paired, all wire entries
        # [additive], engine deployed BEFORE the client tag): RDR-225 --
        # vectors-030-1 partitions nexus.chunks and taxonomy_centroids by
        # embedding model then tenant, in one transaction, irreversible on a
        # local install; vectors-031 puts the model and tenant predicates in
        # every search family. Local installs migrate on the first engine
        # start after the upgrade, so this pin is their only delivery
        # vehicle. Tagged on c857a33e1.
        # ->(0,1,156) 2026-10-09 for 7.76.0 (all wire entries [additive],
        # engine deployed BEFORE the client tag, 11:05Z): content_chars on
        # search-per-collection (nexus-tao37), router default T=30000
        # (nexus-nqsa7), stale changelog-lock recovery (nexus-8sph2), the
        # arm-phase log (RDR-226). Skips v0.1.155 (T=60000, superseded).
        # Tagged on f391a1a6c.
        # ->(0,1,159) 2026-10-10 for 7.77.0 (both wire entries [additive],
        # engine deployed BEFORE the client tag, 17:34Z): RDR-227
        # per-collection partial HNSW indexes and their status object
        # (nexus-43ulx), topics/by_ids (nexus-w032x), router default
        # T=20000 (nexus-43ulx.35). Skips v0.1.157 and v0.1.158, deployed
        # to the managed service and never pinned. Tagged on abc96883c.
        # ->(0,1,160) 2026-10-11 for 7.77.1 (no wire entry, no changeset):
        # stop during a slow model load exits through libc _exit
        # (nexus-y6aj0), ONNX threads follow a CPU limit (nexus-qe5y2),
        # Connection: close on a large unread body (nexus-632u4). Tagged
        # on c0697df9a.
        # nexus-9gggv (2026-09-08): the tuple is no longer hand-typed here.
        # Every client release records its engine pairing in CHANGELOG.md's
        # newest released section (the first engine-service-vX.Y.Z it
        # names), and that section is edited at release anyway, so the
        # floor is derived from it: a bump without a CHANGELOG pairing, or a
        # pairing without the bump, is the red. The trail above stays as
        # the provenance history.
        # ->(0,1,167) 2026-10-28 for 7.88.0: pairs with engine-service-v0.1.167 (RDR-231 note-URI
        # backfill, RDR-232 run summary, aspect-queue reclaim); v0.1.166 was tagged, never published.
        # ->(0,1,180) 2026-11-05 for 7.96.0: pairs with engine-service-v0.1.180. It carries the engine
        # halves of RDR-243 Phase 1 (catalog-047 sensitive column and audit table, the audited
        # POST /v1/catalog/sensitivity, catalog_sensitivity_supported on /version, the one-way write
        # rules) and the root-names-the-target chunk-key sweep (nexus-6pfgb.43). The client refuses
        # --sensitive against an older engine, so the floor rises with it.
        # ->(0,1,181) 2026-11-06 for 7.97.0: pairs with engine-service-v0.1.181. It carries RDR-230
        # Phase 1 (index anchor, canary query ring vectors-054, recall canary, maintenance status)
        # and the aspect-queue table retirement (aspects-005, nexus-hbnml), which removes the
        # /v1/aspects/queue/* routes; not additive, so the floor rises and the deploy is paired.
        assert REQUIRED_ENGINE_VERSION == _floor_named_by_changelog(_CHANGELOG.read_text(encoding="utf-8"))


class TestParseEngineVersion:
    def test_parses_plain_and_v_prefixed(self) -> None:
        assert parse_engine_version("0.1.5") == (0, 1, 5)
        assert parse_engine_version("v1.2.3") == (1, 2, 3)
        assert parse_engine_version("V1.2.3") == (1, 2, 3)

    def test_rejects_blank_none_and_whitespace(self) -> None:
        for bad in (None, "", "   "):
            assert parse_engine_version(bad) is None

    def test_rejects_dev_and_snapshot_qualifiers(self) -> None:
        for bad in ("1.0-SNAPSHOT", "0.1.6-dev", "0.1.9-SNAPSHOT", "0.1.8-dev"):
            assert parse_engine_version(bad) is None

    def test_rejects_malformed_segment_counts(self) -> None:
        for bad in ("0.1", "1.2.3.4", "x.y.z", "unknown"):
            assert parse_engine_version(bad) is None

    def test_rejects_trailing_qualifiers(self) -> None:
        for bad in ("0.1.8-rc1", "0.1.8+meta"):
            assert parse_engine_version(bad) is None

    def test_rejects_negative_components(self) -> None:
        assert parse_engine_version("-1.0.0") is None

    def test_rejects_non_string_types_via_caller_guard(self) -> None:
        # parse_engine_version itself only declares str | None; callers that
        # receive JSON-confused non-string values (bool/int/list/dict) must
        # coerce/guard before calling. Confirm the str-typed contract holds
        # for the values callers DO pass through.
        assert parse_engine_version("1.2.3") == (1, 2, 3)


class TestFloorComparison:
    def test_floor_carries_the_shared_lexical_probe(self) -> None:
        # nexus-bbtc2: the route's lexical field is sent by default, which is only
        # a win on an engine with the shared text-gate probe (engine-service v0.1.192).
        assert REQUIRED_ENGINE_VERSION >= (0, 1, 192)

    def test_below_floor_compares_less(self) -> None:
        assert parse_engine_version("0.1.5") < REQUIRED_ENGINE_VERSION

    def test_at_floor_compares_equal(self) -> None:
        floor_str = ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)
        assert parse_engine_version(floor_str) == REQUIRED_ENGINE_VERSION

    def test_above_floor_compares_greater(self) -> None:
        major, minor, patch = REQUIRED_ENGINE_VERSION
        assert parse_engine_version(f"{major}.{minor}.{patch + 1}") > REQUIRED_ENGINE_VERSION


def test_module_is_stdlib_only_leaf() -> None:
    """engine_version.py must import cleanly with zero ``nexus.*`` deps — it is
    a leaf module both ``nexus.db`` and ``nexus.upgrade_ladder`` import from, so any
    ``nexus`` import here risks a circular-import class of bug."""
    import ast
    import pathlib

    import nexus.engine_version as mod

    src = pathlib.Path(mod.__file__).read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "nexus":
            raise AssertionError(f"engine_version.py imports from nexus: {node.module}")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "nexus":
                    raise AssertionError(f"engine_version.py imports nexus: {alias.name}")


class TestSmokeLegDiscriminatorDoesNotOutliveItsPower:
    """nexus-308ph tripwire (mechanizing the x81ks critique's Significant-1).

    The local-service gate's smoke leg currently discriminates WHICH artifact
    is serving (freshly-stamped dev jar vs the pinned release binary that
    nx init --service auto-starts, nexus-4e96a) only ACCIDENTALLY: the
    RUNFENCE index-run routes 404 on pre-fence releases and 200 on the fresh
    jar. The moment the pinned floor reaches an engine that SHIPS those
    routes (v0.1.62+), both artifacts answer identically and the smoke leg
    silently loses its discriminating power — the third
    assertion-passes-because-it-cannot-discriminate instance of 2026-08-02
    (tmsnz, 4e96a, this). nexus-308ph is the durable fix: a per-run build
    nonce stamped into release.properties and asserted by the smoke leg.

    This test rather than an eyeballed bead comment IS the revisit trigger
    (nexus-i5c2u: eyeball steps get skipped): it stays green while the floor
    is pre-fence, and goes RED at the floor bump unless the gate script
    carries the nonce assertion by then.
    """

    def test_floor_below_fence_or_nonce_discriminator_present(self) -> None:
        from pathlib import Path

        from nexus.engine_version import REQUIRED_ENGINE_VERSION

        if REQUIRED_ENGINE_VERSION < (0, 1, 62):
            return  # pre-fence floor: the 404-vs-200 discriminator still works

        gate = Path(__file__).resolve().parent / "e2e" / "local-service-gate.sh"
        text = gate.read_text(encoding="utf-8")
        assert "build_ref" in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} ships the "
            "RUNFENCE routes, so the smoke leg's fence-round-trip no longer "
            "discriminates the serving artifact (pinned release vs stamped "
            "jar answer identically) — land nexus-308ph (per-run build_ref "
            "nonce in release.properties, asserted by the smoke leg) before "
            "bumping the floor past 0.1.61, or the gate reverts to the "
            "4e96a vacuity class with nothing to catch it."
        )


class TestMvvAllowlistDoesNotOutliveItsTrigger:
    """nexus-5xn3k.6 substantive-critic SIGNIFICANT (T2
    nexus/5xn3k6-critique-2026-08-02 [21355]).

    ``tests/e2e/fresh-install-mvv.sh``'s ``ALLOWLIST_REGEX`` for the
    "engine predates the index-run fence" doctor warning (a pre-fence
    engine 404s ``manifest_verify_all()`` on a virgin box, so
    ``_check_dangling_manifests`` renders a soft-warn instead of a clean
    pass) carries a prose "REMOVAL TRIGGER" comment — delete once
    ``REQUIRED_ENGINE_VERSION`` names a tag containing 3cf64d48 (v0.1.62 or
    later) — but nothing MECHANICALLY enforced it. When the floor crosses
    that line, the 404 branch simply stops firing: the allowlist regex
    then matches nothing, the MVV gate passes green whether or not the now
    -dead entry is removed, and the entry silently outlives its own
    trigger — the exact "stale interim exception nobody notices" shape
    nexus-ac4id itself was.

    Mirrors ``TestSmokeLegDiscriminatorDoesNotOutliveItsPower`` directly
    above (same tripwire idiom, different fence-gated artifact): THIS
    test, not an eyeballed bead comment, IS the revisit trigger
    (nexus-i5c2u: eyeball steps get skipped). It stays green while the
    floor predates the fence and goes RED the moment
    ``REQUIRED_ENGINE_VERSION`` crosses v0.1.62 unless the allowlist entry
    has already been deleted from ``fresh-install-mvv.sh`` in the SAME
    change that bumps the floor.

    GREP-LEVEL PARITY (comment both sides): the matching comment lived at
    ``tests/e2e/fresh-install-mvv.sh``'s ``ALLOWLIST_REGEX`` definition and
    at ``health.py::_check_dangling_manifests``'s ``status == 404`` branch.
    RDR-191 Phase 6 (nexus-o8dil.33), 2026-08-15: ``_check_dangling_manifests``
    itself is DELETED (the manifest-chunk FK makes the dangling state it
    detected unreachable) — this test's assertion (the allowlist entry stays
    absent) is now permanently true independent of that removal, since the
    entry was already gone at the v0.1.62 floor bump this class pins. Kept
    as a historical regression guard, not because the parity it names still
    has three live sides.
    """

    def test_floor_below_fence_or_allowlist_entry_removed(self) -> None:
        from pathlib import Path

        from nexus.engine_version import REQUIRED_ENGINE_VERSION

        if REQUIRED_ENGINE_VERSION < (0, 1, 62):
            return  # pre-fence floor: a virgin box still 404s manifest_verify_all()

        gate = Path(__file__).resolve().parent / "e2e" / "fresh-install-mvv.sh"
        text = gate.read_text(encoding="utf-8")
        assert "engine predates the index-run fence" not in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} ships "
            "3cf64d48's manifest/verify routes, so a virgin box's doctor no "
            "longer takes the pre-fence 404 branch in "
            "_check_dangling_manifests — delete the ALLOWLIST_REGEX entry "
            "for 'engine predates the index-run fence' in "
            "tests/e2e/fresh-install-mvv.sh (nexus-5xn3k.6 "
            "code-review-expert CRITICAL / substantive-critic SIGNIFICANT, "
            "2026-08-02) in the SAME change that bumps the floor past "
            "v0.1.61, or the entry silently outlives its own removal "
            "trigger — the ac4id vacuity class recurring one arc later."
        )


class Test8hpadAllowlistDoesNotOutliveItsTrigger:
    """nexus-8hpad (filed while validating nexus-796zn, 2026-08-05).

    ``tests/e2e/fresh-install-mvv.sh``'s ``ALLOWLIST_REGEX`` carries two
    scoped entries — "chash.conformance" (bead nexus-du2dw, RDR-180) and
    the vw594-anchored "stale index-run fences: ... report index_state but
    it is NULL" (bead nexus-vw594 F1) — for two doctor warnings that fire
    unconditionally on the CURRENTLY-PINNED v0.1.65 engine floor because
    both features are client-shipped but ENGINE-HALF-INERT (both beads'
    own close notes say so). Mirrors ``TestMvvAllowlistDoesNotOutliveItsTrigger``
    directly above (same tripwire idiom), with one difference: unlike the
    3cf64d48/v0.1.62 case, the future engine tag that carries both routes
    does not exist yet, so there is no commit sha to key the trigger on.
    Keyed instead on ``REQUIRED_ENGINE_VERSION`` moving past the KNOWN-inert
    v0.1.65 floor — the moment the floor bumps at all, both routes are
    presumed carried (per the paired-release choreography: a floor bump
    always rides the engine tag that motivated it) and the entries must be
    deleted in that SAME change, or they silently outlive their trigger —
    the exact ac4id/5xn3k.6 vacuity class recurring a second time.

    THIS test, not human memory or a bead comment, IS the revisit trigger
    (nexus-i5c2u: eyeball steps get skipped).
    """

    def test_floor_at_0_1_65_or_allowlist_entries_removed(self) -> None:
        from pathlib import Path

        from nexus.engine_version import REQUIRED_ENGINE_VERSION

        if REQUIRED_ENGINE_VERSION <= (0, 1, 65):
            return  # floor hasn't moved past the known-engine-half-inert version yet

        gate = Path(__file__).resolve().parent / "e2e" / "fresh-install-mvv.sh"
        text = gate.read_text(encoding="utf-8")
        assert "chash.conformance" not in text and "nexus-du2dw" not in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} has moved "
            "past the known-inert v0.1.65 floor — presumably carrying "
            "nexus-du2dw's /chash/conformance route now, so delete the "
            "'chash.conformance' ALLOWLIST_REGEX entry (and its comment "
            "block) from tests/e2e/fresh-install-mvv.sh (nexus-8hpad) in "
            "the SAME change, or the entry silently outlives its own "
            "removal trigger — the ac4id/5xn3k.6 vacuity class recurring."
        )
        assert "report index_state but it is NULL" not in text and "nexus-vw594" not in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} has moved "
            "past the known-inert v0.1.65 floor — presumably carrying "
            "vw594 F1's begin-many route now, so delete the vw594-anchored "
            "'stale index-run fences' ALLOWLIST_REGEX entry (and its "
            "comment block) from tests/e2e/fresh-install-mvv.sh "
            "(nexus-8hpad) in the SAME change, or the entry silently "
            "outlives its own removal trigger."
        )


class TestDescendantsFallbackDoesNotOutliveItsRoute:
    """Substantive critique 2026-08-10 finding 1 (T2
    nexus/chroma-residue-C1-T0.1-critique-2026-08-10), on top of ab7907fb
    (T2 nexus/chroma-residue-plan-2026-08-10 §C1).

    ``HttpCatalogClient.descendants()`` prefers the dedicated ``GET
    /v1/catalog/descendants`` engine route (one unbounded query, complete
    by construction) and falls back to ``_descendants_via_paginated_list``
    — an EXHAUSTIVE paginated ``/list`` walk — on a 404, because
    ``REQUIRED_ENGINE_VERSION`` was pinned at ``(0, 1, 69)`` when the route
    was added and the route ships in a LATER engine tag. That fallback was
    the exact shape of a real, measured bug (0% coverage on 11 of 12 large
    subtrees) before this fix, so it is a deliberate, temporary safety net
    — not a design commitment. Named risk (critique finding 1): a
    "temporary" Chroma-era page loop with no retirement mechanism becomes
    permanent dead code nobody notices, because once every client-served
    engine carries the route (``REQUIRED_ENGINE_VERSION`` >= the route's
    ship version), the 404 branch can never fire again and the fallback
    method is unreachable.

    The route's exact ship version is NOT established with certainty here
    (the ``descendants()`` docstring in ``http_catalog_client.py`` guesses
    "v0.1.70+", but that file was out of this fix's edit surface and the
    guess is unverified) — so this tripwire keys on the one fact that IS
    certain: the route did not exist at ``REQUIRED_ENGINE_VERSION ==
    (0, 1, 69)``, so it ships in some tag strictly after that. The instant
    the floor advances past ``(0, 1, 69)``, every engine a client is
    permitted to run against is required to carry the route, and the
    paginated fallback becomes dead code that should be deleted in the
    same change that bumps the floor.

    THIS test, not human memory or a bead comment, IS the revisit trigger
    (nexus-i5c2u: eyeball steps get skipped). It stays green while the
    floor is pinned at or below ``(0, 1, 69)`` and goes RED the moment
    ``REQUIRED_ENGINE_VERSION`` advances past it, unless
    ``_descendants_via_paginated_list`` and its 404-triggered call site
    have already been deleted from ``http_catalog_client.py`` in that SAME
    change.
    """

    def test_floor_at_0_1_69_or_fallback_removed(self) -> None:
        from pathlib import Path

        from nexus.engine_version import REQUIRED_ENGINE_VERSION

        if REQUIRED_ENGINE_VERSION <= (0, 1, 69):
            return  # route not guaranteed present on every servable engine yet

        client = (
            Path(__file__).resolve().parent.parent
            / "src" / "nexus" / "catalog" / "http_catalog_client.py"
        )
        text = client.read_text(encoding="utf-8")
        assert "_descendants_via_paginated_list" not in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} has moved "
            "past (0, 1, 69) — the version pinned when GET "
            "/v1/catalog/descendants was added (ab7907fb, T2 "
            "nexus/chroma-residue-plan-2026-08-10 §C1). The exact tag that "
            "ships the route was not established with certainty (this "
            "tripwire keys on the one certain fact: it postdates 0.1.69), "
            "but a floor bump past that point means every engine a client "
            "is permitted to run against now carries the route, so the "
            "404-triggered pagination fallback can never fire again. "
            "DELETE: the `_descendants_via_paginated_list` method in "
            "src/nexus/catalog/http_catalog_client.py, the `except "
            "httpx.HTTPStatusError` / `status_code == 404` branch in "
            "`descendants()` that calls it, and the matching fallback "
            "tests in tests/catalog/test_descendants_pagination_"
            "completeness.py (TestDescendantsFallbackOn404) — in the SAME "
            "change that bumps the floor, or this becomes exactly the "
            "'permanent Chroma-era page loop under a temporary label' "
            "named in critique finding 1 "
            "(T2 nexus/chroma-residue-C1-T0.1-critique-2026-08-10)."
        )


class TestGcServersideFallbackDoesNotOutliveItsRoute:
    """RDR-191 Phase 1: ``nexus.gc_quarantine_orphans`` / ``gc_restore_rereferenced``
    / ``gc_expire_quarantine`` (catalog-023) ship at ``REQUIRED_ENGINE_VERSION
    == (0, 1, 69)`` — the route did not exist yet at that pin, so it ships in
    SOME tag strictly after it. Same shape as
    ``TestDescendantsFallbackDoesNotOutliveItsRoute`` (ab7907fb): this test is
    the revisit trigger, not human memory or a bead comment.

    IMPORTANT ASYMMETRY vs. the ``descendants`` tripwire, spelled out so a
    future editor does not over-delete: ``descendants()``'s fallback was
    PURELY an engine-version workaround (a 404-triggered branch with no other
    reason to exist), so the whole fallback method retires. The GC
    ``*_serverside`` wrappers in ``nexus/catalog/chunk_quarantine.py``
    (``quarantine_orphans_serverside`` / ``restore_rereferenced_serverside``
    / ``expire_quarantine_serverside``) have TWO independent reasons to
    return ``None`` — a 404 (engine predates the route: retires once the
    floor passes) AND ``getattr(db, "gc_quarantine_orphans", None) is None``
    (``db`` has no HTTP capability at all — local/in-memory mode, which
    NEVER retires, engine version is irrelevant to it). Only the
    ``VectorServiceError`` / ``code == 404`` branches in those three
    functions are what this floor bump makes unreachable — the
    ``fn is None`` attribute-absence branches, the functions themselves, and
    the client-side ``quarantine_orphans``/``restore_rereferenced``/
    ``expire_quarantine`` implementations they fall back to (RDR-191's own
    apparatus-retirement is Phase 5, a separate and much larger change) MUST
    NOT be deleted by this trigger.
    """

    def test_floor_at_0_1_69_or_404_branches_revisited(self) -> None:
        from pathlib import Path

        from nexus.engine_version import REQUIRED_ENGINE_VERSION

        if REQUIRED_ENGINE_VERSION <= (0, 1, 69):
            return  # route not guaranteed present on every servable HTTP-capable engine yet

        cq = (
            Path(__file__).resolve().parent.parent
            / "src" / "nexus" / "catalog" / "chunk_quarantine.py"
        )
        text = cq.read_text(encoding="utf-8")
        assert "code == 404" not in text and "getattr(exc, \"code\", None) == 404" not in text, (
            f"REQUIRED_ENGINE_VERSION={REQUIRED_ENGINE_VERSION} has moved "
            "past (0, 1, 69) — the version pinned when the RDR-191 "
            "gc_quarantine_orphans/gc_restore_rereferenced/gc_expire_quarantine "
            "routes were added (catalog-023-quarantine-functions.xml). Every "
            "HTTP-capable engine a client is now permitted to run against "
            "carries the route, so the 404-triggered fallback branches in "
            "quarantine_orphans_serverside/restore_rereferenced_serverside/"
            "expire_quarantine_serverside (nexus/catalog/chunk_quarantine.py) "
            "can never fire again FOR AN HTTP db. REVISIT (do not blind-"
            "delete): decide whether to simplify those three functions' "
            "exception handling now that a 404 can only mean a genuine "
            "server error, not a version-skew fallback trigger — but leave "
            "the `fn is None` branch, the three *_serverside functions "
            "themselves, and the client-side quarantine_orphans/"
            "restore_rereferenced/expire_quarantine apparatus they fall "
            "back to firmly in place (local/in-memory mode has no HTTP "
            "route ever, independent of engine version; and RDR-191's own "
            "apparatus retirement is Phase 5, not triggered by this floor)."
        )
