# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""Reap old generations. THE ONLY SWEEP IN THIS ARC: it decides what to delete.

nexus-utpuw.6 (P2b). Everything else in ``_install/`` builds beside, points at,
or reports on, with one exception that is not a sweep: a builder that fails
removes the tree IT just built (``install_generation.sh``'s trap,
``generation_core.build_generation``'s ``finally``, ``self_cmd``'s unflipped
generation), which no process can be running from. Read the refusals before the
logic.

Stdlib-only and importing nothing from nexus, for the reason
``layout_core`` and ``census_core`` are: ``gc.sh`` dispatches here and is
sourced by the installer, which runs with nothing installed. Pinned by
``tests/test_install_gc_core_is_bootstrap_safe.py``.

FIVE NEVER-DELETE RULES

    (a) the generation ``current`` points at
    (b) the PREVIOUS current, which is rollback for free, recorded by .3
    (c) any generation with a live holder, from .5's census
    (d) the generation hosting the RUNNING INSTALLER. Under ``nx self install``
        the installer is exec'd from its own generation. keep-last-N usually
        covers this; the plan is explicit that "usually" is not a rule, so it
        is passed in and checked.
    (e) any generation whose LEASE a live interpreter holds (``lease_core``).
        This covers what the census cannot see: a process started through
        ``tools/current/...``, one that rewrote its title, one whose argv was
        cut. Asked of the kernel, not of ``ps``; ORed with (c), never replacing it.
        A generation with no lease file (built before leases) is judged by (c)
        alone, as it always was. The lock is re-taken just before the delete and
        held through it.

They are ABSOLUTE, not tiebreaks: a held generation far outside keep-last-N is
still retained.

THE DATA-LOSS HAZARD IS THE PARENT DIRECTORY

``~/.local/share/nexus/`` also holds ``chroma/`` and ``fastembed_cache/``, user
data ``nx uninstall`` deliberately does not remove. This sweep is scoped to
``<tools>/gen-*`` and touches nothing else, not even the pointers beside them.
A glob that walked the parent would delete someone's vector store.

THE BASE INTERPRETER IS NEVER OURS

