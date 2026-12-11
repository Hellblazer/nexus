# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-h33x8.4/.5, nexus-dg7i6.6: SessionStart guidance imperative -- Tier B
delivery, the byte budget, and the destinations it names.

Pins:

1. Byte budget + imperative-first (nexus-h33x8.5 VERIFICATION 1):
   ``GUIDANCE_IMPERATIVE`` is the SHORT SessionStart-only form -- imperative,
   trigger conditions, and one short destination per condition -- under its
   budget with the imperative sentence within the first 500 bytes.
   ``TestGuidanceByteBudgetIntegration`` in test_hooks.py pins the same
   property end-to-end through ``session_start()``.
2. Destinations (nexus-dg7i6.6): ``using-nx-skills`` was retired, so the text
   no longer points at a skill the reader must load first. Every skill or
   agent it names must exist, and every trigger condition must still carry its
   destination. The routing menu it used to hold lives in
   ``conexus/skills/orchestration/reference.md``; every destination the
   SessionStart channel ever named stays reachable from there
   (``test_all_destinations_still_reachable_from_the_routing_reference``).
3. ``legacy_cat_channel_active`` / ``guidance_block``: the interim
   double-emission guard required by nexus-h33x8.4's item 4 -- suppress the
   wheel-side emission whenever the installed (pinned) plugin's own
   ``hooks.json`` still carries the legacy ``cat`` entry, fail OPEN (emit)
   whenever the check cannot be completed.
