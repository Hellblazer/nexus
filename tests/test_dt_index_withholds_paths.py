# SPDX-License-Identifier: AGPL-3.0-or-later
"""Under Claude Code, ``nx dt index`` names no file of an excluded or sensitive record (nexus-1gmnm).

A path leads a model to the content, so every route out counts: the command's own lines, the errors it
raises, its log events, and whatever the indexer below it logs or prints about the file. The records
are fakes; the per-record indexer (``nexus.commands.dt._index_record``) is faked to speak of the file
the way the real pipeline can.
"""
from __future__ import annotations

import logging
import sys
import warnings

import click
import pytest
import structlog
from click.testing import CliRunner

import nexus.commands.dt as dtcmd
import nexus.devonthink as dt_mod
from nexus.cli import main
from nexus.devonthink import DtRecord
from tests._module_seam import setattr_in

SECRET = "Salary review"
UUID_A = "8EDC855D-213F-40AD-A9CF-9543CC76476B"
UUID_B = "1F05B518-6F8C-4020-B511-40EE0FF79EDD"
BGE_DOCS = "docs__withhold__bge-base-en-v15-768__v1"


class _Catalog:
    """``by_source_uri`` over a set of sensitive URIs; ``down`` fails every read."""

    def __init__(self) -> None:
        self.sensitive: set[str] = set()
        self.down = False
        self.reads = 0

    def by_source_uri(self, uri: str):
        self.reads += 1
        if self.down:
            raise OSError("catalog unreachable")
        if uri in self.sensitive:
            return type("Entry", (), {"tumbler": "1.2.3", "sensitive": True, "alias_of": ""})()
        return None

    def resolve_many(self, tumblers):
        return {}


@pytest.fixture
def catalog(monkeypatch):
    cat = _Catalog()
    monkeypatch.setattr("nexus.doc_sensitivity._catalog_reader", lambda: cat)
    return cat


@pytest.fixture(autouse=True)
def _claude_code(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr("nexus.sensitive_write.require_sensitive_engine", lambda what: None)


def _terminal(monkeypatch) -> None:
    monkeypatch.delenv("CLAUDECODE", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)


def _secret_path(tmp_path, suffix: str = ".md") -> str:
    folder = tmp_path / "Inbox.dtBase2" / "Files.noindex"
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{SECRET}{suffix}"
    p.write_text("body")
    return str(p)


def _records(monkeypatch, *recs) -> None:
    monkeypatch.setattr("nexus.commands.dt._gather_records", lambda **kw: list(recs))


def _indexer(monkeypatch, behaviour) -> None:
    monkeypatch.setattr(dtcmd, "_index_record", lambda uuid, path, **kw: behaviour(uuid, path))


def _run(*extra: str):
    return CliRunner().invoke(main, ["dt", "index", "--uuid", UUID_A, "--collection", BGE_DOCS, *extra])


def _said(result) -> str:
    return result.output + result.stderr


def _noisy(uuid: str, path: str) -> None:
    """Every way the pipeline below ``dt index`` can speak of a file."""
    structlog.get_logger("nexus.doc_indexer").warning("indexer_probe", path=path)
    structlog.get_logger("nexus.doc_indexer").error("indexer_probe_uri", source=f"file://{path}")
    logging.getLogger("third.party").warning("could not open %s", path)
    try:
        raise OSError(f"no such file: {path}")
    except OSError:
        logging.getLogger("third.party").exception("read failed")
    click.echo(f"reading {path}")
    click.echo(f"note: {path.rsplit('/', 1)[1]}", err=True)
    print(path, file=sys.stderr)
    warnings.warn(f"odd file {path}", stacklevel=1)


def _excluded(path, catalog):
    return DtRecord(UUID_A, path, excluded=True), []


def _sensitive_row(path, catalog):
    catalog.sensitive.add("file://" + path)
    return DtRecord(UUID_A, path), []


def _sensitive_flag(path, catalog):
    return DtRecord(UUID_A, path), ["--sensitive"]


def _unreadable(path, catalog):
    catalog.down = True
    return DtRecord(UUID_A, path), []


WHY = {"excluded": _excluded, "sensitive_row": _sensitive_row, "sensitive_flag": _sensitive_flag,
       "unreadable": _unreadable}


@pytest.mark.parametrize("chunks", [0, 3], ids=["unchanged", "indexed"])
@pytest.mark.parametrize("why", WHY)
def test_a_real_run_names_no_file(monkeypatch, tmp_path, catalog, why, chunks):
    record, args = WHY[why](_secret_path(tmp_path), catalog)
    _records(monkeypatch, record)

    def behaviour(uuid, path):
        _noisy(uuid, path)
        return True, chunks

    _indexer(monkeypatch, behaviour)

    result = _run(*args)

    assert result.exit_code == 0, _said(result)
    assert SECRET not in _said(result)
    assert "indexer_probe" in _said(result)  # the event is kept; only the name is taken out


@pytest.mark.parametrize("error", [RuntimeError, ValueError, OSError])
def test_a_failed_record_names_no_file(monkeypatch, tmp_path, catalog, error):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))

    def behaviour(uuid, path):
        raise error(f"cannot read {path}")

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert result.exit_code != 0
    assert SECRET not in _said(result) and UUID_A in result.output


