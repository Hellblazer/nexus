# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Tests for the ``preflight`` hook verb (RDR-215 bead nexus-q02nx.21).

Carries what ``conexus/hooks/scripts/preflight.py`` used to be tested for.
That script was the pre-RDR-215 implementation, and while it was still wired
in ``hooks.json`` every assertion here ran against both copies through a dual
``impl`` fixture. ``hooks.json``'s SessionStart entry now names
``nx-hook preflight``, the script has been deleted, and this verb is the only
implementation left -- so the fixture is gone with it.

``tests/test_nx_preflight_hook.py`` keeps the other half: that the hook is
wired SECOND, above the guidance emission it counter-signals.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexus._install.layout_core import render_shim
from nexus.hooks import preflight_verb
from tests._child_encoding import PYTHON_CHILD_ENCODING

#: A child process, not an in-process call: these tests vary PATH per case,
#: and ``os.environ`` is process-global.
_PY_DRIVER = """
import sys
from nexus._hook_runtime._io import never_fail
from nexus.hooks import preflight_verb as _hook

result = never_fail(lambda: _hook.run(None), "preflight")
if result.stdout is not None:
    sys.stdout.write(result.stdout + "\\n")
sys.exit(0)
"""


def _run_preflight(env_path: str | None = None) -> tuple[int, str]:
    """Run the active implementation under *env_path* (or the current PATH
    if ``None``). Returns ``(exit_code, stdout)``.
    """
    env = os.environ.copy()
    if env_path is not None:
        env["PATH"] = env_path
    result = subprocess.run(
        [sys.executable, "-c", _PY_DRIVER],
        capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, timeout=20, env=env,
    )
    return result.returncode, result.stdout


class TestPreflightVerbExists:
    def test_module_present(self) -> None:
        module_path = (
            Path(__file__).resolve().parents[2]
            / "src" / "nexus" / "hooks" / "preflight_verb.py"
        )
        assert module_path.exists()


