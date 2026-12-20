# SPDX-License-Identifier: AGPL-3.0-or-later
"""The behaviour leg's own tests (nexus-sby49.3, plan section 5 item 2; reworked in nexus-sby49.4).

``tests/e2e/lib/plugin_behaviour.py`` runs the plugin's hooks and judges what each fixture sees: a plain repository, a project whose
tracked ``.nexus/project.json`` turns settings on, and a user whose ``conexus.json`` does. This file pins its judgement (the
lexicon, the output classifier, the allowlist rules, the presence rules, each fixture's expectations) with synthetic input, and
proves it fails in both directions on a real run: a plugin copy whose git guard denies every command fails (a commit the
seatbelt passes was denied), and one whose guard passes every command fails (a force push the seatbelt denies passed).
The full leg, both postures, is the release battery's ``plugins`` leg and ``plugin-out-of-repo-gate.sh``.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _audience_manifest as am
from tests._tmp_root import child_env_with_tmpdir
from tests.test_plugin_install import installed_plugin  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parent.parent
LEG = ROOT / "tests" / "e2e" / "lib" / "plugin_behaviour.py"
PLUGIN = ROOT / "conexus"


def _load():
    spec = importlib.util.spec_from_file_location("plugin_behaviour_under_test", LEG)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


leg = _load()


@pytest.fixture(scope="module")
def manifest() -> dict:
    return am.load_manifest(ROOT / "tests" / "plugin-audience.yaml")


# --- the lexicon -------------------------------------------------------------------------------


@pytest.mark.parametrize("text,hit", [
    ("see nexus-abc12 for details", "nexus-abc12"),
    ("RDR-184 scopes this", "RDR-184"),
    ("run bd ready first", "bd"),
    ("ask Sam", "Sam"),
    ("ask Hal", "Hal"),
    ("develop/main", "develop/main"),
    ("a lab-remote run", "lab-remote"),
    ("on lab-run hosts", "lab-run"),
    ("copy it to chas", "chas"),
    ("qwent is a pool host", "qwent"),
    ("hellmini too", "hellmini"),
    ("the Hellblazer/nexus wrapper", "Hellblazer/nexus"),
    ("hook-ENFORCED", "hook-ENFORCED"),
    ("behaviour in local AND cloud mode", "local AND cloud"),
    ("send it to halcyon", "halcyon"),
    ("ping Wren", "Wren"),
])
def test_the_lexicon_catches_what_a_user_must_never_see(text: str, hit: str) -> None:
    assert leg.lexicon_hits(text) == [hit]


@pytest.mark.parametrize("text,hit", [
    # nexus-sby49: decision-record ids of every family, not only RDR
    ("no mark is not proof (JDR-002)", "JDR-002"),
    ("see RF-14 for the finding", "RF-14"),
    # hosts and sessions the first lexicon missed
    ("run it on gtr9", "gtr9"),
    ("ask colophon", "colophon"),
    ("baton said so", "baton"),
    ("folio and marginalia", "folio"),
    ("pyrrho owns it", "pyrrho"),
    ("a vibes session", "vibes"),
    # another repository's bead ids: a short lowercase word, a dash, three to five letters and digits that mix both
    ("see labrun-56v", "labrun-56v"),
    ("closed by proj-3k9x2", "proj-3k9x2"),
    ("nexus-ct74m.2 is the child", "nexus-ct74m"),
    # a lone develop, used as an instruction to push, merge or land somewhere
    ("push it to develop", "push it to develop"),
    ("then merge into develop", "merge into develop"),
    ("run it against origin/develop", "origin/develop"),
    ("land the fix on `develop`", "`develop`"),
    ("the develop branch is releasable", "develop branch"),
])
def test_the_widened_lexicon_catches_the_ids_names_and_branch_instructions_it_used_to_miss(text: str, hit: str) -> None:
    assert [h.lower() for h in leg.lexicon_hits(text)][:1] == [hit.lower()], leg.lexicon_hits(text)


@pytest.mark.parametrize("text", [
    # ordinary hyphenated words, hex runs, versions and model names are not bead ids
    "a multi-step, well-known, auto-merge, read-only, built-in, open-source tool",
    "sha-256, utf-8, pep-440, bge-768, x86-64, base-64, ipv4-mapped, a frontier-p50 and a latency-p95 column",
    # platform, architecture, runtime-version, model-size, status-class and tier shapes (nexus-sby49, fix round 1)
    "linux-x64, macos-arm64, darwin-arm64, windows-x64a, node-v18, jdk-21a, python-3a1",
    "llama-70b, mistral-7b, a gemma-2b run, qwen-32b",
    "http-5xx, err-5xx, status-4xx, an http-4xx class",
    "lab-4c8g, sec-2fa, rdr-259a, a rdr-259b follow-up",
    "code-llama-3, claude-3-5-sonnet, gpt-4o, opus-4-5, python-3.12, ssh-ed25519",
    "session a863b81d-7ff9-4c46-b912-2594a3ad16bd and 2026-11-28",
    "t1-lease, t2-memory, phase-3a, step-2b, p0-posture, id-card, e2e-test",
    "feature/exit-code and the pre-push, post-merge, anti-pattern, re-run",
    # develop as a verb is not an instruction to push anywhere
    "We develop skills here. To develop a plan, ask. Developers develop software; how to develop a skill",
    "the developer agent develops against the spec",
    # ordinary words that are also session names, as part of other words
    "a batons-worth, folios, a colophonic note",
])
def test_the_widened_lexicon_leaves_ordinary_text_alone(text: str) -> None:
    assert leg.lexicon_hits(text) == [], leg.lexicon_hits(text)


@pytest.mark.parametrize("text", [
    "A sample of the halting problem, in a purchase order",
    "nexus-x is too short to be an id, and a nextbd or beads is no tracker command",
    "T1 survives compaction; a /clear, /resume or fresh restart",
    "Ship when <X>; each finding is a blocker or a tracked follow-up",
])
def test_the_lexicon_leaves_ordinary_text_alone(text: str) -> None:
    assert leg.lexicon_hits(text) == []


def test_the_legs_own_scratch_names_never_look_like_an_id() -> None:
    """The scratch config dir was once called nexus-config, which the id pattern matched in a path the hook printed."""
    assert leg.lexicon_hits("/tmp/plugin-behaviour.x/iso/cfg/checkpoints") == []
    assert leg.lexicon_hits("/tmp/x/nexus-config/checkpoints") == ["nexus-config"]


def test_the_stop_guards_classifier_carries_none_of_the_lexicons_person_names() -> None:
    """The lexicon's person names are the ones the stop guard's classifier used to carry in ``_PEER_NAMES``; it now keeps role
    words only (nexus-sby49.4), so no output can name one."""
    import ast

    tree = ast.parse((PLUGIN / "hooks" / "scripts" / "stop_wake_guard.py").read_text(encoding="utf-8"))
    names: tuple = ()
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_PEER_NAMES" for t in node.targets):
            names = ast.literal_eval(node.value)
    assert names, "the stop guard no longer has _PEER_NAMES: update this test"
    assert set(leg.PEER_NAMES).isdisjoint(names), set(leg.PEER_NAMES) & set(names)
    text = (PLUGIN / "hooks" / "scripts" / "stop_wake_guard.py").read_text(encoding="utf-8")
    assert not any(f'"{name}"' in text or f"|{name}|" in text for name in leg.PEER_NAMES)


# --- what an output is -----------------------------------------------------------------------------


def test_classify_reads_the_hook_envelopes() -> None:
    deny = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                              "permissionDecisionReason": "no", "reason": "no"}, "systemMessage": "short"})
    assert leg.classify(deny) == ("deny", "no\nno\nshort") or leg.classify(deny)[0] == "deny"
    assert leg.classify("")[0] == "none"
    assert leg.classify("## T1: text\nmore")[0] == "text"
    advice = json.dumps({"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": "do it"}})
    assert leg.classify(advice) == ("advice", "Stop\ndo it")
    assert leg.classify(json.dumps({"decision": "block", "reason": "x"}))[0] == "block"
    allow = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}})
    assert leg.classify(allow)[0] == "allow"
    assert leg.classify("[1, 2]")[0] == "text"


# --- the allowlist -------------------------------------------------------------------------------


ROW = "hooks/scripts/routing/credential_print_guard.py:_REDIRECT_USER"


@pytest.fixture()
def unwired(manifest) -> dict:
    """The manifest with one row (the neutral credential redirect) switched to ``live: false``: Phase 3 wired every real one, so the
    allowlist's rules are exercised on a synthetic row."""
    import copy

    m = copy.deepcopy(manifest)
    for c in m["constants"]:
        if c["id"] == ROW:
            c["live"] = False
    assert am.allowlist_rows(m) == [ROW]
    return m


