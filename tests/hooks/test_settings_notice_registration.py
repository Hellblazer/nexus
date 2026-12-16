# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-2jomg.7; conexus/hooks/hooks.json,conexus/hooks/scripts/settings_notice.py
# class: U
"""Which events start the settings notice, and that nothing else decides whether it prints.

The notice is a ``UserPromptSubmit`` hook because Claude Code on Desktop shows a UserPromptSubmit ``systemMessage`` and hides a
SessionStart one, while the CLI shows both: registered for both, a CLI user would be told twice, registered only for the
session start, a Desktop user never. These tests start every registration of the two events as ``hooks.json`` declares it,
in a repository with a settings problem, and read what the user would see.

What is not tested here: how ``hooks.json`` groups the two UserPromptSubmit hooks (the mailbox drain and the notice). Claude Code
starts each hook as its own process, so the grouping is its business and cannot be observed from outside it; merging the two
groups would still pass these tests. What can be observed, and is checked, is that the notice's output does not depend on the
drain: it prints once when the drain has failed.
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from tests._platform import IS_WINDOWS
from tests.hooks._registered import Box, matching, registrations
from tests._tmp_root import child_env_with_tmpdir

#: The text of the problem the fixture plants, as the notice words it.
_PROBLEM = "did you mean subagent_git"


def _broken_repo(path: Path) -> Path:
    (path / ".git").mkdir(parents=True)
    settings = path / ".nexus" / "project.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"version": 1, "subagent-git": "strict"}), encoding="utf-8")
    return path


def _box(tmp_path: Path) -> Box:
    temp = tmp_path / "tmp"
    temp.mkdir()
    return Box(tmp_path, env_extra=child_env_with_tmpdir({"TMP": str(temp), "TEMP": str(temp)}, temp))


def _shown(proc: subprocess.CompletedProcess[str]) -> int:
    """How many times the notice's text is in what the hook printed (the user-facing ``systemMessage`` and the model's line)."""
    return proc.stdout.count(_PROBLEM)


def test_the_notice_prints_once_on_the_first_prompt_and_never_at_session_start(tmp_path: Path) -> None:
    box = _box(tmp_path)
    repo = _broken_repo(tmp_path / "repo")
    prompt = {"hook_event_name": "UserPromptSubmit", "prompt": "hello", "session_id": "notice-reg", "cwd": str(repo)}
    prompt_runs = [box.run(r.hook, prompt) for r in registrations("UserPromptSubmit")]
    assert all(p.returncode == 0 for p in prompt_runs), [p.stderr for p in prompt_runs]
    assert sum(_shown(p) for p in prompt_runs) == 1, [p.stdout for p in prompt_runs]
    start = {"hook_event_name": "SessionStart", "source": "startup", "session_id": "notice-reg-start", "cwd": str(repo)}
    start_runs = [(r.label, box.run(r.hook, start)) for r in matching("SessionStart", "startup")]
    assert len(start_runs) >= 5, [label for label, _ in start_runs]  # non-vacuity: every startup entry ran
    assert [label for label, p in start_runs if _PROBLEM in p.stdout or _PROBLEM in p.stderr] == []


#: A drain that cannot run: ``NX_HOOK_PYTHON`` names an interpreter that passes the launcher's probe (``-c ""`` exits 0) and
#: then, for the script, leaves a marker beside itself and exits 3, so the drain's re-exec lands on it. The marker is the
#: proof the drain failed on every platform: on Windows ``execv`` is a spawn followed by an exit 0 of the parent
#: (``_interpreter.py``), so the drain's own exit status cannot show the 3.
_FAILING_PYTHON = (
    "import pathlib, sys\n"
    "if sys.argv[1:2] == ['-c']:\n"
    "    sys.exit(0)\n"
    "pathlib.Path(sys.argv[0]).with_name('failing-python.ran').write_text('ran')\n"
    "sys.exit(3)\n"
)


def test_a_prompt_hook_that_fails_does_not_take_the_notice_with_it(tmp_path: Path) -> None:
    box = _box(tmp_path)
    repo = _broken_repo(tmp_path / "repo")
    failing = box.fake("failing-python", _FAILING_PYTHON)
    prompt = {"hook_event_name": "UserPromptSubmit", "prompt": "hello", "session_id": "notice-reg-fail", "cwd": str(repo)}
    by_script = {Path(r.hook["args"][-1]).name: r for r in registrations("UserPromptSubmit")}
    assert set(by_script) == {"mailbox_drain.py", "settings_notice.py", "board-needs"}, sorted(by_script)
    drain = box.run(by_script["mailbox_drain.py"].hook, prompt, harness=False, NX_HOOK_PYTHON=str(failing))
    marker = failing.parent / "failing-python.ran"
    deadline = time.monotonic() + 30  # on Windows the re-exec'd child can outlive the parent that returned
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.exists(), ("the drain never reached the failing interpreter", drain.returncode, drain.stderr)
    if not IS_WINDOWS:
        assert drain.returncode == 3, ("the drain was meant to fail", drain.returncode, drain.stderr)
    notice = box.run(by_script["settings_notice.py"].hook, prompt)
    assert notice.returncode == 0 and _shown(notice) == 1, (notice.returncode, notice.stdout, notice.stderr)
