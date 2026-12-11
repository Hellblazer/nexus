# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 review 1 (nexus-2jomg.2, Sam 2026-12-11, T2 nexus/sam-ruling-rdr258-review-1-2026-12-11 ruling 3).

A citation check (``docs_reference_rot``) fails an item per dangling citation, and its item path is the citing file. A cited RDR
landing resolves such an item without anyone touching the citing text: the doc it names now exists. Sam ruled that this is
not a guard catch; only a correction to the citing text is. ``check_review.py`` therefore counts, for a check named in
``CITING_TEXT_CHECKS``, only a range that changed the file an item was reported in. The generic rule (a guarded path touched
and the failing count fell) stays for every other check.
"""
from __future__ import annotations

import pytest
from _check_review_fixture import STEM, check, history, load, record

cr = load()

CITATIONS_BEFORE = ["docs/a.md:10", "docs/b.md:20"]
CITATIONS_AFTER = ["docs/a.md:10"]
GUARDS = "nexus-1; docs/"


@pytest.fixture
def citing_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register the fixture's check as a citation check, as ``test_docs_reference_rot`` is in the real tree."""
    monkeypatch.setattr(cr, "CITING_TEXT_CHECKS", frozenset({STEM}))


def _catches(tmp_path, fix_files: dict[str, str]) -> int:
    repo, art, _ = history(tmp_path, guards=GUARDS, fix_files=fix_files, items_before=CITATIONS_BEFORE, items_after=CITATIONS_AFTER)
    return check(record(cr, repo, art))["catches_total"]


def test_the_real_docs_reference_rot_check_is_a_citation_check() -> None:
    assert "test_docs_reference_rot" in cr.CITING_TEXT_CHECKS


def test_a_cited_rdr_landing_resolves_the_citation_and_is_not_a_catch(tmp_path, citing_check) -> None:
    # docs/b.md cited an RDR that did not exist; the RDR lands under docs/rdr, the citing file is untouched
    repo, art, _ = history(tmp_path, guards=GUARDS, fix_files={"docs/rdr/rdr-264.md": "landed\n"},
                           items_before=CITATIONS_BEFORE, items_after=CITATIONS_AFTER)
    c = check(record(cr, repo, art))
    assert c["catches_total"] == 0 and c["catches"] == [] and c["due"] is True


def test_a_correction_to_the_citing_text_is_a_catch(tmp_path, citing_check) -> None:
    repo, art, sha = history(tmp_path, guards=GUARDS, fix_files={"docs/b.md": "the citation, corrected\n"},
                             items_before=CITATIONS_BEFORE, items_after=CITATIONS_AFTER)
    c = check(record(cr, repo, art))
    assert c["catches_total"] == 1 and c["due"] is False
    (catch,) = c["catches"]
    assert catch["items_resolved"] == ["docs/b.md"] and "docs/b.md" in catch["guard_files"]
    assert (catch["from_sha"], catch["to_sha"]) == (sha["d31"], sha["d30"])


def test_a_landing_and_a_correction_in_one_range_counts_once_for_the_correction(tmp_path, citing_check) -> None:
    assert _catches(tmp_path, {"docs/rdr/rdr-264.md": "landed\n", "docs/b.md": "corrected\n"}) == 1


def test_without_the_registration_the_same_landing_is_a_catch_by_the_generic_rule(tmp_path) -> None:
    """The control: the rule is the registration's, not a change to the generic catch rule."""
    assert _catches(tmp_path, {"docs/rdr/rdr-264.md": "landed\n"}) == 1