Old generations' ``pyvenv.cfg`` ``home=`` points at a uv-managed CPython
outside the tools tree. Deleting or pruning it silently breaks every old
generation (the pipx#146 / uv#8028 class). Never reaching outside ``tools/`` is
what makes that true.

WHAT COUNTS AS A GENERATION

A ``gen-*`` directory CONTAINING a receipt, which is .2's completion marker. A
receipt-less ``gen-*`` is wreckage from a build that died before writing one:
it is reaped, and it does NOT count toward keep-last-N, or one crashed install
shields a real generation from retention it is entitled to. Nothing ever
pointed ``current`` at it, which is what makes reaping it safe.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

#: Minutes a receipt-less ``gen-*`` tree is presumed to be a build in progress.
#: A generation build takes minutes; an hour is well past any of them.
DEFAULT_BUILD_GRACE_MINUTES = 60

#: Minutes a receipt-less tree carrying the builder's claim marker is presumed
#: to be a build in progress even if nothing under it was written since: a slow
#: resolve or download phase lands packages in uv's cache, not the tree. Six
#: hours is past any build; a crashed one is reaped after that.
DEFAULT_BUILD_CLAIM_MINUTES = 360

#: EX_USAGE, matching ``layout_core.LAYOUT_USAGE_EXIT``. Restated rather than
#: imported so a refusal does not depend on the sibling loading; pinned equal.
GC_USAGE_EXIT = 64

_LAYOUT: object | None = None
_CENSUS: object | None = None
_LEASE: object | None = None


def _sibling(name: str):
    """A neighbour module in ``_install/``, as ONE object per process.

    Two worlds, and the rule differs between them:

    * Imported as part of the package, ``__package__`` is ``nexus._install``
      and the package sibling IS the adjacent file, so it is imported
      normally. That keeps ONE module object per process, which matters for
      more than tidiness: ``LayoutError`` must be one class or
      ``except InstallLayoutError`` stops catching errors raised in here, and
      a test patching ``nexus._install.layout_core`` must reach this caller.
    * Run as a script at bootstrap there is no package, so the file is loaded
      by path under a stable key and REUSED from ``sys.modules`` on the next
      ask.

    Measured before the sys.modules check existed: gc_core loaded its own
    layout_core, census_core loaded another under the same key and clobbered
    it, and three distinct layout_core objects coexisted with three distinct
    LayoutError classes. Pinned by
    ``tests/test_install_cores_share_one_module_identity.py``.
    """
    if __package__:
        from importlib import import_module  # noqa: PLC0415 -- package world only

        return import_module(f"{__package__}.{name}")

    key = f"_nx_install_{name}"
    cached = sys.modules.get(key)
    if cached is not None:
        return cached

    import importlib.util  # noqa: PLC0415 -- bootstrap path only

    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:  # pragma: no cover -- unreachable
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec, so a sibling that reaches back mid-import finds
    # the partially-built module rather than starting a second load of it.
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


def _layout():
    global _LAYOUT
    if _LAYOUT is None:
        _LAYOUT = _sibling("layout_core")
    return _LAYOUT


def _census():
    global _CENSUS
    if _CENSUS is None:
        _CENSUS = _sibling("census_core")
    return _CENSUS


def _lease():
    global _LEASE
    if _LEASE is None:
        _LEASE = _sibling("lease_core")
    return _LEASE


class GCError(Exception):
    """The sweep refuses to proceed. Never raised after a deletion begins."""


def _protected_targets(root: Path, platform: str | None = None) -> list[str]:
    """The generations ``current`` and ``previous`` name, as written.

    Read with ``readlink`` and compared as STRINGS, exactly as the shell half
    does. Not resolved: the contract is that both pointers hold absolute
    targets, and resolving here would start matching a generation reached by a
    different spelling, which is a behaviour change dressed as a tidy-up.

    On Windows the pointers are junctions (``is_link`` covers them, where
    ``is_symlink`` reads a junction as a plain directory and protects
    nothing), the target loses its ``\\\\?\\`` prefix, and :func:`plan`
    compares :func:`layout_core.compare_key` forms rather than strings.
    """
    layout = _layout()
    out: list[str] = []
    for name in (layout.CURRENT_LINK_NAME, layout.PREVIOUS_LINK_NAME):
        link = root / name
        if layout.is_link(link, platform=platform):
            target = layout.read_link(link, platform=platform)
            if target:
                out.append(target)
    return out


def _is_entry(entry: Path, prefix: str, platform: str | None) -> bool:
    """Whether *entry* is something the sweep judges: a ``gen-*`` directory, or a
    pointer (the legacy ledger entry: a symlink, a junction, or on Windows since
    nexus-f9bgu.47 a pointer FILE).

    Never ``Path.is_dir``: on a junction RedirectionGuard refuses to traverse it
    raises OSError 448 where ``os.path.isdir`` answers False, and a pointer file
    is not a directory at all.
    """
    layout = _layout()
    # A dangling gen-* symlink is not an entry on POSIX (it never was); on Windows a pointer is one.
    return entry.name.startswith(prefix) and (
        os.path.isdir(entry) or (layout._is_nt(platform) and layout.is_link(entry, platform=platform))
    )


def _has_receipt(entry: Path, receipt: str) -> bool:
    """Whether the generation *entry* holds its receipt. ``os.path.isfile`` swallows what
    ``Path.is_file`` raises for a path through an untrusted junction (OSError 448)."""
    return os.path.isfile(os.path.join(entry, receipt))


def _recently_written(tree: Path, minutes: int) -> bool:
    """True when anything at or under *tree* was written within *minutes*.

    The shell half is ``find "$tree" -mmin -N -print -quit``, which stops at
    the first hit; this walks until it finds one, for the same reason. The tree
    itself counts, which is what ``find`` does with a bare path argument.
    """
    cutoff = time.time() - minutes * 60
    try:
        if tree.stat().st_mtime > cutoff:
            return True
    except OSError:
        return False
    for dirpath, dirnames, filenames in os.walk(tree, onerror=lambda _e: None):
        for name in list(dirnames) + list(filenames):
            try:
                if (Path(dirpath) / name).lstat().st_mtime > cutoff:
                    return True
            except OSError:
                continue
    return False


def _claimed_recently(tree: Path, marker: str, minutes: int) -> bool:
    """True when *tree*'s build-claim marker is younger than *minutes*.

    The claim is separate from the write check because a slow resolve or
    download writes nothing INTO the tree for minutes at a time: packages land
    in uv's cache. The marker is written the instant the directory exists.
    """
    try:
        return (tree / marker).lstat().st_mtime > time.time() - minutes * 60
    except OSError:
        return False


def census_state(view: str, *, own_pid: int | None = None) -> tuple[bool, str]:
    """``(ok, why)`` for a process table.

    POSITIVE, not merely non-empty: when *own_pid* is given (gc took the table
    itself) the table must list that pid, because ``ps`` always lists the process
    that ran it. A ``ps`` that lists a subset (a sandbox, a pid namespace) is a
    failed census, as is an empty table (``ps`` failed, timed out or is not on
    PATH). A table a caller hands in (*own_pid* None) need only have rows."""
    pids = {
        int(head[0]) for line in view.splitlines()
        if (head := line.split(maxsplit=1)) and head[0].isdigit()
    }
    if not pids:
        return False, "empty table"
    if own_pid is not None and own_pid not in pids:
        return False, f"own pid {own_pid} not in the table ({len(pids)} rows)"
    return True, f"{len(pids)} rows"


#: The append-only record of every gc run, under the nexus config directory's
#: ``logs/``. Apart from hook.log, which rotates on nearly every write: the
#: SessionStart sweep discards its output, and on 2026-11-21/22 generations live
#: MCP servers ran from went with no trace of which run removed them.
GC_LOG_NAME = "install-gc.log"

#: The record rotates to ``install-gc.log.1`` past this size (one previous file kept).
GC_LOG_MAX_BYTES = 1_000_000

#: Who ran the reap, set by ``self_cmd._reap_generations`` (``self-gc-hook`` from
#: the SessionStart hook, ``self-gc`` by hand, ``self-install``, ``bootstrap``);
#: empty for a direct ``gc.sh`` caller such as ``scripts/reinstall-tool.sh``,
#: which the record's ``ancestry`` then names.
GC_CALLER_ENV = "NX_GC_CALLER"

#: The nx that ran the reap: its generation (``sys.prefix``) and version, set by
#: ``self_cmd._reap_generations``. gc_core itself runs under whatever ``python3``
#: gc.sh found, which says nothing about the install.
GC_RUNNER_PREFIX_ENV = "NX_GC_RUNNER_PREFIX"
GC_RUNNER_VERSION_ENV = "NX_GC_RUNNER_VERSION"


def gc_log_path() -> Path:
    """``$NEXUS_CONFIG_DIR/logs/install-gc.log``, else under ``~/.config/nexus``:
    ``nexus.config.nexus_config_dir``'s rule, restated because this file runs with
    nexus absent."""
    override = os.environ.get("NEXUS_CONFIG_DIR", "").strip()
    base = Path(override) if override else Path.home() / ".config" / "nexus"
    return base / "logs" / GC_LOG_NAME


#: The Windows file calls, chosen on the first Windows call and reused: ``(create, close)``, where
#: ``create(path, disposition)`` returns a CreateFileW handle (append-only, shared read/write/delete)
#: or raises ``OSError`` and ``close(handle)`` releases it. ``_winapi`` is the route taken: measured
#: on qwent (Python 3.13, n=200) it is within noise of a plain ``O_APPEND`` open (-6.7 and +2.9 ms),
#: where ``import ctypes`` plus the kernel32 load cost +14.1 ms per process that appends. A build without
#: ``_winapi.CreateFile`` falls back to ctypes, never to the CRT's lossy ``O_APPEND``. Stays None on
#: POSIX, which imports neither. Two threads racing the first call store equivalent pairs.
_WIN32_API: "tuple | None" = None


def _win32_api() -> tuple:
    global _WIN32_API
    if _WIN32_API is None:
        try:
            from _winapi import CloseHandle, CreateFile  # noqa: PLC0415 -- Windows only
        except ImportError:
            _WIN32_API = _ctypes_win32_api()
        else:
            def create(path: str, disposition: int) -> int:
                return CreateFile(path, 0x0004, 0x0007, 0, disposition, 0x80, 0)

            _WIN32_API = (create, CloseHandle)
    return _WIN32_API


def _ctypes_win32_api() -> tuple:
    """The same pair through ctypes, for a Python without ``_winapi.CreateFile``."""
    import ctypes  # noqa: PLC0415 -- Windows fallback only
    from ctypes import wintypes  # noqa: PLC0415 -- Windows fallback only

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    invalid = wintypes.HANDLE(-1).value

    def create(path: str, disposition: int) -> int:
        handle = create_file(path, 0x0004, 0x0007, None, disposition, 0x80, None)
        if handle is None or handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())  # ERROR_FILE_EXISTS becomes FileExistsError
        return handle

    return create, close_handle


