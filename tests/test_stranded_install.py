# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stranded-install detector (nexus-gynt2, N+1 P4b prerequisite).

After P4b deletes Chroma + the migration tool (and RDR-158 P4 deletes
SQLite T2), a 4.x/5.x/early-6.x box that pip-upgrades DIRECTLY to N+1
would otherwise get a fresh empty PG install beside its unmigrated
``chroma/``, ``t2.db``, ``memory.db``, ``catalog/.catalog.db`` —
indistinguishable from data loss. The detector trips LOUD with the
literal two-hop instruction instead.

The detector ships DISARMED in every migration-capable release
(``LAST_MIGRATION_CAPABLE is None``): on those releases the migration
ladder exists in-place, ``memory.db``/``.catalog.db`` are
still LIVE stores, and tripping would false-positive every healthy box
(and the fresh-install MVV). Stamping the constant at N+1 cut time arms
every entry point at once — the same one-constant discipline as
``REQUIRED_ENGINE_VERSION``.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import pathlib
import subprocess
import sys
import threading
import tomllib
from importlib.metadata import version as _dist_version
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

import nexus.commands.init as init_mod
import nexus.config as config_mod
import nexus.stranded_install as stranded_install
import nexus.upgrade_finish as upgrade_finish
import nexus.upgrade_ladder.http_store as http_store_mod
from nexus.commands.stranded_cmd import stranded_group
from nexus.mcp._first_run import apply_stranded_notice
from nexus.cli import main
from nexus.commands.init import init_cmd
from nexus.config import detect_stranded_install_default
from nexus.health import _check_stranded_install
from nexus.stranded_install import (
    ACK_CONSENT_TEXT,
    LAST_MIGRATION_CAPABLE,
    STAMP_FILENAME,
    StrandedInstall,
    _has_matching_ack,
    artifact_fingerprint,
    detect_stranded_install,
    discover_artifacts,
    write_ack_marker,
)

_SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "nexus"

_PIN = "6.16.0"  # an arbitrary armed value for tests — NOT the real constant

#: Captured BEFORE the module-scoped autouse fixture below ever patches
#: ``config_mod._ladder_migration_verified`` -- ``TestConfigLadderProbe``
#: calls this direct function reference (bypassing the attribute lookup the
#: fixture stubs) so it can test the REAL implementation while every other
#: test in this file gets the hermetic stub.
_REAL_LADDER_MIGRATION_VERIFIED = config_mod._ladder_migration_verified


@pytest.fixture(autouse=True)
def _no_live_ladder_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """nexus-4922x: every test in this module exercises the pure file-stat
    detector (directly, or indirectly through ``detect_stranded_install_default``
    at the CLI/init/doctor/MCP wiring layer). ``_ladder_migration_verified``
    is the production probe and reaches out to a REAL engine over HTTP —
    this file must stay a hermetic unit suite (no live substrate, per
    AGENTS.md), so stub it to the "indeterminate" return (``None``)
    everywhere by default. ``None`` reproduces the exact legacy-report-only
    behavior every pre-existing test in this file was written against.
    ``TestLadderMigrationSignal`` / ``TestConfigLadderProbe`` below override
    this per-test to exercise the new signal explicitly (both the injected-
    callable contract and the production probe's own HttpLadderStore
    plumbing, with HttpLadderStore itself faked)."""
    monkeypatch.setattr(config_mod, "_ladder_migration_verified", lambda: None)


@pytest.fixture()
def dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    """(config_dir, chroma_dir, catalog_dir) — all existing, all empty."""
    config = tmp_path / "config"
    chroma = tmp_path / "chroma"
    catalog = config / "catalog"
    for d in (config, chroma, catalog):
        d.mkdir(parents=True)
    return config, chroma, catalog


def _write_report(config_dir: Path, *, verification: str | None, total_failed: int = 0,
                  name: str = "migration-aaaa1111.json", body: str | None = None) -> Path:
    reports = config_dir / "migration-reports"
    reports.mkdir(exist_ok=True)
    path = reports / name
    if body is not None:
        path.write_text(body)
        return path
    report: dict = {"summary": {"total_failed": total_failed}}
    if verification is not None:
        report["verification"] = verification
    path.write_text(json.dumps(report))
    return path


