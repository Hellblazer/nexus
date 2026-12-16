# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board reminder that rides the plugin's mailbox drain (nexus-xmqr2).

``conexus/hooks/scripts/mailbox_drain.py`` starts the thread of ``_board_reminder.py`` beside the drain; the thread checks the
prompt and the ``board_reminder`` setting, then imports ``nexus.hooks.board_needs`` and asks it for the reminder, with the
drain's own stdlib reads. These tests run the real script as a
subprocess against the mock engine of ``test_mailbox_drain_hook``. The isolation cases put a FAKE ``nexus`` package first on
``PYTHONPATH`` (one that is missing, raises, hangs, or imports slowly), so what they prove is about the script, not about the
board code. The gating and ordering cases use the real ``nexus`` and the mock engine's memory-search route.

The account home comes from the OS account database, so each run goes through ``audience_harness.py``, which points it at a tmp
directory (plain, or one whose ``conexus.json`` turns the reminder off).
"""
from __future__ import annotations

import json
import re
import sys
import time
import types
from pathlib import Path

import pytest

from tests.hooks.audience_harness import plain_home, write_user_settings
from tests.hooks import test_mailbox_drain_hook as _drain_tests
from tests.hooks.test_mailbox_drain_hook import IDENTITY, _bind_identity, _payload, _PLUGIN_SCRIPT, _row, _run, _wired

engine = _drain_tests.engine  # the mock-engine fixture, re-exported so pytest finds it in this module

_HARNESS = Path(__file__).with_name("audience_harness.py")

_FAKE_BODIES = {
    "text": 'def reminder_from_rows(payload, identity=None, search=None, record=None):\n    return "FAKE-REMINDER " + str(identity)\n',
    "empty": 'def reminder_from_rows(payload, identity=None, search=None, record=None):\n    return ""\n',
    "raise": 'def reminder_from_rows(payload, identity=None, search=None, record=None):\n    raise RuntimeError("board down")\n',
    "hang": 'import time\n\ndef reminder_from_rows(payload, identity=None, search=None, record=None):\n    time.sleep(60)\n    return "NEVER"\n',
    "slow-import": 'import time\ntime.sleep(8)\n\ndef reminder_from_rows(payload, identity=None, search=None, record=None):\n    return "SLOW-REMINDER"\n',
    "marker": (
        'import os\nopen(os.environ["BOARD_MARKER"], "w").write("imported")\n\n'
        'def reminder_from_rows(payload, identity=None, search=None, record=None):\n    return "FAKE-REMINDER " + str(identity)\n'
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
def test_a_board_that_fails_leaves_the_mail_byte_identical_and_holds_the_exit_no_longer_than_its_budget(tmp_path, engine, kind) -> None:
    """No nexus on the box, an exception, a read that never returns, an import that takes 8 s: the mail the drain printed is
    what it prints with no board at all, the exit code is 0, and the exit is held for the board no longer than its own deadline
    (budget 0.5 s plus the 0.5 s join slack, here, so well under 3 s with the interpreter's start)."""
    baseline = _mail_baseline(tmp_path, engine)
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path / "run", eng)
    res, elapsed = _drain(tmp_path / "run", fake=kind)
    assert res.returncode == 0, res.stderr
    assert _norm(res.stdout) == baseline
    assert "Traceback" not in res.stderr
    assert elapsed < 3.0, f"{kind}: the drain waited {elapsed:.1f}s for the board"


@pytest.mark.parametrize("kind", ["unimportable", "raise", "hang", "slow-import"])
def test_a_board_that_fails_with_no_mail_prints_nothing(tmp_path, engine, kind) -> None:
    _wired(tmp_path, engine())
    res, _ = _drain(tmp_path, fake=kind)
    assert res.returncode == 0 and res.stdout == "", (res.stdout, res.stderr)