"""
from __future__ import annotations

import json
import pathlib
import re

from nexus.hooks import _guidance_imperative_block, _project_has_rdr_dir
from nexus.session_start_guidance import (
    GUIDANCE_IMPERATIVE,
    RDR_FACTS_BULLET,
    guidance_block,
    legacy_cat_channel_active,
)

REPO_ROOT = pathlib.Path(__file__).parent.parent
SKILLS_DIR = REPO_ROOT / "conexus" / "skills"
AGENTS_DIR = REPO_ROOT / "conexus" / "agents"
ROUTING_MD = SKILLS_DIR / "orchestration" / "reference.md"

#: Budget for the SessionStart-only imperative (nexus-h33x8.5 VERIFICATION
#: 1: SessionStart total under 6,000 bytes). This constant carries only
#: the ``nx hook session-start`` emitter's own share — ``session_start()``
#: also prefixes "Nexus ready (session: ...)." (~40-70 bytes) and an
#: occasional best-effort stale-process NOTE — so 1,500 leaves headroom
#: for both while keeping this the dominant, hard-pinned share of the
#: budget the bead actually controls. The current text measures 1,135
#: bytes (2026-10-17, nexus-dg7i6.6); a regression toward the old ~7,500-byte routing-
#: menu copy would trip this long before the shared total budget did.
_IMPERATIVE_BUDGET_BYTES = 1500

#: The routing destinations the SessionStart channel named at nexus-h33x8.4
#: landing (2026-08-08), before the .5 content inversion: 36 ``/conexus:*``
#: commands + 3 ``mcp__...`` tool tokens. Frozen here (not re-derived from the
#: commit history) as the VERIFICATION 4 baseline: every one of them must stay
#: reachable from the routing reference even though none survive in the short
#: SessionStart form.
#:
#: nexus-dg7i6.2: nine command destinations became user-only
#: (``disable-model-invocation: true``) and the routing named the skill each
#: wrapped; ``/conexus:rdr-list`` became the CLI line ``nx rdr preamble
#: rdr-list`` (pinned by ``TestModelHiddenCommands``).
#: nexus-dg7i6.6: five of those skills (code-review, debugging, development,
#: query, test-validation) were retired as wrappers the model never loaded. Their
#: rows are gone: the agents they wrapped are dispatched directly (named in the
#: reference's routing tables and in ``GUIDANCE_IMPERATIVE``), and ``nx_answer``
#: replaced ``/conexus:query``. 33 rows remain.
_PRE_INVERSION_DESTINATIONS = frozenset(
    {
        "/conexus:analyze",
        "/conexus:codebase-analysis",  # was /conexus:analyze-code (nexus-dg7i6.2)
        "/conexus:architecture",
        "/conexus:brainstorming-gate",
        "/conexus:catalog",
        "/conexus:cli-controller",
        "/conexus:strategic-planning",  # was /conexus:create-plan (nexus-dg7i6.2)
        "/conexus:deep-analysis",
        "/conexus:document",
        "/conexus:enrich-plan",
        "/conexus:finishing-branch",
        "/conexus:git-worktrees",
        # nexus-cnzei.4: /conexus:knowledge-tidy (command) was merged into the
        # /conexus:knowledge-tidying skill, the sole entry point now.
        "/conexus:knowledge-tidying",
        "/conexus:nexus",
        "/conexus:pdf-process",
        "/conexus:phase-review-gate",
        "/conexus:plan-validation",  # was /conexus:plan-audit (nexus-dg7i6.2)
        "/conexus:rdr-accept",
        "/conexus:rdr-audit",
        "/conexus:rdr-close",
        "/conexus:rdr-create",
        "/conexus:rdr-gate",
        "/conexus:rdr-research",
        "/conexus:rdr-show",
        "/conexus:receiving-review",
        "/conexus:research-synthesis",  # was /conexus:research (nexus-dg7i6.2)
        # nexus-cnzei.4: the bare-verb "review" skill was renamed to
        # decision-drift-review. Destination moved, not dropped.
        "/conexus:decision-drift-review",
        "/conexus:serena-code-nav",
        "/conexus:substantive-critique",
        "/conexus:writing-nx-skills",
        "mcp__plugin_conexus_nexus__answer_plan_save",
        "mcp__plugin_conexus_nexus__answer_plan_search",
        "mcp__plugin_conexus_sequential",
    }
)

_DESTINATION_RE = re.compile(r"/conexus:[a-zA-Z0-9-]+|mcp__[a-zA-Z0-9_]+")


def _destinations(text: str) -> set[str]:
    return set(_DESTINATION_RE.findall(text))


# ── nexus-h33x8.5: byte budget + imperative-first ───────────────────────────


def test_guidance_imperative_under_byte_budget():
    """VERIFICATION 1: the SessionStart-only imperative stays small.
    A regression that re-inlines the routing menu trips this long
    before it could reach the shared 6,000-byte SessionStart total."""
    n = len(GUIDANCE_IMPERATIVE.encode("utf-8"))
    assert n < _IMPERATIVE_BUDGET_BYTES, (
        f"GUIDANCE_IMPERATIVE grew to {n} bytes, budget is "
        f"{_IMPERATIVE_BUDGET_BYTES} — did the routing menu creep back in?"
    )


def test_the_review_gate_line_assumes_no_bead_tracker():
    """nexus-sby49 D3: every user gets this line, and not every project tracks work in beads."""
    assert "each finding is a blocker or a tracked follow-up" in GUIDANCE_IMPERATIVE
    assert "or a bead" not in GUIDANCE_IMPERATIVE


def test_routing_statement_within_first_500_bytes():
    """VERIFICATION 1: the routing statement, not a preamble, leads.

    TONE CHANGED 2026-08-23 (nexus-dkotg). This asserted the literal
    "You MUST invoke `Skill`". That sentence was measured, not assumed,
    and it did not work: across 6 sandboxed runs of the eval corpus case
    that exercises exactly this (p01 using-nx-skills-generic-turn), the
    SessionStart hook fired, this text reached the model verbatim, and
    a conexus skill was invoked 1 time in 6. Three of those runs made
    ZERO Skill calls and went straight to Bash. The instruction was
    already maximal -- "hard rule, not a hint or a preference",
    "skipping is a defect" -- so writing it harder was the one remedy
    known to fail, because that IS what shipped.

    What this test protects is unchanged: the lead must state why
    routing helps, not preamble around it. Only the sentence it pins
    changed."""
    head = GUIDANCE_IMPERATIVE.encode("utf-8")[:500].decode("utf-8", errors="ignore")
    assert "Conexus skills and agents carry this project's accumulated practice" in head


def test_guidance_imperative_carries_no_routing_destinations():
    """The inversion's whole point: the command-spelled destination LIST
    stays off this channel. No ``/conexus:*`` spelling and no ``mcp__`` tool
    token appears in the short SessionStart form; it names a handful of
    agents and skills in bare form. The full list is in the routing
    reference (see test_all_destinations_still_reachable_from_the_routing_reference)."""
    assert _destinations(GUIDANCE_IMPERATIVE) == set()


def test_guidance_imperative_retains_trigger_conditions():
    """The "when" stays even though the "what" (destinations) left.
    A handful of the routing table's trigger conditions, reworded as
    conditions rather than destinations, must still be present so an
    agent recognizes it should route even without the menu."""
    lowered = GUIDANCE_IMPERATIVE.lower()
    for phrase in (
        "no design of record",
        "failed fix attempt",
        "quality gate",
        "reduced from many documents",
        "t1/t2/t3",
    ):
        assert phrase in lowered, f"trigger condition {phrase!r} missing from GUIDANCE_IMPERATIVE"


# ── nexus-dg7i6.6: destinations ─────────────────────────────────────────────

#: (trigger-condition phrase, destination token that must sit in the same text).
#: Each destination is a skill directory, an agent file, or an MCP tool the
#: routing reference names. Do not "fix" a red run by deleting a row: either the
#: text lost a destination or a destination was renamed.
_TRIGGER_DESTINATIONS: tuple[tuple[str, str], ...] = (
    ("failed fix attempt", "debugger"),
    ("no design of record", "brainstorming-gate"),
    ("cross-module", "strategic-planning"),
    ("quality gate", "code-review-expert"),
    ("quality gate", "substantive-critic"),
    ("quality gate", "test-validator"),
    ("quality gate", "plan-validation"),
    ("reduced from many documents", "nx_answer"),
    ("t1/t2/t3", "memory_search"),
    ("go unstored", "store_put"),
    ("phase/rdr boundary", "phase-review-gate"),
)


def _destination_exists(token: str) -> bool:
    return (
        (SKILLS_DIR / token / "SKILL.md").is_file()
        or (AGENTS_DIR / f"{token}.md").is_file()
        or token in ROUTING_MD.read_text(encoding="utf-8")
    )


def test_every_trigger_condition_still_carries_its_destination():
    lowered = GUIDANCE_IMPERATIVE.lower()
    for phrase, token in _TRIGGER_DESTINATIONS:
        assert phrase in lowered, (
            f"trigger-condition phrase {phrase!r} is missing from GUIDANCE_IMPERATIVE "
            "(src/nexus/session_start_guidance.py)"
        )
        assert f"`{token}`" in GUIDANCE_IMPERATIVE, (
            f"GUIDANCE_IMPERATIVE no longer names `{token}` for {phrase!r}"
        )
        assert _destination_exists(token), (
            f"`{token}` (named for {phrase!r}) is neither a conexus skill, a conexus agent, "
            "nor a term in orchestration/reference.md: the destination was renamed or retired"
        )


def test_every_name_the_session_start_hook_emits_is_a_skill_an_agent_or_a_tool(tmp_path):
    """Run the registered ``session-start`` hook and read what a user's session receives: every backticked name in it is a conexus skill,
    a conexus agent, or a registered Nexus tool, so the model is never pointed at nothing, a retired skill included. The
    ``orchestration`` skill, which the text names as the routing reference, is one of them."""
    from nexus.hooks.auto_approve import _ALLOWED_TOOLS  # noqa: PLC0415 -- the registered tool names (its drift guard keeps it whole)
    from tests.hooks._registered import Box, registrations  # noqa: PLC0415 -- the helper starts uv

    box = Box(tmp_path)
    box.fake("nx-hook", "from nexus._hook_runtime.entry import main\nmain()\n")
    (hook,) = [r.hook for r in registrations("SessionStart") if r.hook["args"][-1] == "session-start"]
    proc = box.run(hook, {"hook_event_name": "SessionStart", "source": "startup", "session_id": "guidance"})
    assert proc.returncode == 0, proc.stderr
    names = set(re.findall(r"`([^`]+)`", proc.stdout))
    assert "orchestration" in names, "the session start no longer names the routing skill"
    assert len(names) >= 10, f"only {sorted(names)} named: the hook printed no guidance"
    tools = {n.rsplit("__", 1)[-1] for n in _ALLOWED_TOOLS}
    nowhere = sorted(
        n for n in names
        if not (SKILLS_DIR / n / "SKILL.md").is_file() and not (AGENTS_DIR / f"{n}.md").is_file() and n not in tools
    )
    assert nowhere == [], f"the session start names {nowhere}: not a skill, an agent or a tool of this plugin"
    assert ROUTING_MD.is_file()


def test_all_destinations_still_reachable_from_the_routing_reference():
    """Every destination the SessionStart channel used to name is still
    reachable from the routing reference -- moved, not dropped. A guard against
    a future edit that drops a destination without updating its callers."""
    reachable = _destinations(ROUTING_MD.read_text(encoding="utf-8"))
    missing = _PRE_INVERSION_DESTINATIONS - reachable
    assert not missing, f"destinations dropped from orchestration/reference.md: {sorted(missing)}"
    assert len(_PRE_INVERSION_DESTINATIONS) == 33, "the frozen baseline changed size"


def test_guidance_imperative_is_nonempty():
    assert 200 < len(GUIDANCE_IMPERATIVE) < _IMPERATIVE_BUDGET_BYTES


# ── legacy_cat_channel_active: the interim double-emission guard ───────────


def _write_hooks_json(tmp_path: pathlib.Path, *, session_start_commands: list[str]) -> pathlib.Path:
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume|clear|compact",
                    "hooks": [
                        {"type": "command", "command": cmd, "timeout": 10}
                        for cmd in session_start_commands
                    ],
                }
            ]
        }
    }
    (hooks_dir / "hooks.json").write_text(json.dumps(payload))
    return tmp_path


class TestLegacyCatChannelActive:
    def test_no_plugin_root_fails_open(self, monkeypatch):
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
        assert legacy_cat_channel_active() is False

    def test_explicit_none_root_and_no_env_fails_open(self, monkeypatch):
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
        assert legacy_cat_channel_active(None) is False

    def test_legacy_entry_present_reports_active(self, tmp_path):
        root = _write_hooks_json(
            tmp_path,
            session_start_commands=[
                "nx upgrade --auto",
                "nx hook session-start",
                "cat $CLAUDE_PLUGIN_ROOT/skills/using-nx-skills/SKILL.md",
            ],
        )
        assert legacy_cat_channel_active(str(root)) is True

    def test_legacy_entry_absent_reports_inactive(self, tmp_path):
        root = _write_hooks_json(
            tmp_path,
            session_start_commands=[
                "nx upgrade --auto",
                "nx hook session-start",
            ],
        )
        assert legacy_cat_channel_active(str(root)) is False

    def test_missing_hooks_json_fails_open(self, tmp_path):
        # tmp_path has no hooks/hooks.json at all.
        assert legacy_cat_channel_active(str(tmp_path)) is False

    def test_malformed_hooks_json_fails_open(self, tmp_path):
        hooks_dir = tmp_path / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "hooks.json").write_text("not json {{")
        assert legacy_cat_channel_active(str(tmp_path)) is False

    def test_hooks_json_not_a_dict_fails_open(self, tmp_path):
        hooks_dir = tmp_path / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "hooks.json").write_text("[1, 2, 3]")
        assert legacy_cat_channel_active(str(tmp_path)) is False

    def test_env_var_used_when_no_explicit_root(self, tmp_path, monkeypatch):
        root = _write_hooks_json(
            tmp_path,
            session_start_commands=[
                "cat $CLAUDE_PLUGIN_ROOT/skills/using-nx-skills/SKILL.md",
            ],
        )
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
        assert legacy_cat_channel_active() is True


# ── guidance_block: the actual emission gate ────────────────────────────────


class TestGuidanceBlock:
    def test_emits_full_text_when_legacy_channel_absent(self, tmp_path):
        root = _write_hooks_json(tmp_path, session_start_commands=["nx hook session-start"])
        assert guidance_block(str(root)) == GUIDANCE_IMPERATIVE

    def test_suppressed_when_legacy_channel_present(self, tmp_path):
        root = _write_hooks_json(
            tmp_path,
            session_start_commands=[
                "cat $CLAUDE_PLUGIN_ROOT/skills/using-nx-skills/SKILL.md",
            ],
        )
        assert guidance_block(str(root)) == ""

    def test_emits_when_no_plugin_root_at_all(self, monkeypatch):
        """Bare CLI / dev / test invocation: no legacy channel could
        possibly be running, so fail-open means emit."""
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
        assert guidance_block() == GUIDANCE_IMPERATIVE


class TestRdrFactsBullet:
    """Sam 2026-12-10, RDR facts from T2: a project with an RDR directory gets one more bullet, routing RDR facts to T2 and an RDR's
    decisions to ``search``; a project with none gets ``GUIDANCE_IMPERATIVE`` alone."""

    def _open_channel(self, monkeypatch) -> None:
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)

    def test_a_project_with_no_rdr_directory_gets_the_imperative_alone(self, monkeypatch):
        self._open_channel(monkeypatch)
        assert guidance_block(rdr_dir=False) == GUIDANCE_IMPERATIVE == guidance_block()
        assert "RDR status" not in GUIDANCE_IMPERATIVE

    def test_the_bullet_is_added_before_the_closing_line_and_nothing_else_changes(self, monkeypatch):
        self._open_channel(monkeypatch)
        text = guidance_block(rdr_dir=True)
        assert text.count(RDR_FACTS_BULLET) == 1
        assert text.replace(RDR_FACTS_BULLET, "") == GUIDANCE_IMPERATIVE
        assert text.index(RDR_FACTS_BULLET) < text.index("Routing, review gate, rules:")
        assert text.index("`phase-review-gate`") < text.index(RDR_FACTS_BULLET), "the bullet follows the others"

    def test_the_bullet_names_the_real_t2_titles_the_file_fallback_and_the_decision_route(self):
        """The titles are the ones ``nx rdr`` writes: the project is named for the MAIN checkout, ``<id>`` holds status (and epic),
        ``<id>-gate-latest`` the gate outcome, ``<id>-research-<n>`` research; no T2 record means the file is read."""
        for needle in ("T2 `<main checkout>_rdr`", "`<id>` status", "`<id>-gate-latest`", "`<id>-research-<n>`", "else the file",
                       "decisions: `search` corpus `rdr`"):
            assert needle in RDR_FACTS_BULLET, needle
        assert "<repo>" not in RDR_FACTS_BULLET and "grep" not in RDR_FACTS_BULLET, "no reading of the file is forbidden"
        assert RDR_FACTS_BULLET.startswith("- ") and RDR_FACTS_BULLET.endswith("\n") and RDR_FACTS_BULLET.count("\n") == 1
        assert "nexus" not in RDR_FACTS_BULLET.lower(), "plugin text carries no nexus-specific name (the repo is a placeholder)"

    def test_the_imperative_with_the_bullet_is_inside_its_budget(self, monkeypatch):
        self._open_channel(monkeypatch)
        n = len(guidance_block(rdr_dir=True).encode("utf-8"))
        assert n < _IMPERATIVE_BUDGET_BYTES, f"{n}B >= {_IMPERATIVE_BUDGET_BYTES}B"
        assert n - len(GUIDANCE_IMPERATIVE.encode("utf-8")) == len(RDR_FACTS_BULLET.encode("utf-8")) <= 144

    def test_the_legacy_channel_still_silences_the_whole_block(self, tmp_path):
        root = _write_hooks_json(tmp_path, session_start_commands=["cat $CLAUDE_PLUGIN_ROOT/skills/using-nx-skills/SKILL.md"])
        assert guidance_block(str(root), rdr_dir=True) == ""

    def test_the_session_hook_adds_the_bullet_only_in_a_project_with_an_rdr_directory(self, monkeypatch, tmp_path):
        self._open_channel(monkeypatch)
        plain, with_rdr = tmp_path / "plain", tmp_path / "with-rdr"
        plain.mkdir()
        (with_rdr / "docs" / "rdr").mkdir(parents=True)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(plain))
        assert RDR_FACTS_BULLET not in _guidance_imperative_block()
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(with_rdr))
        assert RDR_FACTS_BULLET in _guidance_imperative_block()

    def test_a_configured_rdr_path_counts(self, monkeypatch, tmp_path):
        self._open_channel(monkeypatch)
        (tmp_path / "design" / "records").mkdir(parents=True)
        (tmp_path / ".nexus.yml").write_text("indexing:\n  rdr_paths: [design/records]\n", encoding="utf-8")
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
        assert RDR_FACTS_BULLET in _guidance_imperative_block()


def test_guidance_imperative_does_not_tell_sessions_to_use_the_step_log_tool():
    """nexus-cn11i (GH #1661): step-logging guidance in the system prompt, together with a task that demands a count
    of recorded steps, gets requests stopped with [reasoning_extraction]; the SessionStart guidance carries no
    sequential-thinking rule, so no session receives the guidance half from here."""
    lowered = GUIDANCE_IMPERATIVE.lower()
    assert "sequential" not in lowered and "sequentialthinking" not in lowered



class TestRdrFactsGateFailsClosed:
    """The SessionStart gate leaves the bullet out when the probe cannot read the project directory, as SubagentStart's gate does
    (``session_context._has_rdr_dir`` names the index topic on any doubt; this gate must not)."""

    def test_a_probe_that_raises_leaves_the_bullet_out(self, monkeypatch, tmp_path):
        (tmp_path / "docs" / "rdr").mkdir(parents=True)
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
        assert _project_has_rdr_dir() is True

        def boom(_root):
            raise OSError("unreadable")

        monkeypatch.setattr("nexus.hooks.rdr_verb._rdr_dir", boom)
        assert _project_has_rdr_dir() is False
