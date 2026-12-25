# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""The engine-release skill must not drift from the rehearsal harness it drives.

Instance of nexus-1e2eh ("release-only procedures rot silently: mechanize a
sweep so a deleted verb/contract cannot leave a gate naming it"). Release-only
scripts are exercised once per cut, by a human following a checklist, so nothing
catches a checklist that has gone stale — until the cut fails, or worse, until a
gate is silently skipped.

FOUR incidents, in BOTH directions:

  * v0.1.53 -> v0.1.54: a release-only script nobody swept when the contract
    under it changed.
  * RDR-155 P4b retired ``--guided`` / ``--cold`` / ``--hole-punch``; the skill
    kept prescribing ``--guided`` for one more cut and would have failed the
    next one at the gate.
  * The same retirement took the published-artifact gate with it.
  * 2026-07-25 (this file): the INVERSE. ``nexus-1ddsy`` rebuilt that gate as
    ``--acquire`` and used it in production to gate v0.1.55, but the skill still
    said "CURRENTLY NO LEG / BROKEN, escalate to Hal". A stale *banner* is as
    costly as a stale flag: it sends the operator to escalate a decision that
    was already made, and invites re-proposing an option Hal had refused.

So the guard is BIDIRECTIONAL — one direction per failure mode:

  forward  every flag the skill PRESCRIBES must be a live, non-retired flag.
           Catches the skill naming something deleted.
  reverse  every standalone journey the harness DEFINES must be named somewhere
           in the skill. Catches a gate landing in the harness that the skill
           never learns about — the 2026-07-25 class.

``run.sh`` is the single source of truth; the skill is checked against it. This
deliberately does NOT assert prose quality, only that no flag can be prescribed
that does not work and no journey can exist that the checklist has never heard
of.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import check_engine_release_floor as gate
import pytest
import yaml

from nexus import ci_service_verdict as v
from nexus.engine_version import REQUIRED_ENGINE_VERSION

REPO_ROOT = Path(__file__).parent.parent
RUN_SH = REPO_ROOT / "tests" / "e2e" / "migration-rehearsal" / "run.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "engine-release" / "SKILL.md"

#: ``--flag)   VAR=1 ;;`` in the arg-parse case block. ``=1`` deliberately:
#: it selects behaviour flags and skips ``--no-build) DO_BUILD=0``.
_CASE_RE = re.compile(r"^\s*(--[a-z][a-z-]*)\)\s*([A-Z_]+)=1", re.M)

#: The retirement refusal: ``if [ "$GUIDED" = 1 ] || ... ; then`` followed by a
#: ``RETIRED`` echo. Matched on the echo so a renamed guard variable cannot
#: silently empty the retired set.
_RETIRED_BLOCK_RE = re.compile(
    r"^if ((?:\[ \"\$[A-Z_]+\" = 1 \](?: \|\| )?)+); then\n\s*echo \"RETIRED",
    re.M,
)
_VAR_IN_COND_RE = re.compile(r"\$([A-Z_]+)")

#: ``"--acquire is a standalone published-artifact gate..."`` — the harness's own
#: statement that a flag is a standalone journey.
_STANDALONE_GUARD_RE = re.compile(r"\"(--[a-z][a-z-]*) is a standalone")

_FENCE_RE = re.compile(r"```(?:bash|sh)?\n(.*?)```", re.S)
_PRESCRIBED_RE = re.compile(r"run\.sh\s+((?:--[a-z][a-z-]*\s*)+)")


def _run_sh() -> str:
    return RUN_SH.read_text(encoding="utf-8")


def _skill() -> str:
    return SKILL.read_text(encoding="utf-8")


def _live_flags() -> dict[str, str]:
    """flag -> guard variable, for every flag the arg loop accepts."""
    return {m.group(1): m.group(2) for m in _CASE_RE.finditer(_run_sh())}


def _retired_flags() -> set[str]:
    src = _run_sh()
    m = _RETIRED_BLOCK_RE.search(src)
    if m is None:
        return set()
    retired_vars = set(_VAR_IN_COND_RE.findall(m.group(1)))
    return {f for f, var in _live_flags().items() if var in retired_vars}


def _standalone_flags() -> set[str]:
    """Journeys the harness itself calls standalone — its own words, two ways."""
    src = _run_sh()
    flags = set(_STANDALONE_GUARD_RE.findall(src))
    for line in src.splitlines():
        m = _CASE_RE.match(line)
        if m and "standalone" in line.split("#", 1)[-1]:
            flags.add(m.group(1))
    return flags & set(_live_flags())


def _prescribed_flags() -> set[str]:
    """Flags the skill tells the operator to RUN — fenced commands only.

    Prose is excluded on purpose: the skill legitimately *names* retired flags
    when explaining why they are retired, and that must not read as a
    prescription.
    """
    out: set[str] = set()
    for fence in _FENCE_RE.findall(_skill()):
        for group in _PRESCRIBED_RE.findall(fence):
            out.update(re.findall(r"--[a-z][a-z-]*", group))
    return out


# ── Non-vacuity ─────────────────────────────────────────────────────────────


def test_parsers_are_not_vacuous() -> None:
    """Every assertion below is `for x in <parsed set>` — an empty set passes
    vacuously. If the parse breaks (reworded guard, restructured case block),
    fail HERE rather than let the real guards go quietly green."""
    live = _live_flags()
    # Cleanup step 11 (nexus-0r1uz) deleted every journey but these two, and
    # with them the RETIRED refusal block: the retired set is empty now, kept
    # wired so a future retirement is policed the same way.
    assert set(live) == {"--package-upgrade", "--acquire"}, sorted(live)

    standalone = _standalone_flags()
    assert standalone == {"--package-upgrade", "--acquire"}, (
        f"standalone parse looks broken: {sorted(standalone)}"
    )

    prescribed = _prescribed_flags()
    assert prescribed, "skill prescribes no run.sh flags; fence parse broke"
    assert "--acquire" in prescribed, sorted(prescribed)


# ── Forward: the skill cannot prescribe something that does not work ────────


def test_skill_prescribes_only_live_flags() -> None:
    live = set(_live_flags())
    unknown = sorted(_prescribed_flags() - live)
    assert not unknown, (
        f"engine-release skill prescribes flag(s) run.sh does not accept: "
        f"{unknown}. run.sh exits 2 on an unknown arg, so the next cut fails at "
        f"the gate. Live flags: {sorted(live)}"
    )


def test_skill_does_not_prescribe_retired_flags() -> None:
    retired = _retired_flags()
    prescribed_retired = sorted(_prescribed_flags() & retired)
    assert not prescribed_retired, (
        f"engine-release skill prescribes RETIRED flag(s): {prescribed_retired}. "
        "run.sh refuses these pre-build with a RETIRED message and exits 2. "
        "This is the exact incident that left the skill naming --guided for a "
        "cut after RDR-155 P4b retired it."
    )


# ── Reverse: a journey cannot exist that the checklist never heard of ──────


def test_every_live_standalone_journey_is_named_in_the_skill() -> None:
    """The 2026-07-25 class: --acquire landed in the harness (nexus-1ddsy) and
    gated v0.1.55 in production while the skill still declared the step broken.

    'Named' is deliberately loose — a mention anywhere in the skill is enough.
    The point is that a new gate cannot land invisibly, not that the skill must
    describe it in any particular section.
    """
    skill = _skill()
    missing = sorted(
        f for f in _standalone_flags() - _retired_flags()
        if f not in skill
    )
    assert not missing, (
        f"run.sh defines standalone journey/gate flag(s) the engine-release "
        f"skill never mentions: {missing}. A gate the checklist does not name "
        f"is a gate that does not get run."
    )


@pytest.mark.parametrize("flag", ["--acquire"])
def test_the_release_gates_are_prescribed_as_commands(flag: str) -> None:
    """--acquire (post-publish, the PUBLISHED bytes) is the run.sh gate the skill
    must give the operator a runnable command for. --package-upgrade left this
    list with audit cut 7 (Sam 2026-11-10, nexus-jh1f2): Step 5b.1 runs the
    user's-seat upgrade rehearsal instead (pinned below), and the
    --package-upgrade leg itself runs in the PyPI release skill's Step 1.

    Mentioning them is not enough — the failure mode being guarded is a step
    degrading into prose nobody executes. The published artifact is different
    bytes from any locally built candidate (full native build, codesign,
    cosign, PG-bundle packaging), so a workflow-introduced defect is invisible
    to every local gate by construction (nexus-2oh5q).
    """
    assert flag in _prescribed_flags(), (
        f"{flag} is not prescribed as a runnable command in the engine-release "
        f"skill. Hal REFUSED accepting this gap on 2026-07-24 (nexus-1ddsy); "
        f"the gate historically caught nexus-pi3s3 + nexus-qeoxf, defects in "
        f"published bytes that every local suite missed."
    )


def test_step_5b1_prescribes_the_user_seat_upgrade_rehearsal() -> None:
    """Audit cut 7 (Sam 2026-11-10, nexus-jh1f2): a schema- or data-carrying tag's
    representative-scale rehearsal is tests/e2e/upgrade-rehearsal.sh (release Step
    6e, nexus-f3yqd.5) as a runnable command, on the tag's published bytes: run from
    a tree that pins the tag, never with --engine-jar."""
    skill = _skill()
    start = skill.index("### 5b.")
    step = skill[start : skill.index("\n2. ", start)]
    fenced = "\n".join(_FENCE_RE.findall(step))
    # Release-process deep cut (Sam 2026-12-15, nexus-zzbtl.22): a paired cut skips the engine-time
    # run because the client release's own Step 6e covers it; an unpaired cut keeps it.
    assert "A paired cut skips this item" in step, "5b.1 must say a paired cut skips the engine-time rehearsal"
    assert "An unpaired cut runs it" in step, "5b.1 must keep the rehearsal for an unpaired cut"
    assert "tests/e2e/upgrade-rehearsal.sh" in fenced, "5b.1 has no runnable rehearsal command"
    assert "--engine-jar" not in fenced, "5b.1 must drive the published binary, not a jar"
    assert "run.sh --package-upgrade" not in fenced, "5b.1 still runs the retired toy-seed leg"
    assert "REQUIRED_ENGINE_VERSION" in step, "5b.1 must say the tree pins this tag"
    assert "NEXUS_SERVICE_JAR" in step, "5b.1 must rule out the environment's jar override too"
    assert "every line must name this tag" in step, "5b.1 must have the operator read the served engine"
    assert "--expect-engine X.Y.Z" in fenced, "5b.1 must have the driver check the tag itself"


# ── The one-engine-identity directive, as a test (Hal 2026-07-15) ────────────
#
# "A conexus release installs the engine it was built and validated with. Every
# install path. There is no 'floor.' ... Treat any reappearance of 'compatibility
# floor' semantics in code, docs, or checklists as a defect and flag it."
#
# That directive was issued emphatically after the 14h GH #1402 incident and
# lived only as prose. Nine days later the checklists still carried the exact
# clause it bans ("the floor is a minimum, not 'latest'", "ONLY if the release
# hard-requires the new engine's features"), which is what authorized leaving
# REQUIRED_ENGINE_VERSION at v0.1.52 across engine tags .53 .54 .55 .56 — the
# 2026-07-14 v0.1.42 incident, recurring, for the same stated reason.
#
# Prose directives depend on a reader noticing. This does not.

#: nexus-2ziaz (2026-10-14): the verbatim § Engine-service release moved here
#: and is the authority; AGENTS.md keeps the short rules, so both are pinned.
#: Anchored on REPO_ROOT / "docs" so scripts/select_docs_reader_tests.py picks
#: this file for a docs-only push that edits the authority.
ENGINE_RELEASE_AUTHORITY = REPO_ROOT / "docs" / "agents" / "engine-service-release.md"

GOVERNANCE_DOCS = (
    # The engine section moved verbatim from AGENTS.md to a path-scoped rule
    # (loads when service/** or engine_version.py is read), 2026-10-15.
    ".claude/rules/releases-and-engine.md",
    ENGINE_RELEASE_AUTHORITY.relative_to(REPO_ROOT).as_posix(),
    ".claude/skills/release/SKILL.md",
    ".claude/skills/engine-release/SKILL.md",
)

#: Conditional-bump connectives. The BANNED_DOCTRINE list below catches the four
#: phrasings that have literally recurred; it does NOT survive a rewrite — the
#: test-validator built a working bypass on 2026-07-25:
#:
#:   "...follows the ONE engine identity model... REQUIRED_ENGINE_VERSION should
#:    be treated as a lower bound: bump it only when a shipped feature genuinely
#:    needs the newer engine..."
#:
#: which contains the required phrase, none of the banned ones, and means exactly
#: the retired thing. So the semantic being smuggled back in is targeted directly:
#: CONDITIONALITY attached to the bump. Scoped to a window around
#: REQUIRED_ENGINE_VERSION so ordinary conditional prose elsewhere is untouched.
_CONDITIONAL_BUMP_CUES = (
    "lower bound",
    "upper bound",
    "minimum",
    "only when",
    "only if",
    "unless the release",
    "as needed",
    "when necessary",
    "if required",
)

#: Negations of the retired concept. Prose that says the pin is NOT a minimum /
#: NOT a floor / NOT a lower bound is stating the rule correctly and must not be
#: flagged for containing the word it is rejecting.
#: Matched against the text IMMEDIATELY PRECEDING a cue. A cue introduced by a
#: negator is the rule being stated correctly — including the common form where
#: the doc QUOTES the retired phrasing in order to reject it:
#:     unconditionally, not "only if the release needs the features"
#: which is why the optional quote mark is part of the pattern.
_NEGATED_RE = re.compile(
    r"\b(?:not|no|never|no longer|rather than|instead of)\s+"
    r"(?:a\s+|an\s+|the\s+)?"
    r"(?:\w+\s+){0,2}"          # "not a COMPATIBILITY minimum"
    r"[\"'\u201c\u2018]?\s*$",  # "not \"only if ...\""
)

#: Lines either side of a REQUIRED_ENGINE_VERSION mention that count as "near".
#: Narrow on purpose: the whole doc legitimately contains "only if" elsewhere.
_NEAR_WINDOW = 4

#: Phrases that re-establish floor/minimum semantics as CURRENT doctrine.
#: Deliberately NOT the bare word "floor": these files legitimately narrate the
#: incidents that produced the directive ("the floor moved to v0.1.34 while the
#: pin sat at v0.1.36"), and banning the word would force deleting the very
#: history that explains why the rule exists.
_BANNED_DOCTRINE = (
    "floor is a minimum",
    "compatibility floor",
    "ONLY if the release hard-requires",
    "advertises engine-side fixes",
    "only when the compatible engine-service version advances",
    "not bumped every release",
)

#: At least one must appear in each governance doc — the positive half. Without
#: it, deleting the guidance entirely would pass the ban check.
_REQUIRED_DOCTRINE = (
    "ONE engine identity",
    "ONE engine IDENTITY",
    "engine it was built and gated with",
    "built and validated with",
)


@pytest.mark.parametrize("doc", GOVERNANCE_DOCS)
def test_governance_doc_carries_no_floor_semantics(doc: str) -> None:
    path = REPO_ROOT / doc
    assert path.is_file(), f"governance doc moved: {doc}"
    text = path.read_text(encoding="utf-8")
    found = sorted(p for p in _BANNED_DOCTRINE if p.lower() in text.lower())
    assert not found, (
        f"{doc} reintroduces compatibility-floor semantics: {found}. Hal directive "
        f"2026-07-15: a release installs the engine it was built and gated with, on "
        f"EVERY install path — not a minimum, not a range. That carve-out is what "
        f"left local-mode installs on v0.1.52 across four gated engine tags."
    )


@pytest.mark.parametrize("doc", GOVERNANCE_DOCS)
def test_governance_doc_states_the_one_engine_rule(doc: str) -> None:
    """Non-vacuity for the ban above: silence must not read as compliance."""
    text = (REPO_ROOT / doc).read_text(encoding="utf-8")
    assert any(p in text for p in _REQUIRED_DOCTRINE), (
        f"{doc} no longer states the one-engine-identity rule. Deleting the "
        f"guidance passes the banned-phrase check while leaving the next release "
        f"with nothing to follow."
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args], check=True,
                   capture_output=True, text=True)