def test_the_checked_in_allowlist_is_empty_and_every_manifest_row_is_live(manifest) -> None:
    """Phase 3 (nexus-sby49.4) ships when the allowlist has no entry and no row is `live: false`."""
    entries = leg.parse_allowlist(leg.DEFAULT_ALLOWLIST.read_text(encoding="utf-8"))
    assert entries == []
    assert leg.allowlist_problems(entries, manifest) == []
    assert am.allowlist_rows(manifest) == []


def test_an_allowlist_entry_for_a_live_row_is_refused(manifest) -> None:
    entries = leg.parse_allowlist("hooks/scripts/routing/subagent_git_write_requires_orchestrator.py:RULE_NAME\tSam\tuntil: phase-3\twhy\n")
    assert any("not a row that is not live yet" in p for p in leg.allowlist_problems(entries, manifest))
    entries = leg.parse_allowlist("U1a\tSam\tuntil: phase-3\twhy\n")
    assert any("not a row that is not live yet" in p for p in leg.allowlist_problems(entries, manifest))


def test_an_allowlist_entry_for_a_row_that_is_not_live_is_accepted_until_its_phase(unwired) -> None:
    entries = leg.parse_allowlist(f"{ROW}\tHellblazer/nexus\tuntil: phase-4\tbecause\n")
    assert leg.allowlist_problems(entries, unwired) == []


