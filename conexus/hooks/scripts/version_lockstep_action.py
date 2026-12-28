#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""RDR-143 detached upgrade action for the plugin<->CLI version lockstep.

Fire-and-forget worker dispatched by ``version_lockstep_hook.py`` after it
detects skew. Runs AFTER the current session has already started against
the old binary, so the upgrade takes effect next session (CA-4). It owns
the editable gate and the marker write.

Flow:
  1. Editable gate (CA-3): only act on a real ``uv tool install`` of
     conexus. A dev/editable tree has no uv-tool receipt -> SKIP, never
     clobber.
  2. No-op fast path: if ``nx --version`` already equals the target, just
     write the marker.
  3. Two-command safe upgrade (CA-2), in strict order:
       a. ``uv tool upgrade conexus``  (binary, extras-preserving:
          keeps the ``[local]`` extra; raw ``uv tool install`` /
          ``--reinstall`` / ``--force`` would strip it and reintroduce
          the 5.6.2 local-search P0 -- never use them).
       b. ``nx upgrade``               (migrations only, RDR-076;
          idempotent + flock-serialized; does NOT touch the binary).
          Started DETACHED by this script (nexus-qytet): an upgrade-time
          rebuild (the PDF carry-forward, the installer rebuild rung, about
          0.8 GB) outlasts any subprocess timeout, and a kill mid-build
          wastes the download. PLAIN ``nx upgrade``, not ``--auto``: --auto
          skips plugin convergence, the generated-agent and hooks refresh,
          the repos.json migration and the engine install, and this action is
          where those run (not beads PRIME: that file is a person's step, and
          the unattended child skips it, nexus-sby49.4). See :func:`start_background_upgrade`.
  4. Marker on confirmed work only (nexus-rcngf). The binary must satisfy
     the target (``nx --version`` re-read) before anything is written. Then
     the retry sentinel ``UPGRADE_RETRY_MARKER`` goes into the marker BEFORE
     the ``nx upgrade`` child is spawned: from then on the work is owed, and
     every failure path (a child that dies, exits nonzero, loses the lock,
     this action dying) leaves it, so the next session dispatches the action
     again. This action then WAITS on its own child. Exit 0 writes the target,
     compare-and-swap: only while the marker still holds the sentinel, since
     a sibling action or the CLI's own settle may have written a version.
     It needs nothing from the CLI: a plugin-only fast-lane release ships a
     CLI without ``settle_upgrade_retry``, and the marker settles all the same.
     The fast path, the synchronous ``nx upgrade`` fallback and the dev-tree
     and ref-drift branches are as they were.
  5. Two guards before a child is spawned. IN FLIGHT: the upgrade lock
     (``<config>/upgrade-auto.lock``) is probed without blocking
     (:func:`upgrade_lock_held`, a copy of ``nexus.util.upgrade_auto_lock.
     auto_lock_held``); a held lock means an upgrade is running, so nothing is
     spawned and the marker is left as it is. BOUND: after
     :data:`_MAX_CONSECUTIVE_FAILURES` consecutive failed upgrade exits for one
     target (counted in ``<marker>.failures``) nothing is spawned either; the
     action logs the remedy once per dispatch and leaves the sentinel, so
     ``nx doctor`` still says the work is owed. A new target resets the count.

nexus-konsk (P0, 2026-09-11): a FIFTH entry point, gated by the sentinel
target ``_REF_DRIFT_SENTINEL`` (``version_lockstep_hook.detect_ref_drift``
dispatches it, never a real version string). Bypasses steps 2-4 above --
a same-version plugin-only cut (RDR-197) moves no CLI version, so there
is nothing to compare or write a marker for -- and runs ONLY ``nx
upgrade`` (still behind gate 1's editable/generation check), which is
where ``nexus.plugin_lockstep.converge_plugins``'s ref-drift step
(refreshes the marketplace over the network, re-confirms, then
uninstalls+reinstalls on a genuine mismatch) actually lives. See
``_run_nx_upgrade_for_ref_drift`` and ``main``'s ``ref_drift_only``
branch.

nexus-konsk (fix round 2, 2026-09-11): the hook now dispatches this
sentinel branch AT MOST ONCE per distinct (plugin, target sha) drift --
see ``version_lockstep_hook.write_ref_drift_marker``'s docstring. As a
direct consequence, every ``log_event("ref_drift_upgrade_result", ...)``
call below now fires at most once for a given drift rather than once
per session while it keeps failing, so the ``remedy=`` field each
failure outcome now carries is genuinely "logged once with the remedy",
not repeated noise.

Stdlib-only; the conexus package is not importable here. No structlog
under a bare interpreter -> the NX_HOOK_DEBUG stderr convention.

The interpreter is inherited, not resolved. ``version_lockstep_hook.py``
spawns this script with its OWN ``sys.executable`` (RDR-215 bead
nexus-q02nx.22, which deleted the ``_run_python_hook.sh`` launcher that
used to resolve one per dispatch). That is safe without a second probe
because the hook calls ``_interpreter.reexec_if_needed()`` at module
scope and then exits on ``sys.version_info < (3, 12)`` immediately after,
so nothing in it reaches a dispatch under an unvetted interpreter -- on
every path, including the one where resolution fails and
``reexec_if_needed()`` returns having changed nothing.
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 12):
    sys.stderr.write(
        f"ERROR: conexus plugin hook requires Python 3.12+, got {sys.version.split()[0]}\n"
    )
    sys.exit(1)

import os
import re
import subprocess
import time
from pathlib import Path
from typing import IO

# PATH-only lookup (finding A, nexus-f9bgu.36): on Windows a bare name is
# searched in the cwd first, and this detached action inherits the project cwd.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _append_atomic  # noqa: E402 -- must follow the sys.path insert
import _cli_lookup  # noqa: E402 -- must follow the sys.path insert
import _endpoint_resolve  # noqa: E402 -- must follow the sys.path insert
import _exec_path  # noqa: E402 -- must follow the sys.path insert
import _run_tree  # noqa: E402 -- must follow the sys.path insert

