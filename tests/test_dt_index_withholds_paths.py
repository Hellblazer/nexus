# SPDX-License-Identifier: AGPL-3.0-or-later
"""Under Claude Code, ``nx dt index`` names no file of an excluded or sensitive record (nexus-1gmnm).

A path leads a model to the content. While such a record is processed every log record and every write
to ``sys.stdout`` and ``sys.stderr`` is dropped, and the command says of it only its UUID with an
outcome or an exception class. The records are fakes; the per-record indexer
(``nexus.commands.dt._index_record``) is faked to speak of the file the way the real pipeline can.
"""
from __future__ import annotations

import logging
import sys
import traceback
import unicodedata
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
            structlog.get_logger("nexus.catalog.client").warning("catalog_request_failed", uri=uri)
            raise OSError(f"catalog unreachable for {uri}")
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


def _secret_path(tmp_path, suffix: str = ".md", name: str = SECRET) -> str:
    folder = tmp_path / "Inbox.dtBase2" / "Files.noindex"
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / f"{name}{suffix}"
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


def _assert_nameless(said: str, name: str) -> None:
    assert name not in said and "Files.noindex" not in said, said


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
    _assert_nameless(_said(result), SECRET)
    assert "indexer_probe" not in _said(result)
    assert f"  {UUID_A}: {'indexed' if chunks else 'skipped'}" in result.output.splitlines()


#: Names a filter over the output would have to recognise in escaped or decomposed forms.
NAMES = {
    "apostrophe": "Zanzibar's notes",
    "nbsp": "Zanzibar\u00a0notes",
    "narrow_nbsp": "Zanzibar\u202fnotes",
    "backslash": "Zanzibar\\notes",
    "nfd": unicodedata.normalize("NFD", "Zanzibar r\u00e9vis\u00e9"),
    "plain": "Zanzibar notes",
}


@pytest.mark.parametrize("why", ["excluded", "sensitive_row", "unreadable"])
@pytest.mark.parametrize("name", NAMES.values(), ids=NAMES.keys())
def test_an_indexer_error_and_its_traceback_name_no_file(monkeypatch, tmp_path, catalog, name, why):
    record, args = WHY[why](_secret_path(tmp_path, name=name), catalog)
    _records(monkeypatch, record)

    def behaviour(uuid, path):
        try:
            raise OSError(f"cannot read {path}")
        except OSError as exc:
            structlog.get_logger("nexus.doc_indexer").warning("indexer_probe", error=str(exc), exc_info=True)
            logging.getLogger("third.party").warning("could not open %r", path, exc_info=True)
            raise

    _indexer(monkeypatch, behaviour)

    result = _run(*args)

    assert result.exit_code != 0
    _assert_nameless(_said(result), "Zanzibar")
    assert f"  {UUID_A}: OSError" in result.output.splitlines(), _said(result)


def test_a_record_named_like_the_command_leaves_the_summary_and_uuid_intact(monkeypatch, tmp_path, catalog):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path, name="index"), excluded=True))
    _indexer(monkeypatch, lambda uuid, path: (True, 3))

    result = _run()

    assert result.exit_code == 0, _said(result)
    assert f"  {UUID_A}: indexed" in result.output.splitlines(), _said(result)
    assert "Indexed 1 record(s) (0 skipped)." in result.output.splitlines(), _said(result)
    assert "index.md" not in _said(result)


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["run", "dry_run"])
def test_an_unreachable_catalog_says_once_why_names_are_not_shown(monkeypatch, tmp_path, catalog, extra):
    catalog.down = True
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path)),
             DtRecord(UUID_B, _secret_path(tmp_path, name="Other")))
    _indexer(monkeypatch, lambda uuid, path: (True, 1))

    result = _run(*extra)

    assert result.exit_code == 0, _said(result)
    assert result.output.count("File names are not shown for some records") == 1, _said(result)
    assert "could not check the sensitivity flag in the catalog" in result.output
    _assert_nameless(_said(result), SECRET)


