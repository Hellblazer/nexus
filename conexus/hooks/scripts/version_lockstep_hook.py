#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# PEP 723 metadata: `uv run` reads the interpreter floor from here, so no shell-
# special `>=` has to ride in hooks.json argv (nexus-efk2h). This script refuses
# Python 3.11 and older below.
# /// script
# requires-python = ">=3.12"
# ///
"""RDR-143 SessionStart hook: plugin<->CLI version lockstep (Shape B).

The blocking, stdlib-only SessionStart entry point. It detects skew
between the installed plugin version (the marketplace surface) and the
last-confirmed CLI version (a per-user marker; a missing or stale marker
falls back to the CLI's own ``nx --version``, nexus-ehg1y), and when they
diverge it
(a) emits an additionalContext nudge so the in-session model knows an
upgrade is in flight, and (b) dispatches a DETACHED action that performs
the extras-preserving two-command upgrade. The hook returns immediately
and NEVER wedges synchronous SessionStart (CA-4), NEVER writes the marker
(the action owns that: it writes the retry sentinel before it spawns the
detached upgrade and the version when it has seen that child exit 0, so it
confirms the marker itself and needs nothing from the CLI, nexus-rcngf), and NEVER raises
(fail-safe exit 0).

nexus-konsk (P0, 2026-09-11): a same-version plugin-only cut (RDR-197)
never moves plugin.json's ``version`` field, so the skew check above can
never see it -- ``plugin-v7.41.0-1`` shipped to nobody automatically this
way (measured; see RDR-197's Validation section). RDR-197's original CA-2
("the lockstep hook stays silent on a plugin-cut install") is REVISED by
this fix: the hook now ALSO checks, with no network, whether each
installed plugin's registry ``gitCommitSha`` still matches what the local
marketplace clone's pinned ``source.ref`` resolves to (plain
``git rev-parse <ref>^{commit}`` plumbing -- no
``claude plugin marketplace update`` fetch, so a not-yet-refreshed clone
is a false negative here, never a false positive; the DEFINITIVE check,
which does refresh over the network, is
``nexus.plugin_lockstep.converge_plugins``'s own ref-drift step, run
inside the ``nx upgrade`` this dispatches). A mismatch gets the same
treatment as a version mismatch: one nudge line naming the drift, plus a
detached dispatch -- see ``detect_ref_drift`` and
``dispatch_ref_drift_action``.

nexus-konsk (fix round 2, 2026-09-11): two follow-on fixes.

(1) The ref-drift dispatch now converges the way the version-mismatch
path does: ``write_ref_drift_marker`` records, per plugin, the target
sha of the last-DISPATCHED drift (mirrors ``write_marker``'s shape and
override convention, but keyed per plugin and written on every dispatch
ATTEMPT rather than on confirmed success only -- see its docstring for
why). ``main`` compares each detected drift against this marker before
dispatching: a plugin whose target sha already matches the marker's
recorded attempt is NOT re-dispatched -- the underlying reinstall may
still be failing every session for a persistent reason (network,
permissions, a `claude` CLI error), but this hook fires `nx upgrade`
for that EXACT drift at most once, not on every SessionStart. The
schedule this bounds retries to is real events, not a wall-clock
interval: a further genuine ref move (a new plugin-only cut) changes
the target sha and is a fresh, distinct drift the marker has never
seen, so it dispatches again -- no new interval constant is introduced.
A confirmed SUCCESS needs no separate convergence signal: a real
reinstall updates ``installed_plugins.json``'s own ``gitCommitSha``, so
the next session's ``detect_ref_drift`` already reports no drift for
that plugin on its own (identical convergence shape to the CLI-version
path's ``nx --version`` reflecting reality). The action's own
``ref_drift_upgrade_result`` log line (version_lockstep_action.py)
carries a ``remedy=`` field on every failure outcome -- since dispatch
now fires at most once per distinct drift, that log line is itself
"logged once with the remedy", not repeated every session.

(2) ``detect_ref_drift``'s ``git rev-parse`` calls now share ONE 2s
wall-clock budget across every plugin checked, not 2s per plugin --
see ``_GIT_TIMEOUT_S``'s updated docstring. A budget miss skips the
remaining plugin(s) for that session (a named, debug-logged skip, not
a raise, not a partial/garbled result) and detection simply reports
whatever it resolved before the budget ran out.

Stdlib-only: this runs under whichever interpreter
``_interpreter.reexec_if_needed()`` resolves -- the same order the retired
``_run_python_hook.sh`` launcher used to walk, now performed in Python
before this module imports anything past stdlib (see ``_interpreter.py``).
Since nexus-4ti7e that is the installed generation's python when one
exists, but a ``uv tool install conexus`` deployment or a box with no
generation still gets a bare python that cannot import the ``conexus``
package, so the hook stays stdlib-only (same constraint as
``t2_prefix_scan.py`` / ``preflight.py``) -- the ref-drift functions below
duplicate ``nexus.plugin_lockstep``'s registry/marketplace readers rather
than importing them, the same trade this file already made for the
version check.
"""
from __future__ import annotations

