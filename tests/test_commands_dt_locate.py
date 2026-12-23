# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Tests for ``nx dt open`` and ``nx dt path``: the verbs that take one record reference (a tumbler or a UUID).

``nx dt path`` is faked at the same two boundaries the other DEVONthink tests use: the osascript
resolver in :mod:`nexus.aspect_readers` and ``nexus.devonthink._run_osascript``. The catalog is faked
at ``make_catalog_reader``. Nothing here needs macOS or DEVONthink.
"""
from __future__ import annotations

import pytest
from click.testing import CliRunner

from tests._module_seam import setattr_in


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


# ── nx dt open ───────────────────────────────────────────────────────────────


@pytest.fixture
def fake_open(monkeypatch) -> list[list[str]]:
    """Replace ``subprocess.run`` inside ``nexus.commands.dt_cmds.locate`` with a
    stub that records the argv it was asked to launch and returns a
    success ``CompletedProcess``. Lets tests assert ``open <uri>`` is
    invoked without spawning a real ``open(1)`` process.
    """
    import subprocess as _subprocess  # noqa: PLC0415

    calls: list[list[str]] = []

    def fake_run(argv, *args, **kwargs):
        calls.append(list(argv))
        return _subprocess.CompletedProcess(args=argv, returncode=0)

    setattr_in(monkeypatch, "nexus.commands.dt_cmds.locate", "subprocess.run", fake_run)
    return calls


@pytest.fixture
def fake_resolve_tumbler(monkeypatch) -> dict:
    """Replace the catalog tumbler resolver with a stub. Default
    behaviour raises ``click.ClickException("tumbler not found ...")``;
    tests override ``store["uri"]`` or ``store["error"]`` to drive
    specific resolution outcomes.
    """
    import click as _click  # noqa: PLC0415

    store: dict = {"uri": None, "error": None}

    def fake_resolve(tumbler: str) -> str | None:
        if store["error"] is not None:
            raise _click.ClickException(store["error"])
        return store["uri"]

    monkeypatch.setattr(
        "nexus.commands.dt_cmds.locate._resolve_dt_uri_from_tumbler", fake_resolve,
    )
    return store


class TestDtOpenUuidForm:
    def test_uuid_builds_uri_directly(
        self, runner, fake_open, monkeypatch,
    ):
        """A UUID-shaped argument bypasses the catalog entirely — the
        URI is just ``x-devonthink-item://<UUID>``. Saves a DB hit
        when the operator already has the UUID in hand."""
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        uuid = "8EDC855D-213F-40AD-A9CF-9543CC76476B"
        result = runner.invoke(main, ["dt", "open", uuid])
        assert result.exit_code == 0, result.output
        assert fake_open == [["open", f"x-devonthink-item://{uuid}"]]

    def test_uuid_on_non_darwin_exits_with_macos_only(
        self, runner, fake_open, monkeypatch,
    ):
        """``open(1)`` is darwin-only and the URL scheme requires DT
        to handle it — refuse on Linux/Windows with the same
        operator-friendly message the index command uses."""
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "linux")
        uuid = "8EDC855D-213F-40AD-A9CF-9543CC76476B"
        result = runner.invoke(main, ["dt", "open", uuid])
        assert result.exit_code != 0
        assert "macOS-only" in result.output
        assert fake_open == []  # no spawn attempt

    def test_tumbler_form_on_non_darwin_does_not_touch_catalog(
        self, runner, fake_open, monkeypatch,
    ):
        """The platform gate fires BEFORE tumbler resolution. A
        non-darwin user passing a tumbler argument should see
        ``macOS-only``, not a catalog-not-initialized error or a
        tumbler-not-found error. Asserts the resolver helper isn't
        called at all on non-darwin."""
        from nexus.cli import main

        resolver_calls: list[str] = []

        def must_not_resolve(tumbler):
            resolver_calls.append(tumbler)
            raise AssertionError("resolver must not run on non-darwin")

        monkeypatch.setattr(
            "nexus.commands.dt_cmds.locate._resolve_dt_uri_from_tumbler",
            must_not_resolve,
        )
        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "linux")
        result = runner.invoke(main, ["dt", "open", "1.2.3"])
        assert result.exit_code != 0
        assert "macOS-only" in result.output
        assert resolver_calls == []
        assert fake_open == []


class TestDtOpenTumblerForm:
    def test_tumbler_uses_devonthink_uri_from_meta(
        self, runner, fake_open, fake_resolve_tumbler, monkeypatch,
    ):
        """``meta.devonthink_uri`` is the canonical reverse-lookup
        per RDR-099 — when the catalog entry carries it, that's the
        URI we open."""
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        fake_resolve_tumbler["uri"] = "x-devonthink-item://META-UUID"
        result = runner.invoke(main, ["dt", "open", "1.2.3"])
        assert result.exit_code == 0, result.output
        assert fake_open == [["open", "x-devonthink-item://META-UUID"]]

    def test_tumbler_falls_back_to_source_uri(
        self, runner, fake_open, fake_resolve_tumbler, monkeypatch,
    ):
        """When ``meta.devonthink_uri`` is absent but ``source_uri``
        is itself a DT URI (the entry was registered with a DT
        identity from the start), fall through to it. The fake
        resolver mimics the production helper that checks meta first
        and source_uri second."""
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        fake_resolve_tumbler["uri"] = "x-devonthink-item://SOURCE-UUID"
        result = runner.invoke(main, ["dt", "open", "1.2.3"])
        assert result.exit_code == 0, result.output
        assert fake_open == [["open", "x-devonthink-item://SOURCE-UUID"]]

    def test_tumbler_with_no_dt_uri_exits_non_zero(
        self, runner, fake_open, fake_resolve_tumbler, monkeypatch,
    ):
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        fake_resolve_tumbler["uri"] = None  # no DT URI on the entry
        result = runner.invoke(main, ["dt", "open", "1.2.3"])
        assert result.exit_code != 0
        assert "DEVONthink URI" in result.output or "not found" in result.output
        assert fake_open == []

    def test_tumbler_not_found_exits_non_zero(
        self, runner, fake_open, fake_resolve_tumbler, monkeypatch,
    ):
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        fake_resolve_tumbler["error"] = "tumbler not found: 9.9.9"
        result = runner.invoke(main, ["dt", "open", "9.9.9"])
        assert result.exit_code != 0
        assert "not found" in result.output.lower()
        assert fake_open == []


class TestDtOpenMalformedArg:
    def test_malformed_argument_exits_with_usage_error(
        self, runner, fake_open, monkeypatch,
    ):
        from nexus.cli import main

        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
        result = runner.invoke(main, ["dt", "open", "not-a-tumbler-or-uuid"])
        assert result.exit_code != 0
        # Hint mentions both accepted shapes so the operator can correct it.
        assert "tumbler" in result.output.lower()
        assert "uuid" in result.output.lower()
        assert fake_open == []


class TestDtOpenHelp:
    def test_open_help_renders(self, runner):
        from nexus.cli import main

        result = runner.invoke(main, ["dt", "open", "--help"])
        assert result.exit_code == 0
        assert "tumbler" in result.output.lower() or "uuid" in result.output.lower()


# ── _select_dt_uri_from_entry (pure unit) ────────────────────────────────────


class _FakeEntry:
    """Minimal duck-typed shape that ``_select_dt_uri_from_entry``
    inspects: ``meta`` dict + ``source_uri`` string."""

    def __init__(self, meta=None, source_uri=""):
        self.meta = meta if meta is not None else {}
        self.source_uri = source_uri


class TestSelectDtUriFromEntry:
    """Locks the meta-first / source-second / None fall-through rule
    independently of catalog plumbing. The CLI tumbler tests in
    TestDtOpenTumblerForm stub the whole resolver, so without these
    tests a regression that reorders the branches inside
    _select_dt_uri_from_entry would slip through.
    """

    def test_meta_devonthink_uri_wins_over_source_uri(self):
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(
            meta={"devonthink_uri": "x-devonthink-item://META-UUID"},
            source_uri="x-devonthink-item://SOURCE-UUID",
        )
        assert (
            _select_dt_uri_from_entry(entry)
            == "x-devonthink-item://META-UUID"
        )

    def test_source_uri_used_when_meta_absent(self):
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(
            meta={},
            source_uri="x-devonthink-item://SOURCE-UUID",
        )
        assert (
            _select_dt_uri_from_entry(entry)
            == "x-devonthink-item://SOURCE-UUID"
        )

    def test_source_uri_used_when_meta_devonthink_uri_empty(self):
        """Empty string in meta is not a match — fall through."""
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(
            meta={"devonthink_uri": ""},
            source_uri="x-devonthink-item://SOURCE-UUID",
        )
        assert (
            _select_dt_uri_from_entry(entry)
            == "x-devonthink-item://SOURCE-UUID"
        )

    def test_returns_none_when_neither_present(self):
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(meta={}, source_uri="")
        assert _select_dt_uri_from_entry(entry) is None

    def test_returns_none_when_uris_not_devonthink_scheme(self):
        """``file://`` and ``https://`` source URIs are common; the
        helper must not treat them as DT URIs even though they share
        the ``://`` shape."""
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(
            meta={"devonthink_uri": "file:///Users/x/doc.pdf"},
            source_uri="https://example.com/paper.pdf",
        )
        assert _select_dt_uri_from_entry(entry) is None

    def test_meta_none_is_tolerated(self):
        """Some catalog rows may surface ``meta=None`` rather than
        ``{}``; the helper coerces via ``or {}`` so callers don't need
        to special-case the shape."""
        from nexus.commands.dt_cmds.locate import _select_dt_uri_from_entry

        entry = _FakeEntry(
            meta=None,
            source_uri="x-devonthink-item://FALLBACK",
        )
        assert (
            _select_dt_uri_from_entry(entry)
            == "x-devonthink-item://FALLBACK"
        )


