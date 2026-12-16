# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder that rides the plugin's mailbox drain (nexus-xmqr2).

``conexus/hooks/scripts/mailbox_drain.py`` starts a daemon thread beside the drain; the thread reads the ``board_reminder``
setting, then imports ``nexus.hooks.board_needs`` and asks it for the reminder. These tests run the real script as a
subprocess against the mock engine of ``test_mailbox_drain_hook``. The isolation cases put a FAKE ``nexus`` package first on
``PYTHONPATH`` (one that is missing, raises, hangs, or imports slowly), so what they prove is about the script, not about the
board code. The gating and ordering cases use the real ``nexus`` and the mock engine's memory-search route.

The account home comes from the OS account database, so each run goes through ``audience_harness.py``, which points it at a tmp
directory (plain, or one whose ``conexus.json`` turns the reminder off).
"""
from __future__ import annotations

import re
import sys
import time
import types
from pathlib import Path

import pytest

from tests.hooks.audience_harness import plain_home, write_user_settings
from tests.hooks.test_mailbox_drain_hook import (  # noqa: F401 -- engine is a fixture
    IDENTITY,
    SESSION_ID,
    _bind_identity,
    _payload,
    _PLUGIN_SCRIPT,
    _row,
    _run,
    _wired,
    engine,
)

_HARNESS = Path(__file__).with_name("audience_harness.py")

_FAKE_BODIES = {
    "text": 'def reminder_for_prompt(payload, identity=None):\n    return "FAKE-REMINDER " + str(identity)\n',
    "empty": 'def reminder_for_prompt(payload, identity=None):\n    return ""\n',
    "raise": 'def reminder_for_prompt(payload, identity=None):\n    raise RuntimeError("board down")\n',
    "hang": 'import time\n\ndef reminder_for_prompt(payload, identity=None):\n    time.sleep(60)\n    return "NEVER"\n',
    "slow-import": 'import time\ntime.sleep(8)\n\ndef reminder_for_prompt(payload, identity=None):\n    return "SLOW-REMINDER"\n',
    "marker": (
        'import os\nopen(os.environ["BOARD_MARKER"], "w").write("imported")\n\n'
        'def reminder_for_prompt(payload, identity=None):\n    return "FAKE-REMINDER " + str(identity)\n'
    ),
}


def _fake_nexus(root: Path, kind: str) -> str:
    """A directory to put first on PYTHONPATH: a ``nexus`` package that stands in for the client."""
    package = root / "fake-nexus" / "nexus"
    (package / "hooks").mkdir(parents=True)
    if kind == "unimportable":
        (package / "__init__.py").write_text('raise ImportError("no nexus on this box")\n', encoding="utf-8")
        return str(root / "fake-nexus")
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "hooks" / "__init__.py").write_text("", encoding="utf-8")
    (package / "hooks" / "board_needs.py").write_text(_FAKE_BODIES[kind], encoding="utf-8")
    return str(root / "fake-nexus")


def _norm(text: str) -> str:
    """Each mail block carries a random 16-hex nonce; everything else is byte for byte."""
    return re.sub(r"\b[0-9a-f]{16}\b", "NONCE", text)


def _drain(tmp_path: Path, *, fake: str | None = None, home: Path | None = None, prompt: str = "what is the status",
           extra: dict[str, str] | None = None):
    home = home or Path(plain_home(tmp_path / "home"))
    env = {"NX_BOARD_NEEDS_BUDGET_S": "0.5", **(extra or {})}
    if fake is not None:
        env["PYTHONPATH"] = _fake_nexus(tmp_path, fake)
    t0 = time.monotonic()
    res = _run(tmp_path=tmp_path, stdin=_payload(prompt=prompt), env_overrides=env,
               argv=[sys.executable, str(_HARNESS), str(home), str(_PLUGIN_SCRIPT)], watched=())
    return res, time.monotonic() - t0


def _mail_baseline(tmp_path: Path, engine) -> str:
    """The drain's own output for one waiting row, with no reminder anywhere (the real nexus finds no board entry)."""
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path / "base", eng)
    sub = tmp_path / "base"
    res, _ = _drain(sub)
    assert res.returncode == 0 and "hello mail" in res.stdout, res.stderr
    return _norm(res.stdout)


def test_mail_and_a_stale_line_print_the_mail_then_the_reminder(tmp_path, engine) -> None:
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, fake="text")
    assert res.returncode == 0, res.stderr
    assert res.stdout.index("hello mail") < res.stdout.index("FAKE-REMINDER")
    assert res.stdout.endswith(f"FAKE-REMINDER {IDENTITY}\n"), "the reminder is the last thing printed, the identity passed in"


def test_a_stale_line_with_no_mail_prints_only_the_reminder(tmp_path, engine) -> None:
    _wired(tmp_path, engine())
    res, _ = _drain(tmp_path, fake="text")
    assert res.returncode == 0, res.stderr
    assert res.stdout == f"FAKE-REMINDER {IDENTITY}\n"


def test_neither_mail_nor_a_stale_line_prints_nothing(tmp_path, engine) -> None:
    _wired(tmp_path, engine())
    res, _ = _drain(tmp_path, fake="empty")
    assert res.returncode == 0 and res.stdout == "", (res.stdout, res.stderr)