@pytest.mark.parametrize("step", ["enrich", "catalog_warning"])
def test_a_step_after_the_records_is_silent_when_one_is_withheld(monkeypatch, tmp_path, catalog, step):
    path = _secret_path(tmp_path)
    _records(monkeypatch, DtRecord(UUID_A, path, excluded=True))
    _indexer(monkeypatch, lambda uuid, path: (True, 1))

    def speak(*args, **kwargs):
        _noisy(UUID_A, path)
        if step == "enrich":
            raise click.ClickException(f"cannot enrich {path}")
        return True

    target = ("nexus.commands.enrich.run_bib_enrichment" if step == "enrich"
              else "nexus.commands._helpers.emit_identity_drop_summary")
    monkeypatch.setattr(target, speak)

    result = _run("--enrich") if step == "enrich" else _run()

    _assert_nameless(_said(result), SECRET)
    if step == "enrich":
        assert result.exit_code == 0, _said(result)
        assert "did not run (indexing is unaffected): ClickException" in result.stderr
    else:
        assert result.exit_code != 0
        assert "had catalog write problems this run; details are withheld under Claude Code" in result.stderr


@pytest.mark.parametrize("error", [RuntimeError, ValueError, OSError])
def test_a_failed_record_names_no_file(monkeypatch, tmp_path, catalog, error):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))

    def behaviour(uuid, path):
        raise error(f"cannot read {path}")

    _indexer(monkeypatch, behaviour)

    result = _run()

    assert result.exit_code != 0
    _assert_nameless(_said(result), SECRET)
    assert f"  {UUID_A}: {error.__name__}" in result.output.splitlines(), _said(result)


def test_a_run_level_error_names_no_file(monkeypatch, tmp_path, catalog):
    from nexus.errors import NexusError

    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))

    def behaviour(uuid, path):
        raise NexusError(f"the service refused {path}") from OSError(path)

    _indexer(monkeypatch, behaviour)

    result = CliRunner().invoke(
        main, ["dt", "index", "--uuid", UUID_A, "--collection", BGE_DOCS], standalone_mode=False)

    assert result.exception.message == f"{UUID_A}: NexusError"
    _assert_nameless(_said(result) + "".join(traceback.format_exception(result.exception)), SECRET)


def test_a_non_file_record_that_is_skipped_names_no_file(monkeypatch, tmp_path, catalog):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path, ".webarchive"), excluded=True))

    result = _run()

    assert result.exit_code == 0, _said(result)
    _assert_nameless(_said(result), SECRET)
    assert f"  {UUID_A}: skipped" in result.output.splitlines() and "1 skipped" in result.output


def test_a_plain_record_beside_a_withheld_one_keeps_its_name(monkeypatch, tmp_path, catalog):
    plain = tmp_path / "Garden notes.md"
    plain.write_text("body")
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True), DtRecord(UUID_B, str(plain)))

    def behaviour(uuid, path):
        structlog.get_logger("nexus.doc_indexer").warning("indexer_probe", record=uuid)
        raise RuntimeError("extraction failed")

    _indexer(monkeypatch, behaviour)
    disabled_before = logging.root.manager.disable

    result = _run()

    assert f"  {UUID_B}\tGarden notes.md: RuntimeError: extraction failed" in result.output.splitlines()
    assert f"  {UUID_A}: RuntimeError" in result.output.splitlines()
    _assert_nameless(_said(result), SECRET)
    # logging is back on for the record after the withheld one, and only for it
    assert "indexer_probe" in _said(result) and UUID_A not in "".join(
        ln for ln in _said(result).splitlines() if "indexer_probe" in ln)
    assert logging.root.manager.disable == disabled_before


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
    """click prints the run's closing error after the command has returned, and it names the stopping record."""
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
    assert f"Stopped: MinerU failed systemically on {UUID_A} (failure class timeout)" in result.output
    assert f"  {UUID_B}: not attempted" in result.output.splitlines()
    _assert_nameless(_said(result), SECRET)