def _remote_with_engine_tags(tmp_path: Path, *tags: str) -> Path:
    """A remote whose engine tags sit on its FIRST commit, with two commits after it (so a depth-1 clone cannot reach them)."""
    remote = tmp_path / "remote"
    remote.mkdir()
    _git(remote, "init", "-q", "-b", "main")
    (remote / "f").write_text("1")
    _git(remote, "add", "f")
    _git(remote, "commit", "-q", "-m", "one")
    for tag in tags:
        _git(remote, "tag", tag)
    for n in ("2", "3"):
        (remote / "f").write_text(n)
        _git(remote, "commit", "-q", "-am", n)
    return remote


def test_the_pin_currency_gate_needs_full_history_and_release_yml_checks_out_with_it(tmp_path: Path, monkeypatch) -> None:
    """The gate reads engine-service-v* tags from the checkout it runs in. Run it against a full clone and against a
    depth-1 clone (what actions/checkout makes by default) of the same remote: the full one sees the pinned tag and
    passes, one with a newer unpinned tag fails, the shallow one sees no tag and fails CLOSED (exit 2), never green.
    Then the only thing only Actions can run: release.yml's publish checkout must ask for full history."""
    # This test is about history depth: every tag it makes counts as released.
    monkeypatch.setattr(gate, "_release_view", lambda tag, fields, root: ({"isDraft": False}, ""))
    pinned = "engine-service-v" + ".".join(str(p) for p in REQUIRED_ENGINE_VERSION)
    newer = "engine-service-v" + ".".join(str(p) for p in (*REQUIRED_ENGINE_VERSION[:-1], REQUIRED_ENGINE_VERSION[-1] + 1))
    remote = _remote_with_engine_tags(tmp_path, pinned)
    full, shallow = tmp_path / "full", tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", remote.as_uri(), str(full)], check=True, capture_output=True)
    subprocess.run(["git", "clone", "-q", "--depth", "1", remote.as_uri(), str(shallow)], check=True, capture_output=True)
    assert gate.check_pin_currency(gate.newest_published_engine(full)) == 0
    assert gate.check_pin_currency(gate.newest_published_engine(shallow)) == 2, "a checkout with no tags must fail closed"
    _git(remote, "tag", newer)
    ahead = tmp_path / "ahead"
    subprocess.run(["git", "clone", "-q", remote.as_uri(), str(ahead)], check=True, capture_output=True)
    assert gate.check_pin_currency(gate.newest_published_engine(ahead)) == 1, "a published but unpinned engine tag fails"

    wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    steps = wf["jobs"]["publish"]["steps"]
    checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout.get("with", {}).get("fetch-depth") == 0, "the publish checkout must fetch full history, or the gate sees no tags"
    assert "fetch-tags" not in checkout.get("with", {}), "fetch-tags does not deliver tags outside a shallow history (nexus-dhs30)"
    assert any("check_engine_release_floor.py" in s.get("run", "") for s in steps), "the publish job no longer runs the gate"