@pytest.mark.parametrize("kind", ["unimportable", "raise", "hang", "slow-import"])
def test_a_board_that_fails_leaves_the_mail_byte_identical_and_costs_no_wait_for_it(tmp_path, engine, kind) -> None:
    """No nexus on the box, an exception, a read that never returns, an import that takes 8 s: the mail the drain printed is
    what it prints with no board at all, the exit code is 0, and the process is not held for the board past its own budget."""
    baseline = _mail_baseline(tmp_path, engine)
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path / "run", eng)
    res, elapsed = _drain(tmp_path / "run", fake=kind)
    assert res.returncode == 0, res.stderr
    assert _norm(res.stdout) == baseline
    assert "Traceback" not in res.stderr
    assert elapsed < 6.0, f"{kind}: the drain waited {elapsed:.1f}s for the board"


@pytest.mark.parametrize("kind", ["unimportable", "raise", "hang", "slow-import"])
def test_a_board_that_fails_with_no_mail_prints_nothing(tmp_path, engine, kind) -> None:
    _wired(tmp_path, engine())
    res, _ = _drain(tmp_path, fake=kind)
    assert res.returncode == 0 and res.stdout == "", (res.stdout, res.stderr)


def test_a_drain_that_cannot_reach_the_engine_still_prints_the_reminder(tmp_path) -> None:
    """No storage lease: the drain skips with one stderr line, and the reminder is not lost with it."""
    res, _ = _drain(tmp_path, fake="text")
    assert res.returncode == 0, res.stderr
    assert "no reachable tuple space" in res.stderr
    assert res.stdout == f"FAKE-REMINDER {IDENTITY}\n"


def test_a_malformed_engine_answer_still_prints_the_reminder(tmp_path, engine) -> None:
    eng = engine()
    eng.malformed_rd = True
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, fake="text")
    assert res.returncode == 0, res.stderr
    assert res.stdout == f"FAKE-REMINDER {IDENTITY}\n"


def test_an_unexpected_failure_in_the_drain_does_not_suppress_the_reminder(tmp_path, monkeypatch, capsys) -> None:
    import importlib.util  # noqa: PLC0415

    scripts = str(_PLUGIN_SCRIPT.parent)
    monkeypatch.syspath_prepend(scripts)
    spec = importlib.util.spec_from_file_location("mailbox_drain_under_test", _PLUGIN_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "config"))
    _bind_identity(tmp_path / "config")
    monkeypatch.setitem(sys.modules, "_audience", types.SimpleNamespace(board_reminder_enabled=lambda: True))
    board = types.ModuleType("nexus.hooks.board_needs")
    board.reminder_for_prompt = lambda payload, identity=None: "IN-PROCESS-REMINDER"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nexus.hooks.board_needs", board)

    def boom(_config_dir, _addresses):
        raise RuntimeError("drain blew up")

    monkeypatch.setattr(module, "_drain_mail", boom)
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(read=lambda: _payload()))
    assert module.main() == 0
    captured = capsys.readouterr()
    assert captured.out == "IN-PROCESS-REMINDER\n"
    assert "drain blew up" in captured.err


def test_the_setting_off_means_no_import_of_nexus_at_all(tmp_path, engine) -> None:
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path, eng)
    marker = tmp_path / "imported"
    off = Path(plain_home(tmp_path / "off-home"))
    write_user_settings(off, board_reminder=False)
    res, _ = _drain(tmp_path, fake="marker", home=off, extra={"BOARD_MARKER": str(marker)})
    assert res.returncode == 0 and "hello mail" in res.stdout and "FAKE-REMINDER" not in res.stdout, res.stderr
    time.sleep(0.5)  # the thread had its chance
    assert not marker.exists(), "nexus.hooks.board_needs was imported with board_reminder off"
    on = tmp_path / "on"
    on.mkdir()
    res, _ = _drain(on, fake="marker", extra={"BOARD_MARKER": str(marker)})
    assert "FAKE-REMINDER" in res.stdout and marker.exists(), "control: with the setting on, the module is imported"


# --- the real client: the prompt gate and the order -------------------------------------------------------------------------------


def _board_row(engine_, text: str = "needs_sam: say go once the counts are back") -> None:
    engine_.board_rows = [{
        "id": 1, "project": "threads", "title": "marlowe", "tags": "", "agent": "", "session": "", "ttl": None,
        "timestamp": "2026-12-15T00:00:00Z", "content": f"identity: {IDENTITY}\n## Cloud dry-run\nstate: waiting\n{text}\n",
    }]


def _real_env(eng) -> dict[str, str]:
    return {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": str(eng.port), "NX_SERVICE_TOKEN": "test-token",
            "NX_BOARD_NEEDS_BUDGET_S": "5"}


def test_the_real_reminder_follows_the_mail_for_a_prompt_the_user_typed(tmp_path, engine) -> None:
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _board_row(eng)
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, extra=_real_env(eng))
    assert res.returncode == 0, res.stderr
    assert res.stdout.index("hello mail") < res.stdout.index("Your threads board entry (marlowe)")
    assert "Cloud dry-run: say go once the counts are back (free text)" in res.stdout
    assert any(p == "/v1/memory/search" for p, _ in eng.calls)


@pytest.mark.parametrize("prompt", [
    '<channel source="peer">hi</channel>',
    "Another Claude session sent a message: go",
    "<task-notification>done</task-notification>",
    "",
])
def test_a_prompt_that_is_not_the_users_gets_no_reminder_and_the_mail_still_drains(tmp_path, engine, prompt) -> None:
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _board_row(eng)
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, prompt=prompt, extra=_real_env(eng))
    assert res.returncode == 0, res.stderr
    assert "hello mail" in res.stdout and "Your threads board entry" not in res.stdout
