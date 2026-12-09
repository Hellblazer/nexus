# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zir6y: the pure parts of ``nx catalog update --bib-* / --clear-bib / --meta-unset``.

The command against a real engine is ``tests/integration/test_zir6y_catalog_update_bib.py``; this file pins the value
rules and the exact fields the command hands the writer, with no engine and no tenant.
"""
from __future__ import annotations

from datetime import UTC, datetime

import click
import pytest
from click.testing import CliRunner

from nexus.catalog.tumbler import Tumbler
from nexus.cli import main
from nexus.commands.catalog_cmds.update import BIB_CLEARED, bib_fields, normalize_doi, split_meta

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