RERUN = ("details are withheld under Claude Code; repeat the same command in a terminal with the same flags, "
         "replacing its selector with `--uuid <UUID>` to narrow it")
RECOVER = "nx catalog update <tumbler> --source-uri x-devonthink-item://<UUID>"
NOT_SHOWN = "Details of 1 withheld record(s) are not shown under Claude Code; a terminal run shows them."


def _pdf_stack(monkeypatch) -> None:
    from nexus import pdf_stack

    monkeypatch.setattr(pdf_stack, "ensure_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(pdf_stack, "refuse_bad_mineru_bounds", lambda *a, **k: None)


def _raising(exc: Exception):
    def behaviour(uuid, path):
        raise exc

    return behaviour


def _failures():
    from nexus.pdf_extractor import AllPagesUnextractedError

    return {
        "errored": (RuntimeError("x"), "dt_index_failed"),
        "unexpected": (ValueError("x"), "dt_index_unexpected_error"),
        "all_unextracted": (AllPagesUnextractedError("x", total_pages=2), "dt_index_failed"),
    }


@pytest.mark.parametrize("kind", ["errored", "unexpected", "all_unextracted"])
def test_the_closing_error_points_at_no_log_event_that_was_not_written(monkeypatch, tmp_path, catalog, kind):
    error, event = _failures()[kind]
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))
    _indexer(monkeypatch, _raising(error))

    withheld = _run()
    _terminal(monkeypatch)
    seen = _run("--sensitive")

    assert RERUN in withheld.stderr and event not in _said(withheld), _said(withheld)
    assert f"'{event}' log event" in seen.stderr and RERUN not in _said(seen), _said(seen)
    assert withheld.output.count(NOT_SHOWN) == 1 and NOT_SHOWN not in seen.output


def test_a_failed_catalog_stamp_is_on_the_records_line_and_points_at_a_rerun(monkeypatch, tmp_path, catalog):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))
    _indexer(monkeypatch, lambda uuid, path: (False, 1))

    result = _run()

    assert f"  {UUID_A}: indexed (catalog stamp failed)" in result.output.splitlines(), _said(result)
    assert RERUN in result.output and RECOVER in result.output and "dt_stamp_" not in _said(result), _said(result)


def _plain(tmp_path) -> str:
    plain = tmp_path / "Garden notes.md"
    plain.write_text("body")
    return str(plain)


@pytest.mark.parametrize("who", ["both", "plain_only"])
def test_a_plain_records_failure_keeps_its_own_pointer(monkeypatch, tmp_path, catalog, who):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True), DtRecord(UUID_B, _plain(tmp_path)))

    def behaviour(uuid, path):
        if uuid == UUID_B or who == "both":
            raise RuntimeError("extraction failed")
        return True, 1

    _indexer(monkeypatch, behaviour)

    result = _run()

    event = "'dt_index_failed' log event names each"
    assert event in result.stderr, _said(result)
    assert (f"{event}; for a withheld record, {RERUN}" in result.stderr) is (who == "both"), _said(result)
    assert (RERUN in _said(result)) is (who == "both"), _said(result)


@pytest.mark.parametrize("who", ["both", "plain_only"])
def test_a_plain_records_failed_stamp_keeps_its_recovery(monkeypatch, tmp_path, catalog, who):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True), DtRecord(UUID_B, _plain(tmp_path)))
    _indexer(monkeypatch, lambda uuid, path: (uuid == UUID_A and who == "plain_only", 1))

    result = _run()

    assert "'dt_stamp_failed'" in result.output and RECOVER in result.output, _said(result)
    assert (RERUN in result.output) is (who == "both"), _said(result)


