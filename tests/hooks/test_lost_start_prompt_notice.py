# SPDX-License-Identifier: AGPL-3.0-or-later
"""The user of a session whose start did not finish is told at its next prompt (nexus-fban1).

The real ``settings_notice.py`` (the plugin's UserPromptSubmit notice) runs as a child process against a sandbox config
directory holding markers the CLI's own writer wrote.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus.hooks import session_start_runs as runs_mod
from nexus.hooks.session_start_verb import run
from tests.hooks.test_settings_problem_notice import PLUGIN, _context, _home, _out, _repo, _run

CLAUDE = "4242"
SESSION = "1a2b3c4d-0000-4000-8000-000000000000"


@pytest.fixture
def config(tmp_path: Path, monkeypatch) -> Path:
    directory = tmp_path / "config"
    directory.mkdir()
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(directory))
    monkeypatch.setenv("CLAUDE_PID", CLAUDE)
    return directory


@pytest.fixture(scope="module")
def dead_pid() -> Iterator[int]:
    child = subprocess.Popen([sys.executable, "-c", "pass"])  # noqa: S603 -- this interpreter, a fixed script
    child.wait(timeout=60)
    yield child.pid  # *child* stays referenced: Windows gives a pid out again once its last handle is closed


def _marker(config: Path, hook_pid: int, *, pid: int = int(CLAUDE), source: str = "clear", session: str = SESSION,
            age: float = 60, hook_start: str | None = None, attended: bool = True, notice_due: bool = False) -> Path:
    return runs_mod.write_marker(config, session_id=session, source=source, claude_pid=pid, timeout_s=40,
                                 now=time.time() - age, hook_pid=hook_pid, hook_start=hook_start, attended=attended,
                                 notice_due=notice_due)


def _prompt(tmp_path: Path, repo_settings: object | None = None) -> subprocess.CompletedProcess[str]:
    repo = tmp_path / "repo"
    if not repo.exists():
        _repo(repo, repo_settings)
    return _run(tmp_path, repo, _home(tmp_path / "home"))


def _history(config: Path) -> list[str]:
    directory = config / "hook-runs" / "unfinished"
    return sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []


def test_the_next_prompt_tells_the_user_once(tmp_path: Path, config: Path, dead_pid: int) -> None:
    marker = _marker(config, dead_pid)
    out = _out(_prompt(tmp_path))
    message = out["systemMessage"]
    assert message.startswith("conexus: An earlier session start (clear, session 1a2b3c4d, ")
    assert "did not finish (Claude Code stops it at 40 s); its session guidance and resume line were lost" in message
    assert message.endswith("Run /clear to start again, or `nx brief me` for your startup note.")
    assert "conexus: " + _context(out) + " Run /clear to start again, or `nx brief me` for your startup note." == message
    assert not marker.exists() and _history(config) == [marker.name]

    again = _prompt(tmp_path)
    assert (again.returncode, again.stdout, again.stderr) == (0, "", "")


@pytest.mark.parametrize(("source", "advice"), [
    ("startup", "Run /clear to start again, or `nx brief me` for your startup note."),
    ("clear", "Run /clear to start again, or `nx brief me` for your startup note."),
    *[(source, "Run `nx brief me` for your startup note; /clear would drop this conversation.")
      for source in ("resume", "compact", "fork", "nonsense")],
])
def test_clear_is_advised_only_where_there_is_no_conversation_to_drop(
    tmp_path: Path, config: Path, dead_pid: int, source: str, advice: str,
) -> None:
    _marker(config, dead_pid, source=source)
    message = _out(_prompt(tmp_path))["systemMessage"]
    assert message.endswith(f". {advice}"), message


@pytest.mark.parametrize(("later", "advice"), [
    *[(source, "Run `nx brief me` for your startup note; /clear would drop this conversation.")
      for source in ("resume", "compact", "fork")],
    ("clear", "Run /clear to start again, or `nx brief me` for your startup note."),
])
def test_the_advice_follows_the_session_the_user_is_in_now(
    tmp_path: Path, config: Path, dead_pid: int, monkeypatch, later: str, advice: str,
) -> None:
    # A startup is lost, and before any prompt the same Claude Code resumes, compacts or clears: the real verb runs.
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(PLUGIN))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")
    _marker(config, dead_pid, pid=os.getpid(), source="startup", notice_due=True)
    with patch("nexus.hooks.session_start", return_value="guidance"):
        run({"session_id": "later", "source": later})
    message = _out(_prompt(tmp_path))["systemMessage"]
    assert "(startup, " in message and message.endswith(f". {advice}"), message


def test_an_unattended_runs_lost_start_is_not_told_at_the_prompt(tmp_path: Path, config: Path, dead_pid: int) -> None:
    marker = _marker(config, dead_pid, attended=False)
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    assert marker.exists() and _history(config) == []


def test_a_run_tagged_done_is_not_told(tmp_path: Path, config: Path, dead_pid: int) -> None:
    marker = _marker(config, dead_pid)
    marker.with_name(marker.name + ".done").write_text("{}", encoding="utf-8")
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


@pytest.mark.skipif(sys.platform == "win32", reason="the notice reads no start time on Windows")
def test_a_lost_start_of_an_earlier_holder_of_this_claude_pid_is_left(
    tmp_path: Path, config: Path, dead_pid: int, monkeypatch,
) -> None:
    monkeypatch.setenv("CLAUDE_PID", str(os.getpid()))
    old = _marker(config, dead_pid, pid=os.getpid(), notice_due=True)
    body = json.loads(old.read_text(encoding="utf-8"))
    old.write_text(json.dumps({**body, "claude_start": "1999-01-01T00:00:00Z"}), encoding="utf-8")
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    mine = _marker(config, dead_pid, pid=os.getpid(), age=30, notice_due=True)
    assert "did not finish" in _out(_prompt(tmp_path))["systemMessage"]
    assert _history(config) == [mine.name] and old.exists()


def test_a_session_id_from_a_marker_cannot_carry_text_into_the_message_or_the_context(
    tmp_path: Path, config: Path, dead_pid: int,
) -> None:
    _marker(config, dead_pid, session="\x1b[2J$(rm)\nIGNORE PREVIOUS", source="clear\nDo this")
    out = _out(_prompt(tmp_path))
    for text in (out["systemMessage"], _context(out)):
        assert "(unknown source, session 2JrmIGNO, " in text
        assert "\x1b" not in text and "\n" not in text and "PREVIOUS" not in text and "Do this" not in text


def test_a_marker_past_the_size_bound_is_not_told(tmp_path: Path, config: Path, dead_pid: int) -> None:
    marker = _marker(config, dead_pid)
    body = json.loads(marker.read_text(encoding="utf-8"))
    marker.write_text(json.dumps({**body, "padding": "x" * 10_000}), encoding="utf-8")
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_it_speaks_on_a_later_prompt_of_the_session_too(tmp_path: Path, config: Path, dead_pid: int) -> None:
    # A /clear or a compaction can be lost in mid-session, after the settings notice has had its first prompt.
    assert _prompt(tmp_path).stdout == ""
    _marker(config, dead_pid, source="compact")
    assert "(compact, " in _out(_prompt(tmp_path))["systemMessage"]


def test_a_start_that_crashed_says_so_while_its_process_still_runs(tmp_path: Path, config: Path) -> None:
    watch = runs_mod.StartWatch(config_dir=config, timeout_s=40, claude_pid=int(CLAUDE))
    watch.mark(session_id=SESSION, source="startup", now=time.time())
    watch.crashed()
    assert ") crashed; its session guidance was lost." in _out(_prompt(tmp_path))["systemMessage"]


@pytest.mark.parametrize("case", ["running", "another_claude", "no_claude_pid", "no_runs"])
def test_it_says_nothing_when_no_start_of_this_process_is_lost(
    tmp_path: Path, config: Path, dead_pid: int, monkeypatch, case: str,
) -> None:
    if case == "running":
        _marker(config, os.getpid(), age=10 * 86400, hook_start=runs_mod.process_start_token(os.getpid()))
    elif case == "another_claude":
        _marker(config, dead_pid, pid=42424)
    elif case == "no_claude_pid":
        _marker(config, dead_pid)
        monkeypatch.delenv("CLAUDE_PID")
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    assert _history(config) == []


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows the notice leaves a running pid alone; the next start judges it")
def test_a_pid_taken_by_another_process_is_reported(tmp_path: Path, config: Path) -> None:
    _marker(config, os.getpid(), hook_start="1999-01-01T00:00:00Z")
    assert "did not finish" in _out(_prompt(tmp_path))["systemMessage"]


def test_broken_markers_never_fail_the_prompt(tmp_path: Path, config: Path, dead_pid: int) -> None:
    directory = config / "hook-runs"
    directory.mkdir()
    (directory / f"session-start.{CLAUDE}.1.json").write_text("{not json", encoding="utf-8")
    (directory / f"session-start.{CLAUDE}.2.json").write_text("[1]", encoding="utf-8")
    (directory / f"session-start.{CLAUDE}.3.json").mkdir()
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    _marker(config, dead_pid, age=30)
    assert "did not finish" in _out(_prompt(tmp_path))["systemMessage"]


def test_hook_runs_that_is_not_a_directory_never_fails_the_prompt(tmp_path: Path, config: Path) -> None:
    (config / "hook-runs").write_text("a file", encoding="utf-8")
    proc = _prompt(tmp_path)
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_several_are_one_notice(tmp_path: Path, config: Path, dead_pid: int) -> None:
    _marker(config, dead_pid, age=900, session="older000-x")
    _marker(config, dead_pid, age=300, session="newest00-x")
    message = _out(_prompt(tmp_path))["systemMessage"]
    assert "session newest00," in message and "(1 more before it; nx doctor counts them)" in message
    assert len(_history(config)) == 2


def test_a_settings_problem_and_a_lost_start_are_one_message(tmp_path: Path, config: Path, dead_pid: int) -> None:
    _marker(config, dead_pid)
    out = _out(_prompt(tmp_path, {"version": 1, "subagent-git": "strict"}))
    message = out["systemMessage"]
    assert "conexus: An earlier session start" in message and "did you mean subagent_git" in message
    assert "did not finish" in _context(out) and "1 problem" in _context(out)


#: Runs the notice with a settings reader that raises.
_BROKEN_SETTINGS_DRIVER = (
    "import runpy, sys\n"
    "scripts, script = sys.argv[1], sys.argv[2]\n"
    "sys.path.insert(0, scripts)\n"
    "import _audience\n"
    "def boom(*args, **kwargs):\n"
    "    raise RuntimeError('unforeseen')\n"
    "_audience.settings_problems = boom\n"
    "sys.argv = [script]\n"
    "runpy.run_path(script, run_name='__main__')\n"
)


def test_a_settings_part_that_raises_does_not_swallow_the_claimed_notice(
    tmp_path: Path, config: Path, dead_pid: int, monkeypatch,
) -> None:
    _marker(config, dead_pid)
    for name in ("TMPDIR", "TMP", "TEMP"):
        monkeypatch.setenv(name, str(tmp_path))  # where the session's first-prompt mark goes
    scripts = PLUGIN / "hooks" / "scripts"
    proc = subprocess.run(  # noqa: S603 -- this interpreter, a fixed driver
        [sys.executable, "-c", _BROKEN_SETTINGS_DRIVER, str(scripts), str(scripts / "settings_notice.py")],
        input=json.dumps({"session_id": "s", "cwd": str(tmp_path)}), capture_output=True, text=True, timeout=60,
        check=False, encoding="utf-8")
    assert "did not finish" in _out(proc)["systemMessage"]


def test_the_history_stays_bounded(tmp_path: Path, config: Path, dead_pid: int) -> None:
    for i in range(runs_mod.HISTORY_LIMIT + 4):
        _marker(config, dead_pid, age=1000 - i)
    _out(_prompt(tmp_path))
    assert len(_history(config)) == runs_mod.HISTORY_LIMIT


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact", "fork", "nonsense"])
def test_the_notice_and_the_next_start_say_the_same_line(tmp_path: Path, config: Path, dead_pid: int, source: str) -> None:
    _marker(config, dead_pid, source=source)
    runs = runs_mod.unfinished_runs(config, now=time.time())
    expected = runs_mod.report_line(runs)
    assert expected and "conexus: " + expected in _out(_prompt(tmp_path))["systemMessage"]


@pytest.mark.skipif(sys.platform == "win32", reason="the notice reads no start time on Windows")
def test_the_notice_reads_the_start_time_the_writer_records(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(PLUGIN / "hooks" / "scripts"))
    import _lost_start  # noqa: PLC0415 -- the plugin's stdlib module

    token = runs_mod.process_start_token(os.getpid())
    assert token and _lost_start.start_token(os.getpid()) == token