class TestLeafContract:
    def test_module_is_stdlib_only_leaf(self) -> None:
        """stranded_install.py must import cleanly with zero ``nexus.*`` deps —
        it is imported by ``nexus.config`` (the default-path assembler) and,
        through it, by CLI/doctor/MCP startup; a nexus import here risks the
        circular-import class engine_version.py's leaf contract guards
        against."""
        src = pathlib.Path(stranded_install.__file__).read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] == "nexus":
                raise AssertionError(f"stranded_install.py imports from nexus: {node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "nexus":
                        raise AssertionError(f"stranded_install.py imports nexus: {alias.name}")

    def test_zero_chromadb_or_sqlite3_imports(self) -> None:
        """The bead's hard requirement: detection is PURE file stats. At N+1
        neither chromadb nor the sqlite3-backed stores exist any more — an
        import here would crash the very detector meant to explain their
        absence. Filenames like ``chroma.sqlite3`` are strings, not imports
        (the 19svb inverse-grep must not flag them)."""
        src = pathlib.Path(stranded_install.__file__).read_text()
        tree = ast.parse(src)
        banned = {"chromadb", "sqlite3"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in banned:
                raise AssertionError(f"stranded_install.py imports {node.module}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in banned:
                        raise AssertionError(f"stranded_install.py imports {alias.name}")

    def test_stamp_filename_matches_upgrade_finish(self) -> None:
        """The leaf module duplicates the ``last_seen_version`` literal (it
        cannot import ``nexus.upgrade_finish``); this tripwire keeps the two
        in sync."""
        assert STAMP_FILENAME == upgrade_finish.STAMP_FILENAME


class TestDisarmedUntilNPlusOne:
    def test_constant_is_stamped_on_the_post_migration_release(self) -> None:
        """TRIPWIRE (flipped at the 7.0.0 cut, 2026-08-01): the constant is
        STAMPED to 6.18.1 — the last released version whose
        ``nx guided-upgrade`` reads the pre-PG stores — arming detection at
        every wired entry point. It was ``None`` (disarmed) on every 6.x
        release; un-stamping it now would silently strand every Chroma-era
        install that upgrades past the migration window."""
        assert LAST_MIGRATION_CAPABLE == "6.18.1"

    def test_disarmed_returns_none_even_with_artifacts(self, dirs: tuple[Path, Path, Path]) -> None:
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        (config / "t2.db").write_bytes(b"x")
        (chroma / "chroma.sqlite3").write_bytes(b"x")
        (catalog / ".catalog.db").write_bytes(b"x")
        assert detect_stranded_install(config, chroma, catalog, last_migration_capable=None) is None


class TestArmedDetection:
    def _detect(self, dirs: tuple[Path, Path, Path]) -> StrandedInstall | None:
        config, chroma, catalog = dirs
        return detect_stranded_install(config, chroma, catalog, last_migration_capable=_PIN)

    def test_fresh_box_negative(self, dirs: tuple[Path, Path, Path]) -> None:
        """A virgin install has none of the pre-PG files — the armed detector
        must stay silent (the fresh-install MVV stays green at N+1)."""
        assert self._detect(dirs) is None

    def test_fresh_box_negative_with_missing_dirs(self, tmp_path: Path) -> None:
        config = tmp_path / "nope-config"
        assert detect_stranded_install(
            config, tmp_path / "nope-chroma", config / "catalog",
            last_migration_capable=_PIN,
        ) is None

    @pytest.mark.parametrize("artifact", [
        ("chroma", "chroma.sqlite3"),
        ("config", "t2.db"),
        ("config", "memory.db"),
        ("catalog", ".catalog.db"),
    ])
    def test_each_artifact_alone_trips(self, dirs: tuple[Path, Path, Path],
                                       artifact: tuple[str, str]) -> None:
        config, chroma, catalog = dirs
        base = {"config": config, "chroma": chroma, "catalog": catalog}[artifact[0]]
        (base / artifact[1]).write_bytes(b"x")
        result = self._detect(dirs)
        assert result is not None
        assert result.artifacts == (str(base / artifact[1]),)

    def test_migrated_box_negative(self, dirs: tuple[Path, Path, Path]) -> None:
        """Artifacts remain on disk (copy-not-move rollback sources) but a
        VERIFIED migration report means the data made it to PG — no trip."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        _write_report(config, verification="verified", total_failed=0)
        assert self._detect(dirs) is None

    @pytest.mark.parametrize("verification,total_failed", [
        ("verified", 3),       # verified verdict but recorded failures
        ("mismatch", 0),
        ("indeterminate", 0),
        (None, 0),             # pre-6.2 legacy report: no verdict recorded
    ])
    def test_unverified_report_still_trips(self, dirs: tuple[Path, Path, Path],
                                           verification: str | None,
                                           total_failed: int) -> None:
        """Anything short of ``verification=="verified" && total_failed==0``
        is NOT proof of migration — fail closed (the nexus-r0esi
        never-silently-pass rule). Re-running the ladder on an
        actually-migrated box is a near-no-op re-verify; silence on an
        unmigrated one is data loss."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        _write_report(config, verification=verification, total_failed=total_failed)
        assert self._detect(dirs) is not None

    def test_unreadable_report_trips(self, dirs: tuple[Path, Path, Path]) -> None:
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        _write_report(config, verification=None, body="{not json")
        assert self._detect(dirs) is not None

    def test_newest_report_wins(self, dirs: tuple[Path, Path, Path]) -> None:
        """Recency is mtime-based (migration ids are random UUIDs — same rule
        as doctor's ``_newest_migration_report_path``). An old failed run
        followed by a newer verified run = migrated."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        old = _write_report(config, verification="mismatch", name="migration-old1.json")
        os.utime(old, (1_000_000, 1_000_000))
        _write_report(config, verification="verified", name="migration-new1.json")
        assert self._detect(dirs) is None

    def test_stranded_box_positive_exact_message(self, dirs: tuple[Path, Path, Path]) -> None:
        config, chroma, catalog = dirs
        (config / "t2.db").write_bytes(b"x")
        (config / STAMP_FILENAME).write_text("5.2.0\n")
        result = self._detect(dirs)
        assert result is not None
        assert result.era == "5.2.0"
        assert result.pinned_release == _PIN
        assert result.message == (
            f"This install carries unmigrated pre-PG data from conexus 5.2.0 "
            f"({config / 't2.db'}). This conexus version no longer ships the "
            f"migration tool, so it cannot read or migrate that data — proceeding "
            f"would look like an empty install, not data loss; nothing has been "
            f"touched. Two-hop upgrade: (1) install conexus=={_PIN} "
            f"(`uv tool install conexus=={_PIN}` or `pip install conexus=={_PIN}`), "
            f"(2) run `nx upgrade` there to migrate the data "
            f"({stranded_install.LOCAL_ENGINE_CLAUSE}), "
            f"(3) upgrade back to this version."
        )

    def test_first_hop_clause_names_what_the_user_must_do(self) -> None:
        """The banner, the doctor remedy and the retired-sqlite message all print
        LOCAL_ENGINE_CLAUSE. It must name the config key (a cloud-mode strandee's
        endpoint is the config service_url, not the env var), say how to clear
        it (`nx config unset` with the current client, before the pin is
        installed: the pin has none), name NX_LOCAL=1 as REQUIRED alongside
        clearing it (at 6.18.1 the pin's provisioning refuses unless
        is_local_mode() is true, and NX_LOCAL=1 by itself does not override a
        configured service_url), carry the note-the-values, clear-the-endpoint-env
        and Voyage-key preconditions, and point at the runbook. It must NOT offer
        NX_LOCAL=1 as an alternative to clearing service_url."""
        c = stranded_install.LOCAL_ENGINE_CLAUSE
        assert "service_url" in c
        assert "`nx config unset service_url`" in c
        assert "`nx config unset service_token`" in c
        assert "before you install the pin" in c
        assert "the pin has no `nx config unset`" in c
        assert "config.yml" not in c
        assert "`export NX_LOCAL=1`" in c
        assert "needed in addition" in c
        assert "does not by itself override a configured service_url" in c
        assert "or export NX_LOCAL=1" not in c
        assert "NX_SERVICE_HOST" in c and "NX_SERVICE_PORT" in c
        assert "service_token" in c and "need both again" in c
        assert "nx daemon service stop" in c
        assert "NX_VOYAGE_API_KEY" in c
        assert "migration-runbook.md" in c

    def test_era_fallback_when_stamp_missing(self, dirs: tuple[Path, Path, Path]) -> None:
        """A box that never ran the stamped CLI (or predates the stamp) still
        gets the full redirect — era is advisory, never a gate."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        result = self._detect(dirs)
        assert result is not None
        assert result.era is None
        assert "an earlier, pre-PG conexus release" in result.message
        assert f"conexus=={_PIN}" in result.message

    def test_artifact_dirs_do_not_trip(self, dirs: tuple[Path, Path, Path]) -> None:
        """Only FILES count — a stray empty directory named like an artifact
        is not pre-PG data."""
        config, chroma, catalog = dirs
        (config / "memory.db").mkdir()
        assert self._detect(dirs) is None

    def test_era_clobbered_by_own_version_stamp_is_unknown(self, dirs: tuple[Path, Path, Path]) -> None:
        """Critique 21029 Critical 1: check_version_transition rewrites the
        stamp to the RUNNING version on the first invocation after the direct
        hop onto N+1 — a stamp equal to this install's own version is that
        clobber's signature, and reporting it as the pre-PG era would make
        the message self-contradictory. It must degrade to the fallback
        clause instead."""
        config, chroma, catalog = dirs
        (config / "t2.db").write_bytes(b"x")
        (config / STAMP_FILENAME).write_text(_dist_version("conexus") + "\n")
        result = self._detect(dirs)
        assert result is not None
        assert result.era is None
        assert "an earlier, pre-PG conexus release" in result.message
        assert f"data from conexus {_dist_version('conexus')}" not in result.message

    def test_later_unverified_report_reverts_to_stranded(self, dirs: tuple[Path, Path, Path]) -> None:
        """DELIBERATE fail-closed choice (critique 21029, Significant 2): a
        box that once verified but whose NEWEST report is unverified (a
        later partial/interrupted rerun) trips again. The newest report is
        the current statement of migration state; the redirect's cost on a
        genuinely-migrated box is a near-no-op re-verify, while trusting a
        stale verified verdict over a newer failed rerun could silence a
        real gap. Newest-by-mtime, both directions."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        old = _write_report(config, verification="verified", name="migration-old1.json")
        os.utime(old, (1_000_000, 1_000_000))
        _write_report(config, verification="mismatch", name="migration-new1.json")
        assert self._detect(dirs) is not None


class TestWiring:
    """The four entry points from the bead spec: nx init, first CLI run,
    MCP startup, nx doctor. Behavioral tests where cheap; a source census
    holds the full set (same pattern as test_kmo9h_catalog_gate_census)."""

    #: Wiring markers for the surfaces that are not console scripts (the init command body, the doctor check):
    #: wired when the source calls the config assembler directly or the MCP instructions-channel wrapper.
    _WIRING_MARKERS = ("detect_stranded_install_default", "apply_stranded_notice")

    #: Console-script modules with a rationaled exemption from wiring.
    #: nexus._session_end_launcher: fire-and-forget SessionEnd daemonizer
    #: with a hard pre-fork budget invariant (near-zero cost before
    #: os.fork(), see its module docstring) — it is a shutdown path, not a
    #: user-facing entry surface; the CLI/MCP/doctor wirings cover the box.
    #: nexus._hook_runtime.entry (RDR-215, nexus-q02nx.2): the nx-hook command-tier
    #: hook dispatcher, spawned by Claude Code's own hooks.json, never by a
    #: person — the CLI/MCP/doctor wirings the other three entry points
    #: cover are the surfaces a person actually starts a session through.
    _CENSUS_EXEMPT = {"nexus._session_end_launcher", "nexus._hook_runtime.entry"}

    #: How to start each non-exempt console script and where its stranded notice shows. ``cli`` entries are run
    #: with ``doctor --help`` and print the banner to stderr; ``mcp`` entries are sent an ``initialize`` and carry it
    #: in the server ``instructions``. A console script added to pyproject without a row here (or an exemption
    #: above) fails the test, so a new entry point cannot ship unwired.
    #: ``mcp-codex``: the Codex server keeps its instructions empty (Codex repeats them in every tool's spec), so the
    #: notice shows in the ``setup_status`` tool description and its answer (nexus-hxa24).
    _DRIVERS = {"nexus.cli:main": "cli", "nexus.mcp.core:main": "mcp", "nexus.mcp.catalog:main": "mcp",
                "nexus.codex_mcp:main": "mcp-codex"}

    #: Runs ``module:function`` with the detector armed (the release constant is None on this release).
    _DRIVER_SCRIPT = (
        "import sys, importlib\n"
        "import nexus.stranded_install as s\n"
        f"s.LAST_MIGRATION_CAPABLE = {_PIN!r}\n"
        "mod, fn = sys.argv[1].split(':')\n"
        "sys.argv = ['nx', *sys.argv[2:]]\n"
        "getattr(importlib.import_module(mod), fn)()\n"
    )

    @staticmethod
    def _serve_until_answered(argv: list[str], requests: str, env: dict[str, str], stderr_path: Path,
                              last_id: int) -> tuple[dict[int, dict], str]:
        """Write *requests* to the server, keep its stdin open until the reply to *last_id* is read, then close it.

        Closing stdin with a request still in flight loses that request: at EOF the SDK's JSON-RPC dispatcher cancels
        the handlers it has not finished (``mcp.shared.jsonrpc_dispatcher.JSONRPCDispatcher.run``); only
        ``initialize`` is answered inline, before the next read. On a loaded runner ``tools/list`` lost that race
        (develop 910b6c4715, nexus-hxa24). A real Codex client holds stdin open the same way. Returns the replies by id
        and the raw stdout."""
        answered = threading.Event()
        lines: list[str] = []
        with stderr_path.open("w", encoding="utf-8") as err:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env,
                                    text=True, encoding="utf-8")

            def read() -> None:
                assert proc.stdout is not None
                try:
                    for line in proc.stdout:
                        lines.append(line)
                        with contextlib.suppress(ValueError, AttributeError):
                            if json.loads(line).get("id") == last_id:
                                answered.set()
                finally:
                    answered.set()  # stdout closed: the server is gone, so stop waiting for a reply

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            try:
                assert proc.stdin is not None
                with contextlib.suppress(BrokenPipeError):
                    proc.stdin.write(requests)
                    proc.stdin.flush()
                answered.wait(120)
                with contextlib.suppress(BrokenPipeError):
                    proc.stdin.close()
                proc.wait(timeout=60)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=30)
            reader.join(30)
        replies: dict[int, dict] = {}
        for line in lines:
            if line.startswith("{"):
                reply = json.loads(line)
                if "id" in reply:
                    replies[reply["id"]] = reply
        return replies, "".join(lines)

    @staticmethod
    def _console_scripts() -> dict[str, str]:
        pyproject = tomllib.loads((_SRC_ROOT.parent.parent / "pyproject.toml").read_text())
        scripts: dict[str, str] = pyproject["project"]["scripts"]
        assert scripts, "pyproject [project.scripts] disappeared?"
        return scripts

    def test_every_console_script_has_a_driver_or_an_exemption(self) -> None:
        """Census derived from ``pyproject.toml`` ``[project.scripts]`` — the ground truth for entry points — so a
        forgotten console script fails here instead of shipping unwired (critique 21029 Critical 2/3: the original
        hand-typed list silently omitted nx-mcp-catalog, repeating the nexus-4xgfy dual-MCP-entrypoint bug class)."""
        unaccounted = {
            name: target for name, target in self._console_scripts().items()
            if target.split(":")[0] not in self._CENSUS_EXEMPT and target not in self._DRIVERS
        }
        assert not unaccounted, (
            f"console scripts with no stranded-install driver and no exemption (nexus-gynt2): {unaccounted}; every "
            "user-facing entry point must show the notice, or be added to _CENSUS_EXEMPT with a rationale"
        )

    @pytest.mark.parametrize("target", sorted(_DRIVERS))
    def test_every_console_script_entry_shows_the_stranded_notice(self, target: str, tmp_path: Path) -> None:
        """Start each console script's real entry on a stranded box (pre-PG ``t2.db`` beside the config, detector
        armed) and read the notice where a person sees it: the CLI's stderr banner, the MCP servers' ``initialize``
        ``instructions``. Run as a child process so the entry's own startup path is what answers."""
        assert target in self._console_scripts().values(), f"{target} is no longer a console script; drop its driver"
        config = tmp_path / "cfg"
        config.mkdir()
        (config / "t2.db").write_bytes(b"x")
        driver = tmp_path / "drive.py"
        driver.write_text(self._DRIVER_SCRIPT, encoding="utf-8")
        env = {
            **os.environ, "NEXUS_CONFIG_DIR": str(config), "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
            "NX_LOCAL_CHROMA_PATH": str(tmp_path / "chroma-none"), "NX_NO_TELEMETRY": "1",
        }
        env.pop("NEXUS_CATALOG_PATH", None)
        if self._DRIVERS[target] == "cli":
            proc = subprocess.run([sys.executable, "-I", str(driver), target, "doctor", "--help"],
                                  capture_output=True, text=True, env=env, timeout=120, check=False)
            assert "[stranded-install]" in proc.stderr, proc.stderr[-2000:]
            assert f"conexus=={_PIN}" in proc.stderr
            return
        initialize = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "stranded-wiring-test", "version": "0"}},
        }) + "\n"
        if self._DRIVERS[target] == "mcp-codex":
            requests = initialize + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n" + json.dumps(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
            stderr_path = tmp_path / "server.stderr"
            replies, stdout = self._serve_until_answered(
                [sys.executable, "-I", str(driver), target], requests, env, stderr_path, last_id=2)
            assert 2 in replies, (stdout[-1000:], stderr_path.read_text(encoding="utf-8")[-2000:])
            assert not replies[1]["result"].get("instructions"), "Codex repeats the instructions in every tool spec"
            status = next(t for t in replies[2]["result"]["tools"] if t["name"] == "setup_status")
            assert "stranded install was found" in status["description"], status["description"]
            return
        proc = subprocess.run([sys.executable, "-I", str(driver), target], input=initialize,
                              capture_output=True, text=True, env=env, timeout=120, check=False)
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
        assert replies, (proc.stdout[-1000:], proc.stderr[-2000:])
        instructions = replies[0]["result"].get("instructions", "")
        assert "STRANDED INSTALL" in instructions, instructions
        assert f"conexus=={_PIN}" in instructions

    @pytest.mark.parametrize("rel", ["commands/init.py", "health.py", "mcp/catalog.py"])
    def test_non_script_surfaces_wire_detector(self, rel: str) -> None:
        """Surfaces not enumerable from [project.scripts]: the init command
        body, the doctor check, and the catalog MCP server (reached via its
        console script, but pinned here too for symmetry with core)."""
        src = (_SRC_ROOT / rel).read_text()
        assert any(m in src for m in self._WIRING_MARKERS), (
            f"{rel} lost its stranded-install wiring (nexus-gynt2)"
        )

    def test_config_default_assembler(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``nexus.config.detect_stranded_install_default`` resolves the three
        real path roots (config dir, chroma dir, catalog dir) and delegates."""
        config = tmp_path / "cfg"
        chroma = tmp_path / "chroma-data"
        config.mkdir()
        chroma.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(chroma))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (chroma / "chroma.sqlite3").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        result = detect_stranded_install_default()
        assert result is not None
        assert result.artifacts == (str(chroma / "chroma.sqlite3"),)
        # Disarmed (the real constant) → None even with the artifact present.
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", None)
        assert detect_stranded_install_default() is None

    def test_doctor_check_trips_when_stranded(self, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "t2.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        results = _check_stranded_install()
        assert len(results) == 1
        assert results[0].ok is False
        assert results[0].fatal is True
        assert "unmigrated pre-PG data" in results[0].detail
        assert any(f"conexus=={_PIN}" in s for s in results[0].fix_suggestions)
        # The remedy names the local-engine preconditions, the config key included.
        assert any(
            "service_url" in s and "migration-runbook.md" in s
            for s in results[0].fix_suggestions
        ), results[0].fix_suggestions

    def test_doctor_keeps_the_pin_and_agrees_with_itself_on_a_generation_box(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """nexus-utpuw.13, two failures at once.

        (1) THE PIN. Hop one is a DOWNGRADE to the last migration-capable
        release. The suggestion used to run the whole sentence through
        _upgrade_advice, which on a generation box replaced it wholesale with
        the generic installer — dropping the pin and advising the NEWEST
        release, the exact hop this procedure exists to avoid.

        (2) ONE ANSWER. `detail` comes from the stdlib-only leaf, which cannot
        ask which layout the box has, while `fix_suggestions` can. Left alone
        they print different commands for one procedure.
        """
        from tests import _generation_layout

        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "t2.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        _generation_layout.build(tmp_path, monkeypatch)

        results = _check_stranded_install()
        hop = f"nx self install --version {_PIN}"
        assert hop in results[0].detail, results[0].detail
        assert any(hop in s for s in results[0].fix_suggestions), (
            results[0].fix_suggestions
        )
        assert "uv tool install" not in results[0].detail
        # the ladder and the return hop must survive the rewrite
        assert any("nx upgrade" in s for s in results[0].fix_suggestions)

    def test_the_leaf_message_stays_uv_shaped(self) -> None:
        """The default must NOT consult the layout: this module is a
        stdlib-only leaf (TestLeafContract) and importing nexus here is the
        circular-import class that contract exists to prevent. Callers that
        can ask, ask — via message_for."""
        s = stranded_install.StrandedInstall(
            era="6.17.0", artifacts=["t2.db"], pinned_release=_PIN
        )
        assert f"uv tool install conexus=={_PIN}" in s.message
        assert "nx self install" not in s.message

    def test_message_for_substitutes_only_the_first_hop(self) -> None:
        s = stranded_install.StrandedInstall(
            era="6.17.0", artifacts=["t2.db"], pinned_release=_PIN
        )
        out = s.message_for("nx self install --version " + _PIN)
        assert f"nx self install --version {_PIN}" in out
        assert "uv tool install" not in out
        # the pip alternative and the rest of the procedure are untouched
        assert f"pip install conexus=={_PIN}" in out
        assert "nx upgrade" in out

    def test_doctor_check_disarmed_is_ok(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", None)
        results = _check_stranded_install()
        assert len(results) == 1
        assert results[0].ok is True
        assert "disarmed" in results[0].detail

    def test_init_refuses_when_stranded(self, tmp_path: Path,
                                        monkeypatch: pytest.MonkeyPatch) -> None:
        """``nx init`` on a stranded box must exit non-zero with the two-hop
        message BEFORE provisioning anything — never a fresh empty install
        beside unmigrated data."""
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        # Regression guard: if the refusal is ever lost, fail FAST here
        # instead of falling through into real provisioning (the mutation
        # run showed that path attempts actual PG/service setup).

        def _must_not_reach() -> str:
            raise AssertionError("init proceeded past the stranded-install refusal")

        monkeypatch.setattr(init_mod, "_resolve_init_mode", _must_not_reach)
        runner = CliRunner()
        result = runner.invoke(init_cmd, ["--yes"], obj={})
        assert result.exit_code == 1
        assert "unmigrated pre-PG data" in result.output
        assert f"conexus=={_PIN}" in result.output

    def test_cli_startup_banner_when_stranded(self, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
        """First (and every) CLI invocation on a stranded box prints the loud
        banner to stderr — correctness class, no stamp-once suppression."""
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "t2.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        # Neutralize the unrelated startup hooks (finish-pass would otherwise
        # see a fresh stamp dir and run its restart choreography).
        monkeypatch.setattr(upgrade_finish, "check_version_transition", lambda _dir: None)
        runner = CliRunner()
        result = runner.invoke(main, ["doctor", "--help"], obj={})
        assert "[stranded-install]" in result.output
        assert f"conexus=={_PIN}" in result.output

    def test_cli_banner_era_survives_real_transition_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Critique 21029 Critical 1, exercised WITHOUT neutralizing
        check_version_transition: the group callback runs the detector
        BEFORE the upgrade-finish trigger, so the first invocation after a
        direct hop reports the TRUE pre-PG era even though the trigger
        clobbers the stamp in the same invocation; the second invocation
        (stamp now = running version) degrades to the fallback clause and
        never claims the running version as the era. nexus-i24r4: a dev
        checkout no longer stamps at all (only a managed install owns the
        stamp), so the trigger is run as a tool install with every leg after
        the stamp write stubbed to a no-op; the stamp write itself is real."""
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "t2.db").write_bytes(b"x")
        (config / STAMP_FILENAME).write_text("5.2.0\n")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        monkeypatch.setattr(upgrade_finish, "running_from_tool_install", lambda: True)
        monkeypatch.setattr(upgrade_finish, "detect_stale_processes", lambda: None)
        monkeypatch.setattr(upgrade_finish, "restart_stale", lambda report, dry_run=False: [])
        for leg in (
            "converge_engine", "converge_service_autostart_unit", "heal_diag_view",
            "unload_stale_t2_launchagent", "unload_stale_service_launchagent",
        ):
            monkeypatch.setattr(upgrade_finish, leg, lambda *a, **k: [])
        monkeypatch.setattr(upgrade_finish, "pending_data_rung_callout", lambda: [])
        runner = CliRunner()

        first = runner.invoke(main, ["doctor", "--help"], obj={})
        assert "unmigrated pre-PG data from conexus 5.2.0" in first.output

        # The un-neutralized trigger has now rewritten the stamp to the
        # running version — the exact clobber the era guard exists for.
        running = _dist_version("conexus")
        assert (config / STAMP_FILENAME).read_text().strip() == running

        second = runner.invoke(main, ["doctor", "--help"], obj={})
        assert "[stranded-install]" in second.output
        assert "an earlier, pre-PG conexus release" in second.output
        assert f"unmigrated pre-PG data from conexus {running}" not in second.output

    def test_apply_stranded_notice_armed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The MCP LOUD surface: the notice lands in the server
        `instructions` string (the channel MCP-only users actually see —
        structlog alone is invisible to them), preserving any existing
        instructions."""
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)

        server = SimpleNamespace(_lowlevel_server=SimpleNamespace(instructions=None))
        assert apply_stranded_notice(server) is True
        assert "STRANDED INSTALL" in server._lowlevel_server.instructions
        assert f"conexus=={_PIN}" in server._lowlevel_server.instructions

        prior = SimpleNamespace(_lowlevel_server=SimpleNamespace(instructions="keep me"))
        assert apply_stranded_notice(prior) is True
        assert prior._lowlevel_server.instructions.startswith("keep me\n\n")

    def test_apply_stranded_notice_disarmed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", None)
        server = SimpleNamespace(_lowlevel_server=SimpleNamespace(instructions="untouched"))
        assert apply_stranded_notice(server) is False
        assert server._lowlevel_server.instructions == "untouched"


class TestAssemblerScopeConsistency:
    """nexus-rjod2: detect_stranded_install_default must never mix roots.

    Found at the 7.0.0 release gate: 60 tests (init/doctor/CLI — the wired
    entry points) ran with NEXUS_CONFIG_DIR under tmp while the legacy
    chroma probe fell back to the REAL ~/.local/share/nexus/chroma, so a
    lived-in dev box's artifacts tripped the armed detector against a
    sandbox config root that held no migration report. Artifacts from one
    scope, suppression evidence from another = phantom stranded banner.
    """

    def test_config_override_scopes_the_chroma_probe(
        self, tmp_path, monkeypatch,
    ) -> None:
        from nexus.config import detect_stranded_install_default

        real_global = tmp_path / "fake-home-data" / "nexus" / "chroma"
        real_global.mkdir(parents=True)
        (real_global / "chroma.sqlite3").write_bytes(b"x")
        # The global default would find artifacts...
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "fake-home-data"))
        # ...but the config root is overridden to a clean sandbox scope.
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "sandbox-config"))
        monkeypatch.delenv("NX_LOCAL_CHROMA_PATH", raising=False)
        assert detect_stranded_install_default() is None, (
            "config-root override must scope the chroma probe with it — "
            "global artifacts must not trip a sandboxed detector"
        )

    def test_override_scope_still_detects_its_own_artifacts(
        self, tmp_path, monkeypatch,
    ) -> None:
        from nexus.config import detect_stranded_install_default

        sandbox = tmp_path / "sandbox-config"
        (sandbox / "chroma").mkdir(parents=True)
        (sandbox / "chroma" / "chroma.sqlite3").write_bytes(b"x")
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(sandbox))
        monkeypatch.delenv("NX_LOCAL_CHROMA_PATH", raising=False)
        result = detect_stranded_install_default()
        assert result is not None, (
            "a sandbox that seeds <override>/chroma must still detect"
        )

    def test_explicit_chroma_override_wins_regardless(
        self, tmp_path, monkeypatch,
    ) -> None:
        from nexus.config import detect_stranded_install_default

        chroma = tmp_path / "explicit-chroma"
        chroma.mkdir(parents=True)
        (chroma / "chroma.sqlite3").write_bytes(b"x")
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(chroma))
        result = detect_stranded_install_default()
        assert result is not None, "NX_LOCAL_CHROMA_PATH is always honored"


class TestLadderMigrationSignal:
    """nexus-4922x: the engine-side ladder-completion signal is now the
    PRIMARY de-strand check — the legacy migration-reports/*.json file
    (``_has_verified_migration_report``) is SECONDARY. Root cause: neither
    of the two remedy paths the two-hop message can name at the pin release
    (the advertised ``nx upgrade``, or the hidden ``nx guided-upgrade``)
    ever wrote that file format (verified against the v6.18.1 tag's own
    source: only the separate, unadvertised ``nx storage migrate*``
    family calls ``_write_report`` — see the bead's T2 write-up) — so
    relying on it alone left every real user re-tripping hop 3 forever."""

    def _detect_with_artifact(
        self, dirs: tuple[Path, Path, Path], ladder_result: bool | None,
    ) -> StrandedInstall | None:
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        return detect_stranded_install(
            config, chroma, catalog,
            last_migration_capable=_PIN,
            ladder_migration_verified=lambda: ladder_result,
        )

    def test_ladder_verified_true_destrands_without_report_file(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """No legacy report file anywhere -- the ladder signal alone is
        sufficient to de-strand."""
        assert self._detect_with_artifact(dirs, True) is None

    def test_ladder_verified_false_stays_stranded_without_report(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """Engine reachable, rung genuinely not recorded, no legacy report
        either -- correctly stays stranded."""
        assert self._detect_with_artifact(dirs, False) is not None

    def test_ladder_indeterminate_none_stays_stranded_without_report(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """DESIGN DECISION (nexus-4922x): an unreachable/indeterminate
        engine degrades to 'stay stranded, loud reason' -- NEVER a silent
        de-strand. This is the expected state at nx init time on a
        genuinely stranded box (the engine has not been provisioned yet):
        treating 'can't tell' as 'verified' would silently wave through a
        box that was never migrated at all."""
        assert self._detect_with_artifact(dirs, None) is not None

    def test_ladder_false_falls_through_to_legacy_report_secondary(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """A box migrated via the OLDER nx storage migrate* report-writing
        path (pre-dates the ladder becoming the documented remedy) must
        still de-strand even when the ladder signal itself says no --
        constraint (b) from the bead: the legacy check is preserved as a
        secondary signal, not removed."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        _write_report(config, verification="verified", total_failed=0)
        result = detect_stranded_install(
            config, chroma, catalog,
            last_migration_capable=_PIN,
            ladder_migration_verified=lambda: False,
        )
        assert result is None

    def test_ladder_none_also_falls_through_to_legacy_report_secondary(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """Same as above but with an indeterminate (engine-unreachable)
        ladder result -- the legacy report is still consulted, not
        short-circuited into a stranded verdict."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        _write_report(config, verification="verified", total_failed=0)
        result = detect_stranded_install(
            config, chroma, catalog,
            last_migration_capable=_PIN,
            ladder_migration_verified=lambda: None,
        )
        assert result is None

    def test_no_ladder_probe_supplied_is_legacy_only(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """The default (``ladder_migration_verified=None``) reproduces the
        EXACT prior behavior -- callers that never opt in (this module's
        pre-existing tests, historical callers) see no new dependency and
        no behavior change."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        assert detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
        ) is not None

    def test_indeterminate_ladder_result_yields_distinguishable_message(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """nexus-cmtpa (critique [22009] Significant): a transiently
        unreachable engine (``ladder_migration_verified() -> None``) must
        NOT read to the user identically to a confirmed-unmigrated box --
        an already-migrated LOCAL user hitting a supervisor restart or
        brief unresponsiveness deserves a message that says verification
        could not be CONFIRMED this run, not a flat "this is unmigrated"
        claim."""
        result = self._detect_with_artifact(dirs, None)
        assert result is not None
        assert result.verification_unavailable is True
        assert "could NOT be verified against the engine this run" in result.message
        assert "start it (`nx daemon service start`)" in result.message
        # The base two-hop redirect must STILL be present -- this is an
        # ADDED clause, not a replacement of the actionable remedy.
        assert "Two-hop upgrade:" in result.message

    def test_confirmed_not_verified_does_not_get_the_indeterminate_clause(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """A confirmed ``False`` (engine reachable, rung genuinely absent)
        is a DIFFERENT state from indeterminate -- no false reassurance
        that verification merely "couldn't be checked"."""
        result = self._detect_with_artifact(dirs, False)
        assert result is not None
        assert result.verification_unavailable is False
        assert "could NOT be verified" not in result.message

    def test_no_ladder_probe_supplied_does_not_get_the_indeterminate_clause(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """The signal never being consulted at all (callable is None --
        e.g. cloud mode post-nexus-cmtpa gating) is ALSO distinct from a
        consulted-but-indeterminate probe -- no clause either way."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
        )
        assert result is not None
        assert result.verification_unavailable is False
        assert "could NOT be verified" not in result.message


class TestConfigLadderProbe:
    """nexus-4922x: ``nexus.config._ladder_migration_verified`` -- the
    production probe that queries the REAL engine-side ladder store
    (``HttpLadderStore``, faked here at its import site so these stay
    hermetic unit tests, no live engine)."""

    class _FakeLadderStore:
        def __init__(self, verified: frozenset[str]) -> None:
            self._verified = verified

        def verified_rungs(self) -> frozenset[str]:
            return self._verified

        def __enter__(self) -> "TestConfigLadderProbe._FakeLadderStore":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    def test_verified_rung_present_returns_true(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            http_store_mod, "HttpLadderStore",
            lambda **kw: self._FakeLadderStore(frozenset({"substrate-etl", "chash-rekey"})),
        )
        assert _REAL_LADDER_MIGRATION_VERIFIED() is True

    def test_rung_absent_returns_false(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            http_store_mod, "HttpLadderStore",
            lambda **kw: self._FakeLadderStore(frozenset({"chash-rekey"})),
        )
        assert _REAL_LADDER_MIGRATION_VERIFIED() is False

    def test_no_completions_at_all_returns_false(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            http_store_mod, "HttpLadderStore",
            lambda **kw: self._FakeLadderStore(frozenset()),
        )
        assert _REAL_LADDER_MIGRATION_VERIFIED() is False

    def test_engine_unreachable_returns_none_never_raises(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Construction-time failure (e.g. ServiceEndpointUnresolvableError,
        the expected shape when nothing has been provisioned yet)."""

        def _boom(**kw: object) -> "TestConfigLadderProbe._FakeLadderStore":
            raise RuntimeError("nexus-service endpoint is not resolvable")

        monkeypatch.setattr(http_store_mod, "HttpLadderStore", _boom)
        assert _REAL_LADDER_MIGRATION_VERIFIED() is None

    def test_query_failure_returns_none_never_raises(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Construction succeeds (endpoint resolvable) but the GET itself
        fails (e.g. connection refused mid-restart) -- also degrades to
        None, never propagates."""

        class _RaisingStore:
            def __init__(self, **kw: object) -> None:
                pass

            def verified_rungs(self) -> frozenset[str]:
                raise ConnectionRefusedError("connection refused")

            def __enter__(self) -> "_RaisingStore":
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        monkeypatch.setattr(http_store_mod, "HttpLadderStore", _RaisingStore)
        assert _REAL_LADDER_MIGRATION_VERIFIED() is None

    def test_short_explicit_timeout_is_passed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """nexus-4922x code-review [22008] Important: without an explicit
        SHORT timeout, HttpLadderStore inherits RefreshableHttpStoreMixin's
        30.0s data-operation default (~60s worst case with the mixin's
        self-heal retry) -- at CLI STARTUP, for every box that ever carried
        pre-PG artifacts, whenever the engine is resolvable-but-unresponsive.
        Pins that the probe passes a short explicit ``timeout`` kwarg
        (matching health.py's 2-5s best-effort-diagnostic convention), not
        the mixin's bare default."""
        calls: list[dict[str, object]] = []

        def _capturing_factory(**kw: object) -> "TestConfigLadderProbe._FakeLadderStore":
            calls.append(kw)
            return self._FakeLadderStore(frozenset({"substrate-etl"}))

        monkeypatch.setattr(http_store_mod, "HttpLadderStore", _capturing_factory)
        assert _REAL_LADDER_MIGRATION_VERIFIED() is True
        assert len(calls) == 1
        assert calls[0].get("timeout") == config_mod._LADDER_PROBE_TIMEOUT_S
        # The pin itself must actually BE short -- a future regression that
        # widens the constant back toward the 30.0s data-operation default
        # would pass this test's "some timeout was passed" half while
        # reintroducing the startup-hang exposure; assert the magnitude too.
        assert config_mod._LADDER_PROBE_TIMEOUT_S <= 5.0


class TestCloudModeGate:
    """nexus-cmtpa (critique [22009] Critical): the ladder-completion
    signal is keyed ``(tenant_id, rung_name)`` engine-side (verified
    against ``service/.../ladder-001-baseline.xml``) -- NOT machine-scoped.
    In managed/cloud mode a tenant can be shared across machines, so
    trusting it there would let machine A's migration falsely de-strand
    machine B's own, distinct, never-migrated pre-PG data (silent data
    loss -- the exact class this detector exists to prevent). The signal
    is therefore sound ONLY in local mode (one bundled PG per install) and
    MUST be gated to ``is_local_mode()``. House testing memory: pin
    ``is_local_mode`` explicitly in these tests, never rely on ambient
    detection."""

    def _armed_dirs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)

    def test_cloud_mode_never_consults_the_tenant_scoped_ladder_probe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """PINNED cloud mode (``is_local_mode`` explicitly False): even a
        probe that WOULD say "verified" must never be called at all -- the
        gate prevents the network round-trip, not just the trust
        decision."""
        calls: list[int] = []

        def _would_say_verified() -> bool:
            calls.append(1)
            return True

        monkeypatch.setattr(config_mod, "_ladder_migration_verified", _would_say_verified)
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        self._armed_dirs(tmp_path, monkeypatch)

        result = detect_stranded_install_default()
        assert calls == [], "cloud mode must NEVER consult the tenant-scoped ladder probe"
        assert result is not None, (
            "cloud mode falls back to the legacy-only signal -- no report "
            "file exists here, so it correctly stays stranded"
        )
        assert result.verification_unavailable is False, (
            "the probe was never consulted, so this is NOT the "
            "indeterminate-verification case"
        )

    def test_local_mode_still_consults_and_trusts_the_ladder_probe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """PINNED local mode (``is_local_mode`` explicitly True): the exact
        nexus-4922x behavior -- the probe IS consulted and a True result
        de-strands."""
        calls: list[int] = []

        def _says_verified() -> bool:
            calls.append(1)
            return True

        monkeypatch.setattr(config_mod, "_ladder_migration_verified", _says_verified)
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: True)
        self._armed_dirs(tmp_path, monkeypatch)

        result = detect_stranded_install_default()
        assert calls == [1]
        assert result is None

    def test_cloud_mode_consults_a_matching_local_ack_marker(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """PINNED cloud mode: check_local_ack is wired True, so a matching
        `nx stranded ack` marker de-strands even though the ladder probe
        is never consulted at all."""
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        self._armed_dirs(tmp_path, monkeypatch)
        config_dir = Path(os.environ["NEXUS_CONFIG_DIR"])
        chroma_dir = Path(os.environ["NX_LOCAL_CHROMA_PATH"])
        artifacts = discover_artifacts(config_dir, chroma_dir, config_dir / "catalog")
        write_ack_marker(config_dir, artifacts)

        result = detect_stranded_install_default()
        assert result is None

    def test_local_mode_ignores_a_matching_ack_marker(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """PINNED local mode: even a matching ack marker on disk must NOT
        de-strand -- local mode's ONLY signal is the engine-verified
        ladder; a weaker self-attestation must never override it (a local
        user could otherwise `nx stranded ack` their way past a genuinely
        unmigrated box)."""
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: True)
        monkeypatch.setattr(config_mod, "_ladder_migration_verified", lambda: False)
        self._armed_dirs(tmp_path, monkeypatch)
        config_dir = Path(os.environ["NEXUS_CONFIG_DIR"])
        chroma_dir = Path(os.environ["NX_LOCAL_CHROMA_PATH"])
        artifacts = discover_artifacts(config_dir, chroma_dir, config_dir / "catalog")
        write_ack_marker(config_dir, artifacts)

        result = detect_stranded_install_default()
        assert result is not None, (
            "a matching ack marker must be IGNORED in local mode -- only "
            "the ladder signal governs there"
        )
        assert result.ack_eligible is False


class TestArtifactFingerprint:
    """nexus-cmtpa: :func:`artifact_fingerprint` -- stability across
    reboots (path+size+mtime, never content), sensitivity to real
    changes, order-independence."""

    def test_stable_across_repeated_calls(self, tmp_path: Path) -> None:
        f = tmp_path / "a.db"
        f.write_bytes(b"hello")
        p = (str(f),)
        assert artifact_fingerprint(p) == artifact_fingerprint(p)

    def test_order_independent(self, tmp_path: Path) -> None:
        f1 = tmp_path / "a.db"
        f2 = tmp_path / "b.db"
        f1.write_bytes(b"one")
        f2.write_bytes(b"two")
        assert artifact_fingerprint((str(f1), str(f2))) == artifact_fingerprint((str(f2), str(f1)))

    def test_changes_on_size_change(self, tmp_path: Path) -> None:
        f = tmp_path / "a.db"
        f.write_bytes(b"hello")
        before = artifact_fingerprint((str(f),))
        f.write_bytes(b"hello world, now much longer")
        after = artifact_fingerprint((str(f),))
        assert before != after

    def test_changes_on_mtime_change_same_size(self, tmp_path: Path) -> None:
        f = tmp_path / "a.db"
        f.write_bytes(b"hello")
        before = artifact_fingerprint((str(f),))
        os.utime(f, (1_000_000, 1_000_000))
        after = artifact_fingerprint((str(f),))
        assert before != after

    def test_changes_when_a_file_disappears(self, tmp_path: Path) -> None:
        f1 = tmp_path / "a.db"
        f2 = tmp_path / "b.db"
        f1.write_bytes(b"one")
        f2.write_bytes(b"two")
        before = artifact_fingerprint((str(f1), str(f2)))
        f2.unlink()
        after = artifact_fingerprint((str(f1), str(f2)))
        assert before != after

    def test_missing_file_does_not_raise(self, tmp_path: Path) -> None:
        missing = tmp_path / "never-existed.db"
        # Must not raise -- a MISSING sentinel keeps the digest computable.
        artifact_fingerprint((str(missing),))


class TestAckMarkerRoundtrip:
    """nexus-cmtpa: :func:`write_ack_marker` / :func:`_has_matching_ack` --
    the local, file-based, fingerprint-bound consent record."""

    def test_no_marker_is_no_match(self, dirs: tuple[Path, Path, Path]) -> None:
        config, _chroma, _catalog = dirs
        assert _has_matching_ack(config, ("x",)) is False

    def test_written_marker_matches_the_same_artifact_set(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        config, chroma, catalog = dirs
        f = config / "memory.db"
        f.write_bytes(b"x")
        artifacts = (str(f),)
        record = write_ack_marker(config, artifacts)
        assert record["consent"] == ACK_CONSENT_TEXT
        assert record["artifacts"] == list(artifacts)
        assert "acked_at" in record
        assert _has_matching_ack(config, artifacts) is True

    def test_mismatch_after_artifact_changes_re_strands(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """The core safety property: an ack does NOT survive the acked
        files actually changing afterward."""
        config, _chroma, _catalog = dirs
        f = config / "memory.db"
        f.write_bytes(b"x")
        artifacts = (str(f),)
        write_ack_marker(config, artifacts)
        assert _has_matching_ack(config, artifacts) is True

        os.utime(f, (1_000_000, 1_000_000))  # simulate the file changing later
        assert _has_matching_ack(config, artifacts) is False

    def test_malformed_marker_is_no_match(self, dirs: tuple[Path, Path, Path]) -> None:
        config, _chroma, _catalog = dirs
        (config / stranded_install._ACK_MARKER_FILENAME).write_text("{not json")
        assert _has_matching_ack(config, ("x",)) is False

    def test_marker_missing_fingerprint_key_is_no_match(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        config, _chroma, _catalog = dirs
        (config / stranded_install._ACK_MARKER_FILENAME).write_text('{"consent": "hi"}')
        assert _has_matching_ack(config, ("x",)) is False


class TestCheckLocalAckSignal:
    """nexus-cmtpa: :func:`detect_stranded_install`'s ``check_local_ack``
    parameter and the ``ack_eligible`` message-clause wiring it drives."""

    def test_matching_ack_destrands(self, dirs: tuple[Path, Path, Path]) -> None:
        config, chroma, catalog = dirs
        f = config / "memory.db"
        f.write_bytes(b"x")
        artifacts = (str(f),)
        write_ack_marker(config, artifacts)
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
            check_local_ack=True,
        )
        assert result is None

    def test_no_ack_stays_stranded_with_ack_eligible_message(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
            check_local_ack=True,
        )
        assert result is not None
        assert result.ack_eligible is True
        assert "nx stranded ack" in result.message

    def test_check_local_ack_false_never_advertises_ack(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """Default (``check_local_ack=False``): no ack clause, even if a
        marker happens to be sitting on disk -- the signal is opt-in per
        call, not auto-detected."""
        config, chroma, catalog = dirs
        f = config / "memory.db"
        f.write_bytes(b"x")
        write_ack_marker(config, (str(f),))
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
        )
        assert result is not None
        assert result.ack_eligible is False
        assert "nx stranded ack" not in result.message

    def test_message_ordering_two_hop_before_ack_escape(
        self, dirs: tuple[Path, Path, Path],
    ) -> None:
        """Hal's explicit ordering requirement: the two-hop remedy leads;
        the ack escape is the 'if you have already completed this'
        clause, never advertised first."""
        config, chroma, catalog = dirs
        (config / "memory.db").write_bytes(b"x")
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
            check_local_ack=True,
        )
        assert result is not None
        two_hop_idx = result.message.index("Two-hop upgrade:")
        ack_idx = result.message.index("nx stranded ack")
        assert two_hop_idx < ack_idx

    def test_mismatched_ack_stays_stranded(self, dirs: tuple[Path, Path, Path]) -> None:
        config, chroma, catalog = dirs
        f = config / "memory.db"
        f.write_bytes(b"x")
        artifacts = (str(f),)
        write_ack_marker(config, artifacts)
        os.utime(f, (1_000_000, 1_000_000))  # artifact changed since ack
        result = detect_stranded_install(
            config, chroma, catalog, last_migration_capable=_PIN,
            check_local_ack=True,
        )
        assert result is not None
        assert result.ack_eligible is True
        # nexus-cmtpa round-3 critique: name the benign mtime-drift
        # triggers so a re-strand after a real ack does not read as data
        # loss -- a backup restore / volume remount / non-timestamp-
        # preserving copy is the likely cause, not new unmigrated data.
        assert "backup restore" in result.message
        assert "re-run `nx stranded ack`" in result.message


class TestAckCommand:
    """nexus-cmtpa: ``nx stranded ack`` end-to-end via ``CliRunner``."""

    def _env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        config = tmp_path / "cfg"
        config.mkdir()
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(config))
        monkeypatch.setenv("NX_LOCAL_CHROMA_PATH", str(tmp_path / "chroma-none"))
        monkeypatch.delenv("NEXUS_CATALOG_PATH", raising=False)
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", _PIN)
        return config

    def test_disarmed_detector_is_a_noop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = self._env(tmp_path, monkeypatch)
        monkeypatch.setattr(stranded_install, "LAST_MIGRATION_CAPABLE", None)
        result = CliRunner().invoke(stranded_group, ["ack", "--yes"], obj={})
        assert result.exit_code == 0
        assert "nothing to ack" in result.output
        assert not (config / stranded_install._ACK_MARKER_FILENAME).exists()

    def test_local_mode_is_a_noop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = self._env(tmp_path, monkeypatch)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: True)
        result = CliRunner().invoke(stranded_group, ["ack", "--yes"], obj={})
        assert result.exit_code == 0
        assert "LOCAL mode" in result.output
        assert "has no effect" in result.output
        assert not (config / stranded_install._ACK_MARKER_FILENAME).exists()

    def test_no_artifacts_is_a_noop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = self._env(tmp_path, monkeypatch)
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        result = CliRunner().invoke(stranded_group, ["ack", "--yes"], obj={})
        assert result.exit_code == 0
        assert "nothing to attest" in result.output
        assert not (config / stranded_install._ACK_MARKER_FILENAME).exists()

    def test_declining_confirmation_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = self._env(tmp_path, monkeypatch)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        result = CliRunner().invoke(stranded_group, ["ack"], input="n\n", obj={})
        assert result.exit_code == 0
        assert "Aborted" in result.output
        assert not (config / stranded_install._ACK_MARKER_FILENAME).exists()

    def test_yes_flag_writes_the_marker_with_consent_shown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = self._env(tmp_path, monkeypatch)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        result = CliRunner().invoke(stranded_group, ["ack", "--yes"], obj={})
        assert result.exit_code == 0
        assert ACK_CONSENT_TEXT in result.output
        # nexus-cmtpa round-3 critique: the stakes of a false attestation
        # must be stated before the confirm (--yes skips the prompt itself
        # but the stakes line is unconditional output either way).
        assert "If you have NOT completed the migration, do not proceed" in result.output
        assert "Recorded:" in result.output
        marker = config / stranded_install._ACK_MARKER_FILENAME
        assert marker.exists()
        data = json.loads(marker.read_text())
        assert data["consent"] == ACK_CONSENT_TEXT
        assert str(config / "memory.db") in data["artifacts"]

    def test_written_marker_actually_destrands_via_the_full_assembler(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """End-to-end: ack via the CLI, then confirm
        ``detect_stranded_install_default`` (the real production
        assembler, not a hand-built call) sees the marker and de-strands."""
        config = self._env(tmp_path, monkeypatch)
        (config / "memory.db").write_bytes(b"x")
        monkeypatch.setattr(config_mod, "is_local_mode", lambda: False)
        result = CliRunner().invoke(stranded_group, ["ack", "--yes"], obj={})
        assert result.exit_code == 0

        assert detect_stranded_install_default() is None
