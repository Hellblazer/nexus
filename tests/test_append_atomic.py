# SPDX-License-Identifier: AGPL-3.0-or-later
"""Several processes append to one log at once and every line survives, whole.

The shared helper is ``nexus._append_atomic.open_append_atomic``; this file drives it and
every writer that appends through it (or through its stdlib-only mirror): the lease-events
log, the dropped-write record, the gc record and the routing hook's dropped-event record,
and the diagnostic logs: ``hook.log`` (the four hook-script writers, the two copies of the
audience helper and the logging handler), ``brief.log``, ``rdr_hook.log`` and ``lockstep.log``.

The writers are separate PROCESSES because that is the real use: several pytest runs, hooks
or installers writing one file. On Windows the CRT's ``O_APPEND`` is a seek to the end and
then a separate ``WriteFile``, so two writers that read the same end offset overwrite each
other. Measured on qwent (Windows, Python 3.13.13): 40 threads of 50 open/write/close
appends lost 353 to 381 of 2000 lines, and six processes writing 200 lines each through the
lease-events writer kept 985 of 1200 before the fix. POSIX loses nothing either way, so on
POSIX these tests pass and pin the contract; on Windows they are the regression.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from nexus._append_atomic import open_append_atomic
from tests import _suite_lease

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
SCRIPTS: Path = REPO_ROOT / "conexus" / "hooks" / "scripts"
ROUTING: Path = SCRIPTS / "routing"
WORKERS: int = 6
LINES_PER_WORKER: int = 200
#: gc's recorder fsyncs every line, so it writes fewer of them.
GC_LINES_PER_WORKER: int = 100

#: Runs in each child: announce readiness, wait for the start signal, then run ``BODY``
#: ``lines`` times with ``worker`` and ``i`` bound. ``BODY`` is a site's real writer.
_CHILD = """
import sys, time
from pathlib import Path
go, worker, lines = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
{setup}
Path(sys.argv[1] + f".ready{{worker}}").touch()
while not go.exists():
    time.sleep(0.001)
for i in range(lines):
{body}
"""


def _indent(code: str) -> str:
    return "\n".join("    " + line for line in code.strip("\n").splitlines())


def _race(tmp_path: Path, *, setup: str, body: str, env: dict[str, str], lines: int) -> None:
    """Start ``WORKERS`` children, release them together, and wait for every one to finish."""
    go = tmp_path / "go"
    program = _CHILD.format(setup=setup.strip("\n"), body=_indent(body))
    children = [
        subprocess.Popen(
            [sys.executable, "-c", program, str(go), str(w), str(lines)],
            cwd=REPO_ROOT, env={**os.environ, **env},
        )
        for w in range(WORKERS)
    ]
    try:
        deadline = time.monotonic() + 120
        while not all(Path(f"{go}.ready{w}").exists() for w in range(WORKERS)):
            assert time.monotonic() < deadline, "the writers never all started"
            assert all(c.poll() is None for c in children), "a writer exited before the start signal"
            time.sleep(0.01)
        go.touch()  # every writer starts appending at once, and the first ones race to create the file
        assert [c.wait(timeout=120) for c in children] == [0] * WORKERS
    finally:
        for c in children:
            if c.poll() is None:
                c.kill()
            c.wait()  # reap it: a killed child left unwaited is a zombie until the test process exits


def _assert_every_line_survived(log: Path, parse: Callable[[str], tuple[int, int] | None], *, lines: int) -> None:
    """Count, parse and compare the full set: no line lost, none torn, none doubled."""
    text = log.read_bytes().decode()
    got = text.splitlines()
    assert text.endswith("\n")
    assert len(got) == WORKERS * lines, f"{len(got)} of {WORKERS * lines} lines survived"
    parsed = [parse(line) for line in got]
    assert None not in parsed, [line for line, p in zip(got, parsed) if p is None][:5]
    assert sorted(p for p in parsed if p) == [(w, i) for w in range(WORKERS) for i in range(lines)]


def _tag(prefix: str) -> Callable[[str], tuple[int, int] | None]:
    pattern = re.compile(rf"{prefix}(\d+)-l(\d+)")

    def parse(line: str) -> tuple[int, int] | None:
        match = pattern.fullmatch(line)
        return (int(match[1]), int(match[2])) if match else None

    return parse


def _json_field(field: str) -> Callable[[str], tuple[int, int] | None]:
    inner = _tag("w")

    def parse(line: str) -> tuple[int, int] | None:
        try:
            return inner(str(json.loads(line)[field]))
        except (ValueError, KeyError, TypeError):
            return None

    return parse


# --------------------------------------------------------------------------- the helper


_HELPER_CREATE_THEN_OPEN = """
from nexus._append_atomic import open_append_atomic
path = sys.argv[1] + ".log"
try:
    fd = open_append_atomic(path, create=True, mode=0o644)