# nexus-ec37o: a repository's settings env reaches every hook. OpenSSL reads OPENSSL_CONF when it initialises (any import of
# hashlib, ssl, http.client or urllib.request starts it; a configuration can load an engine or provider, which is code) and
# ssl opens the file SSLKEYLOGFILE names. Both are dropped here, before any import beyond os and sys
# (tests/test_ec37o_hook_openssl_env.py reads the first statements of every script hooks.json launches).
import os
import sys

for _openssl_name in ("SSLKEYLOGFILE", "OPENSSL_CONF"):
    os.environ.pop(_openssl_name, None)
del _openssl_name


# RDR-215 nexus-q02nx.21: hooks.json now launches this script with a bare
# `python3`, so PATH decides the interpreter. Put back the resolution
# `_run_python_hook.sh` used to perform, before anything that needs 3.12
# or `nexus` is imported. See _interpreter.py for what is at stake.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _cli_lookup  # noqa: E402 -- must follow the sys.path insert
import _exec_path  # noqa: E402 -- must follow the sys.path insert
import _interpreter  # noqa: E402 -- must follow the sys.path insert
import _run_tree  # noqa: E402 -- must follow the sys.path insert

_interpreter.reexec_if_needed()

if sys.version_info < (3, 12):
    sys.stderr.write(
        f"ERROR: conexus plugin hook requires Python 3.12+, got {sys.version.split()[0]}\n"
        f"  Resolved: {sys.executable}\n"
        f"  Install: brew install python@3.13 (macOS) | apt install python3.12 (Ubuntu) | uv python install 3.12\n"
    )
    sys.exit(1)

import json
import os
import re
import subprocess
import time
from pathlib import Path

import _endpoint_resolve  # noqa: E402 -- stdlib-only; sys.path set above

DEBUG = os.environ.get("NX_HOOK_DEBUG", "0") == "1"

# Detached action script lives beside this hook. Launched with
# sys.executable directly, not a fresh interpreter-resolution pass: by the
# time dispatch_action/dispatch_ref_drift_action run, _interpreter.reexec_
# if_needed() has already resolved this process's interpreter (module
# scope, above) and the >=3.12 guard right after it has already passed --
# so sys.executable is guaranteed to be a working, already-verified >=3.12
# python here, the same one _run_python_hook.sh would have picked, without
# a second bash process or a second round of probes. The action needs
# nothing more: it is stdlib-only itself (no `nexus` import).
_SCRIPTS_DIR = Path(__file__).resolve().parent
_ACTION = _SCRIPTS_DIR / "version_lockstep_action.py"

#: Used only when marketplace.json cannot be located/read (see
#: ``known_plugins`` below) -- the set this hook ships with as of this
#: file's own last edit. Never a silent skip: a fallback is always
#: ``debug()``-logged, so a stale fallback disagreeing with a live
#: marketplace.json is discoverable (NX_HOOK_DEBUG=1), never swallowed.
_FALLBACK_PLUGINS: tuple[str, ...] = ("conexus", "sn", "conexus-tool-spill", "conexus-prose-edit")
#: Same env-var names as ``nexus.plugin_lockstep`` (its ``REGISTRY_ENV`` /
#: ``MARKETPLACES_ENV``) so this hook's no-network probe and ``nx
#: upgrade``'s own network-refreshed confirm read the identical files, and
#: so the suite's one ``_isolate_plugin_registry`` autouse fixture
#: isolates both at once.
_REGISTRY_ENV = "NX_PLUGIN_REGISTRY"
_MARKETPLACES_ENV = "NX_PLUGIN_MARKETPLACES"
#: nexus-konsk fix round 2: a SHARED wall-clock budget for ALL
#: ``git rev-parse`` calls inside one ``detect_ref_drift()`` run, not a
#: per-call timeout -- with N plugins each getting its own 2s, the
#: worst case grew linearly with the plugin count (measured 4s for
#: today's 2 plugins, T2 nexus/fix-check-nexus-konsk-followup-2026-09-11
#: item 7) and would eventually exceed hooks.json's 5s SessionStart
#: budget on a third plugin. ``detect_ref_drift`` computes one deadline
#: at ``time.monotonic() + _GIT_TIMEOUT_S`` and passes the REMAINING
#: time to each ``_resolve_ref_sha`` call; once the budget is spent the
#: rest of the plugins are skipped for this session (a named,
#: debug-logged skip -- never a raise, never a stall past the budget).
#: Plain local-clone plumbing, no network -- measured well under 50ms
#: typical for a one-or-two-plugin check, so this is a defensive cap
#: against a pathological hang, not the expected cost.
_GIT_TIMEOUT_S = 2
#: The sentinel ``dispatch_ref_drift_action`` passes instead of a CLI
#: version -- ``version_lockstep_action.py`` carries the identical
#: literal under the same name;
#: ``tests/hooks/test_version_lockstep_hook.py::
#: TestRefDriftSentinelMatchesAction`` pins the two together so they
#: cannot drift apart silently.
_REF_DRIFT_SENTINEL = "__ref_drift__"