which_off_cwd = _exec_path.which_off_cwd


def resolve_nx() -> str | None:
    """``nx`` by the launcher's lookup: the generation layout, then PATH.

    The hook that starts this action decides "is there a CLI" the same way
    (``version_lockstep_hook.cli_present``). A PATH-only lookup here disagreed
    with it on a machine whose install is newer than the application's PATH:
    the hook said an upgrade was dispatched and this action found no ``nx``,
    every session (RDR-228 Phase 1 review)."""
    return _cli_lookup.resolve("nx")

DEBUG = os.environ.get("NX_HOOK_DEBUG", "0") == "1"

def _env_int(name: str, default: int) -> int:
    """Parse an int env var; fall back to *default* on anything malformed.

    Module-level so a bad env value cannot raise at import time, before
    ``main()``'s fail-safe guard runs (the action must never crash).
    """
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


# uv tool upgrade can be network-bound; it runs detached so a long wait is
# harmless, but bound it. nx upgrade is migration-only and fast.
_UV_TIMEOUT = _env_int("NX_LOCKSTEP_UV_TIMEOUT", 300)
#: Step 3a's ``nx self install`` under the generation layout. A first install
#: downloads about 0.8 GB, which a slow link does not finish in
#: ``_UV_TIMEOUT``. It is bounded, not detached, because step 4 needs its
#: result (the binary must be there to confirm the version). The action itself
#: runs detached from the session (``version_lockstep_hook.dispatch_action``:
#: Popen with ``start_new_session``), so a long wait blocks nothing. 1800 s is
#: 0.8 GB at about 0.5 MB/s; beyond that the install is retried by the next
#: session's nudge.
_SELF_INSTALL_TIMEOUT = _env_int("NX_LOCKSTEP_SELF_INSTALL_TIMEOUT", 1800)
#: The synchronous ``nx upgrade`` budget. Used only where the action needs the
#: upgrade's output or its exit before it can go on: the ref-drift branch, and
#: step 3's fallback when the detached child cannot be started. The normal
#: step 3 no longer waits on ``nx upgrade`` (nexus-qytet).
_NX_UPGRADE_TIMEOUT = _env_int("NX_LOCKSTEP_NX_TIMEOUT", 120)
#: How long to wait for the detached ``nx upgrade`` before calling it started.
#: A child that dies inside this window (an `nx` that rejects the invocation, a
#: missing dependency) exits nonzero in well under a second; one still running
#: after it is an upgrade in progress.
_UPGRADE_START_WAIT_S = 2.0
#: The child's log is rotated to ``<name>.1`` when a new child starts and finds
#: it at this size.
_UPGRADE_LOG_MAX_BYTES = 1024 * 1024
#: Windows, decided once so a test can steer the spawn path without patching
#: ``os.name`` (pathlib reads that on every ``Path()``).
_IS_WINDOWS = os.name == "nt"
#: Windows creation flags, by value (the constants exist only in
#: ``subprocess`` on Windows). Same set, same reasons as
#: ``nexus.hooks.upgrade_auto``: CREATE_NO_WINDOW rather than DETACHED_PROCESS
#: (a console grandchild of a detached process, e.g. ``nx.exe``'s trampoline,
#: would flash a visible window; the two are mutually exclusive),
#: CREATE_NEW_PROCESS_GROUP so a Ctrl-C aimed at this action stays off the
#: child, CREATE_BREAKAWAY_FROM_JOB so a kill-on-close job does not end it.
#: Untested on a real Windows host: the flags are pinned by a recording Popen.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
#: nexus-konsk: the sentinel ``version_lockstep_hook.py`` passes as the
#: "target version" argv for a ref-drift-only dispatch. Same literal
#: under the same name in both files (the hook cannot import this module
#: -- both are bare stdlib scripts, see the hook's own module docstring);
#: ``tests/hooks/test_version_lockstep_hook.py::
#: TestRefDriftSentinelMatchesAction`` pins the two together.
_REF_DRIFT_SENTINEL = "__ref_drift__"
#: nexus-konsk fix round 2: the remedy text logged alongside every
#: ref-drift FAILURE outcome. The hook now dispatches at most once per
#: distinct drift (see this module's own docstring above), so this line
#: appears at most once for a given drift rather than once per session.
_REF_DRIFT_REMEDY = (
    "run `nx upgrade` manually once the blocker (network, permissions, "
    "or a `claude` CLI error) is resolved -- a further genuine ref move "
    "will also re-dispatch automatically"
)
# Matches a leading dotted-numeric core (X.Y.Z) plus an optional separated
# suffix. Nexus ships plain X.Y.Z release tags to users, so a bare
# pre-release like "5.7.0a1" (no separator before the suffix) is out of
# scope and would parse as its numeric core.
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:[.\-+][0-9A-Za-z.\-]+)?)")


def debug(msg: str) -> None:
    """Print a debug line to stderr when NX_HOOK_DEBUG=1."""
    if DEBUG:
        print(f"[version-lockstep-action] {msg}", file=sys.stderr)


def marker_path() -> Path:
    """Per-user lockstep marker (see version_lockstep_hook.marker_path).

    In the config dir the CLI uses (``NEXUS_CONFIG_DIR``, else
    ``~/.config/nexus``; the stdlib mirror in ``_endpoint_resolve``), so the
    hook, this action and ``nexus.upgrade_ladder.preconditions`` read and
    write one file (nexus-f9bgu)."""
    override = os.environ.get("NX_LOCKSTEP_MARKER")
    if override:
        return Path(override)
    return _endpoint_resolve.default_config_dir() / "cli_lockstep_marker"