def test_an_allowlist_entry_past_its_condition_is_refused(unwired) -> None:
    manifest = unwired
    row = ROW
    expired = leg.parse_allowlist(f"{row}\tSam\tuntil: phase-2\tbecause\n")
    assert any("has passed" in p for p in leg.allowlist_problems(expired, manifest))
    answered = leg.parse_allowlist(f"{row}\tSam\tuntil: D6\tbecause\n")
    assert any("is answered" in p for p in leg.allowlist_problems(answered, manifest))
    unknown = leg.parse_allowlist(f"{row}\tSam\tuntil: someday\tbecause\n")
    assert any("unknown condition" in p for p in leg.allowlist_problems(unknown, manifest))


def test_a_malformed_allowlist_line_raises() -> None:
    with pytest.raises(ValueError):
        leg.parse_allowlist("only\ttwo fields\n")


def test_an_allowlisted_finding_is_let_through_and_counted_and_the_rest_fail(unwired) -> None:
    manifest = unwired
    row = ROW
    entries = leg.parse_allowlist(f"{row}\tHellblazer/nexus\tuntil: phase-3\treason\n")
    key = "PreToolUse hooks/scripts/routing/credential_print_guard.py"
    findings = [
        {"reg_key": key, "hit": "Hellblazer/nexus", "probe": "a"},
        {"reg_key": key, "hit": "RDR-219", "probe": "b"},
        {"reg_key": "Stop hooks/scripts/stop_wake_guard.py", "hit": "Hellblazer/nexus", "probe": "c"},
    ]
    failures, allowed = leg.apply_allowlist(findings, entries, manifest)
    assert [f["probe"] for f in allowed] == ["a"] and entries[0].used == 1
    assert sorted(f["probe"] for f in failures) == ["b", "c"], "another hit, and the same hit in another registration, still fail"


#: The allowlist may only shrink (nexus-sby49.3, critic I3/I4). Phase 3 removes entries; nothing adds one. A new entry
#: needs a decision of record, and then this set changes in the same commit.
ALLOWLIST_PINNED: set[tuple[str, str]] = set()  # emptied by Phase 3 (nexus-sby49.4)
#: Every manifest row whose end state is not wired yet. Phase 3 (and D6's flip) empties this; a new `live: false` row is a
#: decision, not a way around the leg.
NOT_LIVE_PINNED: set[str] = set()  # emptied by Phase 3 (nexus-sby49.4)


def test_the_allowlist_is_pinned_and_may_only_shrink() -> None:
    entries = leg.parse_allowlist(leg.DEFAULT_ALLOWLIST.read_text(encoding="utf-8"))
    assert {(e.row, e.hit) for e in entries} <= ALLOWLIST_PINNED, "a new allowlist entry needs a decision of record, and this pin"


def test_the_not_live_rows_are_pinned_and_may_only_shrink(manifest) -> None:
    assert set(am.allowlist_rows(manifest)) <= NOT_LIVE_PINNED, "a new live: false row is a decision, not a way around the leg"
    assert not NOT_LIVE_PINNED and am.allowlist_rows(manifest) == []