@pytest.mark.parametrize("doc", GOVERNANCE_DOCS)
def test_no_conditional_bump_language_near_the_engine_constant(doc: str) -> None:
    """Catches the PARAPHRASE the literal ban cannot (nexus-15iib).

    The banned-phrase list is a regression pin for wording that actually
    recurred four times; this targets the MEANING instead. The retired doctrine
    always reduces to one idea — that bumping REQUIRED_ENGINE_VERSION is
    conditional on need — so conditional connectives within a few lines of that
    constant are the signature, whatever words carry them.

    Deliberately windowed and deliberately narrow: these docs legitimately use
    "only if" in unrelated paragraphs, and a whole-file ban would be noise that
    gets suppressed. Both halves are needed — a paraphrase evades the literal
    list, and a novel literal phrasing evades this one.
    """
    lines = (REPO_ROOT / doc).read_text(encoding="utf-8").splitlines()
    anchors = [i for i, ln in enumerate(lines) if "REQUIRED_ENGINE_VERSION" in ln]
    assert anchors, f"{doc} no longer mentions REQUIRED_ENGINE_VERSION at all"

    offenders: list[str] = []
    for i in anchors:
        lo, hi = max(0, i - _NEAR_WINDOW), min(len(lines), i + _NEAR_WINDOW + 1)
        window = " ".join(lines[lo:hi]).lower()
        # Negation is checked PER CUE, not per window. The first cut skipped the
        # whole window if it contained any negation anywhere — so a window
        # holding BOTH the correct statement and a smuggled conditional clause
        # was waved through entirely. The validator's demonstrated bypass
        # survived that version; this is what actually catches it.
        for cue in _CONDITIONAL_BUMP_CUES:
            start = 0
            while (pos := window.find(cue, start)) != -1:
                start = pos + len(cue)
                lead = window[max(0, pos - 32):pos]
                if _NEGATED_RE.search(lead):
                    continue  # "...unconditionally, not \"only if...\"" — the FIX
                offenders.append(
                    f"{doc}:{i + 1} near REQUIRED_ENGINE_VERSION: {cue!r}"
                )

    assert not offenders, (
        f"conditional-bump language reappeared: {offenders}\n"
        "The directive (Hal, 2026-07-15) is that a release installs the engine "
        "it was built and gated with, on EVERY install path — the bump is "
        "UNCONDITIONAL. Any 'lower bound' / 'only when needed' framing is the "
        "retired carve-out returning in new words; it is what left local-mode "
        "installs on v0.1.52 across four gated engine tags.\n"
        "If a window is a false positive, say 'unconditional' or 'not a "
        "minimum' in it — stating the rule positively is the point."
    )


