"""The POSIX arm of the preflight verb: links and #! wrappers into the hook's own install, and a stub nx that is a #!
script. Kept apart from test_preflight_verb.py so the Windows test set leaves the module out instead of counting its
skips against its non-vacuity ceiling (the deeed70bb4 precedent)."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from nexus._install.layout_core import render_shim
from nexus.hooks import preflight_verb
from tests.hooks.test_preflight_verb import _stub_tools

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="links and #! wrappers are the POSIX arm")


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