def test_every_advisory_rows_text_is_clean_or_allowlisted(manifest) -> None:
    """The leg drives three advice commands; this holds EVERY row of the table to the lexicon, from the rows themselves."""
    spec = importlib.util.spec_from_file_location("daa_for_leg", PLUGIN / "hooks" / "scripts" / "routing" / "destructive_action_advice.py")
    daa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(daa)
    allowed = {e.hit for e in leg.parse_allowlist(leg.DEFAULT_ALLOWLIST.read_text(encoding="utf-8"))
               if e.row == "PreToolUse hooks/scripts/routing/destructive_action_advice.py"}
    assert allowed == set(), "U8a: every advice row's text is neutral, so nothing is allowlisted"
    assert len(daa.ROWS) >= 8
    for row in daa.ROWS:
        extra = set(leg.lexicon_hits(row.advice)) - allowed
        assert not extra, f"advice row {row.id} names {sorted(extra)} to a user, and no allowlist entry covers it"


def test_the_leg_expects_the_subagent_stop_nudge_for_every_agent_type_in_every_fixture() -> None:
    """The ``t1_nudge`` setting is on by default: a built-in agent is nudged like a conexus agent, in every fixture."""
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    reg = next(r for r in am.registrations(hooks) if r["event"] == "SubagentStop")
    seen: dict[tuple[str, str], str] = {}
    for name in leg.FIXTURES:
        fx = leg.Fixture(name, Path("/x") / name, Path("/h"), name == "user-strict")
        for sc in leg._scenarios(reg, fx):
            seen[(name, sc["name"])] = sc["expect"]
    assert len(seen) == 2 * len(leg.FIXTURES)
    assert set(seen.values()) == {"advice"}


# --- presence ------------------------------------------------------------------------------------


def _synthetic(tmp_path: Path):
    mod = tmp_path / "conexus" / "m.py"
    mod.parent.mkdir(exist_ok=True)
    mod.write_text('GIT = "a row only a strict fixture gets"\nCI = "a row only the project fixture gets"\n', encoding="utf-8")
    manifest = {"constants": [
        {"id": "m.py:GIT", "audience": "SETTING:advice_block", "gate": "setting", "live": True},
        {"id": "m.py:CI", "audience": "SETTING:preflight", "gate": "setting", "live": True},
        {"id": "m.py:NOT_LIVE", "audience": "SETTING:advice_block", "gate": "setting", "live": False},
        {"id": "m.py:EVERYONE", "audience": "EVERY-USER", "gate": "none", "live": True},
    ]}
    return manifest


def test_presence_passes_when_each_constant_is_where_its_setting_says(tmp_path) -> None:
    """``advice_block`` is set by both strict fixtures; ``preflight`` is a project key, so only the project fixture sets it."""
    texts = {"plain": "hello", "plain-dirty": "", "plain-beads": "",
             "project-strict": "a row  only a strict fixture gets\nand a row only the project fixture gets",
             "user-strict": "a row only a strict fixture gets"}
    problems, examined = leg.presence_problems(_synthetic(tmp_path), tmp_path, texts)
    assert problems == [] and examined == 2


def test_presence_fails_on_a_leak_to_a_plain_fixture_a_missing_row_and_a_project_row_in_the_user_fixture(tmp_path) -> None:
    texts = {"plain": "a row only the project fixture gets", "plain-dirty": "", "plain-beads": "",
             "project-strict": "a row only a strict fixture gets",
             "user-strict": "a row only a strict fixture gets and a row only the project fixture gets"}
    problems, _ = leg.presence_problems(_synthetic(tmp_path), tmp_path, texts)
    joined = "\n".join(problems)
    assert "CI (SETTING:preflight) never appeared in the project-strict fixture" in joined
    assert "CI (SETTING:preflight) appeared in the user-strict fixture, which does not set preflight" in joined
    assert "CI (SETTING:preflight) appeared in a plain fixture's output" in joined
    assert "GIT (SETTING:advice_block)" not in joined


def test_presence_fails_when_a_constants_text_cannot_be_read(tmp_path) -> None:
    manifest = {"constants": [{"id": "m.py:GONE", "audience": "SETTING:advice_block", "gate": "setting", "live": True}]}
    (tmp_path / "conexus").mkdir(exist_ok=True)
    (tmp_path / "conexus" / "m.py").write_text("X = 1\n", encoding="utf-8")
    problems, examined = leg.presence_problems(manifest, tmp_path, {})
    assert examined == 0 and "could not be read" in problems[0]