# ── The release-process deep cut (Sam 2026-12-15, nexus-zzbtl.22) ───────────
#
# Each rule below is one approved change to the engine cut. They pin the
# phrases the three engine docs now carry, and the absence of the steps the
# cut deleted.

RULES_DOC = REPO_ROOT / ".claude" / "rules" / "releases-and-engine.md"
ENGINE_DOCS = (SKILL, ENGINE_RELEASE_AUTHORITY, RULES_DOC)


def _section(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start + len(start_marker))]


@pytest.mark.parametrize("doc", ENGINE_DOCS, ids=lambda p: p.name)
@pytest.mark.parametrize(
    "pattern",
    [
        r"\b3i\b",                        # the pre-tag cloud leg
        r"\b5c\b",                        # the post-publish size re-read
        r"re-read after publish",
    ],
)
def test_no_engine_doc_names_a_deleted_step(doc: Path, pattern: str) -> None:
    found = [m.group(0) for m in re.finditer(pattern, doc.read_text(encoding="utf-8"))]
    assert not found, f"{doc.name} still names a step the deep cut deleted: {found}"


def test_the_skill_has_no_pre_tag_cloud_leg_command() -> None:
    skill = _skill()
    assert "### 3i" not in skill
    before_deploy = "\n".join(_FENCE_RE.findall(skill[: skill.index("### 6.")]))
    assert "cloud-leg.sh --wheel" not in before_deploy, "the cut has no pre-tag cloud leg command; the run is after the deploy (Step 6.1)"
    assert "--expect-red" not in "\n".join(_FENCE_RE.findall(skill))


def test_step_3h_leg_b_runs_on_every_cut() -> None:
    """Sam 2026-12-17 (after 2026-12-16's unpaired-only ruling): leg B (graceful restart mid-queue) is a deploy gate on every cut."""
    skill = _skill()
    block = _section(skill, "### 3h.", "### 3j.")
    assert "# Leg A" in block and "# Leg B" in block and "# Leg C" in block
    leg_b = next(ln for ln in block.splitlines() if ln.lstrip().startswith("# Leg B"))
    assert "every cut" in leg_b and "UNPAIRED" not in leg_b, leg_b
    flat = " ".join(block.split())
    assert "skips leg B" not in flat and "no longer has a 7.76.0 start" in flat and "Step 6e" in flat
    assert 'LEGS="A B C"' in block and 'LEGS="A C"' not in block, "every cut makes all three worktrees"


def _sentence(text: str, start: str) -> str:
    flat = " ".join(text.split())
    i = flat.index(start)
    return flat[i : flat.index(". ", i) + 1]


def test_steps_3h_and_3j_gate_the_deploy_not_the_engine_tag() -> None:
    skill = _skill()
    for number in ("3h", "3j"):
        heading = next(ln for ln in skill.splitlines() if ln.startswith(f"### {number}."))
        assert "PRE-TAG" not in heading, heading
        assert "DEPLOY gate" in heading, heading
    step_3h = _section(skill, "### 3h.", "### 3j.")
    step_3j = _section(skill, "### 3j.", "### 4.")
    for name, step in (("3h", step_3h), ("3j", step_3j)):
        assert "not the engine tag" in step, f"Step {name} must say its result does not block the engine tag"
        assert "client tag" in step, f"Step {name} must say its result blocks the client tag"
    step_2b = _section(skill, "### 2b.", "### 3b.")
    tag_gates = _sentence(step_2b, "The tag gates are")
    deploy_gates = _sentence(step_2b, "The deploy gates are")
    assert "Step 2" in tag_gates and "3e" in tag_gates and "wire-pairing check" in tag_gates, tag_gates
    assert "3h" not in tag_gates and "3j" not in tag_gates, f"a deploy gate listed among the tag gates: {tag_gates}"
    assert "3h and 3j" in deploy_gates and "3b" in deploy_gates, deploy_gates
    flat_2b = " ".join(step_2b.split())
    assert "do not block the engine tag" in flat_2b and "block the Step 6 relay and the client tag" in flat_2b
    assert "whether the engine tag exists yet or not" in flat_2b, "a red before the tag still holds the deploy"
    step_4 = " ".join(_section(skill, "### 4.", "### 5.").split())
    assert "does not hold the engine tag; it holds the deploy and the client tag" in step_4, "Step 4 must say which tag a deploy gate holds"
    assert "pushes the engine tag once the tag gates are green" in step_4
    step_6 = " ".join(_section(skill, "### 6. Relay", "### 6.1.").split())
    assert "A red or a missing result holds the deploy" in step_6, "the deploy relay must hold on a red or missing 3h/3j result"
    assert "Steps 3h and 3j block the relay" in step_6