def log_path() -> Path:
    """Per-user durable log of every actual venv-mutating lockstep attempt.

    nexus-otnvr item 4: a live 7.4.0 session found the tool venv already
    swapped to PyPI at session start (dist-info mtime 00:17, MCP servers
    spawning 00:17:31 — the swap RACED the server boot) with no way to tell
    afterward that this action had run, let alone when or with what
    outcome. ``debug()`` above is gated behind ``NX_HOOK_DEBUG=1`` and
    ``dispatch_action()`` (the hook) launches this script with stdout/stderr
    both DEVNULL'd (fire-and-forget, CA-4) — so nothing this script prints
    is EVER visible by default, debug flag or not. This log is the loud,
    always-on, un-gated record: one line per actual `uv tool upgrade`
    attempt and one line per its outcome, appended regardless of
    NX_HOOK_DEBUG. ``NX_LOCKSTEP_LOG`` overrides the location for tests,
    mirroring ``NX_LOCKSTEP_MARKER``.
    """
    override = os.environ.get("NX_LOCKSTEP_LOG")
    if override:
        return Path(override)
    return _endpoint_resolve.default_config_dir() / "lockstep.log"


#: code-review Important-3 (2026-08-08): a bare unbounded `open("a")`
#: append has no rotation. In practice this is ~2 lines per infrequent
#: swap event, but an explicit cap costs one `stat()` and is cheap
#: insurance. Deliberately NOT `logging.handlers.RotatingFileHandler` —
#: this hook keeps a minimal footprint (same posture as
#: ``uv_receipt_present``'s docstring: it avoids importing the ``nexus``
#: package itself). A manual single-generation rotate (active file ->
#: `.1`, overwriting any prior `.1`) via `Path.replace()` (an atomic
#: POSIX rename) is enough. ``NX_LOCKSTEP_LOG_MAX_BYTES`` overrides the
#: threshold for tests.
_DEFAULT_LOG_MAX_BYTES = 1_000_000


def _log_max_bytes() -> int:
    try:
        return int(os.environ.get("NX_LOCKSTEP_LOG_MAX_BYTES", str(_DEFAULT_LOG_MAX_BYTES)))
    except (TypeError, ValueError):
        return _DEFAULT_LOG_MAX_BYTES


def log_event(event: str, **fields: str) -> None:
    """Append one human-readable, timestamped line — ALWAYS, never gated
    behind NX_HOOK_DEBUG (that is precisely the gap this closes). Best
    effort: an unwritable config dir must never break the action."""
    import datetime  # noqa: PLC0415 — stdlib, deferred for startup cost

    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kv = " ".join(f"{k}={v}" for k, v in fields.items())
    line = f"{ts} {event} {kv}".rstrip() + "\n"
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > _log_max_bytes():
                path.replace(path.with_name(path.name + ".1"))
        except FileNotFoundError:
            pass
        fd = _append_atomic.open_append_atomic(path, create=True, exclusive=False, mode=0o666)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except OSError as exc:
        debug(f"log_event failed (non-fatal): {exc}")


#: The generation root's env override and default, DUPLICATED FROM
#: ``nexus.install_layout`` by necessity: this hook runs under a bare python3
#: (whatever ``_interpreter.reexec_if_needed()`` resolved for the lockstep
#: hook that spawned it -- the generation python, else python3.13 / python3.12
#: by name, else bare) and cannot import the conexus package -- the same
#: constraint that already
#: forces ``uv_receipt_present`` to be inline rather than shared.
#:
#: Duplication that cannot be removed can still be PINNED.
#: ``TestInlineLayoutKnowledgeMatchesThePackage`` runs in the normal test
#: interpreter, imports both halves, and fails if they drift. Without that, the
#: hook would eventually look for the layout somewhere it is not -- and the
#: symptom would be this exact bug again: a silent no-op.
TOOLS_DIR_ENV = "NX_TOOLS_DIR"
_DEFAULT_TOOLS_SUBPATH = (".local", "share", "nexus", "tools")


def default_tools_dir() -> Path:
    """The generation root, honouring the env override."""
    override = os.environ.get(TOOLS_DIR_ENV)
    if override:
        return Path(override)
    return Path.home().joinpath(*_DEFAULT_TOOLS_SUBPATH)


def generation_install_present() -> bool:
    """True iff this box has a working side-by-side generation install.

    ``<tools>/current`` must resolve to a real directory. A dangling pointer is
    NOT a managed install: fail-safe to False, matching
    ``uv_receipt_present``'s posture, so a broken layout is never something the
    hook tries to upgrade through.
    """
    try:
        current = default_tools_dir() / "current"
        # Windows (nexus-f9bgu.47): the pointer is a FILE naming the generation, since a junction
        # a non-elevated process made is refused by RedirectionGuard (OSError 448 on traversal).
        try:
            with open(current, "rb") as handle:
                lines = handle.read(4096).decode("utf-8").split("\n")
        except (OSError, ValueError):
            lines = []
        if len(lines) >= 3 and lines[0].rstrip("\r") == "nx-pointer 1" and not lines[2].strip():
            target = lines[1].rstrip("\r")
            return os.path.isabs(target) and os.path.isdir(target)
        return current.is_dir()
    except OSError as exc:  # unreadable HOME, permissions, an untrusted junction (448)
        debug(f"generation probe failed: {exc}")
        return False