def _stub_tools(bin_dir: Path) -> str:
    """A PATH whose first entry holds ``nx`` and ``bd`` stubs that answer at once.

    The healthy-path test is about the hook's silence when nx answers, not about how fast the real CLI starts:
    under CI load a cold ``nx --version`` outran the hook's 3 s bounded probe (develop CI shard 4 on 1087db0ef,
    reproduced on chas with the cores saturated), and the hook then emitted the FAILED marker it is meant to.
    POSIX only: the hook runs a bare ``nx`` from PATH there (``nexus.util.nx_argv``)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, text in (("nx", "nx, version 0.0.0-stub"), ("bd", "bd version 0.0.0-stub")):
        tool = bin_dir / name
        tool.write_text(f"#!/bin/sh\necho '{text}'\n", encoding="utf-8")
        tool.chmod(0o755)
    return f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"


class TestPreflightHealthy:
    def test_silent_when_nx_works(self, tmp_path: Path) -> None:
        """When ``nx --version`` answers, preflight emits nothing. Reverting the silence-when-healthy guard would emit
        the FAILED marker on every session and break the existing macOS/Linux flow.
        """
        if sys.platform == "win32":
            # Windows runs nx as ``<python> -m nexus.cli`` (nx_argv), not from PATH: no stub can stand in.
            if shutil.which("nx") is None:
                pytest.skip("nx not on PATH on this host; healthy-path test n/a")
            rc, out = _run_preflight()
        else:
            rc, out = _run_preflight(env_path=_stub_tools(tmp_path / "bin"))
        assert rc == 0
        assert out == "" or out.strip() == "", (
            f"preflight must be silent when nx works; got stdout: {out[:200]!r}"
        )


class TestPreflightDegraded:
    """When nx is unreachable, the marker block must:
    - lead with ``## nx Preflight: FAILED`` so the model can match it,
    - explicitly tell the model the using-nx-skills routing is INACTIVE,
    - name the missing tool by name so the operator knows what to install,
    - exit 0 (never block the session).
    """

    def test_emits_failed_marker_when_nx_missing(self) -> None:
        if shutil.which("nx", path="/usr/bin") is not None:
            pytest.skip("nx is installed at /usr/bin on this host")
        rc, out = _run_preflight(env_path="/usr/bin")
        assert rc == 0, "preflight must always exit 0"
        assert "## nx Preflight: FAILED" in out, (
            f"FAILED marker missing from output:\n{out}"
        )
        assert "INACTIVE" in out, (
            "marker must explicitly tell the model the routing is "
            "INACTIVE so it knows to skip the skills"
        )
        assert "nx (conexus CLI)" in out
        # Per-OS install hint must be present (one of brew/apt/winget).
        assert any(
            kw in out
            for kw in ("brew install", "apt install", "winget install", "https://astral.sh/uv")
        ), f"install hint missing from FAILED marker:\n{out}"
        assert "Restart Claude Code" in out, (
            "marker must tell operator to restart Claude Code so the "
            "newly-installed tool lands on PATH"
        )


class TestPreflightVerbDoesNotReadStdin:
    """The original script never reads stdin at all; the ported verb must
    not either -- ``nexus._hook_runtime.entry.main`` already reads (or
    skips) the payload before dispatch, so a verb that reads it again would
    double-consume a stream that can only be read once.
    """

    def test_runs_with_no_stdin_attached(self) -> None:
        """A closed/empty stdin must not hang or crash the verb."""
        result = subprocess.run(
            [sys.executable, "-c", _PY_DRIVER],
            input="", capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, timeout=20,
        )
        assert result.returncode == 0


class TestPreflightVerbDirect:
    """Exercises :func:`nexus.hooks.preflight_verb.run` in-process, independent
    of the subprocess harness above.
    """

    def test_ignores_payload_argument(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        # A non-None payload must not change behavior: this verb has no
        # stdin contract at all, unlike session-start.
        # The stubbed nx answers at once (see _stub_tools): with the real CLI the
        # first, cold call could outrun the 3 s probe under CI load and report
        # FAILED while the second, warm call passed, so the two outputs differed
        # (develop CI shard 2 on fdf579de29 and 83a0bcd8b5). POSIX only; Windows
        # probes nx through nx_argv, not PATH.
        if sys.platform != "win32":
            monkeypatch.setenv("PATH", _stub_tools(tmp_path / "bin"))
        result_with_payload = preflight_verb.run({"session_id": "whatever"})
        result_without = preflight_verb.run(None)
        assert result_with_payload.stdout == result_without.stdout




@pytest.fixture()
def beads_project(tmp_path: Path) -> dict:
    """A payload whose project has a ``.beads/`` directory (the bd check runs only there)."""
    (tmp_path / "proj" / ".git").mkdir(parents=True)
    (tmp_path / "proj" / ".beads").mkdir()
    return {"cwd": str(tmp_path / "proj")}


class TestTheBdCheckFollowsTheProjectsBeads:
    """nexus-sby49.4: ``bd (beads)`` is probed, and named in the FAILED marker, only where the project has beads."""

    @staticmethod
    def _broken_nx(monkeypatch) -> list[str]:
        probed: list[str] = []

        def fake_probe(name: str, args: list[str], timeout: float = 3.0):
            probed.append(name)
            return preflight_verb._ToolStatus(name=name, available=False, detail="not on PATH", install_hint="")

        monkeypatch.setattr(preflight_verb, "_probe", fake_probe)
        monkeypatch.setattr(preflight_verb, "_platform", lambda: "darwin")
        monkeypatch.setattr(preflight_verb, "_starts_install", lambda nx, bin_dir: False)  # pytest's own bin holds an nx
        return probed

    def test_a_project_without_beads_gets_no_bd_line_and_no_bd_probe(self, monkeypatch, tmp_path: Path) -> None:
        probed = self._broken_nx(monkeypatch)
        (tmp_path / "bare" / ".git").mkdir(parents=True)
        out = preflight_verb.run({"cwd": str(tmp_path / "bare")}).stdout
        assert out and "## nx Preflight: FAILED" in out and "nx (conexus CLI)" in out
        assert "bd" not in out.replace("-bd", "") and probed == ["nx (conexus CLI)"]

    def test_a_beads_project_still_names_bd(self, monkeypatch, beads_project) -> None:
        probed = self._broken_nx(monkeypatch)
        out = preflight_verb.run(beads_project).stdout
        assert "bd (beads)" in out and probed == ["nx (conexus CLI)", "bd (beads)"]

    def test_no_cwd_at_all_is_a_project_without_beads(self, monkeypatch) -> None:
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
        probed = self._broken_nx(monkeypatch)
        preflight_verb.run(None)
        assert probed == ["nx (conexus CLI)"]


class TestWindowsSkipsTheRedundantNxSpawn:
    """nexus-3cydr: on Windows the nx probe re-imported the CLI in this very
    venv (nx_argv uses sys.executable -m nexus.cli) and cost 2-7 s on a fresh
    install, cancelling the 5 s hook. The Windows arm runs here on any host."""

    @staticmethod
    def _wire(monkeypatch, which: dict[str, str | None], hook_dir: str) -> list[list[str]]:
        from nexus.hooks import preflight_verb as pv

        probed: list[list[str]] = []

        def fake_probe(name: str, args: list[str], timeout: float = 3.0):
            probed.append(list(args))
            return pv._ToolStatus(name=name, available=True, detail="probed", install_hint="")

        monkeypatch.setattr(pv, "_platform", lambda: "win32")
        monkeypatch.setattr(pv, "_which", lambda cmd: which.get(cmd))
        monkeypatch.setattr(pv, "_hook_dir", lambda: hook_dir)
        monkeypatch.setattr(pv, "_probe", fake_probe)
        return probed

    def test_nx_beside_the_hook_is_not_spawned(self, monkeypatch, beads_project) -> None:
        from nexus.hooks import preflight_verb as pv

        probed = self._wire(monkeypatch, {"nx": r"C:\u\.local\bin\nx.exe"}, r"C:\u\.local\bin")
        assert pv.run(beads_project).stdout is None
        assert all(a[0] not in (r"C:\u\.local\bin\nx.exe",) and "nexus.cli" not in a for a in probed), probed
        assert probed == [["bd", "version"]]

    def test_nx_missing_from_path_is_reported_without_a_spawn(self, monkeypatch, beads_project) -> None:
        from nexus.hooks import preflight_verb as pv

        probed = self._wire(monkeypatch, {}, r"C:\u\.local\bin")
        out = pv.run(beads_project).stdout
        assert out is not None and "## nx Preflight: FAILED" in out and "not on PATH" in out
        assert probed == [["bd", "version"]]

    def test_a_foreign_nx_on_path_is_probed_itself(self, monkeypatch) -> None:
        from nexus.hooks import preflight_verb as pv

        probed = self._wire(monkeypatch, {"nx": r"D:\other\bin\nx.exe"}, r"C:\u\.local\bin")
        assert pv.run(None).stdout is None
        assert probed[0] == [r"D:\other\bin\nx.exe", "--version"]


@pytest.mark.skipif(sys.platform == "win32", reason="links and #! wrappers are the POSIX arm")
class TestPosixSkipsTheRedundantNxSpawn:
    """In a cloud session an ``nx`` that is the running ``nx-hook``'s own install is not spawned; any other one is
    probed, and a local session probes every one."""

    @staticmethod
    def _install(tmp_path: Path, monkeypatch) -> tuple[Path, Path, list[list[str]]]:
        """A tool ``bin`` with ``nx`` and ``nx-hook``, an empty PATH directory, and the probes made."""
        tool, path = tmp_path / "tool" / "bin", tmp_path / "local" / "bin"
        path.mkdir(parents=True)
        _stub_tools(tool)
        shutil.copy(tool / "nx", tool / "nx-hook")
        probed: list[list[str]] = []

        def fake_probe(name: str, args: list[str], timeout: float = 3.0):
            probed.append(list(args))
            return preflight_verb._ToolStatus(name=name, available=True, detail="probed", install_hint="")

        monkeypatch.setattr(preflight_verb, "_probe", fake_probe)
        monkeypatch.setattr(sys, "argv", [str(tool / "nx-hook"), "preflight"])
        monkeypatch.setenv("PATH", str(path))
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "true")
        return tool, path, probed

    @staticmethod
    def _script(path: Path, body: str) -> None:
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def test_a_link_into_the_same_install_is_not_spawned(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        (path / "nx").symlink_to(tool / "nx")
        assert preflight_verb.run(None).stdout is None and probed == []

    def test_the_hook_started_through_its_own_link_is_followed_too(self, tmp_path: Path, monkeypatch) -> None:
        """uv's layout: both programs are links in one directory, and the hook is started through its link."""
        tool, path, probed = self._install(tmp_path, monkeypatch)
        (path / "nx-hook").symlink_to(tool / "nx-hook")
        monkeypatch.setattr(sys, "argv", [str(path / "nx-hook"), "preflight"])
        (path / "nx").symlink_to(tool / "nx")
        assert preflight_verb.run(None).stdout is None and probed == []
        (path / "nx").unlink()
        self._script(path / "nx", "echo another nx")
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_a_wrapper_that_runs_the_same_install_is_not_spawned(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        self._script(path / "nx", f'exec "{tool}/nx" "$@"')
        assert preflight_verb.run(None).stdout is None and probed == []

    @staticmethod
    def _generation_shim(tmp_path: Path, path: Path, current: Path) -> None:
        """The ``nx`` nexus itself writes to ``~/.local/bin`` (the real writer's body), with ``current`` at *current*."""
        tools = tmp_path / "tools"
        tools.mkdir()
        (tools / "current").symlink_to(current)
        (path / "nx").write_text(render_shim("nx", tools=tools), encoding="utf-8")
        (path / "nx").chmod(0o755)

    def test_the_generated_shim_of_the_same_install_is_not_spawned(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        self._generation_shim(tmp_path, path, tool.parent)
        assert preflight_verb.run(None).stdout is None and probed == []

    def test_the_generated_shim_pointing_at_another_generation_is_probed(self, tmp_path: Path, monkeypatch) -> None:
        _, path, probed = self._install(tmp_path, monkeypatch)
        _stub_tools(tmp_path / "newer" / "bin")
        self._generation_shim(tmp_path, path, tmp_path / "newer")
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_an_nx_that_only_mentions_the_install_in_a_comment_is_probed(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        self._script(path / "nx", f"# used to run {tool}/nx\necho another nx")
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_a_file_that_is_not_a_script_is_probed_though_it_names_the_install(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        (path / "nx").write_bytes(b"\x7fELF " + os.fsencode(tool / "nx") + b" ")
        (path / "nx").chmod(0o755)
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_the_other_true_spelling_of_the_cloud_flag_skips_too(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        monkeypatch.setenv("CLAUDE_CODE_REMOTE", "1")
        (path / "nx").symlink_to(tool / "nx")
        assert preflight_verb.run(None).stdout is None and probed == []

    @pytest.mark.parametrize("remote", [None, "", "false", "0"])
    def test_a_local_session_probes_its_own_install(self, tmp_path: Path, monkeypatch, remote: str | None) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        monkeypatch.delenv("CLAUDE_CODE_REMOTE")
        if remote is not None:
            monkeypatch.setenv("CLAUDE_CODE_REMOTE", remote)
        (path / "nx").symlink_to(tool / "nx")
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_a_local_session_reports_a_broken_nx_of_its_own_install(self, tmp_path: Path, monkeypatch) -> None:
        """uv's layout with a tool that no longer runs: ``nx`` and ``nx-hook`` are one install and ``nx`` exits 1."""
        real = preflight_verb._probe
        tool, path, _ = self._install(tmp_path, monkeypatch)
        monkeypatch.setattr(preflight_verb, "_probe", real)
        monkeypatch.delenv("CLAUDE_CODE_REMOTE")
        self._script(tool / "nx", "exit 1")
        (path / "nx").symlink_to(tool / "nx")
        out = preflight_verb.run(None).stdout
        assert out is not None and "## nx Preflight: FAILED" in out and "exit 1" in out

    def test_a_hook_started_by_name_is_found_on_the_path(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        (path / "nx-hook").symlink_to(tool / "nx-hook")
        (path / "nx").symlink_to(tool / "nx")
        monkeypatch.setattr(sys, "argv", ["nx-hook", "preflight"])
        monkeypatch.chdir(tmp_path)
        assert preflight_verb.run(None).stdout is None and probed == []

    def test_an_nx_of_another_install_is_probed(self, tmp_path: Path, monkeypatch) -> None:
        tool, path, probed = self._install(tmp_path, monkeypatch)
        (path / "nx-hook").symlink_to(tool / "nx-hook")  # shares the link directory, and still is not the same nx
        self._script(path / "nx", f'echo "not {tool}/nx-hook"')
        preflight_verb.run(None)
        assert probed == [["nx", "--version"]]

    def test_a_missing_nx_is_still_reported(self, tmp_path: Path, monkeypatch) -> None:
        real = preflight_verb._probe
        self._install(tmp_path, monkeypatch)
        monkeypatch.setattr(preflight_verb, "_probe", real)
        out = preflight_verb.run(None).stdout
        assert out is not None and "## nx Preflight: FAILED" in out and "not on PATH" in out


@pytest.mark.skipif(sys.platform == "win32", reason="the stub nx is a #! script")
class TestSlowIsNotMissing:
    """An nx that does not answer in time is reported as slow; one that answers with an error is a failure."""

    @staticmethod
    def _run_with_nx(tmp_path: Path, monkeypatch, body: str) -> str:
        path = _stub_tools(tmp_path / "bin")
        TestPosixSkipsTheRedundantNxSpawn._script(tmp_path / "bin" / "nx", body)
        monkeypatch.setenv("PATH", path)
        real = preflight_verb._probe
        monkeypatch.setattr(preflight_verb, "_probe", lambda name, args, timeout=0.5: real(name, args, timeout))
        out = preflight_verb.run(None).stdout
        assert out is not None
        return out

    def test_an_nx_that_outruns_the_limit_is_slow_not_failed(self, tmp_path: Path, monkeypatch) -> None:
        out = self._run_with_nx(tmp_path, monkeypatch, "exec sleep 30")
        assert "## nx Preflight: SLOW" in out and "nx --version" in out
        assert "FAILED" not in out and "INACTIVE" not in out and "Install" not in out

    def test_an_nx_that_exits_with_an_error_is_failed(self, tmp_path: Path, monkeypatch) -> None:
        # The error arm keeps the real limit: a loaded box must not turn it into the slow one.
        path = _stub_tools(tmp_path / "bin")
        TestPosixSkipsTheRedundantNxSpawn._script(tmp_path / "bin" / "nx", "exit 3")
        monkeypatch.setenv("PATH", path)
        out = preflight_verb.run(None).stdout
        assert out is not None and "## nx Preflight: FAILED" in out and "exit 3" in out
        assert "mcp__plugin_conexus_nexus__*" not in out, "the probe does not test the MCP tools"