def test_a_red_deploy_gate_has_a_remedy_per_cause() -> None:
    skill = _skill()
    flat = " ".join(_section(skill, "### 2b.", "### 3b.").split())
    assert "engine regression rides a successor cut" in flat
    assert "stale probe in Step 3j" in flat and "rerun against the same engine tag" in flat
    step_3h = " ".join(_section(skill, "### 3h.", "### 3j.").split())
    assert "engine regression rides a successor cut" in step_3h and "against the same engine tag" in step_3h
    step_3j = " ".join(_section(skill, "### 3j.", "### 4.").split())
    assert "3j is rerun against the same engine tag" in step_3j and "An engine regression rides a successor cut" in step_3j
    assert "and the fix rides a successor cut" not in step_3j, "a stale probe is not a successor cut (review r2)"


def test_step_5_carries_the_size_check_and_no_post_publish_reread() -> None:
    skill = _skill()
    step_5 = _section(skill, "### 5. POST-PUBLISH", "### 5b.")
    assert "promote_engine_release.sh" in step_5 and "check_engine_cut_riders.py sizes" in step_5
    assert "BLOCKING" in step_5 and "DRAFT" in step_5
    assert "rerun the failed legs, or fix and re-cut" in " ".join(step_5.split()), "the remedy the old 5c gave"
    fenced = "\n".join(_FENCE_RE.findall(skill))
    assert "check_engine_cut_riders.py sizes" not in fenced, "the post-publish re-read command is deleted"


def test_step_1b_freezes_at_the_go_on_a_green_commit() -> None:
    skill = _skill()
    heading = next(ln for ln in skill.splitlines() if ln.startswith("### 1b."))
    assert "at the go" in heading, heading
    step = _section(skill, "### 1b.", "### 2.")
    flat = " ".join(step.split())
    assert flat.startswith("### 1b.") and "The go is Sam's instruction" in flat, "the go is defined at its first use"
    assert "the go names the newest green commit" in flat and "a red or pending commit is never tagged" in flat
    assert 'gh api --paginate "repos/Hellblazer/nexus/commits/$TAG_SHA/check-runs?filter=latest&per_page=100"' in step, "green is read from the latest check-runs"
    assert 'check-runs?filter=latest&per_page=1" -q .total_count' in step, "the queued-yet read is latest too"
    assert "every latest check-run `success` or `skipped` and a `total_count` above 0" in flat, "1b says what green is"
    assert "with whether the cut is paired" in flat, "the go records the pairing on the cut bead"
    assert "the exception is a leg whose gated inputs the move left unchanged" in flat and "gate_equivalence.py" in flat, \
        "1b's 'every gate starts again' has its exception, read by the nexus-zzbtl.16 script (Step 2b)"
    assert "the one exception is Step 2's Java verdict" not in flat, "every listed engine leg carries now, not only Step 2"
    step_2 = " ".join(_section(skill, "### 2.", "### 2b.").split())
    assert "ci_service_verdict" in step_2, "Step 2 keeps the nexus-zzbtl.4 Service CI commands"
    assert "Pending and not found are the exception path" in step_2


#: The figures a paired cut's deploy relay quotes from the client release's Step 6e, and the trigger that holds it
#: (Sam 2026-12-16; the order of the parts, halcyon). The release skill is changed in parallel (pyrrho), so no pin here
#: reads it; a cross-skill pin follows once both land.
_RELAY_FIGURES = (
    "the floor, the seed count, the row-count reconciliation, the `nx upgrade` time and WAL figure, "
    "the wall time of each start, and the engine named on each start line"
)
_RELAY_TRIGGER = "meets Step 5b's trigger (a changeset or a data-shape change)"


def test_a_paired_cut_is_defined_and_its_rehearsal_and_relay_follow_it() -> None:
    skill = _skill()
    start = skill.index("### 5b.")
    item_1 = " ".join(skill[start : skill.index("\n2. ", start)].split())
    assert "A cut is paired when a client release will pin this tag" in item_1
    assert "when none will, the cut is unpaired" in item_1
    assert "The owner decides which at the go and records it on the cut bead" in item_1
    assert "branch sets `REQUIRED_ENGINE_VERSION`" not in item_1 and "whose branch sets" not in item_1, "a client branch that already sets the pin cannot hold at the go"
    assert "If the client release slips after this item was skipped" in item_1
    assert "this item runs before the relay" in item_1 and "leg B already ran at the go" in item_1, "a slip adds only the rehearsal: leg B ran at the go on every cut"
    assert "the paired client release's branch" not in item_1, "the paired-branch option is gone"
    assert "engine-time run is iteration" not in item_1
    flat_6 = " ".join(_section(skill, "### 6. Relay", "### 6.1.").split())
    assert "waits until the client release's Step 6e has passed" in flat_6, "Sam 2026-12-16: a paired schema cut's relay waits for 6e"
    assert _RELAY_FIGURES in flat_6
    assert "does not wait for 6e" in flat_6, "an additive paired cut is unaffected"


def test_the_pairing_check_is_named_wire_pairing_everywhere() -> None:
    skill = _skill()
    assert not re.search(r"(?<!wire-)pairing check", skill), "Step 4's script is the wire-pairing check; 'paired' means a client release in flight"


def test_the_machinery_rehearsal_reference_names_no_release_step_number() -> None:
    skill = _skill()
    assert "Step 0c" not in skill and "paragraph on changes to the cut or release machinery" in skill


def test_an_unpaired_cut_runs_the_cloud_leg_once_after_the_deploy() -> None:
    skill = _skill()
    step = _section(skill, "### 6.1.", "### 6.2.")
    flat = " ".join(step.split())
    assert "An unpaired cut also runs the cloud leg once, now" in flat
    fenced = "\n".join(_FENCE_RE.findall(step))
    assert "tests/e2e/cloud-leg.sh --wheel" in fenced and "--require-deployed" in fenced
    assert "--expect-red" not in fenced, "no pre-tag red expectations: the deploy has happened"


def test_engine_pushes_batch_through_one_integration_branch() -> None:
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC, SKILL):
        text = doc.read_text(encoding="utf-8")
        assert "one integration branch" in text, f"{doc.name} must say engine work batches through one integration branch"
        flat = " ".join(text.split())
        assert "one census regen" in flat and "one proof set" in flat and "one push" in flat, doc.name
    authority = ENGINE_RELEASE_AUTHORITY.read_text(encoding="utf-8")
    assert "a change that is not ready stays off it" not in authority, "unapproved sentence"


