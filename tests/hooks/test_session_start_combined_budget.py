# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: plugin
# guards: nexus-h33x8.5; src/nexus/hooks/session_context.py,src/nexus/hooks/session_start_verb.py,sn/hooks/scripts/session-start-section.md
# class: A
"""The SessionStart byte budget: what nexus injects on every start, summed from the REAL renders.

History. nexus-h33x8.5 first held this sum under 6,000 bytes against a 12,817-byte baseline. By 2026-11 it had crept back to
7-9 KB on resume, clear and fork (the reference blocks: the T2 memory scan, ready beads, the bd primer, the capabilities
block, the Knowledge Map and the RDR count were half of it). SessionStart progressive disclosure (T2
nexus/design-sessionstart-progressive-disclosure-2026-11-20, approved by Sam) moved those blocks behind ``nx brief <topic>``
and lowered the ceilings here to the measured values, so the total cannot creep back unnoticed. The topics memory, beads, caps, map and rdr were removed on Sam's ruling of 2026-12-20 (nexus-hczdo), which took the
hook's index line from 227 B to 78 B; rewording it to read on its own made it 73 B.

What is counted, per start (the always-on set):

* guidance: the REAL ``nx hook session-start`` render, with the REAL mailbox-arm instruction (a budget that measured it with its
  largest conditional block absent would not be a budget), the stale-process probe mocked for determinism.
* the context hook: the REAL ``session_context.run`` output, with the one identity-notes line at its worst case (six titles at
  the 60-character cut and the capped overflow note, through the real render) and no threads due. That is the T1 contract,
  the notes line, the one static ``nx brief me`` index line, and nothing else; the hygiene block fires only on a stale cache.
* sn's static ``session-start-section.md``: a plain file read, and not ours, so it is counted separately in the bounded sum.
* a ``/clear`` start also prints the RDR-253 Step 6 resume line, at its 400-byte cap plus the blank line before it.

Conditional lines, each with its own allowance on top of the ceilings (a start that has one is over the unconditional figure
by at most that much, and the tests below hold each and all of them together):

* the resume line on ``clear`` (402 B);
* one line about earlier ``session-start`` hooks that did not finish (nexus-fban1), printed once by a later start (its
  allowance is 300 B and the blank line before it);
* the fire-only T2 line, ``WARNING: T2 memory unreachable`` or the stale-substrate warning, capped at
  ``t2_prefix_scan.REACHABILITY_LINE_MAX`` (nexus-8fvp2: T2 trouble is never silent, so the probe survived the scan's move);
* ``bd prime`` for a project whose beads plugin is off (nexus-dg7i6.4: its only primer), here the 992-byte repo
  ``.beads/PRIME.md``; with the plugin on it is the plugin's own output and not counted;
* the three conditional lines the GUIDANCE emitter can add, which the ceilings do NOT measure (the render is called with a clean
  probe): the stale-MCP NOTE (a running ``nx-mcp`` older than the install), the identity notice (the session's bound identity),
  and the memory-curation line (``nx memory curate`` is due).

Not counted, and why: the fire-only notices (setup, preflight failure, mcp-connect timeout, version lockstep, RDR remedy and
unchecked-fix lines, hygiene), which are zero on a healthy start; and the compaction checkpoint, a state snapshot that fires on
``compact`` only and is capped at 8,192 bytes by its own test. Per-event measurements are in the build record.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from nexus.hooks import identity_notes, session_context, session_start_runs, t2_prefix_scan

#: Sam's ceilings (T2 nexus/sam-ruling-clear-start-bytes-2026-11-20): 3,200 B for every start but /clear, 3,600 B for /clear,
#: which also prints the resume line. Measured on the progressive-disclosure build: guidance 1,900 B + hook 1,279 B = 3,179 B,
#: and 3,581 B on /clear with the resume line at its 400-byte cap. Measured at nexus-hczdo: guidance 1,943 B + hook 1,094 B = 3,037 B.
_COMBINED_BUDGET_BYTES = 3200
_CLEAR_COMBINED_BUDGET_BYTES = 3600

#: Measured at nexus-hczdo: guidance 1,943 B + hook 1,094 B + sn static 1,143 B = 4,180 B (4,322 B on the progressive-disclosure build); the ceiling is 4.8% over it.
_BOUNDED_SESSIONSTART_BUDGET_BYTES = 4380

#: The hook's own always-on output with no notes line and no threads due: 1,094 B measured (the T1 contract and the 73 B index
#: line that names only ``me``, joins), down from 1,248 B before nexus-hczdo removed the other five topics. A notes line adds up
#: to its 300 B cap. The ceiling is 6% over the measured value, and the floor assertion below (0.9 of it) fails when the text shrinks again.
_HOOK_ALWAYS_ON_BUDGET_BYTES = 1160

#: The conditional lines' allowances (see the module docstring). Each is its cap plus the join before it.
_T2_LINE_ALLOWANCE = t2_prefix_scan.REACHABILITY_LINE_MAX + 1
_LOST_START_ALLOWANCE = 300 + 2
_BD_PRIME_REPO_FILE = Path(__file__).resolve().parents[2] / ".beads" / "PRIME.md"

_SN_SESSION_START_SECTION = (
    Path(__file__).resolve().parents[2] / "sn" / "hooks" / "scripts" / "session-start-section.md"
)

#: nexus-6konb.12 (MM-3.4 fix 2): a uuid4()-shaped, 36-char session id -- the
#: real ``CLAUDE_CODE_SESSION_ID`` / ``generate_session_id()`` shape -- not
#: the short synthetic literal this pin used before. See
#: ``TestGuidanceByteBudgetIntegration._REAL_SESSION_ID`` in
#: tests/test_hooks.py for the sibling pin and the measured-vs-fictional
#: history this matches.
_REAL_SESSION_ID = "8154ea0d-6649-4a18-9ef7-ea42818188b0"


def _identity_notes_worst_case() -> list[str]:
    return identity_notes._render("i123", ["x" * 100 + str(i) for i in range(60)], capped=True)


def _real_hook_output(monkeypatch, tmp_path: Path, notes: list[str] | None = None, *, t2_line: list[str] | None = None,
                      prime: list[str] | None = None) -> str:
    """The real ``session_context.run`` output for a session id, in an empty config dir, with no threads due and the notes
    line *notes* (default: the worst case)."""
    notes = _identity_notes_worst_case() if notes is None else notes
    # nexus-sby49.3: the budget bounds the LARGEST start, the maintainer's in a project with beads and an RDR directory
    # (the dispatch sentence, the full index line). A user's start is smaller; its own cases are in test_session_context.py.
    from nexus.hooks import _audience

    flag = tmp_path / "acct" / ".config" / "nexus" / "maintainer-profile"
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text("", encoding="utf-8")
    monkeypatch.setattr(_audience, "_ACCOUNT_HOME_OVERRIDE", str(tmp_path / "acct"))
    (tmp_path / ".beads").mkdir(exist_ok=True)
    (tmp_path / "docs" / "rdr").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("nexus.hooks.board_due.due_lines", lambda sid, **k: [])
    monkeypatch.setattr(identity_notes, "notes_lines", lambda sid, **k: list(notes))
    monkeypatch.setattr(session_context, "_t2_reachability_lines", lambda project: list(t2_line or []))
    monkeypatch.setattr(session_context, "_render_bd_prime", lambda project_dir: list(prime or []))
    return session_context.run({"session_id": _REAL_SESSION_ID}).stdout or ""


def _real_guidance_emitter_output() -> str:
    """The REAL ``nx hook session-start`` emitter output, via the
    side-effect-free :func:`nexus.hooks.render_session_start`
    (nexus-cnzei.2 item 8: no writer to mock any more, the render never
    calls any session, marker or lease writer, so this
    no longer needs to patch one). Stale-process probe mocked, matching
    ``TestGuidanceByteBudgetIntegration`` in tests/test_hooks.py; the
    mailbox-arm text is supplied directly as the REAL rendered
    instruction (never ``""``) for the same reason
    ``TestGuidanceByteBudgetIntegration`` does: a budget that measures an
    emitter with its largest conditional block silently absent is not a
    budget."""
    from nexus.hooks import render_session_start
    from nexus.mailbox_arm import mailbox_arm_instruction

    class _FakeSkewReport:
        def __init__(self) -> None:
            self.stale: list = []

    # Sam 2026-12-10, RDR facts from T2: the emitter adds one bullet in a project with an RDR directory. The budget bounds the
    # LARGEST start, so the gate is held on and the bullet is always in the measure, whatever directory the test runs from.
    with patch(
        "nexus.upgrade_finish.detect_stale_processes",
        return_value=_FakeSkewReport(),
    ), patch("nexus.hooks._project_has_rdr_dir", return_value=True):
        return render_session_start(
            _REAL_SESSION_ID,
            mailbox_arm_text=f"\n\n{mailbox_arm_instruction()}",
        )


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def test_combined_sessionstart_total_stays_under_its_ceiling(monkeypatch, tmp_path: Path) -> None:
    """The two emitters nexus controls, summed: the guidance and the context hook. The ceiling is the measured value rounded up
    a little (progressive disclosure target: about 3 KB on resume, clear and fork, from 7-9 KB)."""
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    guidance_bytes = _bytes(_real_guidance_emitter_output())
    hook_bytes = _bytes(_real_hook_output(monkeypatch, tmp_path))
    combined = guidance_bytes + hook_bytes
    assert combined < _COMBINED_BUDGET_BYTES, (
        f"combined SessionStart total {combined}B (guidance {guidance_bytes}B + context hook {hook_bytes}B) "
        f">= budget {_COMBINED_BUDGET_BYTES}B: drop reference context instead of raising the ceiling"
    )
    assert combined > _COMBINED_BUDGET_BYTES * 0.9, (
        f"{combined}B is far under {_COMBINED_BUDGET_BYTES}B: the ceiling is no longer the measured value, so it no longer "
        "catches creep; re-measure and lower it"
    )


def test_the_context_hook_prints_only_the_always_on_set(monkeypatch, tmp_path: Path) -> None:
    """The hook's own output: the T1 contract, the notes line, the index line. Nothing that used to sit behind ``nx brief`` is in it,
    and its size is held where the reference blocks cannot return."""
    out = _real_hook_output(monkeypatch, tmp_path)
    assert _bytes(out) < _HOOK_ALWAYS_ON_BUDGET_BYTES, f"{_bytes(out)}B >= {_HOOK_ALWAYS_ON_BUDGET_BYTES}B"
    assert _bytes(out) > _HOOK_ALWAYS_ON_BUDGET_BYTES * 0.9, f"{_bytes(out)}B: re-measure and lower the ceiling"
    lines = [ln for ln in out.split("\n") if ln]
    assert lines[0].startswith("## T1:") and lines[-1] == session_context.BRIEF_INDEX_LINE
    assert "`nx brief me`" in lines[-1], "the index line names the one topic left"
    for moved in ("## T2 Memory", "## Ready Beads", "## nx Capabilities", "## Knowledge Map"):
        assert moved not in out


def test_sessionstart_bounded_components_under_budget(monkeypatch, tmp_path: Path) -> None:
    """The guidance, the context hook and sn's static section, summed: what a healthy start shows the model (the plugin's own
    ``bd prime`` and the fire-only notices are not counted; see the module docstring)."""
    assert _SN_SESSION_START_SECTION.exists(), (
        f"{_SN_SESSION_START_SECTION} missing — sn plugin layout changed; update this census's file list"
    )
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    guidance_bytes = _bytes(_real_guidance_emitter_output())
    hook_bytes = _bytes(_real_hook_output(monkeypatch, tmp_path))
    sn_bytes = len(_SN_SESSION_START_SECTION.read_bytes())
    total = guidance_bytes + hook_bytes + sn_bytes
    assert total < _BOUNDED_SESSIONSTART_BUDGET_BYTES, (
        f"bounded SessionStart components {total}B (guidance {guidance_bytes}B + context hook {hook_bytes}B + sn static "
        f"{sn_bytes}B) >= budget {_BOUNDED_SESSIONSTART_BUDGET_BYTES}B"
    )


def test_the_identity_notes_line_is_one_line_inside_its_cap_and_counted_in_the_hook_output(monkeypatch, tmp_path: Path) -> None:
    """RDR-253 Step 6 part 3 adds exactly one SessionStart line, at most ``identity_notes.MAX_LINE`` bytes, and the budget above
    is measured with it present at its worst case (a measurement that left it out would measure a hook that no longer exists)."""
    worst = _identity_notes_worst_case()
    assert len(worst) == 1 and _bytes(worst[0]) <= identity_notes.MAX_LINE
    assert worst[0] in _real_hook_output(monkeypatch, tmp_path).split("\n")


def test_a_typical_notes_line_leaves_room_under_the_ceiling(monkeypatch, tmp_path: Path) -> None:
    """The ceiling is for the worst case; a typical seat (five short titles) is well under it, so the worst case is not what
    every session pays."""
    typical = identity_notes._render("i5", ["design-of-record", "open-questions", "startup", "recurring-commands", "owns"], capped=False)
    assert _bytes(_real_hook_output(monkeypatch, tmp_path, typical)) < _bytes(_real_hook_output(monkeypatch, tmp_path)) - 100


def test_the_resume_line_on_clear_is_counted_and_composes_with_the_other_new_lines(monkeypatch, tmp_path: Path) -> None:
    """RDR-253 Step 6 part 2: a ``/clear`` start also prints one resume line, at most 400 bytes plus the blank line before
    it. The resume line has its own allowance on top of the bounded ceiling, so it neither eats the headroom the notes line was
    measured against nor can be hidden by it: the components stay under the ceiling, and with the worst resume line added they
    stay under the ceiling plus that allowance. A ``clear`` start is the largest of the five by exactly this line."""
    from datetime import datetime, timedelta, timezone

    from nexus.hooks import resume_line

    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    written = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    worst = {"id": "1", "tags": "resume-pointer",
             "content": f"resume {written} | thread: " + "\U0001f600" * 300 + " | worktree: /w/" + "x" * 900 + " | state: " + "y " * 600}

    class Store:
        def list_entries(self):
            return [worst]

    line = resume_line.with_resume_line("", {"source": "clear"}, open_store=lambda: Store())
    assert line and "\n" not in line, "exactly one line"
    added = _bytes(line) + 2
    allowance = resume_line.MAX_BYTES + 2
    assert added <= allowance == 402, f"the resume line is {added} bytes with its blank line; the design says about 400"
    base = (_bytes(_real_guidance_emitter_output()) + _bytes(_real_hook_output(monkeypatch, tmp_path))
            + len(_SN_SESSION_START_SECTION.read_bytes()))
    assert base < _BOUNDED_SESSIONSTART_BUDGET_BYTES, f"{base}B without the resume line >= {_BOUNDED_SESSIONSTART_BUDGET_BYTES}B"
    assert base + added < _BOUNDED_SESSIONSTART_BUDGET_BYTES + allowance
    clear = _bytes(_real_guidance_emitter_output()) + _bytes(_real_hook_output(monkeypatch, tmp_path)) + added
    assert clear <= _CLEAR_COMBINED_BUDGET_BYTES, f"a /clear start is {clear}B, over Sam's {_CLEAR_COMBINED_BUDGET_BYTES}B"
    for source in ("startup", "resume", "compact", "fork"):
        assert resume_line.with_resume_line("", {"source": source}, open_store=lambda: Store()) == "", f"no line on {source}"


def test_each_conditional_line_at_its_cap_stays_inside_its_allowance(monkeypatch, tmp_path: Path) -> None:
    """The fire-only T2 line and ``bd prime`` (beads plugin off), each at its worst case, through the real hook."""
    base = _bytes(_real_hook_output(monkeypatch, tmp_path))
    worst_t2 = [t2_prefix_scan._one_capped_line("WARNING: T2 memory unreachable: " + "x" * 5000)]
    assert _bytes(worst_t2[0]) <= t2_prefix_scan.REACHABILITY_LINE_MAX
    with_t2 = _bytes(_real_hook_output(monkeypatch, tmp_path, t2_line=worst_t2))
    assert 0 < with_t2 - base <= _T2_LINE_ALLOWANCE, with_t2 - base
    assert _BD_PRIME_REPO_FILE.exists(), "this repo's own primer is the measured one"
    prime = [_BD_PRIME_REPO_FILE.read_text(encoding="utf-8").strip(), ""]
    with_prime = _bytes(_real_hook_output(monkeypatch, tmp_path, prime=prime))
    assert 0 < with_prime - base <= _bytes(prime[0]) + 2, with_prime - base
    assert _bytes(prime[0]) < 1100, "a primer this large is its own budget decision"


def test_every_conditional_line_together_stays_inside_the_bounded_ceiling_plus_their_allowances(monkeypatch, tmp_path: Path) -> None:
    """A clear start in a beads-off repo with T2 down: the worst start. It is the sum of the unconditional ceiling and each
    allowance, nothing hidden (the three conditional guidance lines are named in the module docstring and not measured)."""
    prime = [_BD_PRIME_REPO_FILE.read_text(encoding="utf-8").strip(), ""]
    worst_t2 = [t2_prefix_scan._one_capped_line("WARNING: T2 memory unreachable: " + "x" * 5000)]
    hook = _bytes(_real_hook_output(monkeypatch, tmp_path, t2_line=worst_t2, prime=prime))
    lost = _bytes(_worst_lost_start_line())
    assert lost + 2 <= _LOST_START_ALLOWANCE, f"the lost-start line is {lost}B"
    total = (_bytes(_real_guidance_emitter_output()) + hook + len(_SN_SESSION_START_SECTION.read_bytes()) + 402 + lost + 2)
    ceiling = (_BOUNDED_SESSIONSTART_BUDGET_BYTES + 402 + _T2_LINE_ALLOWANCE + _bytes(prime[0]) + 2
               + _LOST_START_ALLOWANCE)
    assert total < ceiling, f"{total}B >= {ceiling}B"


def _worst_lost_start_line() -> str:
    """The longest line about lost starts, through the real render: a clear start, more before it, a long limit."""
    run = session_start_runs.Run(Path("m"), "f" * 36, "clear", 1, 1, None, 4_000_000_000.0, 99999.0, False)
    return session_start_runs.report_line([run] * 100)