# ── nx dt path ───────────────────────────────────────────────────────────────

UUID = "8EDC855D-213F-40AD-A9CF-9543CC76476B"
DT_URI = f"x-devonthink-item://{UUID}"


class _DtBoundary:
    """What the faked DEVONthink answers, and every call that reached it."""

    def __init__(self, path: str) -> None:
        self.running = "true"
        self.excluded = "0"
        self.path: str | None = path
        self.detail = f"DEVONthink record {UUID!r} not found"
        self.resolved: list[str] = []
        self.scripts: list[str] = []


class _Catalog:
    """The catalog reads the command and its sensitivity check make."""

    def __init__(self) -> None:
        self.entries: dict[str, _FakeEntry] = {}
        self.down = False

    def by_source_uri(self, uri: str) -> "_FakeEntry | None":
        if self.down:
            raise OSError("catalog unreachable")
        return next((e for e in self.entries.values() if e.source_uri == uri), None)

    def resolve_many(self, tumblers: list[str]) -> dict:
        if self.down:
            raise OSError("catalog unreachable")
        return {t: self.entries[t] for t in tumblers if t in self.entries}

    def close(self) -> None:
        pass


def _entry(tumbler: str, *, source_uri: str = DT_URI, sensitive: bool = False) -> "_FakeEntry":
    entry = _FakeEntry(meta={}, source_uri=source_uri)
    entry.tumbler, entry.sensitive, entry.alias_of = tumbler, sensitive, ""
    return entry


