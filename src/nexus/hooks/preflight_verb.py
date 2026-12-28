# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-hwbj (GH #619): conexus-plugin preflight, ported to a wheel verb
(RDR-215 bead nexus-q02nx.21).

Runs at SessionStart. Checks whether the tools the conexus skills route
to are actually reachable. When everything works, emits NOTHING
(silent on healthy hosts). When something is missing or broken,
emits a "## nx Preflight: FAILED" marker that names the gap and
tells the model the conexus routing guidance is unsafe in this
session. When nx is there and does not answer in time, emits a "## nx
Preflight: SLOW" note instead: a slow start is not a missing tool.

Why a marker rather than gating the SKILL itself: skills are
loaded by Claude Code's plugin manager from the marketplace, not
from the SessionStart hook output. We can't unload the
SessionStart routing guidance once it's installed, but we can plant
a loud counter-signal in session context that the model will see
before it tries to call the routing.

Cross-platform by design: pure stdlib, ``shutil.which`` for tool
detection, no shell-out except a 3-second probe of ``nx
--version`` and ``bd --version`` (so a hung nx process can't
freeze SessionStart).

Exit code is always 0; failure mode is "emit the marker and
move on", never "block the session".

**Move, not rewrite (RDR-215 Approach item 9).** This module carries
``conexus/hooks/scripts/preflight.py``'s body across mechanically: same
dataclass, same probe/hint helpers, same output text. The one structural
change is the exit boundary -- the original script's ``main()`` called
``sys.exit(0)`` directly from two places (silent-success and the FAILED
marker); this module's :func:`run` returns a
:class:`~nexus._hook_runtime._io.HookResult` instead, since
``nexus._hook_runtime.entry.main`` forces exit 0 for every verb
regardless of what ``run`` returns.

**STDLIB ONLY.** This module must not import ``structlog``, must not import
``nexus.hooks`` (whose package ``__init__`` imports ``structlog`` and
``nexus.session`` at module scope), and must not import
``nexus.logging_setup`` -- the whole point of ``nexus._hook_runtime`` is
that a stdlib-only verb pays the ~20 ms dispatch floor, not the ~75 ms a
``structlog`` import costs (nexus-br31l). This verb never logs, so unlike
``session_start_verb.py`` it has no reason to call
``configure_hook_logging()`` either.

**Does not read stdin.** ``nexus._hook_runtime.entry.main`` already calls
``read_payload`` (or passes ``None`` for a ledger verb) before dispatching
to ``run`` -- this verb ignores the payload entirely, exactly as the
original script never read stdin at all (its only external inputs are
``PATH`` lookups via ``which_off_cwd`` and the two version-probe
subprocesses).

**Wired since bead ``nexus-q02nx.21``** -- ``conexus/hooks/hooks.json``
declares this as ``{"command": "nx-hook", "args": ["preflight"]}``, the
second SessionStart entry, and ``preflight.py`` and the
``_run_python_hook.sh`` launcher that used to run it are both gone. The
declaration is INERT until the next plugin cut, because ``marketplace.json``
pins ``source.ref`` to a release tag -- see ``conexus/PENDING_RELEASE.md``.

No caller branches on this verb's exit code; ``entry.main`` forces 0 for
every verb.

**No nx spawn when it would prove nothing (nexus-3cydr).** On
Windows :func:`nexus.util.nx_argv.nx_argv` runs this venv's own interpreter
with ``-m nexus.cli``, not the ``nx`` on PATH, so the probe re-imports the
whole CLI in the install that is already running this verb and cannot see a
missing or foreign ``nx``. On a fresh install with no compiled bytecode that
import alone took 2 to 7 s on the RDR-224 guest, and the 5 s hook was
cancelled in a new user's first session (and past 3 s the probe would have
reported nx unreachable when it was not). So on Windows the check is what the
skills actually need: ``nx`` resolves on PATH. When it resolves beside the
``nx-hook`` running this verb it is the same install, and nothing is spawned;
when it resolves elsewhere, that ``nx`` is probed.