def _open_append(path: Path, mode: int) -> int:
    """A write descriptor on *path*, created if absent, whose every ``os.write`` lands at the end.

    A stdlib-only mirror of ``nexus._append_atomic.open_append_atomic(path, create=True,
    exclusive=False, mode=mode)``, which is the canonical copy and states the bound (local
    file systems only): this file runs with nexus absent and cannot import it. POSIX is
    ``O_APPEND``. On Windows the CRT's ``O_APPEND`` is a seek then a separate ``WriteFile``
    and concurrent runs overwrite each other's lines, so the file opens with
    ``FILE_APPEND_DATA`` access only and the kernel places each write at the end. Change the
    three together; ``tests/test_append_atomic.py`` drives this one from several processes. The
    handle comes from ``_winapi.CreateFile`` (ctypes only as a fallback): see the canonical copy for why.
    """
    if sys.platform != "win32":
        return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, mode)
    import msvcrt  # noqa: PLC0415 -- Windows only

    open_handle, close_handle = _win32_api()
    # FILE_APPEND_DATA, share read|write|delete, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL
    handle = open_handle(os.fspath(path), 4)
    try:
        return msvcrt.open_osfhandle(handle, 0)  # binary, and no CRT seek
    except BaseException:
        try:
            close_handle(handle)
        except OSError:  # _winapi.CloseHandle raises; the open_osfhandle failure is the error to report
            pass
        raise


class _Recorder:
    """Appends JSON lines to the gc record AS THE RUN GOES, each one flushed and
    fsynced before the caller moves on: a ``gc_reap_begin`` line is on disk
    before its delete starts, so a run killed mid-``rmtree`` still says what it
    was deleting. Never fails the reap it describes: the first failure (an
    unwritable directory, an unresolvable home) is one stderr line, and the
    recorder stays quiet after it."""

    def __init__(self, emit_err) -> None:
        self._emit_err = emit_err
        self._path: Path | None = None
        self._broken = False
        self._mode_checked = False
        try:
            self._path = gc_log_path()  # computed once for the run
        except Exception as exc:  # noqa: BLE001 — Path.home() raises RuntimeError with no resolvable home
            self._fail(exc)

    def _fail(self, exc: BaseException) -> None:
        if not self._broken:
            self._broken = True
            where = str(self._path) if self._path is not None else "the nexus config directory"
            self._emit_err(f"nexus: could not write the gc record to {where}: {exc}")

    def __call__(self, record: dict) -> None:
        if self._broken or self._path is None:
            return
        import json  # noqa: PLC0415 — stdlib, only when a run is recorded

        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as exc:  # noqa: BLE001 — the record must never break the gc it records
            self._fail(exc)
            return
        self._rotate()
        try:
            # 0600: the lines name parent commands. Each line lands whole at the end of the file
            # whatever else is writing it (O_APPEND on POSIX; see _open_append for Windows).
            fd = _open_append(self._path, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                if not self._mode_checked:
                    self._mode_checked = True
                    try:
                        if sys.platform != "win32" and os.stat(fd).st_mode & 0o077:
                            os.chmod(fd, 0o600)  # a log an earlier version created 0644
                    except OSError:
                        pass
                fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except Exception as exc:  # noqa: BLE001 — the record must never break the gc it records
            self._fail(exc)

    def _rotate(self) -> None:
        """Move a log past :data:`GC_LOG_MAX_BYTES` to ``.1``. In its own try, apart from the
        write: the append handle shares ``FILE_SHARE_DELETE``, so a run holding it open does not
        stop the rename and a line that run is writing lands in ``.1``. Two runs can still
        race to rotate. A failed rotation costs nothing; the line is still written."""
        try:
            if self._path.stat().st_size > GC_LOG_MAX_BYTES:
                os.replace(self._path, self._path.with_name(GC_LOG_NAME + ".1"))
        except Exception:  # noqa: BLE001 — rotation is housekeeping; the next run tries again
            pass


#: The most of one parent's command line the record keeps, after redaction.
ANCESTRY_COMMAND_MAX_CHARS = 200
_ANCESTRY_MAX_WORDS = 12
_SECRET_NAME = re.compile(r"token|key|secret|passw|auth", re.IGNORECASE)
_KEY_VALUE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]*)([=:])(.*)$")
_REDACTED = "<redacted>"


