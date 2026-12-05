# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-229 P4.4 (nexus-p2m1x.38): a recovery bundle below format 3 is refused.

Format 3 (P3.9) is the first format that carries each collection's registry row. A bundle of format 2 or older
carries collection NAMES only, which a P3.9 client still imports through the name path. P4.4 refuses it instead,
with a message that says to re-export from the source install and names the last conexus release line that imports
it (the RDR's item 10: a bundle may outlive its source, so the user must learn which release can still restore it).

The refusal is a property of the bundle's header, so it fires in ``read_bundle`` before any record is parsed, which
``import_bundle`` and ``nx catalog import`` both call before they write or connect.
"""
from __future__ import annotations

import json

import pytest
from click.testing import CliRunner

import nexus.catalog.recovery_bundle as rb
import nexus.errors as errors
from nexus.cli import main

#: A name-only bundle's note and link, in the shape the older writers produced.
_NOTE = {"record": "knowledge_doc", "source_uri": "nx-note://knowledge__p44__voyage-context-3__v1/n1",
         "collection": "knowledge__p44__voyage-context-3__v1", "title": "n1", "tags": [], "category": "",
         "content": "p44 body"}
_LINK = {"record": "link", "from_source_uri": "nx-note://knowledge__p44__voyage-context-3__v1/n1",
         "to_source_uri": "nx-note://knowledge__p44__voyage-context-3__v1/n1", "link_type": "relates",
         "from_span": "", "to_span": "", "created_by": "user"}


def _bundle(tmp_path, version: int | None, *, name: str = "old.jsonl"):
    """A well-formed bundle whose header carries ``format_version`` *version* (``None``: the key is absent)."""
    header = {"format": "nexus-recovery-bundle", "exported_at": "2026-11-01T00:00:00Z",
              "knowledge_docs": 1, "links": 1, "ghosts_skipped": 0, "notes_incomplete": 0}
    if version is not None:
        header["format_version"] = version
    path = tmp_path / name
    path.write_text("".join(json.dumps(r) + "\n" for r in (header, _NOTE, _LINK)), encoding="utf-8")
    return path


class _Untouchable:
    """Stands in for the catalog reader, writer and T3: any use fails the test, so a refused import is shown to have
    written (and read) nothing."""

    def __getattr__(self, name: str):
        raise AssertionError(f"a refused bundle touched {name!r}")


@pytest.mark.parametrize("version", [None, 0, 1, 2])
def test_a_bundle_below_format_3_is_refused_by_read_bundle(tmp_path, version):
    path = _bundle(tmp_path, version)
    with pytest.raises(errors.RecoveryBundleFormatTooOldError) as info:
        rb.read_bundle(path)
    err = info.value
    assert err.bundle_version == (version or 0)
    assert err.min_supported == rb.MIN_SUPPORTED_RECOVERY_FORMAT_VERSION == 3
    assert isinstance(err, ValueError) and isinstance(err, errors.NexusError)


def test_the_message_says_to_re_export_and_names_the_last_release_that_imports_it(tmp_path):
    path = _bundle(tmp_path, 2)
    with pytest.raises(errors.RecoveryBundleFormatTooOldError) as info:
        rb.read_bundle(path)
    text = str(info.value)
    assert "re-export" in text
    assert rb.LAST_LEGACY_BUNDLE_IMPORT_VERSION == "8.25"
    assert f"conexus {rb.LAST_LEGACY_BUNDLE_IMPORT_VERSION}.x" in text
    assert str(path) in text and "format_version 2" in text
    # An install that wrote format 2 is older than 8.5.6 and would write it again: the advice is to upgrade first.
    assert rb.FIRST_ROW_BUNDLE_RELEASE == "8.5.6" and "8.5.6" in text
    assert f"{rb.LAST_LEGACY_BUNDLE_IMPORT_VERSION}.x" in text and "8.25" in text


@pytest.mark.parametrize("version", [None, 0], ids=["missing", "zero"])
def test_a_header_with_a_missing_or_zero_format_version_says_it_is_unusable(tmp_path, version):
    """A missing key and an explicit 0 read the same, so the wording is true for both."""
    with pytest.raises(errors.RecoveryBundleFormatTooOldError, match="no usable format_version") as info:
        rb.read_bundle(_bundle(tmp_path, version))
    assert info.value.bundle_version == 0


def test_the_header_reader_the_cli_calls_refuses_it_too(tmp_path):
    with pytest.raises(errors.RecoveryBundleFormatTooOldError):
        rb.read_bundle_header(_bundle(tmp_path, 1))


def test_import_bundle_refuses_a_format_2_bundle_before_any_read_or_write(tmp_path):
    writes: list[dict] = []
    gone = _Untouchable()
    with pytest.raises(errors.RecoveryBundleFormatTooOldError):
        rb.import_bundle(gone, gone, gone, _bundle(tmp_path, 2), import_doc=lambda t3, rec: writes.append(rec))
    assert writes == [], "no note was handed to the writer"


def test_the_cli_refuses_with_one_message_exit_1_and_connects_to_nothing(tmp_path, monkeypatch):
    path = _bundle(tmp_path, 2)
    touched: list[str] = []
    monkeypatch.setattr("nexus.commands.catalog._get_catalog", lambda: touched.append("reader") or object())
    monkeypatch.setattr("nexus.commands.catalog._get_catalog_writer", lambda: touched.append("writer") or object())
    monkeypatch.setattr("nexus.db.make_t3", lambda: touched.append("t3") or object())
    result = CliRunner().invoke(main, ["catalog", "import", str(path)])
    assert result.exit_code == 1, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert "Traceback" not in result.output
    assert "re-export" in result.output and f"conexus {rb.LAST_LEGACY_BUNDLE_IMPORT_VERSION}.x" in result.output
    assert touched == [], "the header is refused before the command connects to anything"


def test_the_floor_is_the_first_row_carrying_format_and_format_3_still_reads(tmp_path):
    assert rb.MIN_SUPPORTED_RECOVERY_FORMAT_VERSION == 3 <= rb.MAX_SUPPORTED_RECOVERY_FORMAT_VERSION
    header, records = rb.read_bundle(_bundle(tmp_path, 3))
    assert header["format_version"] == 3 and [r["record"] for r in records] == ["knowledge_doc", "link"]