macOS and Linux do this only in a cloud session (``CLAUDE_CODE_REMOTE``), where a
cold container ran past the 3 s probe at session start while nx worked, and the
session was told not to use Nexus at all. A local session probes its ``nx``, so
an install that no longer runs is still reported. "The same install" follows the
links: ``~/.local/bin`` may hold links into the tool's own ``bin``, and an
unrelated ``nx`` may share the link directory, so only two programs that end up
in one ``bin`` are one install. So are the shim nexus writes to ``~/.local/bin``
(:func:`nexus._install.layout_core.render_shim`) when its ``current`` pointer
leads to the running verb's ``bin``, and a wrapper script that names the ``nx``
in that ``bin`` outside a comment.
"""
from __future__ import annotations

import ntpath
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

from nexus._hook_runtime._io import HookResult

def _which(name: str) -> str | None:
    """A PATH lookup that never answers with a current-directory hit on Windows
    (``nexus.util.nx_argv.which_off_cwd``). An injectable seam, so the Windows arm
    runs under test on any host. The import is function-level: stdlib-only, and
    it keeps the hook's own import path as small as it was with a bare
    ``shutil.which``."""
    from nexus.util.nx_argv import which_off_cwd  # noqa: PLC0415 - stdlib-only, a few microseconds

    return which_off_cwd(name)


def _platform() -> str:
    return sys.platform


def _hook_dir() -> str:
    """Directory of the ``nx-hook`` launcher running this verb."""
    launched = sys.argv[0] if sys.argv and sys.argv[0] else (_which("nx-hook") or "")
    return os.path.dirname(os.path.abspath(launched)) if launched else ""


def _same_dir(a: str, b: str) -> bool:
    """Windows path equality (the only caller is the Windows arm; ntpath keeps
    it exact on any host the tests run on)."""
    return bool(a and b) and ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(b))


#: The two lines of the generated ``nx`` shim (``layout_core.render_shim``) that say what it runs.
_SHIM_POINTER = re.compile(rb'^NX_GEN="\$\(readlink "([^"\n]+)"\)"', re.MULTILINE)
_SHIM_EXEC = re.compile(rb'^exec "\$NX_GEN/bin/nx" "\$@"$', re.MULTILINE)


def _starts_install(nx: str, bin_dir: str) -> bool:
    """Whether *nx* is the ``nx`` of *bin_dir*: a link into it, the file itself, the generated shim whose pointer leads
    there, or a script that names it (a wrapper that sets something up and then runs the real one)."""
    if os.path.dirname(os.path.realpath(nx)) == bin_dir:
        return True
    try:
        with open(nx, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    if not head.startswith(b"#!"):
        return False
    pointer = _SHIM_POINTER.search(head)
    if pointer and _SHIM_EXEC.search(head):
        return os.path.realpath(os.path.join(os.fsdecode(pointer[1]), "bin")) == bin_dir
    code = b"\n".join(line for line in head.splitlines() if not line.lstrip().startswith(b"#"))
    named = re.escape(os.fsencode(os.path.join(bin_dir, "nx")))
    return re.search(named + rb"(?![\w.-])", code) is not None


def _nx_status_posix() -> "_ToolStatus":
    from nexus.util.cloud_session import is_cloud_session  # noqa: PLC0415 - stdlib-only, a few microseconds
    from nexus.util.nx_argv import nx_argv  # noqa: PLC0415 — stdlib-only; kept off the hook's import path

    name = "nx (conexus CLI)"
    if is_cloud_session():
        nx = _which("nx")
        launched = sys.argv[0] if sys.argv and os.path.isabs(sys.argv[0]) else _which("nx-hook")
        if nx and launched and _starts_install(nx, os.path.dirname(os.path.realpath(launched))):
            return _ToolStatus(name=name, available=True, detail="same install as nx-hook", install_hint="")
    return _probe(name, nx_argv("--version"))


def _nx_status_windows() -> "_ToolStatus":
    name = "nx (conexus CLI)"
    nx = _which("nx")
    if not nx:
        return _ToolStatus(name=name, available=False, detail="not on PATH", install_hint="")
    if _same_dir(ntpath.dirname(nx), _hook_dir()):
        return _ToolStatus(name=name, available=True, detail="same install as nx-hook", install_hint="")
    return _probe(name, [nx, "--version"])


@dataclass
class _ToolStatus:
    name: str
    available: bool
    detail: str
    install_hint: str
    #: The program is there and did not answer in time. Not a failure: it may only be starting slowly.
    slow: bool = False


def _probe(name: str, args: list[str], timeout: float = 3.0) -> _ToolStatus:
    """Run ``args`` with the given ``timeout``. Returns availability +
    a short detail string.
    """
    from nexus.bounded_subprocess import run_bounded  # noqa: PLC0415 — deferred: a hook process pays its import cost on every invocation, and a module-scope import of this pulls structlog + ~231 modules (measured on verification_config: 14ms/106 -> 62-84ms/337). Deferred, it is paid only when we actually spawn

    from nexus.util.nx_argv import argv_off_cwd  # noqa: PLC0415 - stdlib-only, a few microseconds

    path = _which(args[0])
    if not path:
        return _ToolStatus(
            name=name, available=False,
            detail="not on PATH", install_hint="",
        )
    try:
        # Windows: the child is the PATH hit (absolute), never a planted bd.exe.
        result = run_bounded(
            argv_off_cwd(args), timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return _ToolStatus(
            name=name, available=False,
            detail=f"no answer within {timeout:.0f} s", install_hint="", slow=True,
        )
    except OSError as exc:
        return _ToolStatus(
            name=name, available=False,
            detail=f"OSError: {exc}", install_hint="",
        )
    if result.returncode != 0:
        return _ToolStatus(
            name=name, available=False,
            detail=f"exit {result.returncode}", install_hint="",
        )
    detail = (result.stdout.strip().splitlines() or [""])[0][:80]
    return _ToolStatus(
        name=name, available=True, detail=detail, install_hint="",
    )


def _install_hint(name: str) -> str:
    """One-line install hint per tool, OS-aware. Windows uses winget
    --scope user (avoids UAC prompts on unattended install) per
    nexus-njmg; macOS uses brew; Ubuntu uses apt; otherwise points
    at the upstream URL.
    """
    is_windows = sys.platform == "win32"
    is_macos = sys.platform == "darwin"
    hints = {
        "nx": {
            "win32":  "`winget install --id astral-sh.uv --scope user`, then `uv tool install conexus --python 3.12`",
            "darwin": "`brew install uv`, then `uv tool install conexus --python 3.12`",
            "linux":  "`curl -LsSf https://astral.sh/uv/install.sh | sh`, then `uv tool install conexus --python 3.12`",
        },
        "bd": {
            "win32":  "https://github.com/gastownhall/beads/releases   (download for your OS)",
            "darwin": "https://github.com/gastownhall/beads/releases   (download for macOS)",
            "linux":  "https://github.com/gastownhall/beads/releases   (download for Linux)",
        },
    }
    plat = "win32" if is_windows else "darwin" if is_macos else "linux"
    return hints.get(name, {}).get(plat, "")


def _project_walk(payload: dict | None, found: Callable[[str], bool]) -> bool:
    """True when *found* holds for the payload's project directory or a parent up to the repository root: the cwd being the payload's,
    then ``CLAUDE_PROJECT_DIR``. A relative cwd names no project. Never raises."""
    try:
        cwd = payload.get("cwd") if isinstance(payload, dict) and isinstance(payload.get("cwd"), str) else ""
        cwd = cwd or os.environ.get("CLAUDE_PROJECT_DIR", "")
        if not cwd or not os.path.isabs(cwd):
            return False
        here = os.path.realpath(cwd)
        while True:
            if found(here):
                return True
            if os.path.lexists(os.path.join(here, ".git")) or os.path.dirname(here) == here:
                return False
            here = os.path.dirname(here)
    except (OSError, ValueError):
        return False


def _project_has_beads(payload: dict | None) -> bool:
    """True when the payload's project has a ``.beads/`` directory (nexus-sby49.4): the cwd or a parent up to the
    repository root, the cwd being the payload's, then ``CLAUDE_PROJECT_DIR``. Never raises."""
    return _project_walk(payload, lambda here: os.path.isdir(os.path.join(here, ".beads")))