def uv_receipt_present() -> bool:
    """True iff conexus was installed via ``uv tool`` (receipt present).

    Self-contained uv-receipt check. This used to mirror
    ``init.py:_uv_receipt_path``, but that helper was removed in RDR-174 P1.3
    (the embedder-picker extra-add path it served is gone); this is now the sole
    instance. Intentionally NOT imported from nexus.commands.init (the bare hook
    interpreter cannot import the conexus package) and NOT extracted to a shared
    nexus/ helper (the two consumers run in different interpreters: the package
    vs this bare hook).

    Absence of the receipt means a dev/editable tree (or no uv): SKIP, so we
    never clobber a developer checkout. All edge cases fail-safe to False.
    """
    uv = which_off_cwd("uv")
    if uv is None:
        return False
    try:
        out = subprocess.run(
            [uv, "tool", "dir"],
            # uv prints the directory as UTF-8 on every platform (nexus-ikoqj).
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        debug(f"`uv tool dir` failed: {exc}")
        return False
    receipt = Path(out.stdout.strip()) / "conexus" / "uv-receipt.toml"
    return receipt.is_file()


#: Seconds ``nx --version`` may take.
_NX_VERSION_TIMEOUT_S = 15


def installed_nx_version() -> str | None:
    """Return the installed CLI version parsed from ``nx --version``.

    ``nx --version`` prints e.g. ``nx, version 5.7.0``. Returns None when nx
    is absent or the output cannot be parsed.
    """
    nx = resolve_nx()
    if nx is None:
        return None
    try:
        out = _run_tree.run([nx, "--version"], timeout=_NX_VERSION_TIMEOUT_S)
    except (subprocess.SubprocessError, OSError) as exc:
        debug(f"`nx --version` failed: {exc}")
        return None
    if out.returncode != 0:
        debug(f"`nx --version` exited {out.returncode}")
        return None
    m = _VERSION_RE.search(out.stdout)
    return m.group(1) if m else None


def _version_core(version: str) -> tuple[int, ...] | None:
    """Parse the leading dotted-numeric core into a comparable tuple.

    "5.7.0" -> (5, 7, 0). Returns None when no numeric core is present.
    Used for ordering only; pre-release suffixes are ignored (see _VERSION_RE).
    """
    m = re.match(r"(\d+(?:\.\d+)*)", version.strip())
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


def satisfies(installed: str | None, target: str) -> bool:
    """True when the installed CLI is at least the target plugin version.

    Lockstep cares only that the CLI is not OLDER than the plugin (an older
    CLI lacks migrations/features the plugin expects). A CLI that equals or
    exceeds the target is in lockstep. This also breaks the downgrade loop:
    if the plugin ref is pinned back below the installed CLI, `uv tool
    upgrade` cannot reach the older target, so a strict-equality confirm
    would never write the marker and the nudge would fire forever. With a
    >= check the action records lockstep and goes quiet.
    """
    if installed is None:
        return False
    inst, tgt = _version_core(installed), _version_core(target)
    if inst is None or tgt is None:
        return installed == target  # conservative fallback
    return inst >= tgt


#: Standard output of the last :func:`run_cmd` that exited 0 (empty after a failure), so the caller
#: can read a line the command printed. Only ``nx self install``'s PDF line is read from it.
_last_stdout: str = ""

#: The start of the line `nx self install` prints when it builds without PDF support because this
#: Windows machine cannot load the stack (nexus-vyy65; src/nexus/pdf_stack.py, drop_pdf_on_runtime_gap).
_PDF_SLIM_PREFIXES: tuple[str, ...] = ("PDF support will not be installed", "PDF support will NOT be installed")


def pdf_slim_line(stdout: str) -> str | None:
    """The slim-build line in *stdout*, or None."""
    for line in stdout.splitlines():
        if line.strip().startswith(_PDF_SLIM_PREFIXES):
            return line.strip()
    return None


def run_cmd(cmd: list[str], timeout: int = 300) -> bool:
    """Run a command; return True on exit 0, False otherwise. Never raises.

    ``cmd[0]`` is resolved off the cwd and spawned by absolute path: ``nx`` by
    the launcher's lookup (:func:`resolve_nx`), anything else on PATH alone. A
    name that does not resolve is a failed command, never a cwd lookup."""
    global _last_stdout
    _last_stdout = ""
    exe = resolve_nx() if cmd[0] == "nx" else which_off_cwd(cmd[0])
    if exe is None:
        debug(f"{cmd[0]} not found")
        return False
    try:
        # nexus-75w5d: the bounded synchronous nx upgrade fallback is as unattended as the detached one.
        env = {**os.environ, UNATTENDED_ENV: "1"} if cmd[0] == "nx" and cmd[1:2] == ["upgrade"] else None
        result = subprocess.run(
            # exe is nx, uv or git: all write UTF-8 on every platform (nexus-ikoqj).
            [exe, *cmd[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env,
        )
        if DEBUG and result.stdout:
            debug(f"{cmd[0]} stdout: {result.stdout[:500]}")
        if result.returncode != 0:
            debug(f"{' '.join(cmd)} exited {result.returncode}: {result.stderr[-500:]}")
            return False
        _last_stdout = result.stdout or ""
        return True
    except (subprocess.SubprocessError, OSError) as exc:
        debug(f"{' '.join(cmd)} raised: {exc}")
        return False


def upgrade_log_path() -> Path:
    """``<config>/logs/lockstep-upgrade.log``: the detached ``nx upgrade``'s stderr.

    Its own file rather than ``upgrade-auto-child.log``: that one is rotated by
    ``nexus.hooks.upgrade_auto`` when ITS child starts, and two writers rotating
    one file lose lines. The config dir is the one the CLI uses
    (:func:`_endpoint_resolve.default_config_dir`)."""
    return _endpoint_resolve.default_config_dir() / "logs" / "lockstep-upgrade.log"


def _open_upgrade_log() -> IO[bytes] | None:
    """Open :func:`upgrade_log_path` for append (rotating at 1 MiB); None when it
    cannot be opened, so a log problem never stops the upgrade."""
    try:
        path = upgrade_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size >= _UPGRADE_LOG_MAX_BYTES:
                os.replace(path, path.with_name(path.name + ".1"))
        except FileNotFoundError:
            pass
        return path.open("ab")
    except (OSError, RuntimeError):
        return None


#: The filesystem root (the current drive's root on Windows): where a detached
#: child starts, by the nexus-x3m8e rule (``nexus/util/stable_cwd.py``; this file
#: cannot import nexus). A session's cwd is often a disposable worktree, and a
#: child that outlives it would fail every ``os.getcwd()`` once it is deleted.
_STABLE_CWD: str = os.path.abspath(os.sep)

#: How the last :func:`start_background_upgrade` call ended: ``running`` (the
#: child outlived the start window) or ``finished`` (it exited 0 inside it).
_last_start_state: str = ""


def _stable_child_env(env: dict[str, str]) -> dict[str, str]:
    """*env* for a child started in :data:`_STABLE_CWD`: a relative
    ``NEXUS_CONFIG_DIR`` made absolute while this cwd still names it, and
    ``NEXUS_REPO_ROOT`` set to this cwd (``config.load_config`` reads it where
    it used to read the cwd), unless already set or the cwd is gone."""
    out = dict(env)
    raw = out.get("NEXUS_CONFIG_DIR", "").strip()
    if raw and not os.path.isabs(raw):
        try:
            out["NEXUS_CONFIG_DIR"] = os.path.abspath(raw)
        except OSError:
            pass
    if not out.get("NEXUS_REPO_ROOT"):
        try:
            out["NEXUS_REPO_ROOT"] = os.getcwd()
        except OSError:
            pass
    return out


def _popen_detached(argv: list[str], env: dict[str, str], stderr: IO[bytes] | int) -> subprocess.Popen:
    """Popen *argv* outside this action's session (POSIX) or process group and
    job (Windows). Raises OSError when no attempt could start it."""
    # Binary pipes only (null device and a file), so there is no text decoding
    # to name an encoding for. The kwargs are spelled out at each call: the
    # subprocess-encoding census refuses a Popen it cannot read.
    if not _IS_WINDOWS:
        return subprocess.Popen(  # noqa: S603 -- argv list, resolved binary, no shell
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
            close_fds=True, env=env, start_new_session=True, cwd=_STABLE_CWD,
        )
    base = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(  # noqa: S603
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
            close_fds=True, env=env, creationflags=base | _CREATE_BREAKAWAY_FROM_JOB, cwd=_STABLE_CWD,
        )
    except OSError:
        # A job that forbids breakaway refuses the flag; start without it.
        return subprocess.Popen(  # noqa: S603
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
            close_fds=True, env=env, creationflags=base, cwd=_STABLE_CWD,
        )


#: Marks a child nx upgrade as UNATTENDED (nexus-75w5d). The plain nx upgrade this action starts has
#: no --auto flag and binds no deadline, so without it the child would walk a managed catalog once per
#: version drift per box. ``nexus.util.upgrade_auto_lock.UNATTENDED_ENV`` is the same string; this script
#: imports nothing from ``nexus``, so a test keeps the two equal.
UNATTENDED_ENV = "NX_UPGRADE_UNATTENDED"


def start_background_upgrade() -> subprocess.Popen | None:
    """Start plain ``nx upgrade`` DETACHED; return the child, or None when it did not start.

    The caller waits on the returned ``Popen`` (nexus-rcngf): the action confirms the marker
    itself when the child exits 0.

    nexus-qytet: step 3b used to wait on ``nx upgrade`` under a 120 s timeout.
    An upgrade-time rebuild (about 0.8 GB) does not fit, and the timeout KILLED
    it mid-build; only the next SessionStart's detached ``nx upgrade --auto``
    retried it, from scratch.

    The child is PLAIN ``nx upgrade``, not ``--auto`` (which the SessionStart
    hook runs): ``--auto`` skips plugin convergence, the generated-agent and
    hooks refresh, the repos.json migration, the dimension advisory and the
    engine install, and this action is where those run (not beads PRIME: the
    child's unattended marker makes ``nx upgrade`` skip that file). The
    child gets a session of its own, stdin and stdout on the null device and
    stderr appended to :func:`upgrade_log_path`. It starts in the filesystem
    root with ``NEXUS_REPO_ROOT`` naming this process's cwd (nexus-x3m8e: a
    child that outlives a deleted worktree cwd would fail; the old synchronous
    run was short-lived and kept the cwd). The fresh install's ``bin`` leads its
    ``PATH``, so a box whose application ``PATH`` lacks the install does not run
    the child's own ``nx`` subcommands from an older tree.

    "Started" is checked: the child is waited on for
    :data:`_UPGRADE_START_WAIT_S`, and one that has exited NONZERO by then (it
    rejected the invocation, or crashed on import) is not started. A child that
    exited 0 inside the window already finished, which counts (``wait()`` on it
    returns 0 at once). None on a missing ``nx``, a Popen ``OSError`` or an
    immediate nonzero exit: the caller falls back to the bounded synchronous run.
    """
    nx = resolve_nx()
    if nx is None:
        debug("nx not found; cannot start a detached upgrade")
        return None
    global _last_start_state
    _last_start_state = ""
    env = _stable_child_env(dict(os.environ))
    env["PATH"] = os.path.dirname(nx) + os.pathsep + env.get("PATH", "")
    env[UNATTENDED_ENV] = "1"
    log = _open_upgrade_log()
    try:
        try:
            proc = _popen_detached([nx, "upgrade"], env, log if log is not None else subprocess.DEVNULL)
        except OSError as exc:
            debug(f"detached nx upgrade could not start: {exc}")
            return None
    finally:
        if log is not None:
            log.close()  # the child holds its own descriptor
    try:
        rc = proc.wait(timeout=_UPGRADE_START_WAIT_S)
    except subprocess.TimeoutExpired:
        _last_start_state = "running"
        return proc  # still running: an upgrade in progress
    if rc != 0:
        debug(f"detached nx upgrade exited {rc} at once; not started (see {upgrade_log_path()})")
        return None
    _last_start_state = "finished"
    return proc


#: What this action writes into the marker before it spawns the detached ``nx upgrade`` (nexus-rcngf), and what
#: that child leaves when it loses the upgrade lock (exit 75, nexus-emiky): the binary is current and the rest of
#: the upgrade is owed. Not a version. Copy of
#: ``nexus.lockstep_marker.UPGRADE_RETRY_MARKER``; a test keeps the copies equal.
UPGRADE_RETRY_MARKER = "retry-nx-upgrade"


def read_marker() -> str | None:
    """The marker's text, or None when it is absent, empty or unreadable."""
    try:
        return marker_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def write_marker(version: str) -> None:
    """Record *version* as the confirmed-in-lockstep CLI version."""
    path = marker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(version, encoding="utf-8")
    debug(f"wrote marker {path} = {version}")


def try_write_marker(text: str) -> None:
    """:func:`write_marker`, but an unwritable marker is logged and not raised: the callers are the
    retry-sentinel moves (nexus-emiky), which must not stop the upgrade they accompany."""
    try:
        write_marker(text)
    except OSError as exc:
        debug(f"marker could not be written: {exc}")


def settle_marker_if_owed(version: str) -> bool:
    """Compare-and-swap: write *version* only while the marker still holds
    :data:`UPGRADE_RETRY_MARKER`. A sibling action, or the CLI's own
    ``settle_upgrade_retry``, may have written a version since; that stays. True when written."""
    if read_marker() != UPGRADE_RETRY_MARKER:
        return False
    try:
        write_marker(version)
    except OSError as exc:
        debug(f"marker could not be written: {exc}")
        return False
    return True


#: The upgrade lock's file name in the config dir, and the pause before a first "held" is believed.
#: COPIES of ``nexus.util.upgrade_auto_lock.LOCK_NAME`` and ``_PROBE_RETRY_DELAY_S`` (this script
#: imports nothing from ``nexus``); ``TestUpgradeLockProbeCopy`` keeps them, and the probe, equal.
_UPGRADE_LOCK_NAME = "upgrade-auto.lock"
_PROBE_RETRY_DELAY_S = 0.05


def _lock_is_held_once(path: Path) -> bool:
    """One non-blocking try at the lock; the lock is dropped again at once.

    Copy of ``acquire_auto_lock`` + ``nexus._locking.lock_fd(blocking=False)``: ``flock`` on POSIX,
    ``msvcrt.locking`` (byte 0, ``LK_NBLCK``) on Windows, where any failure to lock reads as held.
    Fails open (False) on anything else, so a lock problem never stops the upgrade."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        if _IS_WINDOWS:
            import msvcrt  # noqa: PLC0415 -- Windows only

            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            return False
        import fcntl  # noqa: PLC0415 -- POSIX only

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _upgrade_lock_path() -> Path:
    """COPY of ``nexus.util.upgrade_auto_lock.lock_path()`` with no argument (pinned by test)."""
    override = os.environ.get("NEXUS_CONFIG_DIR", "").strip()
    return (Path(override) if override else Path.home() / ".config" / "nexus") / _UPGRADE_LOCK_NAME


#: How long the action waits for a running upgrade to release the lock before it gives up for this session. The
#: session's own `nx upgrade --auto` (the upgrade-auto hook runs first) holds the lock while it works, so a single
#: probe would let the owed work slip a session at a time; a bounded wait lets a short --auto finish first.
LOCK_WAIT_S: float = 120.0
_LOCK_POLL_S: float = 2.0


def wait_for_upgrade_lock(wait_s: float | None = None, poll_s: float | None = None) -> bool:
    """True when the upgrade lock is free now or frees within *wait_s* (default :data:`LOCK_WAIT_S`, read at call
    time); False when a holder kept it throughout."""
    wait_s = LOCK_WAIT_S if wait_s is None else wait_s
    poll_s = _LOCK_POLL_S if poll_s is None else poll_s
    deadline = time.monotonic() + wait_s
    while upgrade_lock_held():
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)
    return True


def upgrade_lock_held() -> bool:
    """True when a live process holds the upgrade lock (``<config>/upgrade-auto.lock``), i.e. an
    ``nx upgrade`` is in flight. Copy of ``nexus.util.upgrade_auto_lock.auto_lock_held``: a first
    "held" is tried once more after a short pause, so a concurrent probe's instant grab does not read
    as a holder. The path is the CLI's own rule (``upgrade_auto_lock._config_dir``): ``NEXUS_CONFIG_DIR``,
    else ``~/.config/nexus``, and not ``NX_CONFIG_DIR``, which the marker honours but the lock does not."""
    path = _upgrade_lock_path()
    for attempt in range(2):
        if not _lock_is_held_once(path):
            return False
        if attempt == 0:
            time.sleep(_PROBE_RETRY_DELAY_S)
    return True


#: After this many consecutive failed ``nx upgrade`` exits for one target the action stops spawning one.
_MAX_CONSECUTIVE_FAILURES = 3


def failures_path() -> Path:
    """The failure counter, beside the marker (so ``NX_LOCKSTEP_MARKER`` moves both)."""
    marker = marker_path()
    return marker.with_name(marker.name + ".failures")


def read_failures(target: str) -> int:
    """Consecutive failed upgrade exits recorded for *target*; 0 for another target (a new plugin
    starts again), a missing or unreadable file."""
    try:
        parts = failures_path().read_text(encoding="utf-8").split()
    except OSError:
        return 0
    if len(parts) != 2 or parts[0] != target or not parts[1].isdigit():
        return 0
    return int(parts[1])


def record_failure(target: str) -> int:
    """Count one more failed upgrade exit for *target*; returns the new count. Best effort."""
    count = read_failures(target) + 1
    try:
        path = failures_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{target} {count}", encoding="utf-8")
    except OSError as exc:
        debug(f"failure count could not be written: {exc}")
    return count


def clear_failures() -> None:
    """A successful upgrade exit ends the run of failures."""
    try:
        failures_path().unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        debug(f"failure count could not be cleared: {exc}")


#: The remedy logged when the action stops spawning after repeated failures.
_FAILURES_REMEDY = "run `nx upgrade` interactively to see the error"


def _run_nx_upgrade_for_ref_drift(timeout: int) -> None:
    """The nexus-konsk ref-drift-only branch's sole action: run
    ``nx upgrade`` and log what its own plugin-lockstep step reported
    (``nexus.plugin_lockstep.render``'s own text), never a hard
    success/failure signal back to the caller -- ``nx upgrade``'s own
    philosophy is that a failed plugin reinstall never fails ``nx
    upgrade`` itself (the reason is printed instead), so this is a
    durable record of the outcome, not a gate. No CLI binary upgrade and
    no marker write: ref drift is not a CLI-version fact.

    Synchronous under :data:`_NX_UPGRADE_TIMEOUT` (120 s) on purpose: it runs
    plugin convergence and parses three markers out of the output, which a
    detached child cannot give it. KNOWN GAP (nexus-qytet): an upgrade-time
    carry or installer rebuild that is owed at that moment is cut off by the
    cap and retried by the next SessionStart's ``nx upgrade --auto``."""
    nx = resolve_nx()
    try:
        if nx is None:
            raise FileNotFoundError("nx not found")
        result = subprocess.run(
            [nx, "upgrade"], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env={**os.environ, UNATTENDED_ENV: "1"},  # nexus-75w5d: unattended, like the detached run
        )
    except (subprocess.SubprocessError, OSError) as exc:
        debug(f"nx upgrade raised for ref-drift reinstall: {exc}")
        log_event(
            "ref_drift_upgrade_result", outcome="nx_upgrade_raised",
            error=str(exc)[:200], remedy=_REF_DRIFT_REMEDY,
        )
        return
    text = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        debug(f"nx upgrade exited {result.returncode} for ref-drift reinstall")
        log_event(
            "ref_drift_upgrade_result", outcome="nx_upgrade_exit_nonzero",
            rc=str(result.returncode), remedy=_REF_DRIFT_REMEDY,
        )
        return
    # Text markers from nexus.plugin_lockstep.render's own case statement
    # (`ref_moved` / `ref_check_failed`) -- best-effort parse of what `nx
    # upgrade` printed, not a second source of truth.
    if "picked up a plugin-only release" in text:
        log_event("ref_drift_upgrade_result", outcome="ref_moved")
    elif "reinstall failed" in text:
        log_event(
            "ref_drift_upgrade_result", outcome="ref_check_failed",
            remedy=_REF_DRIFT_REMEDY,
        )
    else:
        log_event("ref_drift_upgrade_result", outcome="ran_no_drift_confirmed")


def main(argv: list[str]) -> None:
    """Perform the gated, ordered, confirmed upgrade. Always fail-safe."""
    try:
        if len(argv) < 2 or not argv[1].strip():
            debug("no target version argument; nothing to do")
            return
        target = argv[1].strip()
        ref_drift_only = target == _REF_DRIFT_SENTINEL

        # 1. Editable gate first: never touch a dev/editable tree.
        # GATE 1, nexus-utpuw.15. This used to be `uv_receipt_present()` alone,
        # which is False FOREVER under the generation layout -- so the whole
        # auto-upgrade no-opped silently: no error, no nudge-loop escape, the
        # marker stayed stale and the hook re-nudged forever while this did
        # nothing.
        #
        # Both shapes are managed installs. A box that has not migrated is
        # still upgradable through uv, and .7 leaves boxes in that state
        # deliberately until the legacy tree has zero holders.
        generation = generation_install_present()
        if not generation and not uv_receipt_present():
            debug("no generation layout and no uv-tool receipt (dev tree); skipping")
            # nexus-emiky: a retry sentinel left by an earlier managed install must not nudge a dev box at
            # every session start for work this action will never do. The target is not a version for the
            # ref-drift dispatch, which has no claim on the marker.
            if not ref_drift_only and read_marker() == UPGRADE_RETRY_MARKER:
                try_write_marker(target)
            return

        if ref_drift_only:
            # nexus-konsk: a same-version plugin-only cut (RDR-197) needs
            # only the plugin-lockstep step inside `nx upgrade`
            # (nexus.plugin_lockstep.converge_plugins's ref-drift check,
            # which refreshes the marketplace over the network and
            # re-confirms before acting) -- never a CLI binary upgrade,
            # since the wheel version is unchanged by construction. Skip
            # gates 2-4 below (all keyed on a CLI version target) entirely.
            #
            # Blast radius: RDR-143 CA-4 accepted that a detached action
            # completes AFTER the current session has already started
            # against the old tree, so this delivers on the NEXT session,
            # not this one -- see dispatch_ref_drift_action's docstring in
            # version_lockstep_hook.py for the full citation. No marker
            # write here: the marker records a confirmed CLI version, and
            # this step moves the plugin, not the CLI (same reasoning as
            # nx upgrade's own plugin-lockstep step, which never writes it
            # either -- see plugin_lockstep.py's module docstring).
            log_event("ref_drift_upgrade_started")
            _run_nx_upgrade_for_ref_drift(_NX_UPGRADE_TIMEOUT)
            return

        # 2. No-op fast path: CLI already at or above target -> record
        #    lockstep and stop (also handles the plugin-downgrade case where
        #    the installed CLI is ahead of the pinned plugin version).
        # nexus-otnvr item 4: capture this ONCE and reuse it as the "before"
        # value for the started-log below — a second installed_nx_version()
        # call here would be a second real `nx --version` subprocess for no
        # behavioral gain, and (test seam note) would consume a second
        # element from callers' scripted installed_versions() sequences.
        before = installed_nx_version()
        # nexus-emiky: the retry sentinel says the binary is current and the `nx upgrade` work is owed (an earlier
        # action wrote it before its child, or a child lost the upgrade lock, exit 75), so the fast path must not
        # write the version over it and stop.
        retry_owed = read_marker() == UPGRADE_RETRY_MARKER
        if satisfies(before, target) and not retry_owed:
            debug(f"nx already satisfies target {target}; writing marker")
            write_marker(target)
            return

        # 3. Two-command safe upgrade, strict order. Stop on first failure
        #    so a failed binary upgrade never proceeds to migrations. LOUD
        #    (nexus-otnvr item 4): this is the actual venv-mutating step —
        #    log it starting, unconditionally, before it can race anything
        #    (an MCP host booting concurrently, another `nx` invocation).
        log_event(
            "lockstep_upgrade_started", target=target, installed=str(before),
        )
        # GATE 3's FIRST command follows the layout. On a generation box
        # `uv tool upgrade conexus` would REBUILD THE LEGACY UV TREE and
        # re-symlink over the nexus-owned shims -- nexus-utpuw.7's accepted
        # risk, fired automatically on every session start. That is why gate 1
        # and gate 3 had to move together: fixing detection alone would have
        # converted a silent no-op into an automated shim clobber, which is
        # strictly worse than the bug.
        #
        # `nx self install` (.14) carries extras forward out of
        # nexus-install.json, which is the property `uv tool upgrade` was
        # chosen for in the first place.
        upgrade_cmd = (
            ["nx", "self", "install"] if generation
            else ["uv", "tool", "upgrade", "conexus"]
        )
        # `nx self install` of a first ~0.8 GB generation gets the long
        # budget; the legacy `uv tool upgrade` keeps the short one.
        step_timeout = _SELF_INSTALL_TIMEOUT if generation else _UV_TIMEOUT
        if satisfies(before, target):
            debug("retry owed and the binary is current; starting the upgrade again without the binary step")
            log_event("lockstep_upgrade_retry", target=target, installed=str(before))
        elif not run_cmd(upgrade_cmd, timeout=step_timeout):
            debug("uv tool upgrade failed; leaving marker as it was for retry")
            log_event("lockstep_upgrade_result", target=target, outcome="uv_upgrade_failed")
            return
        # nexus-vyy65: this build runs detached and its output is shown only under NX_HOOK_DEBUG, so a
        # build that left PDF support out (a Windows machine that cannot load the stack) would be silent.
        # Always log the line it printed.
        slim_line = pdf_slim_line(_last_stdout) if generation else None
        if slim_line is not None:
            log_event("lockstep_pdf_slim", target=target, line=slim_line)
        # 3b. Marker on confirmed work only (nexus-rcngf). The binary is
        #     re-read first: nothing is spawned, and no sentinel written, for a
        #     binary still below the target (a failed step 3a never reaches
        #     the migrations; the same holds when it "succeeded" and did not
        #     move the version).
        after = installed_nx_version()
        if not satisfies(after, target):
            debug("version still below target after upgrade; leaving marker as it was")
            log_event(
                "lockstep_upgrade_result", target=target,
                outcome="version_still_mismatched", installed=str(after),
            )
            return
        # The sentinel goes in BEFORE anything is spawned: from here the
        # `nx upgrade` work is owed, and every failure path (a child that
        # dies, exits nonzero or loses the lock, an exception, this action
        # being killed) leaves it for the next session. In retry mode it is
        # already there.
        if not retry_owed:
            try_write_marker(UPGRADE_RETRY_MARKER)
        # In flight: a live holder of the upgrade lock is an upgrade running
        # now. Spawning another would wait up to PLAIN_WAIT_S for the lock and
        # then run the whole upgrade again. Wait up to LOCK_WAIT_S for it (the
        # session's own --auto usually finishes in that time); if it is still
        # held, leave the marker as it is for the next session.
        if not wait_for_upgrade_lock():
            log_event("lockstep_upgrade_in_flight", target=target, installed=str(after))
            return
        # Bound: a failure that repeats on every attempt is not retried for
        # ever. The sentinel stays, so `nx doctor` still says the work is owed.
        failures = read_failures(target)
        if failures >= _MAX_CONSECUTIVE_FAILURES:
            log_event(
                "lockstep_upgrade_gave_up", target=target, failures=str(failures),
                remedy=_FAILURES_REMEDY, log=str(upgrade_log_path()),
            )
            return
        # 3c. The migrations and any upgrade-time rebuild run DETACHED
        #     (nexus-qytet): this step must not be the timeout that kills a
        #     ~0.8 GB rebuild. "Started" is checked (the child survived its
        #     first seconds); if it cannot be started, fall back to the
        #     bounded synchronous run, as before. The action then waits on its
        #     own child: exit 0 settles the sentinel to the target (compare-
        #     and-swap), anything else leaves it and counts a failure.
        child = start_background_upgrade()
        if child is not None:
            log_event(
                "lockstep_upgrade_background", target=target, state=_last_start_state or "started",
                pid=str(child.pid), log=str(upgrade_log_path()),
            )
            rc = child.wait()
            succeeded, exit_text = rc == 0, str(rc)
        else:
            succeeded, exit_text = run_cmd(["nx", "upgrade"], timeout=_NX_UPGRADE_TIMEOUT), "fallback"
        if not succeeded:
            debug("nx upgrade failed; the sentinel stays for retry")
            count = record_failure(target)
            log_event(
                "lockstep_upgrade_result", target=target, outcome="nx_upgrade_failed",
                failures=str(count), exit=exit_text,
            )
            return
        clear_failures()
        if child is not None:
            settled = settle_marker_if_owed(target)
        else:
            write_marker(target)
            settled = True
        log_event(
            "lockstep_upgrade_result", target=target, outcome="success",
            installed=str(after), upgrade="detached" if child is not None else "finished",
            marker="version" if settled else "kept",
        )
    except Exception as exc:  # noqa: BLE001 - detached action must never raise
        debug(f"swallowed unexpected error: {exc}")


if __name__ == "__main__":
    main(sys.argv)
    sys.exit(0)