@pytest.fixture
def pdf(tmp_path) -> str:
    # A space in the name: DEVONthink file names have them, and the output is one line, unquoted.
    path = tmp_path / "Files.noindex" / "A paper.pdf"
    path.parent.mkdir()
    path.write_bytes(b"%PDF-1.4\n")
    return str(path)


@pytest.fixture
def dt_app(monkeypatch, pdf) -> _DtBoundary:
    boundary = _DtBoundary(pdf)

    def resolver(uuid: str) -> tuple[str | None, str]:
        boundary.resolved.append(uuid)
        return (boundary.path, "") if boundary.path is not None else (None, boundary.detail)

    def osascript(script: str, timeout: int) -> str:
        boundary.scripts.append(script)
        if script.endswith("is running"):
            return boundary.running + "\n"
        return boundary.excluded + "\n"

    setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "darwin")
    monkeypatch.setattr("nexus.aspect_readers._devonthink_resolver_default", resolver)
    monkeypatch.setattr("nexus.devonthink._run_osascript", osascript)
    return boundary


@pytest.fixture
def catalog(monkeypatch) -> _Catalog:
    cat = _Catalog()
    monkeypatch.setattr("nexus.catalog.factory.make_catalog_reader", lambda: cat)
    # conftest fakes this seam to "nothing is sensitive" for every test; this file reads real flags.
    monkeypatch.setattr("nexus.doc_sensitivity._catalog_reader", lambda: cat)
    monkeypatch.setattr("nexus.catalog.resolve_tumbler", lambda _cat, t: (t, None) if t in cat.entries else (None, "nope"))
    cat.resolve = cat.entries.get  # type: ignore[attr-defined]
    return cat