def _redact_command(command: str) -> str:
    """*command* as the record keeps it: the program's basename and its first arguments,
    each value that follows a flag, or an env-like ``KEY=`` / ``KEY:``, naming a token, key,
    secret, password or auth replaced by ``<redacted>``, and the whole cut to
    :data:`ANCESTRY_COMMAND_MAX_CHARS`. Parent argv can carry credentials, and the log is
    a file on disk."""
    words = command.split()
    if not words:
        return ""
    out = [os.path.basename(words[0]) or words[0]]
    redact_next = False
    for word in words[1:_ANCESTRY_MAX_WORDS]:
        if redact_next:
            out.append(_REDACTED)
            redact_next = False
        elif word.startswith("-"):
            name, eq, _value = word.partition("=")
            if _SECRET_NAME.search(name):
                if eq:
                    out.append(f"{name}={_REDACTED}")
                else:
                    out.append(word)
                    redact_next = True
            else:
                out.append(word)
        elif (m := _KEY_VALUE.match(word)) and _SECRET_NAME.search(m.group(1)):
            out.append(f"{m.group(1)}{m.group(2)}{_REDACTED}")
        else:
            out.append(word[:80])
    if len(words) > _ANCESTRY_MAX_WORDS:
        out.append("...")
    return " ".join(out)[:ANCESTRY_COMMAND_MAX_CHARS]