def debug(msg: str) -> None:
    """Print a debug line to stderr when NX_HOOK_DEBUG=1."""
    if DEBUG:
        print(f"[version-lockstep-hook] {msg}", file=sys.stderr)


def marker_path() -> Path:
    """Per-user marker recording the last CLI version confirmed in lockstep.

    Lives in the nexus config dir (``NEXUS_CONFIG_DIR``, else
    ``~/.config/nexus/``, resolved as the CLI does through
    ``_endpoint_resolve.default_config_dir``, nexus-f9bgu) so it survives
    ``/plugin update`` (CLAUDE_PLUGIN_ROOT is replaced wholesale on update).
    ``NX_LOCKSTEP_MARKER`` overrides the location for tests.
    """
    override = os.environ.get("NX_LOCKSTEP_MARKER")
    if override:
        return Path(override)
    return _endpoint_resolve.default_config_dir() / "cli_lockstep_marker"


def read_plugin_version() -> str | None:
    """Read the plugin version from ``${CLAUDE_PLUGIN_ROOT}/.claude-plugin/plugin.json``.

    Returns None on any failure (missing env, missing file, malformed JSON,
    absent ``version`` key). The hook must never fail.
    """
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if not root:
        debug("CLAUDE_PLUGIN_ROOT unset")
        return None
    try:
        data = json.loads((Path(root) / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        version = data.get("version")
        return version if isinstance(version, str) and version else None
    except (OSError, ValueError) as exc:
        debug(f"could not read plugin.json: {exc}")
        return None


def _marketplace_json_path() -> Path | None:
    """The marketplace.json that lists the plugin set this process's
    plugin (``CLAUDE_PLUGIN_ROOT``, read by :func:`read_plugin_version`
    above) was installed from. Two install shapes, tried in this order:

    - A dev checkout or a plugin loaded straight from a clone:
      ``CLAUDE_PLUGIN_ROOT`` is ``<clone_root>/<plugin-subdir>``, so its
      PARENT is the clone root and carries
      ``.claude-plugin/marketplace.json``.
    - A marketplace install: ``CLAUDE_PLUGIN_ROOT`` is the versioned
      cache copy, ``<plugins>/cache/<marketplace>/<plugin>/<version>``,
      whose parent holds only version directories. The marketplace's own
      clone is elsewhere, at the ``installLocation``
      ``known_marketplaces.json`` records for ``<marketplace>``
      (:func:`_marketplace_install_location`, the lookup the pinned-ref
      check below already uses).

    Until nexus-gdllu only the first shape was tried, so every installed
    plugin read a path that does not exist and fell back to
    :data:`_FALLBACK_PLUGINS` on every session start (seen on a Windows
    guest, 2026-10-13; the layout is the same on every platform).

    Returns the first candidate that exists; when none does, the last
    one tried, so the fallback notice names where it looked. ``None``
    when ``CLAUDE_PLUGIN_ROOT`` is unset -- :func:`read_plugin_version`
    already returns ``None`` in that case too, so this hook has nothing
    to look a plugin set up for regardless.
    """
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if not root:
        return None
    plugin_root = Path(root)
    beside = plugin_root.parent / ".claude-plugin" / "marketplace.json"
    if beside.is_file():
        return beside
    parents = plugin_root.parents
    if len(parents) >= 3 and parents[2].name == "cache":
        location = _marketplace_install_location(parents[1].name)
        if location is not None:
            return location / ".claude-plugin" / "marketplace.json"
    return beside


def _warn_fallback(reason: str) -> None:
    """Unconditional one-line notice on the marketplace.json fallback
    path, printed to STDERR regardless of ``NX_HOOK_DEBUG``.

    Follow-up (code review, 2026-09-27): this module's fallback used to
    be reachable ONLY through :func:`debug`, which prints nothing unless
    ``NX_HOOK_DEBUG=1`` (off by default) -- so by default the fallback
    WAS the silent-skip failure this whole derivation exists to catch,
    in the exact SessionStart surface meant to catch drift every
    session. SessionStart's own stdout carries the additionalContext
    JSON payload (see :func:`main`) and must stay clean; stderr is safe
    -- the harness does not read it, and it is where :func:`debug`'s own
    output already goes.
    """
    print(f"[version-lockstep-hook] falling back to built-in plugin set "
          f"{_FALLBACK_PLUGINS}: {reason}", file=sys.stderr)


def known_plugins() -> tuple[str, ...]:
    """Plugin short names ``.claude-plugin/marketplace.json`` currently
    lists, read from the clone next to ``CLAUDE_PLUGIN_ROOT`` (see
    :func:`_marketplace_json_path`) -- the ONE thing
    ``nexus.plugin_lockstep`` (which this file cannot import; stdlib-only,
    see the module docstring) also derives from, via
    ``nexus.plugin_registry``. Both readers ultimately parse the SAME
    marketplace.json, so the two stay in agreement without a shared
    import.

    Missing/unreadable/malformed -> :data:`_FALLBACK_PLUGINS`. This is a
    self-heal input (this session's plugin lockstep check), never a
    session-blocking read, so "cannot tell" is never an error here -- but
    it is NEVER a silent skip: the fallback is unconditionally reported
    via :func:`_warn_fallback` (stderr, every time, not gated on
    ``NX_HOOK_DEBUG``), on top of the granular ``NX_HOOK_DEBUG=1``
    diagnostics :func:`debug` still prints along the way.
    """
    path = _marketplace_json_path()
    if path is None:
        reason = "CLAUDE_PLUGIN_ROOT unset; cannot locate marketplace.json"
    else:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            data = None
            reason = f"could not read marketplace.json at {path}: {exc}"
        else:
            reason = f"marketplace.json at {path} had no usable plugins list"
        if isinstance(data, dict):
            plugins = data.get("plugins")
            if isinstance(plugins, list):
                names = tuple(
                    p["name"] for p in plugins
                    if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"]
                )
                if names:
                    return names
    debug(f"falling back to the built-in plugin set {_FALLBACK_PLUGINS}: {reason}")
    _warn_fallback(reason)
    return _FALLBACK_PLUGINS


#: What ``nx upgrade`` leaves in the marker when it is this action's detached child and loses the upgrade lock
#: (exit 75, nexus-emiky): the binary is current and the rest of the upgrade is owed. Not a version. Copied from
#: ``nexus.lockstep_marker.UPGRADE_RETRY_MARKER`` and ``version_lockstep_action.UPGRADE_RETRY_MARKER`` (stdlib
#: scripts import nothing from nexus or each other); a test keeps the three equal.
UPGRADE_RETRY_MARKER = "retry-nx-upgrade"


def read_marker() -> str | None:
    """Return the marker's recorded version, or None when absent/unreadable."""
    try:
        return marker_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


#: Seconds ``nx --version`` may take before the hook gives up on it. The hook
#: runs at every session start whenever the marker is absent or stale, so this
#: is a bound, not an expectation (measured 0.2 s). It shares the hook's 5 s
#: work budget (tests/test_session_start_cold_start_allowance.py) with
#: ``_GIT_TIMEOUT_S`` (2 s), so the two worst cases sum to the budget: 3 + 2.
_CLI_VERSION_TIMEOUT_S = 3.0

#: ``CREATE_NO_WINDOW`` (Windows): the child gets no console window.
_CREATE_NO_WINDOW = 0x08000000


def _is_windows() -> bool:
    """The platform test, as a seam a test can patch without touching ``os``."""
    return os.name == "nt"

#: A COPY of ``version_lockstep_action._VERSION_RE`` (the two bare stdlib
#: scripts cannot import each other); tests/hooks/test_version_lockstep_hook.py
#: pins the copies together.
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+(?:[.\-+][0-9A-Za-z.\-]+)?)")


def _version_core(version: str) -> tuple[int, ...] | None:
    """COPY of ``version_lockstep_action._version_core`` (pinned by test): the
    leading dotted-numeric core as a comparable tuple, or None."""
    m = re.match(r"(\d+(?:\.\d+)*)", version.strip())
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split("."))


