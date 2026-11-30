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

import ctypes.wintypes
import errno
import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from nexus._append_atomic import open_append_atomic as _nexus_open_append_atomic
from tests import _suite_lease
from tests._module_seam import setattr_in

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


def _plugin_helper() -> Callable[..., int]:
    """The plugin's stdlib-only copy, loaded by path as a hook script finds it."""
    spec = importlib.util.spec_from_file_location("_plugin_append_atomic", SCRIPTS / "_append_atomic.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.open_append_atomic


@pytest.fixture(params=["nexus", "plugin"])
def open_append_atomic(request: pytest.FixtureRequest) -> Callable[..., int]:
    return _plugin_helper() if request.param == "plugin" else _nexus_open_append_atomic


def test_the_helper_refuses_to_create_over_an_existing_file_and_never_creates_when_told_not_to(
    tmp_path: Path, open_append_atomic: Callable[..., int],
) -> None:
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


# --------------------------------------------------------------------------- the Windows route


def _load_by_path(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_NEXUS_COPY = REPO_ROOT / "src" / "nexus" / "_append_atomic.py"
_PLUGIN_COPY = SCRIPTS / "_append_atomic.py"
_GC_COPY = REPO_ROOT / "src" / "nexus" / "_install" / "gc_core.py"

#: (id, path of the copy, name of its opener). gc_core's mirror is create-or-open only: ``(path, mode)``.
_COPIES = [("nexus", _NEXUS_COPY, "open_append_atomic"), ("plugin", _PLUGIN_COPY, "open_append_atomic"), ("gc_core", _GC_COPY, "_open_append")]
_ERROR_FILE_EXISTS, _ERROR_FILE_NOT_FOUND = 80, 2
_CREATE_NEW, _OPEN_EXISTING, _OPEN_ALWAYS = 1, 3, 4


def _open_with(module: ModuleType, opener: str, path: Path, *, create: bool = True, exclusive: bool = False) -> int:
    if opener == "_open_append":
        return module._open_append(path, 0o644)
    return module.open_append_atomic(path, create=create, exclusive=exclusive, mode=0o644)


def _force_windows(monkeypatch: pytest.MonkeyPatch, module: ModuleType, *, route: str, existing: tuple[str, ...] = ()) -> SimpleNamespace:
    """Make *module* see win32, with a fake ``_winapi`` (route "winapi") or no ``_winapi`` and a fake ``ctypes`` (route
    "ctypes", "no-createfile" for a ``_winapi`` that lacks ``CreateFile``). Returns the recorder.

    ``CreateFile`` follows the real dispositions: CREATE_NEW on an existing file, and OPEN_EXISTING on a missing one,
    fail with the Windows error the real call reports. The ``winapi`` route raises it as CPython does (``OSError`` that
    its errno maps to ``FileExistsError`` / ``FileNotFoundError``); the ``ctypes`` route returns INVALID_HANDLE_VALUE
    and sets the last error, and the module raises ``WinError`` of it. ``ctypes`` is None in ``sys.modules`` on the
    ``winapi`` route, so importing it fails the test."""
    rec = SimpleNamespace(calls=[], closed=[], kernel32_built=0, files=set(existing), last_error=0)
    errno_of = {_ERROR_FILE_EXISTS: errno.EEXIST, _ERROR_FILE_NOT_FOUND: errno.ENOENT}

    def open_file(path: str, access: int, share: int, disposition: int, attrs: int) -> int:
        rec.calls.append((path, access, share, disposition, attrs))
        exists = path in rec.files
        rec.last_error = 0
        if disposition == _CREATE_NEW and exists:
            rec.last_error = _ERROR_FILE_EXISTS
        elif disposition == _OPEN_EXISTING and not exists:
            rec.last_error = _ERROR_FILE_NOT_FOUND
        else:
            rec.files.add(path)
        return 7

    def close(handle: int) -> None:
        rec.closed.append(handle)

    winapi = ModuleType("_winapi")

    def create_file(path: str, access: int, share: int, security: int, disposition: int, attrs: int, template: int) -> int:
        assert (security, template) == (0, 0)
        handle = open_file(path, access, share, disposition, attrs)
        if rec.last_error:
            raise OSError(errno_of[rec.last_error], "fake CreateFile")
        return handle

    winapi.CreateFile = create_file  # type: ignore[attr-defined]
    winapi.CloseHandle = close  # type: ignore[attr-defined]

    invalid = ctypes.wintypes.HANDLE(-1).value

    class FakeKernel32:
        def __init__(self, name: str, use_last_error: bool = False) -> None:
            assert (name, use_last_error) == ("kernel32", True)
            rec.kernel32_built += 1

            def create_file_w(path: str, access: int, share: int, security: None, disposition: int, attrs: int, template: None) -> int:
                assert (security, template) == (None, None)
                handle = open_file(path, access, share, disposition, attrs)
                return invalid if rec.last_error else handle

            self.CreateFileW = create_file_w  # noqa: N815 -- the Windows API's own name
            self.CloseHandle = close  # noqa: N815

    fake_ctypes = ModuleType("ctypes")
    fake_ctypes.WinDLL = FakeKernel32  # type: ignore[attr-defined]
    fake_ctypes.WinError = lambda code: OSError(errno_of[code], "fake WinError")  # type: ignore[attr-defined]
    fake_ctypes.get_last_error = lambda: rec.last_error  # type: ignore[attr-defined]
    fake_ctypes.wintypes = ctypes.wintypes  # type: ignore[attr-defined]
    fake_msvcrt = ModuleType("msvcrt")
    fake_msvcrt.open_osfhandle = lambda handle, flags: 40 + handle  # type: ignore[attr-defined]
    rec.msvcrt = fake_msvcrt

    if route == "winapi":
        monkeypatch.setitem(sys.modules, "_winapi", winapi)
        monkeypatch.setitem(sys.modules, "ctypes", None)  # an `import ctypes` now raises ImportError
    else:
        if route == "no-createfile":
            monkeypatch.setitem(sys.modules, "_winapi", ModuleType("_winapi"))
        else:
            monkeypatch.setitem(sys.modules, "_winapi", None)  # `from _winapi import ...` raises ImportError
        monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    setattr_in(monkeypatch, module, "sys.platform", "win32")

    def no_crt_append(*args: object, **kwargs: object) -> int:
        raise AssertionError("os.open (the CRT's lossy O_APPEND) was used on the win32 path")

    setattr_in(monkeypatch, module, "os.open", no_crt_append)
    monkeypatch.setattr(module, "_WIN32_API", None)
    return rec


_ROUTES = ["winapi", "ctypes", "no-createfile"]


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(("copy", "path", "opener"), _COPIES, ids=[c[0] for c in _COPIES])
def test_the_windows_branch_opens_append_only_through_winapi_and_falls_back_to_ctypes_never_to_o_append(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, copy: str, path: Path, opener: str, route: str,
) -> None:
    module = _load_by_path(f"_win_{copy}_{route}", path)
    rec = _force_windows(monkeypatch, module, route=route)
    first, second = tmp_path / "a.log", tmp_path / "b.log"
    assert _open_with(module, opener, first) == 47
    assert _open_with(module, opener, second) == 47
    # FILE_APPEND_DATA, share read|write|delete, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, and the path as a str
    assert rec.calls == [(str(first), 0x4, 0x7, _OPEN_ALWAYS, 0x80), (str(second), 0x4, 0x7, _OPEN_ALWAYS, 0x80)]
    assert rec.kernel32_built == (0 if route == "winapi" else 1), "ctypes is only the fallback, and builds its kernel32 once"

    def boom(handle: int, flags: int) -> int:
        raise OSError("no descriptor")

    monkeypatch.setattr(rec.msvcrt, "open_osfhandle", boom)
    with pytest.raises(OSError, match="no descriptor"):
        _open_with(module, opener, tmp_path / "c.log")
    assert rec.closed == [7], "a failed open_osfhandle closes the handle"
    assert rec.kernel32_built == (0 if route == "winapi" else 1)


@pytest.mark.parametrize("route", _ROUTES)
@pytest.mark.parametrize(("copy", "path"), [c[:2] for c in _COPIES[:2]], ids=[c[0] for c in _COPIES[:2]])
def test_the_windows_branch_maps_an_existing_and_a_missing_file_to_the_contract_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, copy: str, path: Path, route: str,
) -> None:
    module = _load_by_path(f"_win_map_{copy}_{route}", path)
    present = tmp_path / "there.log"
    rec = _force_windows(monkeypatch, module, route=route, existing=(str(present),))
    with pytest.raises(FileExistsError):
        module.open_append_atomic(present, create=True, mode=0o644)  # CREATE_NEW on an existing file
    with pytest.raises(FileNotFoundError):
        module.open_append_atomic(tmp_path / "gone.log", create=False, mode=0o644)  # OPEN_EXISTING on a missing one
    assert module.open_append_atomic(present, create=False, mode=0o644) == 47
    assert module.open_append_atomic(tmp_path / "new.log", create=True, mode=0o644) == 47  # CREATE_NEW on a free name
    assert module.open_append_atomic(present, create=True, exclusive=False, mode=0o644) == 47  # OPEN_ALWAYS
    assert [call[3] for call in rec.calls] == [_CREATE_NEW, _OPEN_EXISTING, _OPEN_EXISTING, _CREATE_NEW, _OPEN_ALWAYS]


#: Run in a fresh interpreter: load one copy by path, call its writer on the named branch, report whether
#: ctypes ended up imported. "forced" makes the module see win32 with a fake _winapi and msvcrt.
_NO_CTYPES_PROBE = """
import importlib.util, os, sys, tempfile, types
path, opener, branch = sys.argv[1:4]
spec = importlib.util.spec_from_file_location("_probe_copy", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
target = os.path.join(tempfile.mkdtemp(), "x.log")
if branch == "forced":
    winapi = types.ModuleType("_winapi")
    winapi.CreateFile = lambda *args: 7
    winapi.CloseHandle = lambda handle: None
    msvcrt = types.ModuleType("msvcrt")
    msvcrt.open_osfhandle = lambda handle, flags: 5
    sys.modules["_winapi"], sys.modules["msvcrt"] = winapi, msvcrt
    module.sys = types.SimpleNamespace(platform="win32")
fd = module._open_append(target, 0o644) if opener == "_open_append" else module.open_append_atomic(target, create=True, exclusive=False, mode=0o644)
if branch != "forced":
    os.close(fd)
print("ctypes" in sys.modules)
"""


@pytest.mark.parametrize("branch", ["native", "forced"])
@pytest.mark.parametrize(("copy", "path", "opener"), _COPIES, ids=[c[0] for c in _COPIES])
def test_neither_branch_of_a_copy_imports_ctypes(copy: str, path: Path, opener: str, branch: str) -> None:
    """Neither the POSIX branch nor the win32 branch (with ``_winapi``) imports ctypes: the whole module, loaded fresh."""
    out = subprocess.run([sys.executable, "-c", _NO_CTYPES_PROBE, str(path), opener, branch], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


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
    """The hook script has no nexus dependency, so it imports the plugin's stdlib-only copy of the helper."""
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
    ["import sys\nsys.modules['nexus'] = None\n" + _SCRIPT_PATH + "import _audience", "from nexus.hooks import _audience"],
    ids=["plugin-copy", "nexus-copy"],
)
def test_the_audience_helpers_hook_log_never_loses_a_line_across_processes(tmp_path: Path, import_audience: str) -> None:
    """The two copies are one file; the plugin's finds the appender beside it (nexus is blocked in that child, so a broken
    sibling import loses lines instead of falling back) and the nexus copy imports the wheel's."""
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
    """Rotation renames the live file while a second handle on it is open: the helper's handle shares delete, so that works on
    Windows too (the standard handler's rename fails there)."""
    from nexus.logging_setup import AppendRotatingFileHandler  # noqa: PLC0415

    path = tmp_path / "rotating.log"
    handler = AppendRotatingFileHandler(path, maxBytes=500, backupCount=50, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.Logger("rotation-test")
    logger.addHandler(handler)
    held = _nexus_open_append_atomic(path, create=False, mode=0o666)  # another process's handle, open across every rename
    try:
        for i in range(300):
            logger.warning("line %03d \u00e9", i)
    finally:
        handler.close()
        os.close(held)
    files = [path, *sorted(tmp_path.glob("rotating.log.*"))]
    assert len(files) >= 5, f"{len(files)} files: the log never rotated"
    assert all(f.stat().st_size < 500 + 20 for f in files), "a file grew past the cap"
    lines = [ln for f in files for ln in f.read_bytes().decode("utf-8").splitlines()]
    assert sorted(lines) == [f"line {i:03d} \u00e9" for i in range(300)]
    assert b"\r" not in path.read_bytes()


_PEER = """
import logging, sys, time
from pathlib import Path
from nexus.logging_setup import AppendRotatingFileHandler
path, ctl = sys.argv[1], Path(sys.argv[2])
handler = AppendRotatingFileHandler(path, maxBytes=10**6, backupCount=5, encoding="utf-8")
handler.setFormatter(logging.Formatter("%(message)s"))
log = logging.Logger("peer")
log.addHandler(handler)
log.warning("b-before")
(ctl / "ready").touch()
while not (ctl / "go").exists():
    time.sleep(0.01)
log.warning("b-after-1")
log.warning("b-after-2")
handler.close()
"""


def test_a_peer_that_held_the_log_open_across_a_rotation_writes_to_the_live_file(tmp_path: Path) -> None:
    """Process A rotates ``hook.log`` while process B has its handler open on it. The rename now succeeds on Windows, so B
    would keep writing into the renamed ``.1`` for the rest of its life; B has to notice and reopen the live file."""
    from nexus.logging_setup import AppendRotatingFileHandler  # noqa: PLC0415

    path = tmp_path / "hook.log"
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    mine = AppendRotatingFileHandler(path, maxBytes=10**6, backupCount=5, encoding="utf-8")
    mine.setFormatter(logging.Formatter("%(message)s"))
    log = logging.Logger("rotator")
    log.addHandler(mine)
    log.warning("a-before")
    peer = subprocess.Popen([sys.executable, "-c", _PEER, str(path), str(ctl)], cwd=REPO_ROOT)
    try:
        deadline = time.monotonic() + 60
        while not (ctl / "ready").exists():
            assert time.monotonic() < deadline and peer.poll() is None, "the peer never started"
            time.sleep(0.01)
        mine.doRollover()  # the peer holds the file open: on Windows this rename needs the shared-delete handle
        log.warning("a-after")
        (ctl / "go").touch()
        assert peer.wait(timeout=60) == 0
    finally:
        mine.close()
        if peer.poll() is None:
            peer.kill()
        peer.wait()
    live = path.read_bytes().decode("utf-8").splitlines()
    rotated = (tmp_path / "hook.log.1").read_bytes().decode("utf-8").splitlines()
    assert sorted(live) == ["a-after", "b-after-1", "b-after-2"], (live, rotated)
    assert sorted(rotated) == ["a-before", "b-before"], (live, rotated)


def test_the_handler_with_no_encoding_argument_writes_in_the_locales_encoding(tmp_path: Path) -> None:
    """3.13's ``logging`` hands a handler built without ``encoding`` the string ``"locale"``, which ``str.encode`` rejects."""
    import locale  # noqa: PLC0415

    from nexus.logging_setup import AppendRotatingFileHandler  # noqa: PLC0415

    path = tmp_path / "noenc.log"
    handler = AppendRotatingFileHandler(path, maxBytes=10**6, backupCount=1)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.Logger("noenc")
    logger.addHandler(handler)
    logger.warning("caf\u00e9")
    handler.close()
    assert path.read_bytes() == "caf\u00e9\n".encode(locale.getpreferredencoding(False), "replace")