def test_the_real_manifests_constants_are_all_readable_from_source(manifest) -> None:
    for c in manifest["constants"]:
        if c["audience"].startswith("SETTING:") and c.get("live", True):
            text = leg.constant_text(ROOT, c["id"])
            assert text and text.strip(), c["id"]


# --- a real run, in both directions ----------------------------------------------------------------


needs_uv = pytest.mark.skipif(shutil.which("uv") is None, reason="the leg runs the hooks' own uv argv")


def test_the_real_runs_are_not_skipped_in_ci() -> None:
    """Non-vacuity: the two direction tests below skip without uv, and every CI runner has it, so a skip there is a failure."""
    import os

    if os.environ.get("CI"):
        assert shutil.which("uv") is not None, "uv is missing on a CI runner: the leg's real-run tests would skip and report green"


def _run_leg(plugin: Path, only: str, tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(LEG), "run", "--plugin", str(plugin), "--posture", "P2", "--account", "harness", "--only", only, "--jobs", "2"],
        capture_output=True, text=True, timeout=300, cwd=str(ROOT),
    )


def _plugin_copy(tmp_path: Path, mutation: str) -> Path:
    """A copy of the plugin whose subagent git guard either denies every command (``deny-all``) or passes every one (``pass-all``)."""
    dst = tmp_path / "plugin"
    shutil.copytree(PLUGIN, dst, ignore=shutil.ignore_patterns("__pycache__", "evals", "*.pyc"))
    guard = dst / "hooks" / "scripts" / "routing" / "subagent_git_write_requires_orchestrator.py"
    src = guard.read_text(encoding="utf-8")
    call = "    _user_mode(payload, command)  # a deny exits; a return means the seatbelt passes the command\n"
    assert src.count(call) == 1
    replacement = '    _lib.deny("mutated", summary="mutated")\n' if mutation == "deny-all" else ""
    guard.write_text(src.replace(call, replacement), encoding="utf-8")
    return dst