def _ancestry(depth: int = 4) -> list[dict]:
    """The gc process's parent chain, ``[{pid, command}]`` from the parent up,
    read with ``ps -o ppid=,command= -p`` (POSIX). A bare ppid is gone once that
    process exits; the command line is what names the caller afterwards. Best
    effort: a failing ``ps`` ends the chain with an ``error`` entry."""
    if sys.platform == "win32":
        return []
    import subprocess  # noqa: PLC0415 — stdlib, only for the record

    chain: list[dict] = []
    pid = os.getppid()
    for _ in range(depth):
        if pid <= 1:
            break
        try:
            r = subprocess.run(  # noqa: S603 — fixed argv
                ("ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)),  # -ww: no COLUMNS truncation on Linux
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2,
            )
        except Exception as exc:  # noqa: BLE001 — diagnostics only
            chain.append({"pid": pid, "error": f"{type(exc).__name__}: {exc}"})
            break
        line = r.stdout.strip()
        head = line.split(maxsplit=1)
        if r.returncode != 0 or not head or not head[0].isdigit():
            chain.append({"pid": pid, "error": f"rc={r.returncode}"})
            break
        chain.append({"pid": pid, "command": _redact_command(head[1] if len(head) > 1 else "")})
        pid = int(head[0])
    return chain


def plan(
    root: Path,
    *,
    keep: int = 3,
    self_generation: str = "",
    snapshot: str | None = None,
    grace_minutes: int = DEFAULT_BUILD_GRACE_MINUTES,
    claim_minutes: int = DEFAULT_BUILD_CLAIM_MINUTES,
    platform: str | None = None,
    census_ok: bool | None = None,
    lease_states: dict[str, str] | None = None,
) -> list[tuple[str, Path, str]]:
    """Decide what happens to every ``gen-*`` entry, deleting nothing.

    Returns ``(action, path, detail)`` in directory order, where action is
    ``"reap"``, ``"keep"`` or ``"skip"``. ``skip`` is an entry inside the keep
    window or protected by a pointer, which the shell half reports nothing
    about; ``keep`` is the two cases it prints a line for.

    *lease_states*, when given, is filled with ``{str(entry): lease state}`` for
    every entry rule (e) probed (only those that would otherwise be reaped), so
    the caller can record what the lease said without a fourth tuple field.

    SEPARATED FROM THE DELETION ON PURPOSE. Every rule that decides a tree's
    fate is here, where a test can ask what the sweep WOULD do over any tree
    shape without a single ``rm`` running. ``--dry-run`` becomes "run the plan
    and print it" rather than a second code path that has to be kept honest
    against the first, which is the shape a dry run has to have to be worth
    trusting.
    """
    layout, census, lease = _layout(), _census(), _lease()
    prefix, receipt = layout.GENERATION_PREFIX, layout.RECEIPT_NAME
    marker = layout.BUILDING_MARKER_NAME

    # Rules (a), (b) and (d) compare compare_key forms: the strings themselves
    # on POSIX (unchanged), and on Windows the case-, prefix- and 8.3-folded
    # real path, so the running installer's own generation cannot read as "some
    # other tree" because it was spelt differently from the pointer.
    def key(text: str) -> str:
        return layout.compare_key(text, platform=platform)

    protected = [key(t) for t in _protected_targets(root, platform)]
    if self_generation:
        protected.append(key(self_generation))

    entries = [e for e in sorted(root.iterdir(), key=lambda p: p.name)
               if _is_entry(e, prefix, platform)]

    # Complete generations, counted first. Stamps sort chronologically by .2's
    # construction, so lexical order IS creation order.
    total_complete = sum(1 for e in entries if _has_receipt(e, receipt))

    # ONE census for the whole pass, for the same reason .5 takes one snapshot:
    # a per-generation re-read could reap against a state that never existed at
    # any instant.
    view = census.ps_snapshot() if snapshot is None else snapshot
    # A FAILED CENSUS IS NOT AN EMPTY BOX (census_state). ps_snapshot answers ""
    # when ps fails, times out or is not on PATH, and a real table always lists
    # ps itself. Read as "no holders", that reaped every complete generation
    # outside the window and the pointers, live MCP servers' included
    # (2026-11-21/22: four servers lost the generation they ran from, and their
    # next HTTP client build failed on its vanished CA bundle). Complete
    # generations are kept instead and said so; receipt-less wreckage, which
    # nothing runs from, still goes.
    if census_ok is None:
        census_ok = census_state(view, own_pid=os.getpid() if snapshot is None else None)[0]
    census_failed = not census_ok

    out: list[tuple[str, Path, str]] = []
    index = 0
    for entry in entries:
        if _has_receipt(entry, receipt):
            index += 1
            if total_complete - index < keep:
                out.append(("skip", entry, "inside the keep window"))
                continue
        elif not layout.is_link(entry, platform=platform) and (
            _recently_written(entry, grace_minutes)
            or _claimed_recently(entry, marker, claim_minutes)
        ):
            # A receipt-less tree written to within the grace window is a BUILD
            # IN PROGRESS, not wreckage: install_generation.sh writes the
            # receipt last, and its uv argv names the bare directory, which the
            # holder census does not match. With the reap on every session's
            # SessionStart hook, another session's install is the normal case.
            out.append(("keep", entry,
                        f"build in progress (receipt-less; written within "
                        f"{grace_minutes} min or claimed within {claim_minutes} min)"))
            continue
        # A receipt-less directory falls through deliberately: reapable, and
        # never counted toward the keep window.

        if key(str(entry)) in protected:
            out.append(("skip", entry, "protected pointer"))
            continue

        if census_failed and (_has_receipt(entry, receipt) or layout.is_link(entry, platform=platform)):
            out.append(("keep", entry, "process census unavailable (no process table, or one without gc's own pid); not reaped"))
            continue

        holders = census.generation_holder_pids(entry, snapshot=view, platform=platform)
        if holders:
            # Said on stdout: a held tree outside the keep window is 1.7 GB the
            # operator cannot see go, and a reap that only reported deletions
            # let a box grow one generation per upgrade for as long as its
            # sessions lived.
            out.append(("keep", entry,
                        "held by " + " ".join(str(p) for p in holders)))
            continue

        # (e) THE LEASE. Asked only now, of an entry that would otherwise be
        # reaped: the probe takes the exclusive lock for a moment, and a
        # starting interpreter that meets it retries (~20 ms), so it never runs
        # on current, previous, the keep window or the running installer. The
        # ledger pointer is no tree and carries none.
        if not layout.is_link(entry, platform=platform):
            try:
                state = lease.probe(entry, platform=platform)
            except Exception as exc:  # noqa: BLE001 -- one unreadable lease must not stop the sweep judging the rest
                state = f"error:{type(exc).__name__}"
            if lease_states is not None:
                lease_states[str(entry)] = state
            kind = lease.state_kind(state)
            if kind == lease.STATE_HELD:
                out.append(("keep", entry, "leased: a live interpreter started from it holds its lease"))
                continue
            if kind == lease.STATE_ERROR:
                out.append(("keep", entry,
                            f"lease check failed ({state}); kept for this run, the census cannot vouch for it alone"))
                continue
            # free: reap, because (c) found no holder either. absent / unsupported:
            # no lease to ask, so (c) is the whole answer, as it was before leases.

        out.append(("reap", entry, ""))
    return out


def _rmtree(path: Path, on_error) -> None:
    """``shutil.rmtree`` that reports each failure to *on_error* and carries on.

    Its own function so a test can substitute the deletion; a Windows install
    cannot be made to hold a file open on demand on every host.
    """
    shutil.rmtree(path, onexc=on_error)


def _collecting_handler(failures: list[tuple[str, BaseException]]):
    """An ``onexc`` handler that retries a read-only file once, then records.

    The retry is the one the standard Windows recipe makes: a file with the
    read-only attribute refuses ``os.unlink``/``os.rmdir`` with PermissionError
    until it is made writable. Anything that still fails is RECORDED, not
    swallowed -- ``ignore_errors=True`` is what let a locked, half-deleted
    venv be reported as reaped.

    Only ``os.unlink`` and ``os.rmdir`` are re-called: rmtree also hands over
    ``os.open``, ``os.scandir`` and ``os.lstat``, which need more than a path
    on the POSIX fd walk (the TypeError of 5588beead). ``_reap`` takes the
    platform as a parameter, so this handler can meet that walk; such a
    failure is recorded as it came.
    """
    def handler(func, path, exc) -> None:
        if isinstance(exc, PermissionError) and func in (os.unlink, os.rmdir):
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
            except OSError as retry:
                failures.append((str(path), retry))
            return
        failures.append((str(path), exc))
    return handler


def _remove_all_but_lease(root: Path, lease_name: str, on_error, platform: str | None = None) -> None:
    """Delete everything under *root* except ``root/<lease_name>``, depth first,
    reporting each failure to *on_error* (the ``_collecting_handler`` shape) and
    carrying on. ``shutil.rmtree`` cannot skip one file: its final ``rmdir`` of
    *root* would fail and read as "in use".

    A LINK (a symlink, or on Windows a directory junction, which ``os.path.islink``
    reads as a plain directory) is removed as a link and NEVER entered: following a
    junction here deletes what it names, outside the generation. Every child is asked
    ``layout.is_link`` before anything descends into it."""
    layout = _layout()
    nt = layout._is_nt(platform)

    def clear(directory: Path) -> None:
        try:
            with os.scandir(directory) as scan:
                children = list(scan)
        except OSError as exc:
            on_error(os.scandir, str(directory), exc)
            return
        for child in children:
            path = Path(child.path)
            if directory == root and child.name == lease_name:
                continue
            try:
                # Not layout.is_link: it opens a file to see whether it is a pointer file, and pointers
                # live in the tools root, never inside a generation (tens of thousands of opens under Defender).
                if child.is_symlink() or (nt and os.path.isjunction(path)):
                    layout.remove_link(path)  # the link itself; never what it names
                elif child.is_dir(follow_symlinks=False):
                    clear(path)
                    os.rmdir(path)
                else:
                    os.unlink(path)
            except OSError as exc:
                on_error(os.rmdir if child.is_dir(follow_symlinks=False) else os.unlink, str(path), exc)

    clear(root)


def _reap_windows_tree(path: Path, hold=None, platform: str | None = None) -> tuple[bool, str]:
    """Delete one generation directory on Windows. ``(gone, detail)``.

    Receipt first: with the completion marker gone the tree is not a
    generation to anything that enumerates them, so a half-deleted venv can
    never be mistaken for a usable one. Then the tree, collecting failures. Any
    failure leaves the directory "kept (in use)" for the next run to retry; the
    caller says ``reaped`` only when the directory is actually gone.

    With *hold* (the exclusive delete-sharing handle on ``.nx-lease``, from
    ``lease_core.acquire(for_delete=True)``) the lease file is the last thing
    standing: everything else goes in a walk that skips it and never follows a link,
    then the lease file is unlinked THROUGH the handle, then the handle is closed,
    then the directory goes. The hold is exclusive against every reader, so no
    interpreter can take a lease on the tree while it is being deleted (one that
    starts anyway, its open refused after ~20 ms, runs unleased from a tree that is
    already being gutted: it was never protected, and the tree was unprotected by
    the census too). The handle is released on every path out.

    A reap that stops early (the receipt will not go, a locked file, an exception)
    leaves ``.nx-lease`` where it was: only a COMPLETE reap removes it. Nothing
    holding a lease can exist in a tree we held exclusively, and whatever blocked
    the delete holds none, so what survives is half-deleted, receipt-less wreckage
    that only the process census guards, retried after its grace window, exactly as a
    failed reap was before leases.
    """
    layout = _layout()
    if hold is not None:
        failures: list[tuple[str, BaseException]] = []
        handler = _collecting_handler(failures)
        try:
            try:
                os.unlink(path / layout.RECEIPT_NAME)
            except FileNotFoundError:
                pass
            except OSError as exc:
                return False, f"could not remove the receipt ({exc})"
            _remove_all_but_lease(path, _lease().LEASE_NAME, handler, platform)
            if not failures:
                try:
                    os.unlink(path / _lease().LEASE_NAME)  # through the hold, last
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    failures.append((str(path / _lease().LEASE_NAME), exc))
        finally:
            hold.release()
        if not failures:
            try:
                os.rmdir(path)
            except OSError as exc:
                failures.append((str(path), exc))
        if not path.exists():
            return True, ""
        first = failures[0] if failures else (str(path), "still present")
        return False, f"could not remove {len(failures) or 1} item(s), first {first[0]}: {first[1]}"
    try:
        (path / layout.RECEIPT_NAME).unlink(missing_ok=True)
    except OSError as exc:
        return False, f"could not remove the receipt ({exc})"
    failures: list[tuple[str, BaseException]] = []
    _rmtree(path, _collecting_handler(failures))
    if not path.exists():
        return True, ""
    first = failures[0] if failures else (str(path), "still present")
    return False, f"could not remove {len(failures) or 1} item(s), first {first[0]}: {first[1]}"


def _looks_like_venv(target: Path, nt: bool) -> bool:
    """Whether *target* is the venv the ledger claims, as far as a reap can tell.

    ``pyvenv.cfg`` alone is the POSIX test. On Windows it is not enough: a reap
    that a running ``Scripts\\python.exe`` stops half-way has already removed
    ``pyvenv.cfg`` (NTFS lists ``Include``, ``Lib``, ``pyvenv.cfg``, ``Scripts``),
    so the NEXT run read the remains as "not a venv", unlinked the pointer, and
    printed ``reaped``, stranding the partial tree with nothing left to name it.
    A tree that still holds uv's receipt or a venv interpreter is the same
    venv, mid-delete. A Python install root (``python.exe`` at the root, not in
    ``Scripts``) and a home directory are neither.
    """
    if (target / "pyvenv.cfg").is_file():
        return True
    if not nt:
        return False
    layout = _layout()
    return (target / "uv-receipt.toml").is_file() or layout.venv_python(
        target, platform="win32",
    ).is_file()


def _reap(entry: Path, emit_err, platform: str | None = None, hold=None) -> list[str]:
    """Delete one planned entry. Returns the lines to print on stdout.

    *hold* is the exclusive lease hold (``lease_core.acquire``) the caller took
    just before this call; the delete runs under it and it is released here
    (Windows, where the release removes the lease file) or by the caller (POSIX).

    THE SCOPING GUARD LIVES HERE. Following a ``gen-*`` symlink is the ONLY way
    this sweep can delete anything outside the tools root, so it is fenced
    twice rather than trusted.

    Measured before the guard existed: a ``gen-rogue`` symlink pointing at an
    unrelated directory caused ``rm -rf`` of that directory. The only check was
    that the target was not literally ``/`` -- one value out of infinitely many
    dangerous ones, which is the shape of a guard that reads as protection
    without being any.

    (1) Only the reserved ledger name may be a symlink at all.
    (2) Its target must look like the uv-managed venv it claims to be, a
        directory carrying ``pyvenv.cfg``. A wrong target (a home directory, a
        checkout) has none, so the pointer is unlinked and the tree is left
        alone. Failing that way leaves litter; failing the other way deletes
        data.
    """
    layout = _layout()
    nt = layout._is_nt(platform)

    if not layout.is_link(entry, platform=platform):
        # rmtree on the directory itself, never through a pointer: the pointers
        # live in this same directory and following one would empty the
        # generation it names rather than removing a link.
        if nt:
            gone, detail = _reap_windows_tree(entry, hold, platform)
            return [f"reaped {entry}"] if gone else [f"kept {entry}: in use ({detail})"]
        shutil.rmtree(entry, ignore_errors=True)
        return [f"reaped {entry}"]

    ledger_name = f"{layout.GENERATION_PREFIX}{layout.LEGACY_GENERATION_NAME}"
    if entry.name != ledger_name:
        emit_err(f"nexus: refusing to reap through an unrecognised generation symlink: {entry}")
        return []

    # A pseudo-generation (.7's legacy uv-tool bridge): this entry is only our
    # LEDGER pointer, never the tree itself. Unlinking a symlink leaves its
    # target untouched, which is exactly backwards for a reap whose whole job
    # here is deleting the legacy tree. Resolve one level -- registration only
    # ever writes a direct absolute symlink, never a chain -- and remove both:
    # the real tree, then the now-dangling pointer.
    real = layout.read_link(entry, platform=platform)
    if not (Path(real).is_absolute() if nt else real.startswith("/")):
        emit_err(f"nexus: ledger target is not an absolute path, refusing: '{real}'")
        return []

    target = Path(real)
    if not target.is_dir() or not _looks_like_venv(target, nt):
        emit_err(f"nexus: ledger target is not a venv, unlinking the pointer only: {real}")
        if nt:
            layout.remove_link(entry)
        else:
            entry.unlink(missing_ok=True)
        return [f"reaped {entry}"]

    if nt:
        # Never report a tree reaped that is still there, and keep the pointer
        # until it is gone: the next run retries a locked legacy tree, and the
        # pointer is what tells it which tree.
        failures: list[tuple[str, BaseException]] = []
        _rmtree(target, _collecting_handler(failures))
        if target.exists():
            first = failures[0] if failures else (str(target), "still present")
            return [
                f"kept {entry}: in use (could not remove {len(failures) or 1} "
                f"item(s), first {first[0]}: {first[1]})"
            ]
        layout.remove_link(entry)
    else:
        shutil.rmtree(target, ignore_errors=True)
        entry.unlink(missing_ok=True)
    # Reaping the tree IS what closes uv's door: measured against uv 0.8
    # (2026-08-28), with the venv gone `uv tool list` says "No tools installed"
    # and `uv tool upgrade conexus` REFUSES rather than rebuilding. Never
    # advise `uv tool uninstall` here -- also measured: it deletes a
    # nexus-owned regular-file shim sitting at its bin path.
    emit_err(
        f"nexus: reaped the legacy uv tree {real}; uv no longer lists it and "
        f"'uv tool upgrade conexus' will now refuse rather than rebuild it"
    )
    return [f"reaped {entry}"]


def gc_generations(
    root: Path | None = None,
    *,
    keep: int = 3,
    self_generation: str = "",
    dry_run: bool = False,
    snapshot: str | None = None,
    grace_minutes: int = DEFAULT_BUILD_GRACE_MINUTES,
    claim_minutes: int = DEFAULT_BUILD_CLAIM_MINUTES,
    emit_err=None,
    platform: str | None = None,
    before_reap=None,
) -> list[str]:
    """Run the sweep. Returns the stdout lines; refusals go to *emit_err*.

    Raises :class:`GCError` for a bad ``keep``, BEFORE anything is planned and
    long before anything is deleted.

    *before_reap*, a test seam, is called with each entry about to be reaped,
    after its ``gc_reap_begin`` line and before the exclusive lease is re-taken:
    the gap between ``plan`` and the delete, where a process can start from a
    generation the plan judged idle (an rmtree of 1.7 GB takes long enough for
    that to matter).
    """
    if emit_err is None:
        def emit_err(message: str) -> None:
            sys.stderr.write(message + "\n")

    if keep < 0:
        raise GCError(f"--keep must be a non-negative integer, got '{keep}'")
    if keep < 1:
        # --keep 0 means "retain nothing", leaving only the five rules between
        # the operator and an install with no fallback at all. Almost certainly
        # a mistake, and refusing costs one message.
        raise GCError("--keep 0 would retain no generations; refusing")

    resolved = _layout().tools_dir() if root is None else Path(root)
    record = None if dry_run else _Recorder(emit_err)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    runner = {
        "prefix": os.environ.get(GC_RUNNER_PREFIX_ENV, ""),
        "version": os.environ.get(GC_RUNNER_VERSION_ENV, ""),
        "executable": sys.executable,
    }
    common = {
        "ts": now, "tools": str(resolved), "keep": keep, "caller": os.environ.get(GC_CALLER_ENV, ""),
        "pid": os.getpid(), "ppid": os.getppid(), "runner": runner, "self_generation": self_generation,
    }
    if not resolved.is_dir():
        if record is not None:
            record({**common, "event": "gc_run", "skipped": "tools directory missing", "reaped": 0})
        return []

    # One view for the plan and the record, so the record says what the plan saw.
    # A table gc takes itself must list gc's own pid (census_state); one a caller
    # hands in need only have rows.
    census = _census()
    info: dict = {}
    view = census.ps_snapshot(info=info) if snapshot is None else snapshot
    ok, why = census_state(view, own_pid=os.getpid() if snapshot is None else None)
    rows = sum(1 for row in view.splitlines() if row.split(maxsplit=1)[:1] and row.split()[0].isdigit())
    census_rec = {"state": "ok" if ok else "failed", "why": why, "rows": rows, **info}
    if snapshot is not None:
        census_rec.setdefault("reason", "supplied by the caller")
    common["census"] = census_rec
    # The caller chain (a bare ppid is gone once it exits): on gc_reap_begin and gc_run only.
    ancestry = _ancestry() if record is not None else []
    receipt = _layout().RECEIPT_NAME
    prefix = _layout().GENERATION_PREFIX
    entries = sorted(e for e in resolved.iterdir() if _is_entry(e, prefix, platform))
    holders = {}
    if ok:
        for entry in entries:
            try:
                pids = census.generation_holder_pids(entry, snapshot=view, platform=platform)
            except ValueError:
                continue
            if pids:
                holders[str(entry)] = pids

    lines: list[str] = []
    kept: list[dict] = []
    reaped = 0
    lease = _lease()
    lease_states: dict[str, str] = {}
    steps = plan(
        resolved, keep=keep, self_generation=self_generation, snapshot=view,
        grace_minutes=grace_minutes, claim_minutes=claim_minutes, platform=platform, census_ok=ok,
        lease_states=lease_states,
    )
    # What the lease said, counted once per run: a lease that is silently broken
    # everywhere reads as "free" on every generation, which is invisible without it.
    lease_counts = {kind: 0 for kind in lease.STATES}
    for state in lease_states.values():
        lease_counts[lease.state_kind(state)] += 1
    lease_unsupported = lease_counts[lease.STATE_UNSUPPORTED] > 0
    if lease_unsupported and record is not None:
        record({**common, "event": "lease_unsupported", "count": lease_counts[lease.STATE_UNSUPPORTED]})
    nt = _layout()._is_nt(platform)
    for action, entry, detail in steps:
        if action == "skip":
            continue
        if action == "keep":
            lines.append(f"kept {entry}: {detail}")
            row = {"generation": str(entry), "detail": detail}
            if str(entry) in lease_states:
                row["lease"] = lease_states[str(entry)]
            kept.append(row)
            continue
        if dry_run:
            lines.append(f"would reap {entry}")
            continue
        # Read before the delete: the receipt goes with the tree.
        complete = _has_receipt(entry, receipt) or _layout().is_link(entry, platform=platform)
        reason = (
            f"outside the keep window ({keep}), not current, previous or the running installer, "
            "and no live holder in the process census or lease"
            if complete else "receipt-less build wreckage past its grace window"
        )
        stamp = entry.name[len(prefix):] if entry.name.startswith(prefix) else entry.name
        line = {
            **common, "generation": str(entry), "stamp": stamp, "reason": reason,
            "holders": len(holders.get(str(entry), [])),
        }
        if str(entry) in lease_states:
            line["lease"] = lease_states[str(entry)]
        if record is not None:
            record({**line, "event": "gc_reap_begin", "ancestry": ancestry})  # on disk before the delete starts
        hold = None
        try:
            if before_reap is not None:
                before_reap(entry)
            result = None
            if not _layout().is_link(entry, platform=platform):
                # RE-TAKE the lock now, and keep it through the delete: the plan
                # is a moment in the past, and a process that started since holds
                # a lease the plan never saw. Held (or any error) keeps the tree.
                try:
                    state, hold = lease.acquire(entry, platform=platform, for_delete=nt)
                except Exception as exc:  # noqa: BLE001 -- keep, loudly; never take the sweep down with it
                    state, hold = f"error:{type(exc).__name__}", None
                planned = lease.state_kind(lease_states.get(str(entry), ""))
                kind = lease.state_kind(state)
                if kind in (lease.STATE_HELD, lease.STATE_ERROR) or (
                    planned == lease.STATE_FREE and kind != lease.STATE_FREE
                ):
                    # held or any error keeps it; so does ANY answer but free where the plan
                    # found the lock working a moment ago (a transient ENOLCK is not an
                    # unsupported filesystem, and "unsupported" licenses the census-only
                    # fallback only when it was unsupported all along).
                    if hold is not None:
                        hold.release()
                        hold = None
                    result = [f"kept {entry}: lease {state} at the reap (planned {planned or 'unprobed'}); not reaped"]
                    line["lease"] = state
            if result is None:
                result = _reap(entry, emit_err, platform, hold)
        except BaseException as exc:
            if record is not None:
                record({**line, "event": "gc_reap_failed", "error": f"{type(exc).__name__}: {exc}"})
            raise
        finally:
            if hold is not None:
                hold.release()
        lines.extend(result)
        if any(out.startswith("reaped ") for out in result):
            reaped += 1
            if record is not None:
                record({**line, "event": "gc_reaped"})
        else:
            # The reap kept it (Windows: in use; a refused ledger symlink says nothing). Close the
            # begin line, so a begin with no end means only a run killed mid-delete.
            detail = "; ".join(result) or "the reap refused and kept it (see stderr)"
            row = {"generation": str(entry), "detail": detail}
            if "lease" in line:
                row["lease"] = line["lease"]
            kept.append(row)
            if record is not None:
                record({**line, "event": "gc_reap_kept", "detail": detail})
    if record is not None:
        record({
            **common, "event": "gc_run", "reaped": reaped, "kept": kept, "holders": holders, "ancestry": ancestry,
            "lease": lease_counts, "lease_unsupported": lease_unsupported,
        })
    return lines


def _env_minutes(name: str, default: int) -> int:
    """An operator knob from the environment, ignoring a value we cannot use.

    These reach us from the environment rather than argv because they are
    operator knobs: threading them through arguments would mean every caller of
    ``nx_gc_generations`` had to know about them in order to leave them alone.

    A malformed value falls back to the default rather than refusing. The shell
    half used them unvalidated in a ``find -mmin`` argument, where a bad value
    makes find fail, the test comes back empty, and the tree is treated as not
    recently written -- which is the REAPING direction. Falling back is the
    conservative reading of a typo, and the one that cannot delete anything the
    default would have kept.
    """
    raw = os.environ.get(name, "")
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


def main(argv: list[str]) -> int:
    """``gc.sh``'s calling contract: results on stdout, refusals on stderr with
    an empty stdout and EX_USAGE."""
    keep = 3
    self_generation = ""
    dry_run = False
    root_arg = ""

    args = list(argv)
    while args:
        head = args.pop(0)
        if head == "--keep":
            if not args:
                sys.stderr.write("nexus: --keep needs a value\n")
                return GC_USAGE_EXIT
            raw = args.pop(0)
            if not raw.isdigit():
                sys.stderr.write(
                    f"nexus: --keep must be a non-negative integer, got '{raw}'\n"
                )
                return GC_USAGE_EXIT
            keep = int(raw)
        elif head == "--self":
            self_generation = args.pop(0) if args else ""
        elif head == "--dry-run":
            dry_run = True
        else:
            root_arg = head

    try:
        lines = gc_generations(
            Path(root_arg) if root_arg else None,
            keep=keep, self_generation=self_generation, dry_run=dry_run,
            grace_minutes=_env_minutes(
                "NX_GC_BUILD_GRACE_MINUTES", DEFAULT_BUILD_GRACE_MINUTES),
            claim_minutes=_env_minutes(
                "NX_GC_BUILD_CLAIM_MINUTES", DEFAULT_BUILD_CLAIM_MINUTES),
        )
    except GCError as exc:
        sys.stderr.write(f"nexus: {exc}\n")
        return GC_USAGE_EXIT
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
