# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zir6y: the pure parts of ``nx catalog update --bib-* / --clear-bib / --meta-unset``.

The command against a real engine is ``tests/integration/test_zir6y_catalog_update_bib.py``; this file pins the value
rules and the exact fields the command hands the writer, with no engine and no tenant.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import click
import httpx
import pytest
from click.testing import CliRunner

from nexus.catalog.tumbler import Tumbler
from nexus.cli import main
from nexus.commands.catalog_cmds.update import BIB_CLEARED, bib_fields, lacks_meta_delete, normalize_doi, split_meta

_NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("raw", [
    "10.1093/cercor/11.1.37",
    "  10.1093/CERCOR/11.1.37 ",
    "https://doi.org/10.1093/cercor/11.1.37",
    "http://dx.doi.org/10.1093/CERCOR/11.1.37",
    "doi: 10.1093/cercor/11.1.37",
])
def test_normalize_doi_strips_the_prefix_and_lowercases(raw: str) -> None:
    assert normalize_doi(raw) == "10.1093/cercor/11.1.37"


def test_clear_names_all_eight_columns_with_their_unset_value() -> None:
    assert set(bib_fields(clear=True, given={})) == set(BIB_CLEARED) and len(BIB_CLEARED) == 8
    assert bib_fields(clear=True, given={}) == BIB_CLEARED, "a bare clear stamps nothing"


def test_setting_a_value_stamps_enriched_at_and_a_clear_goes_first() -> None:
    fields = bib_fields(clear=True, given={"bib_doi": "DOI:10.1/X", "bib_year": 2001, "bib_venue": None}, now=_NOW)

    assert fields["bib_doi"] == "10.1/x" and fields["bib_year"] == 2001
    assert fields["bib_venue"] == "" and fields["bib_openalex_id"] == "", "the clear stays for columns not given"
    assert fields["bib_enriched_at"] == _NOW.isoformat()


def test_a_set_without_clear_names_only_the_given_columns() -> None:
    assert set(bib_fields(clear=False, given={"bib_venue": "Cerebral Cortex"}, now=_NOW)) == {"bib_venue", "bib_enriched_at"}
    assert bib_fields(clear=False, given={}, now=_NOW) == {}


def test_a_zero_year_is_a_value_not_an_absence() -> None:
    assert bib_fields(clear=False, given={"bib_year": 0}, now=_NOW)["bib_year"] == 0


def test_a_negative_year_or_count_is_refused() -> None:
    with pytest.raises(click.ClickException, match="bib-year"):
        bib_fields(clear=False, given={"bib_year": -1})
    with pytest.raises(click.ClickException, match="bib-citation-count"):
        bib_fields(clear=False, given={"bib_citation_count": -5})


def test_meta_null_means_delete() -> None:
    assert split_meta('{"a": 1, "b": null, "c": {"d": null}}') == ({"a": 1, "c": {"d": None}}, ["b"])


@pytest.mark.parametrize("raw", ["[1]", '"x"', "{not json"])
def test_meta_that_is_not_a_json_object_is_refused(raw: str) -> None:
    with pytest.raises(click.ClickException):
        split_meta(raw)


class _Writer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def update(self, tumbler, **fields) -> None:
        self.calls.append((str(tumbler), fields))

    def close(self) -> None:
        pass


def _wired(monkeypatch) -> _Writer:
    writer = _Writer()
    monkeypatch.setattr("nexus.commands.catalog._get_catalog", lambda: object())
    monkeypatch.setattr("nexus.commands.catalog._get_catalog_writer", lambda: writer)
    monkeypatch.setattr("nexus.commands.catalog._resolve_tumbler", lambda cat, value: Tumbler.parse(value))
    return writer