except FileExistsError:
    fd = open_append_atomic(path, create=False, mode=0o644)
import os
os.write(fd, f"w{worker}-l{i}\\n".encode())
os.close(fd)
"""

_HELPER_CREATE_OR_OPEN = """
import os
from nexus._append_atomic import open_append_atomic
fd = open_append_atomic(sys.argv[1] + ".log", create=True, exclusive=False, mode=0o644)
os.write(fd, f"w{worker}-l{i}\\n".encode())
os.close(fd)
"""


@pytest.mark.parametrize("body", [_HELPER_CREATE_THEN_OPEN, _HELPER_CREATE_OR_OPEN], ids=["exclusive-then-open", "create-or-open"])
def test_the_helper_never_loses_or_tears_a_line_across_processes(tmp_path: Path, body: str) -> None:
    """Each line is opened, written whole and closed again, as a hook or a lease writer does it."""
    _race(tmp_path, setup="", body=body, env={}, lines=LINES_PER_WORKER)
    log = tmp_path / "go.log"
    assert b"\r" not in log.read_bytes(), "the descriptor is binary: lines end in LF alone"
    _assert_every_line_survived(log, _tag("w"), lines=LINES_PER_WORKER)


def test_the_helper_refuses_to_create_over_an_existing_file_and_never_creates_when_told_not_to(tmp_path: Path) -> None:
    target = tmp_path / "x.log"
    with pytest.raises(FileNotFoundError):
        open_append_atomic(target, create=False, mode=0o644)
    assert not target.exists()
    fd = open_append_atomic(target, create=True, mode=0o644)
    os.close(fd)
    with pytest.raises(FileExistsError):
        open_append_atomic(target, create=True, mode=0o644)
    fd = open_append_atomic(target, create=True, exclusive=False, mode=0o644)  # an existing file is simply opened
    os.write(fd, b"a\n")
    os.close(fd)
    fd = open_append_atomic(str(target), create=False, mode=0o644)  # a str path works as a Path does
    os.write(fd, b"b\n")
    os.close(fd)
    assert target.read_bytes() == b"a\nb\n"


# --------------------------------------------------------------------------- the product sites


_LEASE_LINE = re.compile(
    r"^ts=\S+ lease=suite name=suite host=\S+ pid=\d+ waited_s=0 outcome=refused "
    r'holder_pid=(?P<worker>\d+) holder_label="line (?P<line>\d+)"$'
)


def _lease_line(line: str) -> tuple[int, int] | None:
    match = _LEASE_LINE.match(line)
    return (int(match["worker"]), int(match["line"])) if match else None


def test_the_lease_events_log_never_loses_or_interleaves_a_line_across_processes(tmp_path: Path) -> None:
    log = tmp_path / "state" / "lease-events.log"
    _race(
        tmp_path,
        setup="from tests import _suite_lease",
        body='_suite_lease.record_event("suite", "refused", 0, holder_pid=worker, holder_label=f"line {i}")',
        env={_suite_lease.EVENTS_LOG_ENV: str(log)},
        lines=LINES_PER_WORKER,
    )
    assert b"\r" not in log.read_bytes()
    _assert_every_line_survived(log, _lease_line, lines=LINES_PER_WORKER)


def test_the_dropped_write_record_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    """This record is how a user learns a write did not land; a lost line is a lost warning."""
    log = tmp_path / "config" / "dropped_writes.jsonl"
    _race(
        tmp_path,
        setup="from nexus import dropped_writes",
        body='dropped_writes.record_drop(hook="race", collection="c", rows=1, error=f"w{worker}-l{i}")',
        env={"NX_DROPPED_WRITES_LOG_PATH": str(log)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(log, _json_field("error"), lines=LINES_PER_WORKER)


def test_the_gc_record_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    """``gc_core`` runs with nexus absent, so it carries a stdlib-only mirror of the helper."""
    config = tmp_path / "config"
    _race(
        tmp_path,
        setup="from nexus._install import gc_core\nrecorder = gc_core._Recorder(lambda message: None)",
        body='recorder({"event": "race", "tag": f"w{worker}-l{i}"})',
        env={"NEXUS_CONFIG_DIR": str(config)},
        lines=GC_LINES_PER_WORKER,
    )
    _assert_every_line_survived(config / "logs" / "install-gc.log", _json_field("tag"), lines=GC_LINES_PER_WORKER)


def test_the_routing_hooks_dropped_event_record_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    """The hook script has no nexus dependency, so it carries its own stdlib-only mirror."""
    log = tmp_path / "config" / "dropped_writes.jsonl"
    _race(
        tmp_path,
        setup=f"sys.path.insert(0, {str(ROUTING)!r})\nimport _lib",
        body='_lib._record_dropped_routing_event(f"w{worker}-l{i}", cause="race")',
        env={"NX_DROPPED_WRITES_LOG_PATH": str(log)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(log, _json_field("error"), lines=LINES_PER_WORKER)


# --------------------------------------------------------------------------- the diagnostic logs

_WORKER_TAG = r"w(?P<worker>\d+)-l(?P<line>\d+)"
#: Silences what a writer prints beside its log (stderr, structlog), so the race output stays readable.
_QUIET = "import os\nsys.stderr = sys.stdout = open(os.devnull, 'w')\n"
_SCRIPT_PATH = f"sys.path.insert(0, {str(SCRIPTS)!r})\n"


def _line_matching(pattern: str) -> Callable[[str], tuple[int, int] | None]:
    """Parse a whole log line that is *pattern* with ``_WORKER_TAG`` in it into (worker, line)."""
    compiled = re.compile(pattern.replace("TAG", _WORKER_TAG))

    def parse(line: str) -> tuple[int, int] | None:
        match = compiled.fullmatch(line)
        return (int(match["worker"]), int(match["line"])) if match else None

    return parse


def test_the_stop_wake_guards_hook_log_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    config = tmp_path / "config"
    (config / "logs").mkdir(parents=True)
    _race(
        tmp_path,
        setup=_SCRIPT_PATH + "import stop_wake_guard",
        body='stop_wake_guard._log("INFO", f"w{worker}-l{i}")',
        env={"NEXUS_CONFIG_DIR": str(config)},
        lines=LINES_PER_WORKER,
    )
    log = config / "logs" / "hook.log"
    assert b"\r" not in log.read_bytes()
    _assert_every_line_survived(log, _line_matching(r"\S+ INFO stop-wake-guard: TAG"), lines=LINES_PER_WORKER)


def test_the_compact_checkpoints_hook_log_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    config = tmp_path / "config"
    _race(
        tmp_path,
        setup=_SCRIPT_PATH + "import compact_checkpoint\ncompact_checkpoint._load_siblings()\n" + _QUIET,
        body='compact_checkpoint._log("INFO", f"w{worker}-l{i}")',
        env={"NEXUS_CONFIG_DIR": str(config)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(
        config / "logs" / "hook.log", _line_matching(r"\S+ INFO compact-checkpoint: TAG"), lines=LINES_PER_WORKER,
    )


@pytest.mark.parametrize(
    "import_audience",
    [_SCRIPT_PATH + "import _audience", "from nexus.hooks import _audience"],
    ids=["plugin-copy", "nexus-copy"],
)
def test_the_audience_helpers_hook_log_never_loses_a_line_across_processes(tmp_path: Path, import_audience: str) -> None:
    """The two copies are one file; the plugin's finds the appender beside it and the nexus copy imports the wheel's."""
    home = tmp_path / "home"
    (home / ".config" / "nexus" / "logs").mkdir(parents=True)
    _race(
        tmp_path,
        setup="import os\n" + import_audience + "\n_audience._ACCOUNT_HOME_OVERRIDE = os.environ['RACE_HOME']",
        body='_audience.note_hook_error({"session_id": f"w{worker}-l{i}"}, f"w{worker}-l{i}")',
        env={"RACE_HOME": str(home)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(
        home / ".config" / "nexus" / "logs" / "hook.log",
        _line_matching(r"\S+ WARNING audience: hook error, call passed: TAG"),
        lines=LINES_PER_WORKER,
    )


def test_the_lockstep_actions_log_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    log = tmp_path / "config" / "lockstep.log"
    _race(
        tmp_path,
        setup=_SCRIPT_PATH + "import version_lockstep_action",
        body='version_lockstep_action.log_event("race", tag=f"w{worker}-l{i}")',
        env={"NX_LOCKSTEP_LOG": str(log)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(log, _line_matching(r"\S+ race tag=TAG"), lines=LINES_PER_WORKER)


def test_the_brief_usage_log_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    config = tmp_path / "config"
    _race(
        tmp_path,
        setup="from nexus.hooks import usage_log",
        body='usage_log.append("race", tag=f"w{worker}-l{i}")',
        env={"NEXUS_CONFIG_DIR": str(config)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(config / "logs" / "brief.log", _json_field("tag"), lines=LINES_PER_WORKER)


def test_the_rdr_hooks_failure_log_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    log = tmp_path / "config" / "rdr_hook.log"
    _race(
        tmp_path,
        setup="import sys\n" + _QUIET + "from nexus.hooks import rdr_verb",
        body='rdr_verb._log_resolution_error(f"w{worker}-l{i}", RuntimeError("boom"))',
        env={"NX_RDR_HOOK_LOG": str(log)},
        lines=LINES_PER_WORKER,
    )
    _assert_every_line_survived(
        log, _line_matching(r"\S+ resolution failed TAG: RuntimeError: boom \[python .+\]"), lines=LINES_PER_WORKER,
    )


def test_the_hook_log_handler_never_loses_a_line_across_processes(tmp_path: Path) -> None:
    """``configure_logging("hook")`` is how every nexus hook process gets its ``hook.log``."""
    config = tmp_path / "config"
    _race(
        tmp_path,
        setup=(
            "import logging\n" + _QUIET
            + "from nexus.logging_setup import configure_logging\nconfigure_logging('hook')\nlog = logging.getLogger('race')"
        ),
        body='log.info(f"w{worker}-l{i}")',
        env={"NEXUS_CONFIG_DIR": str(config)},
        lines=LINES_PER_WORKER,
    )
    log = config / "logs" / "hook.log"
    assert b"\r" not in log.read_bytes()
    _assert_every_line_survived(log, _line_matching(r"\S+ \S+ race INFO TAG"), lines=LINES_PER_WORKER)


def test_the_hook_log_handler_still_rotates_and_keeps_every_line(tmp_path: Path) -> None:
    """Rotation renames the live file; the handle the helper opens shares delete, so that works on Windows too."""
    from nexus.logging_setup import AppendRotatingFileHandler  # noqa: PLC0415

    path = tmp_path / "rotating.log"
    handler = AppendRotatingFileHandler(path, maxBytes=500, backupCount=50, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.Logger("rotation-test")
    logger.addHandler(handler)
    try:
        for i in range(300):
            logger.warning("line %03d \u00e9", i)
    finally:
        handler.close()
    files = [path, *sorted(tmp_path.glob("rotating.log.*"))]
    assert len(files) >= 5, f"{len(files)} files: the log never rotated"
    assert all(f.stat().st_size < 500 + 20 for f in files), "a file grew past the cap"
    lines = [ln for f in files for ln in f.read_bytes().decode("utf-8").splitlines()]
    assert sorted(lines) == [f"line {i:03d} \u00e9" for i in range(300)]
    assert b"\r" not in path.read_bytes()