def test_a_drain_with_no_reachable_engine_exits_clean_and_prints_no_reminder(tmp_path) -> None:
    """No storage lease: the drain skips with one stderr line. The reminder reads the same engine, so it has nothing to say."""
    res, took = _drain(tmp_path, fake="text")
    assert res.returncode == 0, res.stderr
    assert "no reachable tuple space" in res.stderr
    assert res.stdout == "" and took < 6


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
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "config"))
    _bind_identity(tmp_path / "config")
    for name, value in {"NX_SERVICE_HOST": "127.0.0.1", "NX_SERVICE_PORT": "9", "NX_SERVICE_TOKEN": "t"}.items():
        monkeypatch.setenv(name, value)  # the thread resolves an endpoint before it reads; nothing is sent to it here
    monkeypatch.setitem(sys.modules, "_audience", types.SimpleNamespace(board_reminder_enabled=lambda: True))
    board = types.ModuleType("nexus.hooks.board_needs")
    setattr(board, "reminder_from_rows", lambda *_args, **_kwargs: "IN-PROCESS-REMINDER")
    monkeypatch.setitem(sys.modules, "nexus.hooks.board_needs", board)

    def boom(*_args):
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
    res, _ = _drain(on, fake="marker", extra={"BOARD_MARKER": str(marker), **_real_env(eng)})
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


def test_a_prompt_that_is_not_the_users_imports_no_nexus_at_all(tmp_path, engine) -> None:
    eng = engine()
    eng.rows = [_row("aa11", body="hello mail")]
    _wired(tmp_path, eng)
    marker = tmp_path / "imported"
    res, _ = _drain(tmp_path, fake="marker", prompt='<channel source="peer">hi</channel>', extra={"BOARD_MARKER": str(marker), **_real_env(eng)})
    assert res.returncode == 0 and "hello mail" in res.stdout and "FAKE-REMINDER" not in res.stdout, res.stderr
    time.sleep(0.5)  # the thread had its chance
    assert not marker.exists(), "nexus.hooks.board_needs was imported for a prompt the user did not type"


def _ask_board(engine_) -> None:
    """A thread whose needs_sam line points at its own ask block ``pick-port``."""
    engine_.board_rows = [{
        "id": 1, "project": "threads", "title": "marlowe", "tags": "", "agent": "", "session": "", "ttl": None,
        "timestamp": "2026-12-15T00:00:00Z",
        "content": (f"identity: {IDENTITY}\n## Port choice\nneeds_sam: ask pick-port\nask: pick-port\nasked: 2026-11-18T08:00Z\n"
                    "question: Which port?\ncontext: Two are free.\noption: 8080\noption: 8081\nreversible: yes\nblocking: no\n"),
    }]


def _record_title() -> str:
    from nexus.console.threads import answer_title, parse_session  # noqa: PLC0415

    entry = _drain_entry_text()
    return answer_title(next(a for t in parse_session("marlowe", entry).threads for a in t.asks))


def _drain_entry_text() -> str:
    return (f"identity: {IDENTITY}\n## Port choice\nneeds_sam: ask pick-port\nask: pick-port\nasked: 2026-11-18T08:00Z\n"
            "question: Which port?\ncontext: Two are free.\noption: 8080\noption: 8081\nreversible: yes\nblocking: no\n")


def test_a_pointer_to_an_open_ask_gets_no_reminder_and_one_to_an_answered_ask_does(tmp_path, engine) -> None:
    eng = engine()
    _ask_board(eng)
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, extra=_real_env(eng))  # no answer record: a 404, so the ask is open
    assert res.returncode == 0 and res.stdout == "", (res.stdout, res.stderr)
    eng.records[("asks", _record_title())] = {"title": _record_title(), "content": json.dumps({"status": "sent"})}
    res, _ = _drain(tmp_path, extra=_real_env(eng))
    assert "Port choice: ask pick-port (that ask is answered)" in res.stdout


def test_an_unreadable_answer_record_keeps_the_free_text_line_and_reads_that_ask_as_open(tmp_path, engine) -> None:
    eng = engine()
    _ask_board(eng)
    eng.board_rows[0]["content"] += "## Cloud dry-run\nneeds_sam: say go\n"
    eng.get_status = 500
    _wired(tmp_path, eng)
    res, _ = _drain(tmp_path, extra=_real_env(eng))
    assert res.returncode == 0, res.stderr
    assert "Cloud dry-run: say go (free text)" in res.stdout and "Port choice" not in res.stdout
    assert res.stdout.startswith("Your threads board entry (marlowe)") and res.stdout.count("\n") == 1, res.stdout