def test_meta_unset_and_a_null_meta_key_reach_the_writer_as_meta_delete_keys(monkeypatch) -> None:
    writer = _wired(monkeypatch)

    result = CliRunner().invoke(main, [
        "catalog", "update", "1.12.304", "--meta-unset", "bib_doi", "--meta", '{"keep": 1, "bib_year": null, "bib_doi": null}',
    ])

    assert result.exit_code == 0, result.output
    assert writer.calls == [("1.12.304", {"meta": {"keep": 1}, "meta_delete_keys": ["bib_doi", "bib_year"]})]


def test_meta_of_only_nulls_sends_only_the_delete_keys(monkeypatch) -> None:
    writer = _wired(monkeypatch)

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--meta", '{"bib_doi": null}'])

    assert result.exit_code == 0, result.output
    assert writer.calls == [("1.12.304", {"meta_delete_keys": ["bib_doi"]})]


@pytest.mark.parametrize("flag", [["--clear-bib"], ["--bib-doi", "10.1/x"], ["--bib-year", "0"]])
@pytest.mark.parametrize("batch", [["--owner", "1.1"], ["--search", "anything"]])
def test_bib_flags_refuse_batch_mode(monkeypatch, flag: list[str], batch: list[str]) -> None:
    writer = _wired(monkeypatch)

    result = CliRunner().invoke(main, ["catalog", "update", *batch, *flag])

    assert result.exit_code != 0 and "ONE document" in result.output, result.output
    assert writer.calls == []


# ── fix round (review + critique of 49461d8517) ──────────────────────────────────────────────────────────────────────

_EIGHT = {
    "bib_year", "bib_authors", "bib_venue", "bib_citation_count",
    "bib_semantic_scholar_id", "bib_openalex_id", "bib_doi", "bib_enriched_at",
}


def test_the_cleared_columns_are_the_eight_bib_columns() -> None:
    """A literal pin of the constant; drift against the engine is the whitelist-reading test at the end of this file."""
    assert set(BIB_CLEARED) == _EIGHT


def test_a_value_that_says_nothing_does_not_stamp_enriched_at() -> None:
    assert "bib_enriched_at" not in bib_fields(clear=False, given={"bib_year": 0}, now=_NOW)
    assert "bib_enriched_at" not in bib_fields(clear=False, given={"bib_doi": "doi:"}, now=_NOW)
    assert bib_fields(clear=True, given={"bib_year": 0}, now=_NOW)["bib_enriched_at"] == "", "a clear leaves it unset"


def test_split_meta_drops_blank_delete_keys() -> None:
    assert split_meta('{"": null, "  ": null, "a": null}') == ({}, ["a"])