@pytest.mark.parametrize("kind", ["exit", "oom"])
def test_a_mineru_stop_of_a_withheld_record_says_the_failure_kind_and_no_stderr(monkeypatch, tmp_path, catalog, kind):
    """A worker's last stderr line rides in the failure class, and its path cleaning stops at a space."""
    from nexus.pdf_extractor import MineruMemoryError, MineruSystemicFailure, MineruWorkerError, _failure_class

    name = "Jane Zanzibar HIV results 2026"
    path = _secret_path(tmp_path, ".pdf", name)
    line = f"FileNotFoundError: [Errno 2] No such file or directory: '{path}/auto/content.md'"
    worker = (MineruMemoryError if kind == "oom" else MineruWorkerError)("failed", returncode=1, stderr_last_line=line)
    failure_class = _failure_class(worker)
    assert failure_class.startswith(f"{kind}:1:") and "Zanzibar" in failure_class, failure_class
    _pdf_stack(monkeypatch)
    _records(monkeypatch, DtRecord(UUID_A, path, excluded=True), DtRecord(UUID_B, path, excluded=True))
    _indexer(monkeypatch, _raising(MineruSystemicFailure(failure_class, line, [1, 2], f"{name}.pdf")))

    result = _run()

    said = _said(result)
    assert "Zanzibar" not in said and "HIV" not in said, said
    assert f"Stopped: MinerU failed systemically on {UUID_A} (failure class {kind}:1); 1 remaining" in said
    assert f"(failure class {kind}:1); 1 PDF record(s) not attempted" in result.stderr, said
    assert "nx doctor" in result.output


VOYAGE_DOCS = "docs__withhold__voyage-context-3__v1"


@pytest.mark.parametrize("ack", [False, True], ids=["routed", "acknowledged"])
def test_where_a_withheld_record_went_is_said_once(monkeypatch, tmp_path, catalog, ack):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path)),
             DtRecord(UUID_B, _secret_path(tmp_path, name="Other")))
    went_to: list[str] = []

    monkeypatch.setattr(dtcmd, "_index_record", lambda uuid, path, **kw: went_to.append(kw["collection"]) or (True, 1))
    args = ["dt", "index", "--uuid", UUID_A, "--collection", VOYAGE_DOCS, "--sensitive"]

    result = CliRunner().invoke(main, [*args, "--ack-external-embedder"] if ack else args)

    assert result.exit_code == 0, _said(result)
    target = went_to[0]
    lines = [ln for ln in _said(result).splitlines() if ln.startswith("sensitive: ") and target in ln]
    assert len(lines) == 1, _said(result)
    assert ("acknowledged" in lines[0]) is ack and (target == VOYAGE_DOCS) is ack, (target, lines)


def test_where_a_record_went_is_said_even_when_it_then_aborts_the_run(monkeypatch, tmp_path, catalog):
    from nexus.errors import NexusError

    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path)))
    _indexer(monkeypatch, _raising(NexusError("the service refused")))

    result = CliRunner().invoke(
        main, ["dt", "index", "--uuid", UUID_A, "--collection", VOYAGE_DOCS, "--sensitive"])

    assert result.exit_code != 0
    assert "sensitive: " in result.output and "which embeds on this machine" in result.output, _said(result)


def test_a_refused_external_embedder_keeps_its_remedy(monkeypatch, tmp_path, catalog):
    from nexus.sensitive_write import ExternalEmbedderRefusedError

    refusal = "a --sensitive index refused: document 1.2.3 is in a Voyage collection. Pass --ack-external-embedder."
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))
    _indexer(monkeypatch, _raising(ExternalEmbedderRefusedError(refusal)))

    result = _run("--ack-external-embedder")

    assert f"  {UUID_A}: ExternalEmbedderRefusedError: {refusal}" in result.output.splitlines(), _said(result)
    _assert_nameless(_said(result), SECRET)