def test_the_board_thread_pulls_no_heavy_module(tmp_path, engine) -> None:
    """The point of the stdlib reads: the thread imports nexus's parsing and wording and nothing heavier. A probe copy of the
    script prints what is in ``sys.modules`` at exit."""
    eng = engine()
    _board_row(eng)
    _wired(tmp_path, eng)
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import atexit, runpy, sys\n"
        "def _report():\n"
        "    heavy = [m for m in ('structlog', 'rich', 'pygments', 'click', 'httpx', 'httpcore', 'nexus.config', 'nexus.db', 'nexus.session')"
        " if m in sys.modules]\n"
        "    sys.stderr.write('HEAVY=' + ','.join(heavy) + ' NEXUS=' + str('nexus.hooks.board_needs' in sys.modules) + '\\n')\n"
        "atexit.register(_report)\n"
        f"sys.argv = [{str(_PLUGIN_SCRIPT)!r}]\n"
        f"runpy.run_path({str(_PLUGIN_SCRIPT)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    home = Path(plain_home(tmp_path / "home"))
    res = _run(tmp_path=tmp_path, stdin=_payload(), env_overrides=_real_env(eng),
               argv=[sys.executable, str(_HARNESS), str(home), str(probe)], watched=())
    assert "Your threads board entry (marlowe)" in res.stdout, res.stderr
    assert "HEAVY= NEXUS=True" in res.stderr, res.stderr


# --- in-process: the thread's own seams ---------------------------------------------------------------------------------------


@pytest.fixture()
def scripts_on_path(monkeypatch):
    monkeypatch.syspath_prepend(str(_PLUGIN_SCRIPT.parent))


def _board_module():
    import importlib  # noqa: PLC0415

    return importlib.import_module("_board_reminder")


def _user_payload() -> dict:
    return {"hook_event_name": "UserPromptSubmit", "session_id": "s", "prompt": "go ahead"}


def test_a_helper_that_cannot_load_leaves_the_reminder_on(scripts_on_path, monkeypatch) -> None:
    """``board_reminder`` defaults on, so a plugin whose ``_audience`` sibling will not import still reminds."""
    monkeypatch.setitem(sys.modules, "_audience", None)  # an import of it raises ImportError
    fake = types.ModuleType("nexus.hooks.board_needs")
    setattr(fake, "reminder_from_rows", lambda *_a, **_k: "STILL-ON")
    monkeypatch.setitem(sys.modules, "nexus.hooks.board_needs", fake)
    board = _board_module()._Board(_user_payload(), IDENTITY, lambda _left: (lambda _q: [], lambda _t: None))
    assert board.finish() == "STILL-ON"


def test_a_raising_answer_read_leaves_stdout_clean_and_logs_nothing(scripts_on_path, tmp_path, monkeypatch, capsys) -> None:
    """The board thread's reads are the drain's: one that raises something other than ``_Skip`` is an open ask, with no log line
    (an unconfigured structlog prints to stdout, the mail channel)."""
    import importlib.util  # noqa: PLC0415

    from nexus.hooks import board_due  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("mailbox_drain_reads_under_test", _PLUGIN_SCRIPT)
    assert spec is not None and spec.loader is not None
    drain = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drain)
    entry = _drain_entry_text() + "## Cloud dry-run\nneeds_sam: say go\n"
    monkeypatch.setattr(drain, "_resolve_endpoint", lambda _dir: ("http://127.0.0.1:9", "t", True))
    monkeypatch.setattr(drain, "_post", lambda *_a, **_k: [{"title": "marlowe", "content": entry}])

    def boom(*_a, **_k):
        raise RuntimeError("not a _Skip")

    monkeypatch.setattr(drain, "_get", boom)
    warned: list[tuple] = []
    monkeypatch.setattr(board_due, "_warn", lambda *a, **k: warned.append((a, k)))
    monkeypatch.setitem(sys.modules, "_audience", types.SimpleNamespace(board_reminder_enabled=lambda: True))
    board = _board_module()._Board(_user_payload(), IDENTITY, drain._board_reads(tmp_path))
    text = board.finish()
    assert "Cloud dry-run: say go (free text)" in text and "Port choice" not in text, text
    assert warned == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize(("value", "expected"), [
    (None, 2.5), ("3", 3.5), ("0", 1.0), ("-4", 1.0), ("nan", 1.0), ("x", 2.5), ("9", 4.5), ("1e9", 4.5), ("inf", 4.5),
])
def test_the_board_deadline_is_clamped_to_four_and_a_half_seconds(scripts_on_path, monkeypatch, value, expected) -> None:
    if value is None:
        monkeypatch.delenv("NX_BOARD_NEEDS_BUDGET_S", raising=False)
    else:
        monkeypatch.setenv("NX_BOARD_NEEDS_BUDGET_S", value)
    assert _board_module()._board_budget_s() == expected