@pytest.fixture
def terminal(monkeypatch) -> None:
    for name in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def claude_code(monkeypatch) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")


def _path(runner: CliRunner, ref: str):
    from nexus.cli import main

    return runner.invoke(main, ["dt", "path", ref])


def _assert_refused(result, *words: str) -> None:
    assert result.exit_code != 0, result.output
    assert result.stdout == ""
    for word in words:
        assert word in result.stderr, result.stderr


class TestDtPathPrintsTheFile:
    def test_uuid_prints_exactly_the_path(self, runner, dt_app, catalog, terminal, pdf):
        result = _path(runner, UUID)

        assert result.exit_code == 0, result.output
        assert result.stdout == pdf + "\n"
        assert dt_app.resolved == [UUID]

    def test_lowercase_uuid_is_upper_cased(self, runner, dt_app, catalog, terminal, pdf):
        result = _path(runner, UUID.lower())

        assert result.stdout == pdf + "\n", result.output
        assert dt_app.resolved == [UUID]

    def test_tumbler_resolves_through_the_catalog(self, runner, dt_app, catalog, terminal, pdf):
        catalog.entries["1.2.3"] = _entry("1.2.3")

        result = _path(runner, "1.2.3")

        assert result.exit_code == 0, result.output
        assert result.stdout == pdf + "\n"
        assert dt_app.resolved == [UUID]

    def test_under_claude_code_a_plain_record_prints(self, runner, dt_app, catalog, claude_code, pdf):
        catalog.entries["1.2.3"] = _entry("1.2.3")

        assert _path(runner, UUID).stdout == pdf + "\n"
        assert _path(runner, "1.2.3").stdout == pdf + "\n"

    def test_the_command_writes_nothing_next_to_the_file(self, runner, dt_app, catalog, terminal, pdf):
        from pathlib import Path

        before = sorted(Path(pdf).parent.iterdir()), Path(pdf).stat().st_mtime_ns

        _path(runner, UUID)

        assert (sorted(Path(pdf).parent.iterdir()), Path(pdf).stat().st_mtime_ns) == before