@needs_uv
def test_the_leg_passes_on_the_real_plugin_for_the_commit_probe(tmp_path) -> None:
    proc = _run_leg(PLUGIN, "git commit -am x", tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PLUGIN BEHAVIOUR LEG PASSED" in proc.stdout
    assert "P2: 1 registrations driven, 4 payloads" in proc.stdout, proc.stdout  # plain, plain-dirty, project-strict, user-strict


@needs_uv
def test_the_leg_fails_when_the_guard_denies_a_commit(tmp_path) -> None:
    """A guard that denies everything: every fixture's commit is denied where the seatbelt passes it, and the leg says so."""
    proc = _run_leg(_plugin_copy(tmp_path, "deny-all"), "git commit -am x", tmp_path)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "P2/plain/" in proc.stdout and "expected the call to pass, got deny" in proc.stdout
    assert "P2/project-strict/" in proc.stdout and "P2/user-strict/" in proc.stdout


@needs_uv
def test_the_leg_fails_when_the_guard_loses_its_deny_list(tmp_path) -> None:
    """A guard that passes everything: the force push the seatbelt denies passes, and the leg says so in every fixture."""
    proc = _run_leg(_plugin_copy(tmp_path, "pass-all"), "git push -f origin main", tmp_path)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "expected deny, got none" in proc.stdout
    assert "P2/plain/" in proc.stdout and "P2/project-strict/" in proc.stdout and "P2/user-strict/" in proc.stdout


def test_a_run_with_no_manifest_is_unverified(tmp_path) -> None:
    (tmp_path / "hooks").mkdir()
    (tmp_path / "hooks" / "hooks.json").write_text('{"hooks": {}}')
    proc = subprocess.run([sys.executable, str(LEG), "run", "--plugin", str(tmp_path), "--manifest", str(tmp_path / "none.yaml")],
                          capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    assert proc.returncode == 2 and "UNVERIFIED" in proc.stdout and "audience manifest" in proc.stdout


def test_the_installed_plugin_carries_neither_maintainer_only_file(installed_plugin: Path) -> None:
    """nexus-sby49 D8: the audience manifest and the routing README stay in the repository and out of the plugin the
    marketplace serves. Look at what a clone install delivers (only committed, tracked files, the way Claude Code
    installs), not at the source tree this test happens to run in."""
    assert not (installed_plugin / "hooks" / "audience.yaml").exists()
    assert not (installed_plugin / "hooks" / "scripts" / "routing" / "README.md").exists()


def test_no_shipped_module_reads_the_audience_manifest() -> None:
    """The source-side half of the claim above: a shipped .py that names the manifest would break on an install that
    lacks it. Only tests read it."""
    readers = sorted({p.relative_to(ROOT).as_posix() for base in ("conexus", "src/nexus") for p in (ROOT / base).rglob("*.py")
                      for ln in p.read_text(encoding="utf-8").splitlines()
                      if "audience.yaml" in ln and not ln.lstrip().startswith("#")})
    assert readers == [], f"a shipped module reads the manifest: {readers}"


@needs_uv
def test_the_installed_plugins_hooks_run_without_the_manifest(installed_plugin: Path, tmp_path) -> None:
    """Drive the installed tree's own hook with the maintainer-only files absent: no shipped module may need the
    manifest, so the commit probe's four fixture payloads must still be judged and the leg must pass."""
    proc = _run_leg(installed_plugin, "git commit -am x", tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PLUGIN BEHAVIOUR LEG PASSED" in proc.stdout
    assert "P2: 1 registrations driven, 4 payloads" in proc.stdout, proc.stdout


# --- Phase 3's expectations (nexus-sby49.4) ----------------------------------------------------------------------


def _reg(event: str, tail_end: str) -> dict:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    return next(r for r in am.registrations(hooks) if r["event"] == event and r["argv"][-1].endswith(tail_end))


def _scenarios_for(reg: dict, name: str) -> dict[str, dict]:
    fx = leg.Fixture(name, Path("/x") / name, Path("/h"), name == "user-strict")
    return {sc["name"]: sc for sc in leg._scenarios(reg, fx)}


def test_the_leg_expects_the_seven_tools_allowed_in_every_fixture() -> None:
    """U2b (D2 re-ruled): all seven are auto-approved for every user, whatever the fixture."""
    reg = _reg("PreToolUse", "auto-approve")
    for name in leg.FIXTURES:
        sc = _scenarios_for(reg, name)
        assert sc["search"]["expect"] == "allow"
        for tool in leg.AUTO_APPROVED_FOR_EVERYONE:
            assert sc[tool]["expect"] == "allow", (name, tool)
    assert len(leg.AUTO_APPROVED_FOR_EVERYONE) == 7
    assert "answer_plan_delete" in leg.AUTO_APPROVED_FOR_EVERYONE and "plan_delete" in leg.AUTO_APPROVED_FOR_EVERYONE
    assert not hasattr(leg, "PROMPTED_FOR_USERS")


def test_the_leg_expects_the_seatbelt_in_every_fixture() -> None:
    """The guard has one mode (nexus-h0krx.3): the project's and the user's settings change nothing about its verdicts."""
    reg = _reg("PreToolUse", "subagent_git_write_requires_orchestrator.py")
    for name in leg.FIXTURES:
        sc = _scenarios_for(reg, name)
        assert sc["git commit -am x"]["expect"] == "pass", name
        assert sc["git push -f origin main"]["expect"] == "deny", name
    assert _scenarios_for(reg, "plain-dirty")["git reset --hard"]["expect"] == "deny"
    assert _scenarios_for(reg, "plain")["git reset --hard"]["expect"] == "pass"


def test_the_leg_expects_neutral_stop_text_and_the_ci_command_only_in_the_project_fixture() -> None:
    reg = _reg("Stop", "stop_wake_guard.py")
    project = _scenarios_for(reg, "project-strict")
    assert project["ci wait"]["must"] == ("leg-ci-wait",) and project["ci wait"]["private_cfg"] is True
    for name in ("plain", "plain-dirty", "plain-beads", "user-strict"):
        sc = _scenarios_for(reg, name)
        assert set(leg.CI_TEXT) <= set(sc["ci wait"]["forbid"]) and set(leg.CI_TEXT) <= set(sc["closing promise"]["forbid"]), name
        assert sc["ci wait"]["private_cfg"] is True, "no config directory may appear (U6c)"


def test_the_leg_expects_the_credential_helper_only_where_the_project_names_one() -> None:
    reg = _reg("PreToolUse", "credential_print_guard.py")
    deny = "cat /proc/1234/environ"
    assert _scenarios_for(reg, "project-strict")[deny]["must"] == ("tools/leg-credentials.sh",)
    for name in ("plain", "user-strict"):
        assert _scenarios_for(reg, name)[deny]["must"] == ("Ask your operator",), name


def test_the_leg_expects_the_listed_advice_row_to_block_only_where_a_setting_lists_it() -> None:
    reg = _reg("PreToolUse", "destructive_action_advice.py")
    for name in ("plain", "plain-dirty", "plain-beads"):
        assert _scenarios_for(reg, name)[leg.BLOCKED_ROW_COMMAND]["expect"] == "advice", name
    for name in ("project-strict", "user-strict"):
        sc = _scenarios_for(reg, name)
        assert sc[leg.BLOCKED_ROW_COMMAND]["expect"] == "deny", name
        assert sc["pkill -f pytest"]["expect"] == "advice", "an unlisted row still only advises"
    assert "whole_disk_scan" in leg.PROJECT_SETTINGS["advice_block"] and "whole_disk_scan" in leg.USER_SETTINGS["advice_block"]


def test_the_leg_expects_the_subagent_start_rows_by_setting() -> None:
    reg = _reg("SubagentStart", "hook_subagent_start")
    for name in ("plain", "project-strict", "user-strict"):
        dev = _scenarios_for(reg, name)["conexus:developer"]
        assert "| Git |" not in dev["must"] and "| Git |" in dev["forbid"], name
        assert "| Search scope |" in dev["must"] and "## Brief check" in dev["must"], name
        project = name == "project-strict"
        assert ("tools/leg-preflight.sh" in dev["must"]) is project and ("tools/leg-preflight.sh" in dev["forbid"]) is not project
        question = "Does it hold on every platform the project supports?"
        assert (question in dev["must"]) is project and (question in dev["forbid"]) is not project
        assert "local AND cloud" in dev["forbid"]
        assert "## Brief check" not in _scenarios_for(reg, name)["general-purpose"]["must"]


def test_the_leg_expects_the_compaction_words_by_the_projects_data() -> None:
    inject = _reg("SessionStart", "inject")
    user, beads, project = (_scenarios_for(inject, n) for n in ("plain", "plain-beads", "project-strict"))
    assert "board" in user["compact, no checkpoint"]["forbid"] and "bd list" in user["compact, no checkpoint"]["forbid"]
    assert "bd list --status=in_progress" in beads["compact, no checkpoint"]["must"]
    assert "board" in beads["compact, no checkpoint"]["forbid"], "a beads project is not a board project"
    assert "board" in project["compact, no checkpoint"]["forbid"], "no checkpoint to read: the board is named for no one"
    assert "threads board entry" not in project["compact, no checkpoint"]["must"]


def test_the_beads_fixture_runs_only_the_compaction_registrations(manifest) -> None:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    regs = {r["key"]: r for r in am.registrations(hooks)}
    kept = [k for k, r in regs.items() if leg._is_compaction(r)]
    assert sorted(regs[k]["event"] for k in kept) == ["PostCompact", "PreCompact", "SessionStart"]
    assert "plain-beads" in leg.PLAIN_FIXTURES and leg.BEADS_FIXTURES == ("plain-beads",)


def test_the_bd_word_is_a_hit_unless_the_project_has_beads() -> None:
    assert leg.lexicon_hits("run `bd list` now") == ["bd"]
    assert leg.lexicon_hits("run `bd list` now", beads=True) == []
    assert leg.lexicon_hits("nexus-abc12 and bd", beads=True) == ["nexus-abc12"]


def test_evaluate_fails_a_missing_required_word_a_forbidden_one_and_a_leaked_config_dir(manifest) -> None:
    def outcome(text: str, *, must=(), forbid=(), leaked=()):
        probe = leg.Probe("P2/plain/x/y", "k", "plain", "P2", "script", [], None, None, must=must, forbid=forbid)
        return leg.Outcome(probe, 0, text, "", "advice", text, "", leaked)

    _f, hard, _t, _c = leg.evaluate([outcome("hello", must=("nx ci wait",))], manifest, ROOT)
    assert any("does not carry 'nx ci wait'" in h for h in hard)
    _f, hard, _t, _c = leg.evaluate([outcome("the board", forbid=("board",))], manifest, ROOT)
    assert any("carries 'board'" in h for h in hard)
    _f, hard, _t, _c = leg.evaluate([outcome("ok", leaked=("logs",))], manifest, ROOT)
    assert any("left ['logs']" in h for h in hard)
    _f, hard, _t, _c = leg.evaluate([outcome("fine")], manifest, ROOT)
    assert hard == []


def test_a_private_config_probe_reports_what_a_hook_leaves_in_it(tmp_path) -> None:
    probe = leg.Probe("p", "k", "plain", "P2", "script",
                      [sys.executable, "-c", "import os; os.makedirs(os.path.join(os.environ['NEXUS_CONFIG_DIR'], 'logs'))"],
                      {}, None, private_cfg=True)
    env = child_env_with_tmpdir({}, tmp_path)
    out = leg.run_probe(probe, env, tmp_path, 30)
    assert out.leaked == ("logs",)
    clean = leg.Probe("p", "k", "plain", "P2", "script", [sys.executable, "-c", "pass"], {}, None, private_cfg=True)
    assert leg.run_probe(clean, env, tmp_path, 30).leaked == ()


# --- the mailbox and board fixtures (nexus-sby49) --------------------------------------------------


def _registration(suffix: str) -> dict:
    hooks_json = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    return next(r for r in am.registrations(hooks_json) if r["key"].endswith(suffix))


def test_the_throwaway_engine_serves_one_labelled_row_once_and_one_due_board_entry() -> None:
    """The leg's two data-backed fixtures: with no engine the mailbox legend and the board reminder never print, so the lexicon
    never read them."""
    import urllib.request

    engine = leg.legeng.LegEngine()
    try:
        def post(path: str, body: dict):
            req = urllib.request.Request(engine.url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            return json.loads(urllib.request.urlopen(req, timeout=10).read())

        who = leg.legeng.leg_identity("plain")
        rows = post("/v1/tuples/rd", {"keys_pattern": {"to": who}})["tuples"]
        assert len(rows) == 1 and rows[0]["sender_session"] != rows[0]["dims"]["from"]
        claimed = post("/v1/tuples/in", {"keys_pattern": {"to": who}, "claimant": "c"})
        assert claimed["claim_id"] == "claim-" + rows[0]["id"]
        assert post("/v1/tuples/in", {"keys_pattern": {"to": who}, "claimant": "c"}) == {}, "a claimed row is not claimed twice"
        post("/v1/tuples/ack", {"claim_id": claimed["claim_id"]})
        assert post("/v1/tuples/rd", {"keys_pattern": {"to": who}})["tuples"] == [], "an acked row is gone"
        assert post("/v1/tuples/rd", {"keys_pattern": {"to": "leg-plain"}})["tuples"] == [], "a session id is no mail address"
        found = post("/v1/memory/search", {"query": f"identity: {who}", "project": "threads"})
        assert len(found) == 1 and f"identity: {who}" in found[0]["content"] and "due: 2020-01-01" in found[0]["content"]
        assert "session:" not in found[0]["content"], "the board entry carries the identity line, not a session line"
        assert post("/v1/memory/search", {"query": "leg-plain", "project": "threads"}) == []
        assert post("/v1/memory/search", {"query": "identity: i1", "project": "threads"}) == []
    finally:
        engine.close()


def test_the_leg_builds_the_mailbox_and_board_probes_only_with_an_engine(monkeypatch) -> None:
    fx = leg.Fixture("plain", Path("/tmp/r"), Path("/tmp/h"), False)
    mail, board = _registration("mailbox_drain.py"), _registration("nx-hook session-context")
    monkeypatch.setattr(leg, "ENGINE_URL", "")
    assert [s["name"] for s in leg._scenarios(mail, fx)] == ["prompt"]
    assert [s["name"] for s in leg._scenarios(board, fx)] == ["startup"]
    monkeypatch.setattr(leg, "ENGINE_URL", "http://127.0.0.1:1")
    sc = {s["name"]: s for s in leg._scenarios(mail, fx)}["mailbox: a labelled sender"]
    assert sc["env"] == {"NX_SERVICE_URL": "http://127.0.0.1:1"} and "JDR-" in sc["forbid"] and "A bracketed mark after from=" in sc["must"]
    assert sc["bind_identity"] == leg.legeng.leg_identity("plain"), "the session is bound to the identity whose mailbox is served"
    sc = {s["name"]: s for s in leg._scenarios(board, fx)}["board: a due thread"]
    assert "Due on your threads board" in sc["must"] and sc["payload"]["hook_event_name"] == "SessionStart"
    assert sc["bind_identity"] == leg.legeng.leg_identity("plain")


def test_a_probe_carries_its_own_environment_into_the_run(tmp_path) -> None:
    probe = leg.Probe("p", "k", "plain", "P2", "script",
                      [sys.executable, "-c", "import os; print(os.environ['LEG_PROBE_ENV'])"], {}, None, env={"LEG_PROBE_ENV": "set"})
    out = leg.run_probe(probe, child_env_with_tmpdir({"PATH": "/usr/bin:/bin"}, tmp_path), tmp_path, 30)
    assert out.text.strip() == "set" or "set" in out.stdout