def satisfies(installed: str | None, target: str) -> bool:
    """COPY of ``version_lockstep_action.satisfies`` (pinned by test): True
    when the installed CLI is at least the target plugin version, comparing
    the numeric core only. The hook must judge skew by the rule the action
    uses, or it nudges for a state the action would call settled."""
    if installed is None:
        return False
    inst, tgt = _version_core(installed), _version_core(target)
    if inst is None or tgt is None:
        return installed == target  # conservative fallback
    return inst >= tgt


def read_cli_version() -> str | None:
    """The CLI's own version from ``nx --version`` (``nx, version 5.7.0``), or
    None when nx does not resolve, fails, times out or prints no version.

    Asked whenever the marker does not already match the plugin (nexus-ehg1y):
    a hand install (``uv tool install conexus`` then ``nx init``) never writes
    one, and on an install where the action cannot rewrite it the marker stays
    stale; the marker alone read that matching CLI as skew. Any failure is
    quiet and means "unknown", which keeps the old behaviour (skew)."""
    exe = _cli_lookup.resolve("nx")
    if exe is None:
        return None
    try:
        proc = _run_tree.run(
            [exe, "--version"],
            # nx writes UTF-8 to its pipes on Windows (nexus.cli reconfigures at import); run() reads UTF-8.
            timeout=_CLI_VERSION_TIMEOUT_S,
            # A hook inherits Claude Code's stdin: never let the child read it.
            stdin=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW if _is_windows() else 0,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        debug(f"`nx --version` failed: {exc}")
        return None
    if proc.returncode != 0:
        return None
    m = _VERSION_RE.search(proc.stdout)
    return m.group(1) if m else None


def _wrap_context(msg: str) -> str:
    """Wrap *msg* as the SessionStart additionalContext JSON nudge (CA-1
    contract). The one place that builds the envelope, so every caller
    (version mismatch, ref drift, or both at once) emits the identical
    shape."""
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": msg,
            }
        }
    )