def test_gate_equivalence_is_a_rule_read_by_the_script_that_lists_each_engine_legs_inputs() -> None:
    legs = sorted(_gate_equivalence_legs())
    assert legs == ["engine", "engine-3h", "engine-3j", "engine-java", "engine-native"], legs
    for doc in (SKILL, ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        text = " ".join(doc.read_text(encoding="utf-8").split())
        assert "is not run again" in text and "gated inputs" in text, f"{doc.name} must state the gate-equivalence rule"
        assert "until each gate's inputs are listed" not in text.lower(), f"{doc.name}: nexus-zzbtl.16 landed, the inputs are listed"
        assert "scripts/gate_equivalence.py" in text and "EQUIVALENT" in text, f"{doc.name} must name the script and its verdict"
        assert "same external inputs" in text, f"{doc.name} must say what the script does not check"
        assert "Every other" in text and "reruns on a new `TAG_SHA`" in text, doc.name
    skill = " ".join(SKILL.read_text(encoding="utf-8").split())
    for leg in legs:
        assert f"`{leg}`" in skill, f"the skill names the {leg} leg the script reads"
    assert "docs proof after a rebase" in " ".join(ENGINE_RELEASE_AUTHORITY.read_text(encoding="utf-8").split())
    assert "the proofs of a push" not in ENGINE_RELEASE_AUTHORITY.read_text(encoding="utf-8")
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = " ".join(doc.read_text(encoding="utf-8").split())
        # The push gate accepts a carried docs proof (nexus-zzbtl): the docs name the rule and the risk it takes.
        assert "the docs proof is run again" not in flat, f"{doc.name} still says a rebase reruns the docs proof"
        assert "PUSH_PROOF_CARRIED" in flat, f"{doc.name} must name the carried docs proof"
        assert "does not show that the docs readers pass over the new upstream commits" in flat, f"{doc.name} must state what a carried proof does not show"


def _gate_equivalence_legs() -> set[str]:
    """The --leg choices of scripts/gate_equivalence.py, read from the script's own table, so the skill cannot name a leg it lacks."""
    import ast
    tree = ast.parse((REPO_ROOT / "scripts" / "gate_equivalence.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Dict):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(x, ast.Name) and x.id == "_INPUTS" for x in targets):
                return {k.value for k in node.value.keys if isinstance(k, ast.Constant)}
    raise AssertionError("scripts/gate_equivalence.py has no _INPUTS table")


def _flat(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def test_the_cloud_leg_never_blocks_the_client_tag() -> None:
    """Phase 4 review, ship-blocker: the authority doc said the additive paired cut's cloud leg 'gates the client tag
    push'. The client release's 6f runs after the tag and never blocks it, and the authority doc wins under client Step 9."""
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = _flat(doc)
        assert "never blocks the client tag" in flat, f"{doc.name} must say the cloud leg never blocks the client tag"
        assert "gates the client tag push" not in flat, f"{doc.name} still says the cloud leg gates the client tag push"


def test_a_paired_cut_that_meets_the_trigger_sends_its_relay_in_two_parts_in_every_engine_doc() -> None:
    """Phase 4 walk, B1: client stage 0's --paired-deploy check needs docs/data-effect-relay/<tag>.json, which the engine
    skill recorded only after the whole relay, which waited for 6e, which waits for a green stage 0. The DATA EFFECTS part
    and its attestation go first; only the deploy request waits for 6e."""
    skill_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert _RELAY_TRIGGER in skill_6
    part_1 = skill_6.index("Part 1 is the DATA EFFECTS table")
    part_2 = skill_6.index("Part 2 is the deploy relay itself, the request to deploy")
    assert part_1 < part_2
    one = skill_6[part_1:part_2]
    assert "before the client release's pin commit" in one and "--record-relay-attestation" in one
    assert "right after the table is pasted" in one and "`docs/data-effect-relay/<tag>.json`" in one
    two = skill_6[part_2 : part_2 + 400]
    assert "waits for 6e and quotes 6e's figures" in two
    assert "Part 2 of the relay waits until the client release's Step 6e has passed" in skill_6
    assert "does not wait for 6e and sends one relay" in skill_6
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = _flat(doc)
        assert "in two parts" in flat, f"{doc.name} must say the relay goes in two parts"
        assert "before the client release's pin commit" in flat, f"{doc.name} must put the DATA EFFECTS part before the pin commit"
        assert "Step 6e" in flat and "attestation" in flat, doc.name
    # the machine-check paragraph sits in the relay it checks, and says which part it checks
    assert "After pasting the table into the relay (Part 1, on a two-part cut)" in " ".join(_skill().split())
    # no site orders the attestation after the whole relay any more
    assert "After pasting the table into the relay, machine-check" not in " ".join(_skill().split())


def test_the_relay_trigger_and_figures_are_one_phrase_in_the_skill_and_the_authority_doc() -> None:
    skill = " ".join(_skill().split())
    item_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert item_6.count(_RELAY_FIGURES) == 1, "Step 6 quotes the figure list once"
    assert _RELAY_FIGURES in _flat(ENGINE_RELEASE_AUTHORITY)
    assert "trigger" in _flat(ENGINE_RELEASE_AUTHORITY) and "a data-shape change" in _flat(ENGINE_RELEASE_AUTHORITY)
    assert _RELAY_TRIGGER in _flat(RULES_DOC)
    assert "Quote the figures Step 6 lists in the deploy relay" in skill, "an unpaired cut's 5b.1 points at the one list"
    assert "the actual seed count" not in skill and "each start's `nx upgrade` time" not in skill, "the older, shorter figure lists are gone"


def test_no_step_of_the_skill_still_says_leg_b_is_unpaired_only() -> None:
    """Leg B runs on every cut (2026-12-17). Steps 2b and 6 once named the legs that apply; the whole file is checked,
    not only the 3h block, because two stale copies of the old rule survived the first fix."""
    flat = re.sub(r"\s+", " ", _skill())
    assert not re.search(r"B on an unpaired", flat, re.I) and not re.search(r"unpaired cut only", flat, re.I), flat
    assert "the legs of Step 3h (A, B and C, on every cut)" in flat, "Step 2b names all three legs"
    assert "every Step 3h leg (A, B and C, on every cut)" in flat and "leg that applies" not in flat, "Step 6's precondition too"


def test_the_slip_rule_is_at_step_3h_as_well_as_5b1_and_the_paired_definition_is_the_go() -> None:
    """Leg B runs on every cut (2026-12-17), so a slip adds only 5b.1's rehearsal; 3h says so, and so do the two docs."""
    step_3h = _sentence(_section(_skill(), "### 3h.", "### 3j."), "A slip changes nothing here")
    assert "leg B already ran at the go" in step_3h, step_3h
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = _flat(doc)
        assert "Step 3h's leg B ran at the go, on every cut" in flat and "unpaired" in flat, doc.name
        assert "the owner decides at the go" in flat.lower() or "The owner decides at the go" in flat, doc.name


def test_step_2_says_what_each_cancel_exit_means() -> None:
    """Review F3: the text and src/nexus/ci_service_verdict.py agree on the cancel exits (3 unreadable freeze, 4 bad sha)."""
    step_2 = " ".join(_section(_skill(), "### 2.", "### 2b.").split())
    assert "`cancel` exits 3 when it cannot read the freeze" in step_2
    assert "exits 4 for a `TAG_SHA` that is not a full 40-hex sha" in step_2
    assert "a clone that cannot answer exits 3, never" not in step_2, "the old sentence put every cause at exit 3"

    assert v.main(["cancel", "not-a-sha", "--dry-run"]) == 4, "the code returns 4 for a sha that is not 40-hex"
    assert v.cancel_superseded("o/r", "a" * 40, dry_run=True, has_commit=lambda c: False) is None, "a clone without the sha cannot answer: exit 3"


def test_the_deploy_relay_has_a_named_trigger_before_the_client_tag_and_the_deploy_fires_at_the_tag() -> None:
    """Review F1: 'the deploy relay fires at client-tag push' read as tag, then relay, then tag, against Step 9's rule that
    the tag waits for conexus to confirm the redeploy. The relay goes before the tag; the deploy fires at it."""
    flat = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert "the relay goes out with a named trigger before the client tag, and the deploy fires at the client tag" in flat
    assert "The client tag itself waits for conexus to confirm the redeploy is staged" in flat
    assert "the deploy relay fires at client-tag push" not in flat
    assert "before or at client-tag push" in _flat(RULES_DOC), "the rules file is the wording this matches"


CLIENT_RELEASE_SKILL = REPO_ROOT / ".claude" / "skills" / "release" / "SKILL.md"
SHARED_RELAY_TRIGGER = "a changeset or a data-shape change"
SHARED_RELAY_FIGURES = (
    "the floor, the seed count, the row-count reconciliation, the `nx upgrade` time and WAL figure, "
    "the wall time of each start, and the engine named on each start line"
)


def test_both_release_skills_hold_the_deploy_request_on_the_same_trigger_and_quote_the_same_figures() -> None:
    """Phase 4 review: the engine skill and the client release skill stated the 6e relay hold with different triggers
    and different figure lists. Both now say the deploy request (Part 2) waits for client 6e on a paired cut that meets
    engine Step 5b's trigger, and quotes one six-item figure list. A change to either skill alone fails here."""
    for doc in (SKILL, CLIENT_RELEASE_SKILL):
        text = _flat(doc)
        assert SHARED_RELAY_TRIGGER in text, f"{doc.name} ({doc.parent.name}) must name the shared 6e relay trigger"
        assert SHARED_RELAY_FIGURES in text, f"{doc.name} ({doc.parent.name}) must quote the shared 6e figure list"
        assert "Part 2" in text and "Part 1" in text, f"{doc.name} ({doc.parent.name}) must name the two relay parts"


# ── Cleanup round after the confirmation pass (nexus-zzbtl.22) ──────────────────────────────────────────────────────

HALCYON_CREDIT = "halcyon (coordinator), 2026-12-16, under Sam's approve-all of the deep cut"
_SAM_RULING_RE = re.compile(r"Sam(?:'s own|'s|,)? 2026-12-16")


def test_the_widened_trigger_and_the_two_parts_are_credited_to_the_coordinator_not_to_sam() -> None:
    """Confirmation F-b: Sam's 2026-12-16 ruling covers only 'a paired cut with a schema change waits for 6e'. Widening the
    hold to Step 5b's trigger, and splitting the relay into two parts, are the coordinator's decisions under Sam's
    approve-all of the deep cut (.claude/rules/ci-and-runners.md writes its coordinator credit in the same form)."""
    assert "halcyon (coordinator), 2026-12-15, under Sam's approve-all of the deep cut" in _flat(REPO_ROOT / ".claude" / "rules" / "ci-and-runners.md"), \
        "the credit form is the one ci-and-runners.md uses, with the date changed"
    for doc in ENGINE_DOCS:
        flat = _flat(doc)
        assert HALCYON_CREDIT in flat, f"{doc.name} must credit the widened trigger and the two parts to the coordinator"
        assert "(Sam, 2026-12-16)" not in flat, f"{doc.name}: a bare Sam credit on the relay hold"
        assert f"{SHARED_RELAY_TRIGGER} (Sam" not in flat and f"(Sam, 2026-12-16) {SHARED_RELAY_TRIGGER}" not in flat
        for m in _SAM_RULING_RE.finditer(flat):
            near = flat[m.start() : m.end() + 160]
            assert "schema change" in near, f"{doc.name}: Sam's ruling is cited for more than the schema-change wait: {near!r}"


def test_the_authority_doc_describes_the_two_part_relay_in_its_overview_bullet_too() -> None:
    """Confirmation F-a: the 'Version is tag-stamped' bullet still described one relay that waits on a schema change."""
    bullet = _section(_flat(ENGINE_RELEASE_AUTHORITY), "- **Version is tag-stamped", "- **A cut is paired")
    assert "On a paired cut that carries a schema change, the deploy relay also waits" not in bullet
    assert "sends its relay in two parts" in bullet and "Part 1" in bullet and "Part 2" in bullet
    assert "meets Step 5b's trigger (a changeset or a data-shape change)" in bullet


def test_the_attestation_is_recorded_in_the_client_release_worktree_and_part_1_stands_on_a_slip() -> None:
    """Confirmation F-f and walk C: name the tree the attestation is written in, and say a slip does not withdraw Part 1."""
    step_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert "in the client release worktree (the tree the pin commit is made in" in step_6
    assert "a file written in the tag tree is not in a tree the pin commit carries" in step_6
    assert "If the client release slips, Part 1 stands: it is not withdrawn, and the unpaired cut's single relay reuses its table. The attestation does not travel with it" in step_6
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = _flat(doc)
        assert "Part 1 stands" in flat, f"{doc.name} must say Part 1 stands when the client release slips"
        assert "in the client release worktree" in flat or "recorded in the client release worktree" in flat, doc.name


def test_the_cloud_leg_is_not_said_to_be_gated_by_6_1_on_a_paired_cut() -> None:
    """Confirmation F-g: on a paired cut the cloud leg is the client's 6f, which never blocks the client tag; 6.1 is the
    unpaired cut's run."""
    step_3e = " ".join(_section(_skill(), "### 3e.", "### 3f.").split())
    assert "Step 6.1 is what gates the paired client release" not in step_3e
    assert "Step 6.1's run on an unpaired cut, the client release's Step 6f on a paired cut (which never blocks the client tag)" in step_3e


def test_an_unpaired_or_slipped_cut_records_its_relay_attestation_in_the_engine_checkout_before_client_precondition() -> None:
    """Final walk B2: `--client-precondition` runs verify_relay_attestation for every tag, and that reads the working tree it
    runs in. The text recorded the attestation only in the client release worktree, so an unpaired cut, or a paired cut whose
    client release slipped, with a data-effecting changeset could never pass."""
    skill_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert "records the attestation in the engine checkout" in skill_6
    assert "before it runs `--client-precondition`" in skill_6 and "and commits `docs/data-effect-relay/<tag>.json` there" in skill_6
    assert "reads the file from the working tree of the checkout the script runs in" in skill_6
    assert "A slipped cut whose Part 1 was already recorded in the client release worktree records again" in skill_6
    assert "the unpaired cut's single relay reuses its table and attestation" not in skill_6, "the attestation does not travel"
    assert "On an unpaired cut this step runs right after the single relay's DATA EFFECTS paste" in skill_6
    assert "on a slipped two-part cut it runs at slip time, because that cut's DATA EFFECTS paste was Part 1" in skill_6
    assert "Right after its single relay's DATA EFFECTS paste" not in skill_6, "a slipped cut pasted in Part 1; the old timing named a paste it never makes"
    machine_check = " ".join(_skill().split())
    assert "on an unpaired or slipped cut run it in the engine checkout" in machine_check
    assert "runs it in `--client-precondition` and in its paired modes" in machine_check
    for doc in (ENGINE_RELEASE_AUTHORITY, RULES_DOC):
        flat = _flat(doc)
        assert "engine checkout" in flat and "before `--client-precondition`" in flat, doc.name
        assert "at slip time" in flat and "was Part 1" in flat, doc.name
        assert "right after its single relay's DATA EFFECTS paste" not in flat and "right after the single relay's DATA EFFECTS paste, committed there" not in flat, doc.name
        assert "reuses its table and attestation" not in flat and "reuses it." not in flat, doc.name
    assert "`verify_relay_attestation` reads the working tree it is run in" in _flat(ENGINE_RELEASE_AUTHORITY)


def test_the_deploy_fires_at_the_client_tag_only_on_the_non_additive_paired_branch() -> None:
    """Walk B: three sites said the deploy fires at client-tag push with no branch. The additive paired branch deploys first."""
    skill = _skill()
    step_3b = " ".join(_section(skill, "### 3b.", "### 3e.").split())
    assert "On the non-additive paired branch the deploy fires at client-tag push" in step_3b
    assert "on the additive paired branch (Step 6) the engine deploys before the client tag" in step_3b
    step_7 = " ".join(_section(skill, "### 7. After", "## Relationship").split())
    assert "On the non-additive paired branch the deploy relay fires at client-tag push" in step_7
    assert "on the additive paired branch, where every wire-ledger `## Unshipped` entry leads with `[additive]`, the engine deploys BEFORE the client tag" in step_7
    assert "bump rides the client release PAIRED with this engine's deploy" in step_7 and "The deploy relay fires at client-tag push" not in step_7, "the unconditional sentence is gone"
    assert "on the non-additive paired branch the deploy fires at client-tag push" in _flat(ENGINE_RELEASE_AUTHORITY)


def test_the_local_3j_sweep_failure_line_is_labelled_as_the_local_sweep() -> None:
    """Walk E: 3j runs the cloud-leg script local-against-local, whose failure line is the script's one 'CLOUD LEG FAILED'
    (tests/e2e/lib/cloud_leg.py). The step must say that line is the local sweep failing, not the cloud leg."""
    script = (REPO_ROOT / "tests" / "e2e" / "lib" / "cloud_leg.py").read_text(encoding="utf-8")
    assert 'lines.append("CLOUD LEG FAILED")' in script, "the script prints its one failure line whatever the mode"
    step_3j = " ".join(_section(_skill(), "### 3j.", "### 4. Push").split())
    assert "CLOUD LEG FAILED" in step_3j and "it prints on this local-against-local sweep too" in step_3j
    assert "here it is the LOCAL 3j sweep failing, not the cloud leg of Step 6.1 or the client's Step 6f" in step_3j


def test_step_6_says_a_red_precondition_holds_the_deploy_not_the_relay_and_what_an_unpaired_cut_does_with_a_blocking_entry() -> None:
    """Walk F and G: a red --client-precondition is the expected result on a non-additive paired cut, where the relay goes
    out with a trigger; an unpaired cut has no client tag to wait for."""
    step_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert "before surfacing the relay: a red exit means" not in step_6, "the red exit was worded as holding the relay"
    assert "A red exit holds the deploy, not the relay, and on a non-additive paired cut it is the expected result" in step_6
    assert "An unpaired cut has no client tag of its own to wait for" in step_6
    assert "paired with the client release that ships the entry" in step_6 and "the ledger is clean before the relay" in step_6


def test_step_5b_item_1_carries_the_5b1_label_every_reference_resolves_to() -> None:
    """Walk H: 'Step 5b.1' was cited in five places and no heading carried the label."""
    skill = _skill()
    start = skill.index("### 5b.")
    assert re.search(r"^1\. \*\*5b\.1\. Representative-scale rehearsal", skill[start : skill.index("\n2. ", start)], re.M)
    assert skill.count("Step 5b.1") >= 3, "the references stay"


def test_the_additive_test_judges_the_shipped_entries_tagged_with_this_release() -> None:
    """Confirmation F-c, engine side: the client's Step 4b moved this release's entries to Shipped in the release commit,
    and the test reads the tree named as that commit."""
    step_6 = " ".join(_section(_skill(), "### 6. Relay", "### 6.1.").split())
    assert "it reads the tree the client release names as its release commit, which is after that release's Step 4b" in step_6
    assert "the entries are the `## Shipped` entries tagged `shipped in vX.Y.Z` with this release" in step_6
    assert "not `## Unshipped`, which 4b has emptied of them" in step_6


def test_the_additive_test_names_the_release_argument_and_the_hand_step_is_gone() -> None:
    """nexus-zzbtl.22: --client-precondition judges this release's tagged Shipped entries when given --release, so the
    skill gives that command and no longer tells the reader to grep the ledger by hand."""
    text = _flat(SKILL)
    assert "--client-precondition engine-service-vX.Y.Z --release vA.B.C" in text
    assert "reads only `## Unshipped` today" not in text
    assert "read them by hand" not in text and "grep -nF 'shipped in" not in text
    script = (REPO_ROOT / "scripts" / "check_engine_release_floor.py").read_text(encoding="utf-8")
    assert '"--release"' in script and "ledger.shipped_entries" in script, (
        "the skill names --release: the script must define it and read the Shipped entries"
    )