def run(payload: dict | None) -> HookResult:
    """Run the preflight checks. Reads *payload* for its ``cwd`` alone (the beads check); this verb never reads
    stdin, exactly as the original script never did.
    """
    nx_status = _nx_status_windows() if _platform() == "win32" else _nx_status_posix()
    if nx_status.slow:
        return HookResult(stdout=(
            "## nx Preflight: SLOW\n\n"
            f"The nx CLI gave {nx_status.detail} at startup. It may only be starting slowly. "
            "Run ``nx --version`` once before relying on it. The Nexus MCP tools were not checked.\n"
        ))
    checks = [nx_status]
    # bd is checked, and named in the FAILED marker, only where the project has beads (nexus-sby49.4): a user with no
    # `.beads/` is not told about a tool they do not use.
    if _project_has_beads(payload):
        checks.append(_probe("bd (beads)", ["bd", "version"]))
    # bd is optional; only nx-being-broken triggers the degraded
    # marker. A missing bd reduces task-tracking convenience but
    # doesn't make the routing guidance unsafe.
    nx_ok = checks[0].available
    if nx_ok:
        # Healthy host: emit nothing. Existing SessionStart hooks
        # downstream of this one (session-context + the
        # session-start guidance emitter) inject the normal routing guidance
        # and capability summary as before.
        return HookResult(stdout=None)

    # Degraded mode: surface a loud, named marker so the model can
    # see the gap and skip routing into broken backends.
    out: list[str] = []
    out.append("## nx Preflight: FAILED")
    out.append("")
    out.append(
        "The nx CLI is not reachable in this session. The "
        "conexus routing guidance below is INACTIVE: "
        "any tool path that starts with ``nx ...`` will fail. The "
        "Nexus MCP tools were not checked. Fall back to "
        "direct ``Read`` / ``Grep`` / ``Glob`` for code "
        "exploration; do NOT attempt to invoke conexus skills "
        "(``/conexus:strategic-planning``, ``/conexus:brainstorming-gate``, "
        "etc.); they will produce confusing partial errors."
    )
    out.append("")
    out.append("### Missing")
    for c in checks:
        if c.available:
            continue
        hint = _install_hint(c.name.split()[0])
        out.append(f"- **{c.name}** ({c.detail})")
        if hint:
            out.append(f"  - Install: ``{hint}``")
    out.append("")
    out.append(
        "Restart Claude Code after installing so the new tools "
        "land on the inherited PATH."
    )
    out.append("")
    return HookResult(stdout="\n".join(out))