def test_a_run_level_error_names_no_file(monkeypatch, tmp_path, catalog):
    from nexus.errors import NexusError

    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))

    def behaviour(uuid, path):
        raise NexusError(f"the service refused {path}")

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert result.exit_code != 0
    assert SECRET not in _said(result) + repr(result.exception)
    assert "the service refused" in _said(result)


def test_a_non_file_record_that_is_skipped_names_no_file(monkeypatch, tmp_path, catalog):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path, ".webarchive"), excluded=True))

    result = _run()

    assert result.exit_code == 0, _said(result)
    assert SECRET not in _said(result) and "1 skipped" in result.output


def test_a_plain_record_beside_a_withheld_one_keeps_its_name(monkeypatch, tmp_path, catalog):
    plain = tmp_path / "Garden notes.md"
    plain.write_text("body")
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True), DtRecord(UUID_B, str(plain)))

    def behaviour(uuid, path):
        raise RuntimeError("extraction failed")

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert "Garden notes.md" in result.output and SECRET not in _said(result)


def test_the_unchanged_line_is_the_uuid_alone(monkeypatch, tmp_path, catalog):
    _terminal(monkeypatch)
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path)))
    _indexer(monkeypatch, lambda uuid, path: (True, 0))

    result = _run()

    line = next(ln for ln in result.output.splitlines() if "index fresh" in ln)
    assert line.strip() == f"skipped: index fresh (use --force)  {UUID_A}"


def test_a_terminal_sees_the_names_and_pays_no_catalog_reads(monkeypatch, tmp_path, catalog):
    _terminal(monkeypatch)
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))

    def behaviour(uuid, path):
        _noisy(uuid, path)
        return True, 1

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert SECRET in _said(result)
    assert catalog.reads == 0
    assert _run("--dry-run").exit_code == 0 and catalog.reads == 0


@pytest.mark.parametrize("selector", [["--selection"], ["--tag", "t"], ["--group", "/G"], ["--smart-group", "S"]])
def test_an_unreadable_exclusion_flag_logs_no_path(monkeypatch, tmp_path, catalog, selector):
    path = _secret_path(tmp_path)
    setattr_in(monkeypatch, "nexus.devonthink", "sys.platform", "darwin")
    monkeypatch.setattr(dt_mod, "_dt_major_version", lambda: 4)
    monkeypatch.setattr("nexus.devonthink._run_osascript", lambda script, timeout: f"{UUID_A}\t{path}\t?\n")

    result = CliRunner().invoke(main, ["dt", "index", *selector, "--dry-run"])

    assert result.exit_code == 0, _said(result)
    assert "dt_exclusion_unreadable_fail_closed" in _said(result)
    assert SECRET not in _said(result)
    line = next(ln for ln in result.output.splitlines() if ln.startswith(f"  {UUID_A}\t"))
    assert "could not be read" in line and "excluded from AI" not in line, line


def test_the_closing_error_of_a_mineru_stop_names_no_file(monkeypatch, tmp_path, catalog):
    """click prints the run's closing error after the command has returned, so the message itself is cleaned."""
    from nexus import pdf_stack
    from nexus.pdf_extractor import MineruSystemicFailure

    monkeypatch.setattr(pdf_stack, "ensure_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(pdf_stack, "refuse_bad_mineru_bounds", lambda *a, **k: None)
    path = _secret_path(tmp_path, ".pdf")
    _records(monkeypatch, DtRecord(UUID_A, path, excluded=True), DtRecord(UUID_B, path, excluded=True))

    def behaviour(uuid, path):
        raise MineruSystemicFailure("timeout", "", [1, 2], f"{SECRET}.pdf")

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert result.exit_code != 0
    assert "Stopped:" in result.output and "not attempted" in result.output
    assert SECRET not in _said(result), _said(result)
