# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-q02nx.26, RDR-215; conexus/hooks/hooks.json
# class: U
"""Every hooks.json entry has one of the declared shapes (RDR-215, nexus-q02nx.26).

`tests/hooks/test_hooks_json_handlers_resolve.py` asks whether a declared
handler EXISTS. This file asks whether the entry is SHAPED like something
this epic still permits -- which is the other half, and the half that
catches a regression rather than a typo.

RDR-215 retires the bash hook layer. The regression it has to survive is
somebody re-introducing a shell string, because that is what every entry
in this file used to look like and what every example in a search result
still looks like. A `"command": "bash ..."` entry is perfectly valid to
Claude Code and resolves to a real handler, so the resolution gate above
would pass it without comment.

WHOLE-STRING MATCHING IS THE POINT, NOT A DETAIL. The forbidden tokens are
`bash`, `sh` and `nx`; the permitted commands include `nx-hook` and
`nx-session-end-launcher`. A substring reading of the `nx` clause rejects
both of the permitted ones. A gate residual was raised on exactly that
misreading during planning, so the comparison is equality against a token
set and `test_the_permitted_commands_are_not_rejected_as_substrings` is
the fixture that fails if anyone rewrites it as `in`.

WHY THE conexus python3 ALLOWLIST IS BY NAME. Bead .21 left five handlers
plugin-resident under a bare `python3`; this lint originally allowed
exactly those five. nexus-t9klx ported all five to `nx-hook` verbs, but
7.58.0 keeps hooks.json on the scripts: an older `nx-hook` exits 2 on a
verb it does not know, so a plugin that updated before its CLI would
block every prompt and every Bash call. Four of the five move to their
verbs once a CLI that knows them is the norm; the lockstep never does,
because it is the hook that repairs that skew
(tests/hooks/test_lockstep_survives_cli_skew.py).

RDR-219 (nexus-wauo1.22) adds a SIXTH, `credential_print_guard`, and it
is not a temporary skew accommodation the way the other four are — it
stays plugin-resident by design, never ported. The Technical Design says
so explicitly: a self-contained stdlib script with no `nexus` import
"depends on no CLI verb, so an older installed CLI cannot change its
behaviour," which is exactly the guarantee a credential-printing guard
needs — nothing about the box's installed generation should ever be able
to widen what it denies. A seventh script appearing is drift the lint
refuses until someone argues for it.

THE LAUNCHER IS `uv`, NOT `python3` (nexus-efk2h, RDR-224 Phase 4). Stock
Windows has no `python3` on PATH, so a conexus entry launched through it
never fires there; the governance gates among them never ran. The seven
plugin-resident entries (four scripts and three nx-hook shim entries) now launch through `uv` with sn's argv plus the 3.12 request. Direct `nx-hook` entries are
unchanged: the console script is `nx-hook.exe` on Windows.

sn left `python3` for the same reason (nexus-j4iy0) by a different route. It
ships no Python package, so it has no console script to ride; it runs its
own stdlib scripts through `uv`, which it already requires because Serena
launches via `uvx`, and which installs as `uv.exe` on Windows. The argv is
pinned whole, the same for both plugins:

    uv tool run --directory ${CLAUDE_PLUGIN_ROOT} --no-config --quiet
       --python >=3.12 python <script> [verb]

`uv tool run`, never `uv run` (finding C, nexus-f9bgu.36). While `uv run`, even
`--no-project`, looks for an interpreter it EXECUTES a `.venv/bin/python` (or
`.venv\\Scripts\\python.exe`) it finds in its starting directory or any parent.
From the hook's cwd that is the project, which a repository controls (11 of 11
entries ran a planted one, macOS and Windows). `--directory ${CLAUDE_PLUGIN_ROOT}`
only moved the start: the plugin root sits under `~/.claude/plugins/cache`, so the
walk still reached `~/.venv` and, on Windows, `C:\\.venv`, which any local user can
create (7 of 11 entries in a real Windows 11 session, uv 0.12.23). A tool
environment is built from a managed or PATH interpreter only and never consults a
`.venv`. `--directory` stays so a script's process cwd is the plugin root and it
takes the project from the payload's `cwd` or `CLAUDE_PROJECT_DIR`.

`--python >=3.12` carries the floor. `uv tool run python` ignores a script's PEP 723
block, which is where the floor lived under `uv run`; exec form passes `>=3.12` to
uv verbatim, with no shell to read `>` as a redirect. `--no-config` keeps a
`uv.toml` above the cwd or the plugin from choosing the interpreter or the index.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from nexus._hook_runtime.entry import VERB_TABLE
from nexus.mcp.hooks import HOOK_TOOLS

pytestmark = pytest.mark.lint

REPO_ROOT = Path(__file__).resolve().parents[1]
CONEXUS_HOOKS = REPO_ROOT / "conexus" / "hooks" / "hooks.json"
SN_HOOKS = REPO_ROOT / "sn" / "hooks" / "hooks.json"

#: Measured on the tree that introduced this gate (2026-09-19, 441eb67d2).
#: A DROP means either entries were removed or the walker stopped
#: recognising how they are declared; rule out the second reading first.
#: 24 -> 25 at 7ad666ebb (bead .22), which gave `behaviour_census.py` its
#: own SessionStart entry. 25 -> 26 at nexus-veh77: the interactive MCP
#: connection barrier (`nx-hook mcp-connect-wait`), `startup` matcher only.
#: 26 -> 27 at nexus-veh77 round 5: the mid-session disconnect detector
#: (`nx-hook mcp-connect-check`), `UserPromptSubmit`, sibling to
#: `mailbox-drain`. 27 -> 25 for 7.58.0: both veh77 entries are held back
#: with the rest of the new verbs (plugin-ahead skew; see the docstring).
#: 25 -> 27 for 7.59.0: both veh77 entries return through the nx-hook shim.
#: 27 -> 28 at nexus-wauo1.22 (RDR-219): a sixth PreToolUse:Bash
#: plugin-resident script, `credential_print_guard`, alongside
#: `subagent_git_write_requires_orchestrator` and
#: `phase_review_close_requires_gate` (that one deleted at step A2).
#: 28 -> 27 at nexus-qxyqz: the `mcp-connect-check` UserPromptSubmit entry
#: is removed (the verb stays registered as a silent no-op for old plugins).
#: 27 -> 21 at cleanup step A1 (nexus-0r1uz): the behaviour_census SessionStart
#: entry and the five RDR-184 ledger / RDR-205 projector entries are deleted.
#: 21 -> 15 at cleanup steps A2 and A3 (nexus-0r1uz): the bd-close gate, the
#: phase-review close gate, and the Stop, StopFailure, PostCompact and
#: divergence-language `mcp_tool` entries are deleted.
#: 15 -> 16 at nexus-sv2wx.8 (RDR-228 Phase 1): the setup notice hook,
#: `nx_setup_notice.py`, is the first SessionStart entry.
#: 16 -> 19 at nexus-i93tz: `subagent_git_integrity_check.py`, registered for
#: PreToolUse, PostToolUse and PostToolUseFailure on Bash (one script, three
#: events; a Bash call that exits non-zero fires PostToolUseFailure instead).
#: 19 -> 16 at nexus-i93tz (Sam's decision 2026-10-25): all three entries removed.
#: 16 -> 19 at nexus-3lqxv: `compact_checkpoint.py`, one script and three modes
#: (`pre` on PreCompact, `post` on PostCompact, `inject` on a SessionStart group
#: whose matcher is `compact` only).
#: 19 -> 20 at nexus-mtheb.3: the SubagentStop `subagent-stop-t1-nudge` entry.
#: 20 -> 21 at nexus-4cgop: the Stop wake guard, `stop_wake_guard.py` (the first Stop
#: entry since cleanup steps A2 and A3 deleted the old `stop_verification_hook.sh` one).
#: 21 -> 22 at nexus-qo7ie.36: `destructive_action_advice.py`, the advise-mode table-driven
#: guard for the destructive-action bright lines; one PreToolUse entry on
#: `Bash|Edit|Write|MultiEdit`.
#: 22 -> 23 at RDR-253 Step 6 part 2: `compact_checkpoint.py end`, a SessionEnd group whose matcher is `clear` only (the
#: resume pointer for a /clear in a session that never compacted).
#: 23 -> 22 at nexus-sby49.5 (RDR-259 S4): the PermissionRequest auto-approve entry is removed; auto-approve answers on
#: PreToolUse only, so a user's own ask rule is not overridden.
#: 22 -> 23 at nexus-sby49.12 (RDR-259 Decision 4): `settings_notice.py`, the settings problem notice, in a UserPromptSubmit group of its own
#: (first prompt of a session; Claude Desktop hides a SessionStart systemMessage and shows a UserPromptSubmit one).
#: 23 -> 24 at nexus-y1ijm.2 (RDR-261 Phase 1): `hook_subagent_rules`, a second SubagentStart entry (its own context string, so the
#: project's rules file has the whole per-string cap).
#: 24 -> 25 at nexus-7t5q1: `nx-hook continuation-check` (through the shim), a second entry of the `startup` group with its
#: own context string, so a restarted session's continuation file has the whole per-string cap.
EXPECTED_CONEXUS_ENTRIES = 25
EXPECTED_SN_ENTRIES = 4

MCP_SERVER = "plugin:conexus:nexus"

#: Equality targets, never substrings. See the module docstring.
FORBIDDEN_TOKENS = frozenset({"bash", "sh", "nx"})

#: `python3` is NOT here. It is not on PATH on stock Windows, so an entry
#: launched through it never fires there (nexus-efk2h). The plugin-resident
#: scripts and the shim go through `uv` instead, with sn's argv.
#: Since RDR-228 (nexus-sv2wx.8) `uv` is the only command. `nx-hook` and
#: `nx-session-end-launcher` are programs of the CLI package, and an entry that
#: names one directly fails with "Executable not found" on a machine that has
#: the plugin and no CLI. They are reached through the launcher
#: (:data:`NX_LAUNCH`), which exits 0 with one line when the program is absent.
CONEXUS_COMMANDS = frozenset({"uv"})

#: The script every CLI hook program is started through, and the programs a
#: hook entry may ask it for.
NX_LAUNCH = "${CLAUDE_PLUGIN_ROOT}/launch/nx_launch.py"
LAUNCHED_HOOK_PROGRAMS = frozenset({"nx-hook", "nx-session-end-launcher"})

#: Everything before the script path, in order: sn's argv (:data:`SN_UV_ARGV`).
#: The interpreter floor IS in the argv (``--python >=3.12``). The conexus scripts
#: refuse Python 3.11 and older, and without a request uv runs them under whatever
#: it finds first (a ``/usr/bin/python3`` 3.9, measured). On POSIX a script
#: re-execs into the install generation's interpreter, which is why that used to
#: be survivable; on Windows it cannot (no ``bin/python``, and ``os.execv`` there
#: spawns and exits), so the old interpreter would fail every hook open,
#: silently. Under ``uv run`` the floor lived in each script's PEP 723 block;
#: ``uv tool run python`` ignores that block, so the argv carries it. The blocks
#: stay (``test_every_launched_script_declares_the_interpreter_floor``) for anyone
#: running a script by hand with ``uv run``. Exec form hands ``>=3.12`` to uv as
#: one argument; no shell reads the ``>``.
CONEXUS_UV_ARGV = ("tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python")

#: The stdlib wrapper an entry uses for a verb that some fail-closed CLI
#: (7.55.0 through 7.57.x) does not register: `uv run ... <shim> <verb>`.
#: tests/test_hooks_json_verb_release_floor.py decides which entries must use it.
NX_HOOK_SHIM = "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/nx_hook_shim.py"

#: The plugin-resident script that takes one mode word after its path (nexus-3lqxv).
COMPACT_CHECKPOINT = "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/compact_checkpoint.py"
COMPACT_CHECKPOINT_MODES = frozenset({"pre", "post", "inject", "end"})

#: The handlers bead .21 resolved as plugin-resident (behaviour_census.py
#: was deleted at cleanup step A1, nexus-0r1uz), plus the one RDR-219 adds
#: deliberately (nexus-wauo1.22) -- see the docstring for why 7.58.0 still
#: wires the first ones, and why the last is not a skew accommodation at all.
PLUGIN_RESIDENT_SCRIPTS = frozenset(
    {
        COMPACT_CHECKPOINT,
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/stop_wake_guard.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/nx_setup_notice.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/settings_notice.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/version_lockstep_hook.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/routing/subagent_git_write_requires_orchestrator.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/routing/credential_print_guard.py",
        "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/routing/destructive_action_advice.py",
    }
)

SN_SCRIPT_PREFIX = "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/"

#: Everything before the script path, in order. See the module docstring.
SN_UV_ARGV = ("tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python")

REGISTERED_TOOLS = frozenset(f"hook_{spec.name}" for spec in HOOK_TOOLS)


def _walk(path: Path) -> list[tuple[str, dict]]:
    """``(event, entry)`` for every leaf hook entry in a manifest."""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: list[tuple[str, dict]] = []
    for event, groups in data["hooks"].items():
        for group in groups:
            for entry in group.get("hooks", []):
                out.append((event, entry))
    return out


def _forbidden_token(entry: dict) -> str | None:
    """The first `bash`/`sh`/`nx` token or `.sh` path in the entry, if any."""
    candidates = [entry.get("command")]
    candidates += [a for a in entry.get("args", []) if isinstance(a, str)]
    for value in candidates:
        if not isinstance(value, str):
            continue
        if value in FORBIDDEN_TOKENS:
            return value
        if value.endswith(".sh"):
            return value
    return None


def reject_conexus(event: str, entry: dict) -> str | None:
    """``None`` if the entry is a permitted shape, else why it is not.

    The real manifest and the fixture cases both go through this one
    function on purpose. A fixture that exercises a second, parallel
    implementation proves that implementation, not the guard.
    """
    if "async" in entry:
        return (
            "carries an `async` key. Bead .20 resolved the two async tuple "
            "projections into daemon threads inside the server, so no "
            "manifest key is needed and an unlinted key is how the shape "
            "drifts back."
        )

    bad = _forbidden_token(entry)
    if bad is not None:
        return f"names the retired shell token or script {bad!r}"

    if entry.get("type") == "mcp_tool":
        if event == "SessionStart":
            return (
                "is an mcp_tool on SessionStart. The MCP server is not up "
                "when SessionStart fires, so a tool-tier entry there cannot "
                "run; SessionStart must be command tier."
            )
        if entry.get("server") != MCP_SERVER:
            return f"names server {entry.get('server')!r}, not {MCP_SERVER!r}"
        tool = entry.get("tool")
        if not isinstance(tool, str) or not tool.startswith("hook_"):
            return f"names tool {tool!r}, which is not a `hook_` tool"
        if tool not in REGISTERED_TOOLS:
            return (
                f"names tool {tool!r}, which nexus.mcp.hooks.HOOK_TOOLS does "
                f"not register. Registered: {sorted(REGISTERED_TOOLS)}"
            )
        return None

    # EVERY entry declares its tier explicitly. Without this the function
    # fell THROUGH to the command tier for any `type` at all -- a missing
    # key, or a typo like "commnd" -- and such an entry was accepted as
    # long as its command happened to be permitted. The fallthrough was
    # the default branch, so nothing pointed at it and no fixture reached
    # it (nexus-q02nx.29).
    if entry.get("type") != "command":
        return (
            f"declares type {entry.get('type')!r}. Every entry is exactly one "
            f"of `mcp_tool` or `command`; anything else is a typo that would "
            f"otherwise be read as the command tier by default."
        )
    if "args" not in entry:
        return (
            "is command tier with no `args` key. Exec form carries its "
            "arguments in `args`; a bare `command` string is the shell form "
            "this epic retires."
        )
    command = entry.get("command")
    if command not in CONEXUS_COMMANDS:
        return f"runs command {command!r}, which is not one of {sorted(CONEXUS_COMMANDS)}"
    args = entry.get("args", [])
    if command == "uv":
        if tuple(args[: len(CONEXUS_UV_ARGV)]) != CONEXUS_UV_ARGV:
            return (
                f"runs uv with {args!r}; the argv must begin with "
                f"{list(CONEXUS_UV_ARGV)} (nexus-efk2h)"
            )
        rest = args[len(CONEXUS_UV_ARGV):]
        if rest and rest[0] == NX_LAUNCH:
            if len(rest) < 2 or rest[1] not in LAUNCHED_HOOK_PROGRAMS:
                return (
                    f"runs the launcher on {rest[1:2]!r}; a hook entry may ask it for "
                    f"exactly one of {sorted(LAUNCHED_HOOK_PROGRAMS)}"
                )
            program, verbs = rest[1], rest[2:]
            if program == "nx-hook":
                if len(verbs) != 1:
                    return (
                        f"runs `nx-hook` through the launcher with {len(verbs)} args; "
                        f"exactly one verb is permitted. None spawns the entry point "
                        f"with no verb, which is a live hook that does nothing."
                    )
                if verbs[0] not in VERB_TABLE:
                    return f"runs `nx-hook` on {verbs[0]!r}, which this wheel does not register"
            elif verbs:
                return f"runs `{program}` through the launcher with {len(verbs)} args; it takes none"
            return None
        if rest and rest[0] == NX_HOOK_SHIM:
            if len(rest) != 2:
                return f"runs the nx-hook shim with {len(rest) - 1} verbs; exactly one is permitted"
            if rest[1] not in VERB_TABLE:
                return f"runs the nx-hook shim on {rest[1]!r}, which this wheel does not register"
            return None
        if rest and rest[0] == COMPACT_CHECKPOINT:
            if len(rest) != 2 or rest[1] not in COMPACT_CHECKPOINT_MODES:
                return (
                    f"runs compact_checkpoint.py with {rest[1:]!r}; exactly one of "
                    f"{sorted(COMPACT_CHECKPOINT_MODES)} is permitted"
                )
            return None
        if len(rest) != 1:
            return f"runs uv with {len(rest)} trailing args; exactly one script path is permitted"
        if rest[0] not in PLUGIN_RESIDENT_SCRIPTS:
            return (
                f"runs uv on {rest[0]!r}, which is not one of the plugin-resident "
                f"handlers (PLUGIN_RESIDENT_SCRIPTS)."
            )
    return None


def reject_sn(event: str, entry: dict) -> str | None:
    """``None`` if the sn entry is a permitted shape, else why it is not.

    sn ships no Python package and no server, so it has one shape only:
    exec-form `uv` with :data:`SN_UV_ARGV` then one script inside sn itself.
    That independence is an RDR-215 Cross-Cutting Concern, which is why
    there is no tool tier here to fall back to.
    """
    if "async" in entry:
        return "carries an `async` key; sn has no async tier"
    bad = _forbidden_token(entry)
    if bad is not None:
        return f"names the retired shell token or script {bad!r}"
    if entry.get("type") == "mcp_tool":
        return (
            "is an mcp_tool. sn runs no MCP server of its own and must not "
            "depend on conexus's, so every sn entry is command tier."
        )
    if entry.get("type") != "command":
        return (
            f"declares type {entry.get('type')!r}, not `command`. Same default"
            f"-branch gap as the conexus side (nexus-q02nx.29)."
        )
    if "args" not in entry:
        return "is command tier with no `args` key"
    if entry.get("command") != "uv":
        return (
            f"runs command {entry.get('command')!r}; sn permits only `uv`. "
            f"`python3` is not on PATH on stock Windows (nexus-j4iy0)."
        )
    args = entry.get("args", [])
    if tuple(args[:-1]) != SN_UV_ARGV:  # [] slices to (), so this also rejects empty args
        return (
            f"runs uv with {args!r}; the argv must be exactly "
            f"{list(SN_UV_ARGV)} followed by one script path"
        )
    script = args[-1]
    if not script.startswith(SN_SCRIPT_PREFIX) or not script.endswith(".py"):
        return f"runs uv on {script!r}, which is not a .py under {SN_SCRIPT_PREFIX}"
    return None


# --------------------------------------------------------------------------
# The real manifests
# --------------------------------------------------------------------------


def test_every_launched_script_declares_the_interpreter_floor() -> None:
    """Every launched script also declares the floor itself (nexus-efk2h).

    The hooks pass ``--python >=3.12`` to ``uv tool run`` (finding C,
    nexus-f9bgu.36), which ignores PEP 723 blocks. Each conexus plugin script
    still carries ``requires-python = ">=3.12"``, the floor its own guard
    enforces, so a hand-run ``uv run <script>`` gets it too.
    """
    scripts = {
        rest[0]
        for _, entry in _walk(CONEXUS_HOOKS)
        if entry.get("command") == "uv"
        for rest in [entry["args"][len(CONEXUS_UV_ARGV):]]
        if rest and rest[0] != NX_HOOK_SHIM
    }
    assert NX_LAUNCH in scripts, "no entry goes through the launcher; the walk lost it"
    assert scripts == PLUGIN_RESIDENT_SCRIPTS | {NX_LAUNCH}, scripts
    for script in sorted(scripts):
        text = (REPO_ROOT / "conexus" / script.removeprefix("${CLAUDE_PLUGIN_ROOT}/")).read_text(encoding="utf-8")
        match = re.search(r"(?m)^# /// script$\n((?:^#(?: .*)?$\n)+?)^# ///$", text)
        assert match, f"{script} has no PEP 723 `# /// script` block, so uv cannot see its floor"
        body = "\n".join(line.removeprefix("# ").removeprefix("#") for line in match.group(1).splitlines())
        assert 'requires-python = ">=3.12"' in body, f"{script}: {body!r}"


def test_the_walk_is_not_vacuous() -> None:
    """A lint that passes over a mis-parsed structure proves nothing."""
    conexus = _walk(CONEXUS_HOOKS)
    sn = _walk(SN_HOOKS)
    assert len(conexus) == EXPECTED_CONEXUS_ENTRIES, (
        f"walked {len(conexus)} conexus entries, expected "
        f"{EXPECTED_CONEXUS_ENTRIES}. If entries were added deliberately, "
        f"move the constant and say why in the commit; if this DROPPED, rule "
        f"out the walker going blind before concluding entries were removed."
    )
    assert len(sn) == EXPECTED_SN_ENTRIES, (
        f"walked {len(sn)} sn entries, expected {EXPECTED_SN_ENTRIES}. Same "
        f"reading order."
    )


@pytest.mark.parametrize(
    "event,entry",
    _walk(CONEXUS_HOOKS),
    ids=[
        f"{e}:{x.get('tool') or x.get('command')}"
        for e, x in _walk(CONEXUS_HOOKS)
    ],
)
def test_every_conexus_entry_has_a_permitted_shape(event: str, entry: dict) -> None:
    reason = reject_conexus(event, entry)
    assert reason is None, f"conexus hooks.json [{event}] {reason}"


@pytest.mark.parametrize(
    "event,entry",
    _walk(SN_HOOKS),
    ids=[f"{e}:{(x.get('args') or [''])[0].rsplit('/', 1)[-1]}" for e, x in _walk(SN_HOOKS)],
)
def test_every_sn_entry_has_a_permitted_shape(event: str, entry: dict) -> None:
    reason = reject_sn(event, entry)
    assert reason is None, f"sn hooks.json [{event}] {reason}"


# --------------------------------------------------------------------------
# Non-vacuity: every clause proved to reject what it exists to reject
# --------------------------------------------------------------------------

CONEXUS_REJECTS = [
    pytest.param(
        "PreToolUse",
        {"type": "command", "command": "bash", "args": ["x.sh"]},
        id="bash-command",
    ),
    pytest.param(
        "PreToolUse",
        {"type": "command", "command": "sh", "args": ["x"]},
        id="sh-command",
    ),
    pytest.param(
        "SessionStart",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/old_hook.sh",
            ],
        },
        id="dot-sh-in-args",
    ),
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "nx", "args": ["hook", "session-start"]},
        id="bare-nx-command",
    ),
    pytest.param(
        "SessionStart",
        {"type": "mcp_tool", "server": MCP_SERVER, "tool": "hook_subagent_start"},
        id="mcp-tool-on-session-start",
    ),
    pytest.param(
        "Stop",
        {"type": "mcp_tool", "server": MCP_SERVER, "tool": "hook_not_a_real_tool"},
        id="unregistered-hook-tool",
    ),
    pytest.param(
        "Stop",
        {"type": "mcp_tool", "server": "plugin:other:server", "tool": "hook_subagent_start"},
        id="wrong-server",
    ),
    pytest.param(
        "Stop",
        {"type": "mcp_tool", "server": MCP_SERVER, "tool": "subagent_start"},
        id="tool-without-hook-prefix",
    ),
    pytest.param(
        "Stop",
        {
            "type": "mcp_tool",
            "server": MCP_SERVER,
            "tool": "hook_subagent_start",
            "async": True,
        },
        id="async-key",
    ),
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "nx-hook session-start"},
        id="shell-string-no-args-key",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/rdr_hook.py",
            ],
        },
        id="uv-on-a-script-outside-the-plugin-resident-set",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py",
                "--extra",
            ],
        },
        id="uv-with-a-second-argument",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/nx_hook_shim.py", "no-such-verb",
            ],
        },
        id="shim-on-an-unregistered-verb",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/nx_hook_shim.py",
                "mailbox-drain",
                "mcp-connect-check",
            ],
        },
        id="shim-with-two-verbs",
    ),
    # nexus-efk2h: python3 is not on PATH on stock Windows, so no conexus
    # entry may launch through it, whatever it runs.
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "python3",
            "args": ["${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"],
        },
        id="python3-launcher-is-not-permitted",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": [
                "run", "--quiet",
                "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py",
            ],
        },
        id="uv-without-no-project-and-no-config",
    ),
    pytest.param(
        "UserPromptSubmit",
        {
            "type": "command",
            "command": "uv",
            "args": ["tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "--python", ">=3.12", "python"],
        },
        id="uv-with-no-script",
    ),
    # Finding C (nexus-f9bgu.36): `uv run` discovers a .venv from the cwd, the project,
    # and EXECUTES it.
    pytest.param(
        "UserPromptSubmit",
        {"type": "command", "command": "uv", "args": ["run", "--no-project", "--no-config", "--quiet", "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"]},
        id="uv-run-discovers-from-the-project",
    ),
    # The first cure: discovery starts at the plugin root but still walks up through
    # ~ and the drive root (a ~/.venv ran on 7 of 11 entries, Windows 11, uv 0.12.23).
    pytest.param(
        "UserPromptSubmit",
        {"type": "command", "command": "uv", "args": ["run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-project", "--no-config", "--quiet", "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"]},
        id="uv-run-discovers-above-the-plugin-root",
    ),
    pytest.param(
        "UserPromptSubmit",
        {"type": "command", "command": "uv", "args": ["tool", "run", "--directory", "${CLAUDE_PROJECT_DIR}", "--no-config", "--quiet", "--python", ">=3.12", "python", "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"]},
        id="uv-directory-is-the-project",
    ),
    pytest.param(
        "UserPromptSubmit",
        {"type": "command", "command": "uv", "args": ["tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--quiet", "--python", ">=3.12", "python", "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"]},
        id="uv-tool-run-without-no-config",
    ),
    # `uv tool run python` ignores PEP 723 blocks, so the floor has to be in the argv.
    pytest.param(
        "UserPromptSubmit",
        {"type": "command", "command": "uv", "args": ["tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "python", "${CLAUDE_PLUGIN_ROOT}/hooks/scripts/mailbox_drain.py"]},
        id="uv-tool-run-without-the-floor",
    ),
    # The default-branch gap. Each of these was ACCEPTED before
    # nexus-q02nx.29, because anything that was not `mcp_tool` fell
    # through to the command tier and was judged only on its command.
    pytest.param(
        "PreToolUse",
        {"command": "nx-hook", "args": ["preflight"]},
        id="no-type-key-at-all",
    ),
    pytest.param(
        "PreToolUse",
        {"type": "commnd", "command": "nx-hook", "args": ["preflight"]},
        id="misspelt-type",
    ),
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "nx-hook", "args": []},
        id="nx-hook-with-no-verb",
    ),
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "nx-hook", "args": ["rdr", "extra"]},
        id="nx-hook-with-two-verbs",
    ),
    pytest.param(
        "SessionEnd",
        {"type": "command", "command": "nx-session-end-launcher", "args": ["x"]},
        id="launcher-with-an-argument",
    ),
    # RDR-228 (nexus-sv2wx.8): a CLI program named directly fails on a machine
    # with no CLI. Each well-formed bare entry is rejected for being bare.
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "nx-hook", "args": ["preflight"]},
        id="bare-nx-hook-with-a-registered-verb",
    ),
    pytest.param(
        "SessionEnd",
        {"type": "command", "command": "nx-session-end-launcher", "args": []},
        id="bare-session-end-launcher",
    ),
    # The launcher form, one clause each.
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH]}, id="launcher-with-no-program"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx-mcp"]}, id="launcher-on-a-server-program"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx", "upgrade"]}, id="launcher-on-nx"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx-hook"]}, id="launcher-nx-hook-with-no-verb"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx-hook", "rdr", "extra"]}, id="launcher-nx-hook-with-two-verbs"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx-hook", "no-such-verb"]}, id="launcher-nx-hook-on-an-unregistered-verb"),
    pytest.param("SessionEnd", {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, "nx-session-end-launcher", "x"]}, id="launcher-session-end-with-an-argument"),
    pytest.param("SessionStart", {"type": "command", "command": "uv", "args": ["tool", "run", "--no-config", "--quiet", "--python", ">=3.12", "python", NX_LAUNCH, "nx-hook", "rdr"]}, id="launcher-without-the-plugin-root-directory"),
    # A command that is neither permitted nor a forbidden token. Without
    # this the CONEXUS_COMMANDS membership check had no case of its own:
    # every command-tier fixture above was rejected by the token ban or
    # the type check first, so the clause was carried by its neighbours.
    pytest.param(
        "PreToolUse",
        {"type": "command", "command": "perl", "args": ["-e", "1"]},
        id="unpermitted-command-that-is-not-a-forbidden-token",
    ),
]


@pytest.mark.parametrize("event,entry", CONEXUS_REJECTS)
def test_the_conexus_lint_rejects_what_it_exists_to_reject(
    event: str, entry: dict
) -> None:
    assert reject_conexus(event, entry) is not None, (
        f"the lint ACCEPTED {entry!r} on {event}. It is the same function the "
        f"real manifest is checked with, so a clause that cannot reject this "
        f"cannot protect the manifest either."
    )


def _sn(script: str, **extra: object) -> dict:
    """A permitted sn entry for *script*, with *extra* keys laid over it."""
    return {
        "type": "command",
        "command": "uv",
        "args": [*SN_UV_ARGV, f"{SN_SCRIPT_PREFIX}{script}"],
        **extra,
    }


SN_REJECTS = [
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "bash", "args": ["session-start.sh"]},
        id="bash-wrapper",
    ),
    pytest.param(
        "SessionStart",
        _sn("session-start.sh"),
        id="dot-sh-in-args",
    ),
    pytest.param(
        "SubagentStart",
        {"type": "mcp_tool", "server": MCP_SERVER, "tool": "hook_subagent_start"},
        id="sn-must-not-use-the-conexus-server",
    ),
    pytest.param(
        "PreToolUse",
        _sn("x.py", args=[*SN_UV_ARGV, "/etc/elsewhere.py"]),
        id="script-outside-sn",
    ),
    pytest.param(
        "PreToolUse",
        {"type": "command", "command": "uv"},
        id="no-args-key",
    ),
    pytest.param(
        "SessionStart",
        {k: v for k, v in _sn("x.py").items() if k != "type"},
        id="no-type-key-at-all",
    ),
    pytest.param(
        "SessionStart",
        _sn("x.py", type="weird"),
        id="bogus-type",
    ),
    # The conexus side had an `async-key` fixture from the start and sn's
    # identical clause had none: the clause was MIRRORED across the two
    # validators and its PROOF was not. Caught in the Phase 4 critique
    # (nexus-q02nx.30), on the plugin whose independence the RDR's
    # Cross-Cutting Concerns single out.
    pytest.param(
        "SubagentStart",
        _sn("subagent_start.py", **{"async": True}),
        id="async-key",
    ),
    pytest.param(
        "SessionStart",
        {"type": "command", "command": "node", "args": ["x.js"]},
        id="unpermitted-command-that-is-not-a-forbidden-token",
    ),
    # The shape sn shipped until nexus-j4iy0. Stock Windows has no python3.
    pytest.param(
        "SessionStart",
        {
            "type": "command",
            "command": "python3",
            "args": [f"{SN_SCRIPT_PREFIX}session_start.py"],
        },
        id="python3-command",
    ),
    pytest.param(
        "SessionStart",
        _sn("x.py", args=[*SN_UV_ARGV, f"{SN_SCRIPT_PREFIX}session_start.py", "--extra"]),
        id="uv-with-an-argument-after-the-script",
    ),
    # Without --no-config a uv.toml above the cwd or the plugin can choose the
    # interpreter or the index.
    pytest.param(
        "SessionStart",
        _sn("x.py", args=["tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--quiet", "--python", ">=3.12", "python", f"{SN_SCRIPT_PREFIX}session_start.py"]),
        id="uv-without-no-config",
    ),
    pytest.param(
        "SessionStart",
        _sn("x.py", args=[]),
        id="uv-with-empty-args",
    ),
    # `uv run` discovers interpreters from the project (the hook's cwd) and EXECUTES a
    # .venv/bin/python it finds there (finding C, nexus-f9bgu.36).
    pytest.param(
        "SessionStart",
        _sn("x.py", args=["run", "--no-project", "--no-config", "--quiet", f"{SN_SCRIPT_PREFIX}session_start.py"]),
        id="uv-run-discovers-from-the-project",
    ),
    # The first cure only moved the origin: from the plugin root uv walks up through ~.
    pytest.param(
        "SessionStart",
        _sn("x.py", args=["run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-project", "--no-config", "--quiet", f"{SN_SCRIPT_PREFIX}session_start.py"]),
        id="uv-run-discovers-above-the-plugin-root",
    ),
    pytest.param(
        "SessionStart",
        _sn("x.py", args=["tool", "run", "--directory", "/tmp", "--no-config", "--quiet", "--python", ">=3.12", "python", f"{SN_SCRIPT_PREFIX}session_start.py"]),
        id="uv-directory-not-the-plugin-root",
    ),
    pytest.param(
        "SessionStart",
        _sn("x.py", args=["tool", "run", "--directory", "${CLAUDE_PLUGIN_ROOT}", "--no-config", "--quiet", "python", f"{SN_SCRIPT_PREFIX}session_start.py"]),
        id="uv-tool-run-without-the-floor",
    ),
]


@pytest.mark.parametrize("event,entry", SN_REJECTS)
def test_the_sn_lint_rejects_what_it_exists_to_reject(event: str, entry: dict) -> None:
    assert reject_sn(event, entry) is not None, (
        f"the sn lint ACCEPTED {entry!r} on {event}."
    )


def test_the_sn_fixture_builder_is_itself_permitted() -> None:
    """Every sn fixture above is `_sn(...)` with one thing broken. If the
    base it breaks were itself rejected, each fixture would pass on that
    and prove nothing about its own clause."""
    assert reject_sn("SessionStart", _sn("session_start.py")) is None


def test_the_permitted_programs_are_not_rejected_as_substrings() -> None:
    """`nx-hook` is not `nx`, and `nx-session-end-launcher` is not `nx` either.

    This is the fixture for the gate residual raised during planning: read
    the `nx` clause as a substring and both permitted programs disappear,
    taking seven live entries with them. It fails the moment someone
    rewrites the token comparison as `in`. Since RDR-228 the programs are
    named as the launcher's arguments, where the same token rule reads them.
    """
    for event, tail in (("SessionStart", ["nx-hook", "session-start"]), ("SessionEnd", ["nx-session-end-launcher"])):
        entry = {"type": "command", "command": "uv", "args": [*CONEXUS_UV_ARGV, NX_LAUNCH, *tail]}
        assert reject_conexus(event, entry) is None, tail
