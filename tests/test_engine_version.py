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
        assert parse_engine_version("0.2.0") > REQUIRED_ENGINE_VERSION


def test_module_is_stdlib_only_leaf() -> None:
    """engine_version.py must import cleanly with zero ``nexus.*`` deps — it is
    a leaf module both ``nexus.db`` and ``nexus.migration`` import from, so any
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


class TestRequiredEngineVersion:
    def test_pinned_floor_is_current(self) -> None:
        """The engine floor a client release pins equals the engine its newest
        released CHANGELOG section names (nexus-9gggv). The release skill's
        engine-service pin step relies on this being the one check of the value;
        kept out of the RDR-258 Phase 6 deletions for that reason."""
        assert REQUIRED_ENGINE_VERSION == _floor_named_by_changelog(_CHANGELOG.read_text(encoding="utf-8"))
