# SPDX-License-Identifier: AGPL-3.0-or-later
"""8.7.1: a completed re-embed's status line names the deleted source by the label the engine recorded for it.

The engine keeps ``source_collection`` as the stand-in ``(deleted collection <id>)`` for a source whose registry row the cutover deleted
(it matches jobs by that value) and, for a job that recorded the label, sends it beside as ``source_label``. A row without the key
(an older engine, a live source, a job that recorded none) prints as before.
"""
from __future__ import annotations

from nexus.commands.collection import _job_line
from nexus.reembed_job import source_shown

LABEL = "docs__owner__bge-base-en-v15-768__v1"
STAND_IN = "(deleted collection 7)"


def _job(**over: object) -> dict:
    job: dict = {
        "job_id": "j1", "state": "done", "disposition": "deleted",
        "source_collection": STAND_IN, "target_collection": "docs__owner__minilm-l6-v2-384__v1",
        "documents_moved": 3, "documents_skipped": 0, "chunks_embedded": 9, "chunks_reused": 0, "tokens_billed": 12,
    }
    job.update(over)
    return job


def test_a_deleted_source_prints_by_its_recorded_label() -> None:
    line = _job_line(_job(source_label=LABEL))
    assert f"{LABEL} (deleted) -> docs__owner__minilm-l6-v2-384__v1" in line
    assert "deleted collection 7" not in line


def test_a_row_with_no_label_prints_as_before() -> None:
    assert f"{STAND_IN} -> docs__owner__minilm-l6-v2-384__v1" in _job_line(_job())
    assert source_shown(_job(source_collection=LABEL)) == LABEL
    assert source_shown(_job(source_label=None)) == STAND_IN
    assert source_shown(_job(source_label="")) == STAND_IN


def test_the_doctor_row_names_a_deleted_source_by_its_recorded_label() -> None:
    """``nx doctor``'s re-embed row and its failed-job fixes print the label, not the stand-in; the stand-in stays for a row with none."""
    from nexus.health import _reembed_failed_fixes, _reembed_job_summary

    labelled = _job(state="failed", failure_reason="token_cap", source_label=LABEL)
    assert f"j1 {LABEL} (deleted) -> docs__owner__minilm-l6-v2-384__v1" in _reembed_job_summary(labelled)
    assert "deleted collection" not in _reembed_job_summary(labelled)
    fixes = _reembed_failed_fixes(labelled)
    assert any(f"releases {LABEL} (deleted)" in f for f in fixes)
    assert not any("deleted collection" in f for f in fixes)

    unlabelled = _job(state="failed", failure_reason="token_cap")
    assert f"j1 {STAND_IN} -> " in _reembed_job_summary(unlabelled)
    assert any(f"releases {STAND_IN}" in f for f in _reembed_failed_fixes(unlabelled))