@pytest.mark.parametrize("allow", [False, True], ids=["gap_fails", "gap_allowed"])
def test_a_page_gap_of_a_withheld_record_keeps_its_numbers(monkeypatch, tmp_path, catalog, allow):
    _pdf_stack(monkeypatch)
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path, ".pdf")))
    _indexer(monkeypatch, lambda uuid, path: (True, 1, [1]))
    monkeypatch.setattr(dtcmd, "_dt_record_facts", lambda uuid: {"name": SECRET, "page_count": 3})
    monkeypatch.setattr(dtcmd, "_stamp_page_gap", lambda uuid, missing: True)

    result = _run("--sensitive", *(["--allow-page-gap"] if allow else []))

    line = next((ln for ln in result.output.splitlines() if ln.startswith(f"  {UUID_A}: ")), "")
    if allow:
        assert line == f"  {UUID_A}: indexed (page gap allowed: missing pages 2, 3 of 3)", _said(result)
    else:
        assert "1 of 3 pages" in line and "missing pages 2, 3" in line and "--allow-page-gap" in line, _said(result)
    _assert_nameless(_said(result), SECRET)


def test_a_mineru_stop_of_a_withheld_record_keeps_its_reason_and_remedy(monkeypatch, tmp_path, catalog):
    from nexus.pdf_extractor import MineruSystemicFailure, mineru_stop_reason

    _pdf_stack(monkeypatch)
    error = MineruSystemicFailure("timeout", "", [1, 2], f"{SECRET}.pdf")
    what, detail, remedy = mineru_stop_reason(error)
    path = _secret_path(tmp_path, ".pdf")
    _records(monkeypatch, DtRecord(UUID_A, path, excluded=True), DtRecord(UUID_B, path, excluded=True))
    _indexer(monkeypatch, _raising(error))

    result = _run()

    assert f"Stopped: {what} on {UUID_A} ({detail})" in result.output, _said(result)
    assert remedy in result.output
    _assert_nameless(_said(result), SECRET)


def test_enrich_says_its_details_are_not_shown(monkeypatch, tmp_path, catalog):
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path), excluded=True))
    _indexer(monkeypatch, lambda uuid, path: (True, 1))
    monkeypatch.setattr("nexus.commands.enrich.run_bib_enrichment", lambda *a, **k: click.echo("enriched"))

    result = _run("--enrich")

    assert "enrichment details not shown" in result.output and "enriched\n" not in result.output, _said(result)


def test_an_interrupt_during_a_withheld_record_stays_an_interrupt_and_names_nothing(monkeypatch, tmp_path, catalog):
    path = _secret_path(tmp_path)
    _records(monkeypatch, DtRecord(UUID_A, path, excluded=True))
    _indexer(monkeypatch, _raising(KeyboardInterrupt(f"interrupted in {path}")))
    disabled_before = logging.root.manager.disable

    result = CliRunner().invoke(
        main, ["dt", "index", "--uuid", UUID_A, "--collection", BGE_DOCS], standalone_mode=False)

    assert isinstance(result.exception, click.Abort), repr(result.exception)
    _assert_nameless(_said(result) + "".join(traceback.format_exception(result.exception)), SECRET)
    assert logging.root.manager.disable == disabled_before


def test_a_catalog_that_fails_only_for_the_file_identity_still_withholds(monkeypatch, tmp_path, catalog):
    def by_source_uri(uri):
        if uri.startswith("file://"):
            raise OSError("catalog unreachable")
        return None

    catalog.by_source_uri = by_source_uri
    _records(monkeypatch, DtRecord(UUID_A, _secret_path(tmp_path)))
    _indexer(monkeypatch, lambda uuid, path: (True, 1))

    for extra in ([], ["--dry-run"]):
        result = _run(*extra)

        assert result.exit_code == 0, _said(result)
        assert "File names are not shown for some records" in result.output, _said(result)
        _assert_nameless(_said(result), SECRET)