class TestDtPathErrors:
    def test_record_not_found(self, runner, dt_app, catalog, terminal):
        dt_app.path = None

        _assert_refused(_path(runner, UUID), UUID, "not found")

    @pytest.mark.parametrize("reported", ["missing value", "relative/paper.pdf", "/nowhere/at/all.pdf"])
    def test_record_with_no_file(self, runner, dt_app, catalog, terminal, reported):
        dt_app.path = reported

        _assert_refused(_path(runner, UUID), "no file")

    def test_a_directory_is_not_a_file(self, runner, dt_app, catalog, terminal, tmp_path):
        dt_app.path = str(tmp_path)

        _assert_refused(_path(runner, UUID), "no file")

    def test_devonthink_not_running_does_not_launch_it(self, runner, dt_app, catalog, terminal):
        dt_app.running = "false"

        _assert_refused(_path(runner, UUID), "not running")
        # The only script sent is the one that asks without launching; no record was requested.
        assert dt_app.scripts == ['application id "DNtp" is running']
        assert dt_app.resolved == []

    def test_osascript_failure_is_a_message_not_a_traceback(self, runner, dt_app, catalog, terminal, monkeypatch):
        import subprocess

        def boom(script: str, timeout: int) -> str:
            raise subprocess.CalledProcessError(1, ["osascript"], stderr="Can't get application id")

        monkeypatch.setattr("nexus.devonthink._run_osascript", boom)

        result = _path(runner, UUID)

        _assert_refused(result, "DEVONthink", "Can't get application id")
        assert "Traceback" not in result.stderr

    def test_non_darwin(self, runner, dt_app, catalog, terminal, monkeypatch):
        setattr_in(monkeypatch, ("nexus.devonthink", "nexus.aspect_readers"), "sys.platform", "linux")

        _assert_refused(_path(runner, "1.2.3"), "macOS-only")
        assert dt_app.scripts == []

    def test_malformed_argument(self, runner, dt_app, catalog, terminal):
        _assert_refused(_path(runner, 'x" & (do shell script "id") & "'), "tumbler", "UUID")
        assert dt_app.scripts == []

    def test_tumbler_not_found(self, runner, dt_app, catalog, terminal):
        _assert_refused(_path(runner, "9.9.9"), "tumbler not found")

    def test_tumbler_with_no_dt_uri(self, runner, dt_app, catalog, terminal):
        catalog.entries["1.2.3"] = _entry("1.2.3", source_uri="file:///tmp/a.pdf")

        _assert_refused(_path(runner, "1.2.3"), "no DEVONthink URI")

    def test_a_catalog_uri_that_is_not_a_uuid_never_reaches_osascript(self, runner, dt_app, catalog, terminal):
        catalog.entries["1.2.3"] = _entry("1.2.3", source_uri='x-devonthink-item://"; do shell script "id')

        _assert_refused(_path(runner, "1.2.3"), "not a DEVONthink record UUID")
        assert dt_app.resolved == []


class TestDtPathDoesNotHandWithheldContentToAModel:
    """RDR-243: under Claude Code the path is a way to the content, so a sensitive or excluded record is refused."""

    @pytest.mark.parametrize("ref", [UUID, UUID.lower(), "1.2.3"])
    def test_sensitive_catalog_document_is_refused(self, runner, dt_app, catalog, claude_code, pdf, ref):
        catalog.entries["1.2.3"] = _entry("1.2.3", sensitive=True)

        result = _path(runner, ref)

        _assert_refused(result, "sensitive")
        assert pdf not in result.output

    def test_sensitive_row_found_by_the_file_uri(self, runner, dt_app, catalog, claude_code, pdf):
        from pathlib import Path

        catalog.entries["1.9.9"] = _entry("1.9.9", source_uri=Path(pdf).as_uri(), sensitive=True)

        _assert_refused(_path(runner, UUID), "sensitive")

    @pytest.mark.parametrize("mark", ["1", "?"])
    def test_record_devonthink_excludes_from_ai_is_refused(self, runner, dt_app, catalog, claude_code, mark, monkeypatch):
        monkeypatch.setattr("nexus.devonthink._dt_major", 4)
        dt_app.excluded = mark

        _assert_refused(_path(runner, UUID), "excludes", "AI")

    def test_unreadable_sensitivity_is_refused(self, runner, dt_app, catalog, claude_code):
        catalog.down = True

        _assert_refused(_path(runner, UUID), "sensitiv")

    def test_a_terminal_gets_the_path(self, runner, dt_app, catalog, terminal, pdf):
        catalog.entries["1.2.3"] = _entry("1.2.3", sensitive=True)
        dt_app.excluded = "1"

        assert _path(runner, "1.2.3").stdout == pdf + "\n"
