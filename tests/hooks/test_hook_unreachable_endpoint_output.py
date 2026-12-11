# SPDX-License-Identifier: AGPL-3.0-or-later
"""A hook's output carries no structlog lines when the engine is unreachable.

Found in the RDR-facts eval, 2026-12-10. With the service endpoint configured and nothing listening, the
SessionStart ``session-context`` verb printed ``refreshable_http_store.retry`` and ``.reresolved`` info lines
(``HttpMemoryStore``, ``HttpCatalogClient``) next to its own ``WARNING: T2 memory unreachable`` line. A model that
reads the hook's output as context took those lines as "T2 is down" evidence beyond the one warning and skipped T2.

``nx-hook`` already routes stdout to stderr for the whole dispatch, so the lines were not on stdout proper. They
were on stderr, where ``configure_logging(mode="hook")`` sent every INFO event as well as writing it to
``<config>/logs/hook.log``, and a runner that reads both streams as one hands them to the model. Hook mode now
keeps INFO in the log file and writes only WARNING and above to stderr.

Every test runs the real ``nx-hook`` entry point in a subprocess: pytest configures structlog, so an in-process
call would pass with or without the defect.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from nexus._hook_runtime import entry
from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests._platform import scrubbed_env

_ENTRY_ARGV = [sys.executable, "-m", "nexus._hook_runtime.entry"]

#: structlog's KeyValueRenderer output as configured for hook mode: ``event='...' timestamp='...' level='info' ...``.
_STRUCTLOG_INFO_LINE = re.compile(r"^event='[^']+'.*\blevel='(info|debug)'", re.MULTILINE)

#: Verbs this sweep does not run, and why. Both start ``nx`` processes that act on the machine's install generations
#: (``nx upgrade --auto``, ``nx self gc``); neither reads the engine, and their tests live in
#: ``tests/hooks/test_upgrade_auto_and_self_gc_verbs.py``.
_NOT_SWEPT = frozenset({"upgrade-auto", "self-gc"})


def _box(tmp_path: Path) -> dict[str, str]:
    """An empty home whose config names an endpoint nothing listens on (port 1), as in the eval."""
    home = tmp_path / "home"
    config = home / ".config" / "nexus"
    config.mkdir(parents=True)
    (config / "config.yml").write_text(
        "credentials:\n  service_token: x\n  service_url: http://127.0.0.1:1\n", encoding="utf-8"
    )
    (home / "proj").mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "NEXUS_CONFIG_DIR": str(config),
        "CLAUDE_PROJECT_DIR": str(home / "proj"),
        "NX_SERVICE_URL": "http://127.0.0.1:1",
        "NX_T2_SCAN_TIMEOUT_S": "5",
        "NX_HOOK_PYTHON": sys.executable,
    }
    return scrubbed_env(**env)


def _payload(tmp_path: Path, source: str = "resume") -> str:
    return json.dumps(
        {"hook_event_name": "SessionStart", "source": source, "session_id": "unreachable-sid", "cwd": str(tmp_path / "home" / "proj")}
    )


def _run_verb(tmp_path: Path, verb: str, source: str = "resume") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*_ENTRY_ARGV, verb],
        input=_payload(tmp_path, source),
        env=_box(tmp_path),
        capture_output=True,
        text=True,
        encoding=PYTHON_CHILD_ENCODING,
        timeout=120,
        cwd=str(tmp_path / "home" / "proj"),
    )


def _hook_log(tmp_path: Path) -> str:
    log = tmp_path / "home" / ".config" / "nexus" / "logs" / "hook.log"
    return log.read_text(encoding="utf-8") if log.exists() else ""


def test_session_context_with_an_unreachable_endpoint_keeps_logs_out_of_both_streams(tmp_path: Path) -> None:
    proc = _run_verb(tmp_path, "session-context")
    assert proc.returncode == 0, proc.stderr[-2000:]

    # The intended output is all there: the T1 section, the reachability warning, and the on-demand line.
    assert "## T1: the working layer" in proc.stdout, proc.stdout
    assert "WARNING: T2 memory unreachable" in proc.stdout, proc.stdout
    assert "More on demand" in proc.stdout, proc.stdout

    for name, stream in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        leaked = _STRUCTLOG_INFO_LINE.findall(stream)
        assert not leaked, f"structlog info lines on {name}: {stream[:600]!r}"
        assert "refreshable_http_store" not in stream, f"{name} carries the client's retry events: {stream[:600]!r}"


def test_the_unreachable_run_did_log_the_retry_to_the_hook_log(tmp_path: Path) -> None:
    """Non-vacuity: the streams are clean because INFO moved to the file, not because nothing was logged."""
    proc = _run_verb(tmp_path, "session-context")
    assert proc.returncode == 0, proc.stderr[-2000:]
    log = _hook_log(tmp_path)
    assert "refreshable_http_store.retry" in log, f"hook.log has no retry event; the test exercised nothing: {log[-600:]!r}"


def test_a_warning_still_reaches_stderr(tmp_path: Path) -> None:
    """The stderr handler is raised to WARNING, not removed: a warning from a verb is still a stderr line."""
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "warn_verb.py").write_text(
        "import structlog\n"
        "from nexus._hook_runtime._io import HookResult, configure_hook_logging\n"
        "def run(payload):\n"
        "    configure_hook_logging()\n"
        "    log = structlog.get_logger('warn_verb')\n"
        "    log.info('only_in_the_file')\n"
        "    log.warning('reaches_stderr')\n"
        "    return HookResult(stdout='the envelope')\n",
        encoding="utf-8",
    )
    env = _box(tmp_path)
    env["PYTHONPATH"] = str(fixtures)
    env[entry._TEST_VERB_OVERRIDE_ENV] = json.dumps({"warn": "warn_verb"})
    proc = subprocess.run(
        [*_ENTRY_ARGV, "warn"], input="{}", env=env, capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING, timeout=60
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip() == "the envelope"
    assert "reaches_stderr" in proc.stderr
    assert "only_in_the_file" not in proc.stderr
    assert "only_in_the_file" in _hook_log(tmp_path)


def test_nexus_log_level_still_opens_stderr_for_a_debugging_run(tmp_path: Path) -> None:
    """``NEXUS_LOG_LEVEL`` is the documented one-off override; an operator who sets it asks for the lines."""
    env = _box(tmp_path)
    env["NEXUS_LOG_LEVEL"] = "INFO"
    proc = subprocess.run(
        [*_ENTRY_ARGV, "session-context"], input=_payload(tmp_path), env=env, capture_output=True, text=True,
        encoding=PYTHON_CHILD_ENCODING, timeout=120, cwd=str(tmp_path / "home" / "proj"),
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "refreshable_http_store.retry" in proc.stderr
    assert not _STRUCTLOG_INFO_LINE.findall(proc.stdout)


_SWEPT = sorted(set(entry.VERB_TABLE) - _NOT_SWEPT)


def test_the_sweep_names_only_registered_verbs() -> None:
    """A verb renamed or deleted must not leave a stale exemption that hides a new one."""
    assert _NOT_SWEPT <= set(entry.VERB_TABLE)
    assert len(_SWEPT) >= 8, _SWEPT


@pytest.mark.parametrize("verb", _SWEPT)
def test_no_verb_puts_a_structlog_line_on_stdout_or_stderr_with_an_unreachable_endpoint(tmp_path: Path, verb: str) -> None:
    """Every ``nx-hook`` verb, not only SessionStart: the leak was in the shared hook logging configuration."""
    proc = _run_verb(tmp_path, verb)
    assert proc.returncode == 0, f"{verb}: {proc.stderr[-1000:]}"
    for name, stream in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        assert not _STRUCTLOG_INFO_LINE.findall(stream), f"{verb}: structlog info lines on {name}: {stream[:600]!r}"