def build_context(target_version: str) -> str:
    """Build the SessionStart additionalContext JSON nudge for a CLI
    version mismatch (CA-1 contract)."""
    msg = (
        f"The conexus CLI (nx) may be out of lockstep with plugin "
        f"v{target_version}. An extras-preserving upgrade has been dispatched "
        f"in the background; it takes effect on your next session. No action "
        f"needed now."
    )
    return _wrap_context(msg)


def dispatch_action(target_version: str) -> None:
    """Fire the detached upgrade action and return immediately (CA-4).

    Uses Popen with detached stdio so synchronous SessionStart is never
    blocked. We deliberately do not wait()/communicate().
    """
    cmd = [sys.executable, str(_ACTION), target_version]
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        debug(f"dispatched detached action for v{target_version}")
    except OSError as exc:
        debug(f"failed to dispatch action: {exc}")


# ---------------------------------------------------------------------------
# nexus-konsk: same-version plugin-only ref-drift detection (no network).
# ---------------------------------------------------------------------------


def _registry_path() -> Path:
    override = os.environ.get(_REGISTRY_ENV, "").strip()
    if override:
        return Path(override)
    return Path.home() / ".claude" / "plugins" / "installed_plugins.json"


def _marketplaces_path() -> Path:
    override = os.environ.get(_MARKETPLACES_ENV, "").strip()
    if override:
        return Path(override)
    return Path.home() / ".claude" / "plugins" / "known_marketplaces.json"