def _status_error(status: int, text: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://engine/v1/catalog/update")
    response = httpx.Response(status, text=text, request=request)
    return httpx.HTTPStatusError(text, request=request, response=response)


class _OldEngineWriter(_Writer):
    """An engine whose update whitelist predates ``meta_delete_keys``: it answers 400 naming the field, writes nothing."""

    def update(self, tumbler, **fields) -> None:
        if "meta_delete_keys" in fields:
            raise _status_error(400, "updateDocument: column not updatable: 'meta_delete_keys' (allowed: [title])")
        super().update(tumbler, **fields)


def _wired_with(monkeypatch, writer: _Writer) -> _Writer:
    monkeypatch.setattr("nexus.commands.catalog._get_catalog", lambda: object())
    monkeypatch.setattr("nexus.commands.catalog._get_catalog_writer", lambda: writer)
    monkeypatch.setattr("nexus.commands.catalog._resolve_tumbler", lambda cat, value: Tumbler.parse(value))
    return writer


def test_an_old_engine_refuses_meta_unset_with_an_upgrade_message_and_writes_nothing(monkeypatch) -> None:
    writer = _wired_with(monkeypatch, _OldEngineWriter())

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--meta-unset", "bib_doi"])

    assert result.exit_code != 0
    assert "must be upgraded" in result.output and "Nothing was written" in result.output, result.output
    assert "Traceback" not in result.output and writer.calls == []


def test_an_old_engine_still_takes_clear_bib_and_says_references_was_left(monkeypatch) -> None:
    writer = _wired_with(monkeypatch, _OldEngineWriter())
    monkeypatch.setattr("nexus.commands.catalog_cmds.update.strip_chunk_bib", lambda t: 0)

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--clear-bib"])

    assert result.exit_code == 0, result.output
    assert len(writer.calls) == 1 and "meta_delete_keys" not in writer.calls[0][1]
    assert writer.calls[0][1]["bib_doi"] == "", "the bib columns went through"
    assert "meta.references was NOT removed" in result.output and "--meta-unset references" in result.output


def test_clear_bib_on_a_current_engine_removes_meta_references_too(monkeypatch) -> None:
    writer = _wired(monkeypatch)
    monkeypatch.setattr("nexus.commands.catalog_cmds.update.strip_chunk_bib", lambda t: 0)

    result = CliRunner().invoke(
        main, ["catalog", "update", "1.12.304", "--clear-bib", "--meta-unset", "other_key", "--year", "2001"],
    )

    assert result.exit_code == 0, result.output
    (_, fields), = writer.calls
    assert fields["meta_delete_keys"] == ["other_key", "references"] and fields["year"] == 2001
    assert all(fields[c] == v for c, v in BIB_CLEARED.items())


def test_a_key_both_set_and_unset_is_refused(monkeypatch) -> None:
    writer = _wired(monkeypatch)

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--meta-unset", "k", "--meta", '{"k": 1}'])

    assert result.exit_code != 0 and "name a key in one or the other" in result.output, result.output
    assert writer.calls == []


class _Entry:
    def __init__(self, tumbler: str) -> None:
        self.tumbler = Tumbler.parse(tumbler)


class _BatchWriter(_Writer):
    def __init__(self, counts: list[int]) -> None:
        super().__init__()
        self.counts = counts

    def update_many(self, updates):
        self.calls.extend((u["tumbler"], u) for u in updates)
        return self.counts


def _batch(monkeypatch, counts: list[int]) -> _BatchWriter:
    writer = _BatchWriter(counts)
    cat = type("Cat", (), {"by_owner": lambda self, owner: [_Entry("1.1.1"), _Entry("1.1.2")]})()
    monkeypatch.setattr("nexus.commands.catalog._get_catalog", lambda: cat)
    monkeypatch.setattr("nexus.commands.catalog._get_catalog_writer", lambda: writer)
    return writer


def test_a_batch_the_engine_refused_does_not_say_updated(monkeypatch) -> None:
    _batch(monkeypatch, [-1, -1])

    result = CliRunner().invoke(main, ["catalog", "update", "--owner", "1.1", "--meta-unset", "bib_doi"])

    assert result.exit_code != 0 and "refused 2 of 2 updates" in result.output and "must be upgraded" in result.output
    assert "Updated 2 entries" not in result.output


def test_a_batch_that_one_slot_refused_names_the_count(monkeypatch) -> None:
    _batch(monkeypatch, [1, -1])

    result = CliRunner().invoke(main, ["catalog", "update", "--owner", "1.1", "--author", "A"])

    assert result.exit_code != 0 and "refused 1 of 2 updates" in result.output, result.output


def test_a_batch_the_engine_took_says_updated(monkeypatch) -> None:
    _batch(monkeypatch, [1, 1])

    result = CliRunner().invoke(main, ["catalog", "update", "--owner", "1.1", "--meta-unset", "x"])

    assert result.exit_code == 0 and "Updated 2 entries" in result.output, result.output


def test_a_failed_chunk_cleanup_exits_non_zero_after_the_row_was_written(monkeypatch) -> None:
    writer = _wired(monkeypatch)

    def _boom(tumbler):
        raise RuntimeError("T3 unreachable")

    monkeypatch.setattr("nexus.commands.catalog_cmds.update.strip_chunk_bib", _boom)

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--bib-venue", "Cerebral Cortex"])

    assert result.exit_code != 0
    assert "Run the same command again" in result.output and "T3 unreachable" in result.output, result.output
    assert len(writer.calls) == 1, "the catalog row was written once, before the cleanup failed"


# ── confirmation round nits (N-A, N-B, N-C) ──────────────────────────────────────────────────────────────────────────

_CAP_400 = "updateDocument: 'meta_delete_keys' has 65 keys, more than the 64 allowed"
_SHAPE_400 = "updateDocument: 'meta_delete_keys' must be an array of non-blank strings"
_OLD_400 = "updateDocument: column not updatable: 'meta_delete_keys' (allowed: [title, author])"


def test_only_the_unknown_column_400_reads_as_an_old_engine() -> None:
    assert lacks_meta_delete(_status_error(400, _OLD_400))
    assert not lacks_meta_delete(_status_error(400, _CAP_400)), "the current engine's own cap error is not 'old engine'"
    assert not lacks_meta_delete(_status_error(400, _SHAPE_400))
    assert not lacks_meta_delete(_status_error(500, _OLD_400))
    assert not lacks_meta_delete(_status_error(400, "updateDocument: column not updatable: 'title'"))


class _CapWriter(_Writer):
    def update(self, tumbler, **fields) -> None:
        raise _status_error(400, _CAP_400)


def test_the_engines_own_cap_error_is_shown_as_the_engines_not_as_an_upgrade_request(monkeypatch) -> None:
    _wired_with(monkeypatch, _CapWriter())

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--meta-unset", "k"])

    assert result.exit_code != 0
    assert "65 keys" in result.output and "must be upgraded" not in result.output, result.output
    assert "Traceback" not in result.output


def test_a_batch_where_the_engine_refused_every_update_does_not_claim_the_others_were_written(monkeypatch) -> None:
    _batch(monkeypatch, [-1, -1])

    result = CliRunner().invoke(main, ["catalog", "update", "--owner", "1.1", "--author", "A"])

    assert result.exit_code != 0 and "refused 2 of 2 updates" in result.output
    assert "others were written" not in result.output, result.output


def test_a_batch_where_some_updates_did_not_land_is_not_reported_as_updated(monkeypatch) -> None:
    """``HttpCatalogClient.update_many`` reports a document whose per-document fallback failed as 0 (the indexer's callers
    count any truthy count as written, so it cannot be -1); a listed live entry the engine reports 0 for was not updated."""
    _batch(monkeypatch, [1, 0])

    result = CliRunner().invoke(main, ["catalog", "update", "--owner", "1.1", "--author", "A"])

    assert result.exit_code != 0 and "did not update 1 of 2" in result.output, result.output
    assert "Updated 2 entries" not in result.output


def test_clear_bib_with_supplied_references_sends_them_beside_the_delete(monkeypatch) -> None:
    """The engine removes first and merges after, so the references the operator supplied are the ones left."""
    writer = _wired(monkeypatch)
    monkeypatch.setattr("nexus.commands.catalog_cmds.update.strip_chunk_bib", lambda t: 0)

    result = CliRunner().invoke(main, ["catalog", "update", "1.12.304", "--clear-bib", "--meta", '{"references": ["a"]}'])

    assert result.exit_code == 0, result.output
    (_, fields), = writer.calls
    assert fields["meta"] == {"references": ["a"]} and fields["meta_delete_keys"] == ["references"]


def test_the_cleared_columns_are_the_ones_the_engines_update_whitelist_names() -> None:
    """Reads the engine source, so a bib column added there or dropped here goes red (the other test only compares a literal)."""
    source = (Path(__file__).resolve().parents[1] / "service/src/main/java/dev/nexus/service/db/CatalogRepository.java").read_text()
    block = source.split("UPDATABLE_DOC_COLUMNS = Set.of(", 1)[1].split(");", 1)[0]
    engine_bib = set(re.findall(r'"(bib_[a-z_]+)"', block))
    assert len(engine_bib) == 8, f"the scan found {sorted(engine_bib)}: the engine's whitelist moved, fix the scan"
    assert engine_bib == set(BIB_CLEARED)