def _our_plugin_shas() -> dict[str, tuple[str, str]]:
    """``{"<plugin>@<marketplace>": (marketplace_name, git_commit_sha)}``
    for every registry entry naming a plugin this wheel ships that also
    carries a ``gitCommitSha``. Mirrors
    ``nexus.plugin_lockstep.registry_entries``'s v2/flat-shape tolerance,
    but inline (see module docstring). Any unreadable/malformed input is
    an empty dict, never an error -- the same "not a plugin box" posture
    the CLI-side reader uses.
    """
    try:
        data = json.loads(_registry_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else data
    if not isinstance(plugins, dict):
        return {}
    ours = known_plugins()
    found: dict[str, tuple[str, str]] = {}
    for key, entries in plugins.items():
        if not isinstance(key, str) or "@" not in key:
            continue
        plugin_short, marketplace_name = key.split("@", 1)
        if plugin_short not in ours:
            continue
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        sha: str | None = None
        for e in entries:
            if isinstance(e, dict) and isinstance(e.get("gitCommitSha"), str) and e["gitCommitSha"]:
                sha = e["gitCommitSha"]
        if sha:
            found[key] = (marketplace_name, sha)
    return found


def _marketplace_install_location(marketplace_name: str) -> Path | None:
    """The local clone directory for *marketplace_name*, per
    ``known_marketplaces.json``. ``None`` on anything unreadable or
    absent -- refuse, never guess (mirrors
    ``plugin_lockstep._marketplace_install_location``)."""
    try:
        data = json.loads(_marketplaces_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    entry = data.get(marketplace_name)
    if not isinstance(entry, dict):
        return None
    loc = entry.get("installLocation")
    return Path(loc) if isinstance(loc, str) and loc else None


def _pinned_ref_for_plugin(plugin_short: str, install_location: Path) -> str | None:
    """The marketplace's currently pinned ``source.ref`` for
    *plugin_short*, read from the ALREADY-ON-DISK
    ``<install_location>/.claude-plugin/marketplace.json`` -- no fetch, so
    a stale clone reads its own stale pin (the "no network" contract: a
    false negative until something else refreshes the clone, never a
    false positive). ``None`` on any unreadable/unexpected shape."""
    try:
        data = json.loads((install_location / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, list):
        return None
    for p in plugins:
        if isinstance(p, dict) and p.get("name") == plugin_short:
            source = p.get("source")
            ref = source.get("ref") if isinstance(source, dict) else None
            return ref if isinstance(ref, str) and ref else None
    return None


def _resolve_ref_sha(install_location: Path, ref: str, timeout: float) -> str | None:
    """The commit *ref* resolves to inside the local clone -- plain git
    plumbing, no network. ``None`` on any failure (unresolvable ref, git
    absent, timeout). *timeout* is the caller's REMAINING share of the
    shared ``_GIT_TIMEOUT_S`` budget (nexus-konsk fix round 2), never
    the full constant -- see ``detect_ref_drift``."""
    # PATH-only lookup: a bare name is searched in the cwd first on Windows.
    git = _exec_path.which_off_cwd("git")
    try:
        if git is None:
            raise FileNotFoundError("git not found on PATH")
        proc = subprocess.run(
            [git, "-C", str(install_location), "rev-parse", f"{ref}^{{commit}}"],
            # git rev-parse prints a hash; UTF-8 is git's output encoding on every platform.
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        debug(f"ref resolve failed for {ref} in {install_location}: {exc}")
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None


def detect_ref_drift() -> list[tuple[str, str, str]]:
    """``[(plugin_id, was_sha, now_sha), ...]`` for every installed
    plugin whose registry ``gitCommitSha`` no longer matches what its
    marketplace's pinned ref resolves to, checked entirely with data
    ALREADY on disk (no ``claude plugin marketplace update`` fetch, no
    ``claude`` invocation at all) -- bounded to a handful of ``git
    rev-parse`` calls against local clones, comfortably inside the 5s
    SessionStart budget (hooks.json) and measured well under 200ms for
    the common one-or-two-plugin case.

    Refuse-not-guess (nexus-konsk): a plugin with no registry entry, no
    ``gitCommitSha``, no ``known_marketplaces.json`` entry, no local
    clone, or no resolvable ref is skipped silently for THAT plugin --
    exactly ``nexus.plugin_lockstep._check_ref_drift``'s own posture.
    Because this never refreshes the clone, it is a best-effort ADDITION
    on top of that definitive, network-refreshed check (run inside the
    ``nx upgrade`` this dispatches): a false negative here just means the
    next session (or a manual ``nx upgrade``) catches it instead -- never
    an incorrect action.

    SHARED budget (nexus-konsk fix round 2): every ``git rev-parse`` call
    this function makes draws from ONE ``_GIT_TIMEOUT_S``-second deadline,
    not one per plugin -- see ``_GIT_TIMEOUT_S``'s docstring. Once the
    deadline passes, the remaining plugin(s) are skipped (one debug line,
    not one per plugin) and whatever was already resolved is returned;
    this never raises and never runs past the budget.
    """
    drift: list[tuple[str, str, str]] = []
    locations: dict[str, Path | None] = {}
    deadline = time.monotonic() + _GIT_TIMEOUT_S
    budget_exhausted = False
    for plugin_id, (marketplace_name, sha) in sorted(_our_plugin_shas().items()):
        if marketplace_name not in locations:
            locations[marketplace_name] = _marketplace_install_location(marketplace_name)
        install_location = locations[marketplace_name]
        if install_location is None:
            continue
        plugin_short = plugin_id.split("@", 1)[0]
        ref = _pinned_ref_for_plugin(plugin_short, install_location)
        if ref is None:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if not budget_exhausted:
                debug(
                    f"ref-drift git budget ({_GIT_TIMEOUT_S}s total) exhausted this "
                    f"session; skipping remaining plugin(s) starting at {plugin_id}"
                )
                budget_exhausted = True
            continue
        target_sha = _resolve_ref_sha(install_location, ref, timeout=remaining)
        if target_sha is None or target_sha == sha:
            continue
        drift.append((plugin_id, sha, target_sha))
    return drift


def build_ref_drift_context(drift: list[tuple[str, str, str]]) -> str:
    """SessionStart additionalContext nudge for the nexus-konsk ref-drift
    path -- one clear line naming which plugin(s) drifted and the sha
    move, so it reads distinctly from the ordinary version-lockstep
    nudge above."""
    names = ", ".join(f"{pid} ({was[:7]} -> {now[:7]})" for pid, was, now in drift)
    msg = (
        f"A plugin-only release moved {names} without changing its version. "
        f"A background `nx upgrade` reinstall has been "
        f"dispatched; it takes effect on your next session (or run /mcp). "
        f"No action needed now."
    )
    return _wrap_context(msg)


def _combined_context(target_version: str, drift: list[tuple[str, str, str]]) -> str:
    """The rare case where a CLI version mismatch AND a plugin-only ref
    drift are both detected in the same session. SessionStart's
    additionalContext is a single string and ``main`` prints exactly one
    JSON line, so both nudges fold into one payload here rather than two
    ``print`` calls (a second JSON line on its own would go unparsed by
    whatever reads this hook's stdout)."""
    names = ", ".join(f"{pid} ({was[:7]} -> {now[:7]})" for pid, was, now in drift)
    msg = (
        f"The conexus CLI (nx) may be out of lockstep with plugin "
        f"v{target_version}, and a plugin-only release moved {names} "
        f"without changing its version. Both upgrades have been "
        f"dispatched in the background; they take effect on your next "
        f"session. No action needed now."
    )
    return _wrap_context(msg)


#: nexus-konsk fix round 2: env override for the ref-drift attempt
#: marker's location, same override convention as ``NX_LOCKSTEP_MARKER``.
_REF_DRIFT_MARKER_ENV = "NX_LOCKSTEP_REF_DRIFT_MARKER"


def ref_drift_marker_path() -> Path:
    """Per-user marker recording, per plugin id, the target sha of the
    LAST ref-drift dispatch attempted for that plugin (nexus-konsk fix
    round 2). Mirrors ``marker_path()``'s shape and override convention
    -- lives beside the CLI-version marker in the nexus config dir so
    it too survives ``/plugin update``. ``NX_LOCKSTEP_REF_DRIFT_MARKER``
    overrides the location for tests."""
    override = os.environ.get(_REF_DRIFT_MARKER_ENV, "").strip()
    if override:
        return Path(override)
    return _endpoint_resolve.default_config_dir() / "ref_drift_lockstep_marker"


def read_ref_drift_marker() -> dict[str, str]:
    """``{"<plugin_id>": "<last target sha attempted>", ...}``. Missing,
    unreadable, or malformed -> ``{}`` -- refuse-not-guess, the same
    posture every other reader in this file takes."""
    try:
        data = json.loads(ref_drift_marker_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def write_ref_drift_marker(entries: dict[str, str]) -> None:
    """Merge *entries* (``{plugin_id: target_sha}``) into the on-disk
    ref-drift marker and persist.

    Unlike ``write_marker`` (written by the ACTION, on CONFIRMED success
    only), this is written by the HOOK, at DISPATCH time, regardless of
    the eventual outcome -- the hook fires the action as a detached
    fire-and-forget process and never learns whether it succeeds (CA-4),
    and the whole point is to stop firing a fresh attempt every session
    while a persistent failure keeps the underlying drift unresolved. A
    genuine success needs no confirmation write here: a real reinstall
    updates ``installed_plugins.json``'s own ``gitCommitSha``, so the
    next session's ``detect_ref_drift`` already reports no drift for
    that plugin on its own -- this marker only matters for bounding
    retries of a drift that is STILL present.

    Best-effort: an unwritable config dir must never break the hook
    (same posture as every other write in this file)."""
    try:
        current = read_ref_drift_marker()
        current.update(entries)
        path = ref_drift_marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, sort_keys=True), encoding="utf-8")
    except OSError as exc:
        debug(f"failed to write ref-drift marker: {exc}")


def dispatch_ref_drift_action() -> None:
    """Fire the detached ref-drift reinstall and return immediately
    (CA-4, same detached-subprocess contract as ``dispatch_action``):
    reuses the SAME action script and machinery, with the sentinel
    target instead of a CLI version, since ref drift needs only the
    plugin-lockstep step inside ``nx upgrade`` -- never a binary upgrade
    (the wheel version is unchanged by construction, RDR-197's whole
    point).

    Blast radius (nexus-konsk critique [25316], SIGNIFICANT finding):
    the reinstall this triggers runs ``claude plugin uninstall`` THEN
    ``claude plugin install`` (``nexus.plugin_lockstep._check_ref_drift``)
    against a plugin whose hooks/MCP servers may be loaded in THIS live
    session. RDR-143's CA-4 already accepted the identical next-session
    shape for the binary-upgrade path: a detached action completes AFTER
    the current session has already started against the old tree, so the
    fix lands on the NEXT session, never the current one (RDR-143 CA-4,
    "the new CLI takes effect on the next session, not the current
    one"). This is that same accepted shape, not a new hazard class --
    the nudge above says so and ``render()``'s own "restart the session"
    line (``src/nexus/plugin_lockstep.py``) is the same instruction a
    manual ``nx upgrade`` already prints on a successful ref-move.
    """
    cmd = [sys.executable, str(_ACTION), _REF_DRIFT_SENTINEL]
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        debug("dispatched detached ref-drift reinstall")
    except OSError as exc:
        debug(f"failed to dispatch ref-drift action: {exc}")


def cli_present() -> bool:
    """True when ``nx`` resolves by the launcher's lookup (the generation
    layout, then ``PATH``; ``_cli_lookup.resolve``) and can start. A CLI that
    cannot start (a pruned interpreter, RDR-228 Phase 2 Step 4) is setup's to
    repair, and the upgrade this hook would dispatch would race that repair
    (found by the setup journey, 2026-10-15); ``nx_setup_notice.py`` gives the
    session's one message about it."""
    exe = _cli_lookup.resolve("nx")
    return exe is not None and _cli_lookup.cannot_start(exe) is None


def main() -> None:
    """Detect skew (version mismatch, and separately, nexus-konsk ref
    drift), nudge + dispatch on either. Always fail-safe.

    A marker equal to the plugin's version means lockstep. A missing or stale
    marker falls back to the CLI's own ``nx --version``: lockstep when the CLI
    is not older than the plugin (the action's ``satisfies`` rule), skew when
    older or unreadable (nexus-ehg1y).

    With no CLI there is nothing to keep in lockstep, so the hook does nothing
    at all: no message, no action, no marker (RDR-228 Gap 2). Before, it told
    the model an upgrade had been dispatched, and the action it started found
    neither a generation nor a ``uv tool`` install and returned. The check comes
    before BOTH paths, the version mismatch and the ref drift. The session's
    one message about a missing CLI is ``nx_setup_notice.py``'s.

    A CLI that is found and cannot start is treated as absent, so the same
    skip also covers what the hook did for it before: the version nudge and
    its upgrade dispatch, the ref-drift check (nexus-konsk) and its
    dispatch, and the old repair of a pruned legacy ``uv tool`` tree through
    ``uv tool upgrade``. ``setup`` repairs that CLI (the user is asked first);
    a plugin-only cut waits for the repaired CLI's next session.
    """
    try:
        if not cli_present():
            debug("no Nexus CLI resolves, or it cannot start; nothing to keep in lockstep")
            return
        plugin_version = read_plugin_version()
        # A marker equal to the plugin's version is lockstep at no cost. With
        # none (a hand install never writes one) or a stale one (the action
        # cannot rewrite it on a pip or dev-tree install), the CLI's own
        # version stands in, judged by the action's rule (CLI >= plugin);
        # a CLI that is older, or unknown, is skew (nexus-ehg1y).
        # The retry sentinel (nexus-emiky) is skew whatever the CLI reports: the binary is current, and the
        # upgrade the lost lock cut off is still owed.
        marker = read_marker()
        version_mismatch = bool(plugin_version) and marker != plugin_version and (
            marker == UPGRADE_RETRY_MARKER or not satisfies(read_cli_version(), plugin_version)  # type: ignore[arg-type]
        )
        if version_mismatch:
            dispatch_action(plugin_version)  # type: ignore[arg-type]
        else:
            debug("marker matches plugin version, or nothing to compare")

        # The two checks are independent: a version mismatch's dispatch
        # only sometimes runs `nx upgrade` (its own no-op fast path skips
        # it when the CLI already satisfies the target), so this hook
        # never assumes the version-mismatch path alone would have caught
        # a same-version ref drift on a DIFFERENT plugin.
        drift = detect_ref_drift()
        # nexus-konsk fix round 2: bound re-dispatch to once per DISTINCT
        # drift (plugin_id, target_sha) -- a plugin whose target sha
        # already matches the ref-drift marker's recorded attempt was
        # already dispatched for this EXACT drift; skip it rather than
        # firing a fresh `nx upgrade` every session while a persistent
        # failure keeps it unresolved. See write_ref_drift_marker's
        # docstring for the full rationale.
        ref_marker = read_ref_drift_marker()
        pending = [(pid, was, now) for pid, was, now in drift if ref_marker.get(pid) != now]
        if pending:
            dispatch_ref_drift_action()
            write_ref_drift_marker({pid: now for pid, _was, now in pending})

        if version_mismatch and pending:
            print(_combined_context(plugin_version, pending))  # type: ignore[arg-type]
        elif version_mismatch:
            print(build_context(plugin_version))  # type: ignore[arg-type]
        elif pending:
            print(build_ref_drift_context(pending))
    except Exception as exc:  # noqa: BLE001 - hook must never raise
        debug(f"swallowed unexpected error: {exc}")


if __name__ == "__main__":
    main()
    sys.exit(0)
