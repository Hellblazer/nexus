# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 5 (nexus-2jomg.2, Sam 2026-12-20, board ask rdr258-batch5-and-stop, option 1): the first Java gates in report mode.

``SqlStringLiteralGateTest`` and ``DbStartClassificationGateTest`` carry ``@Tag("class_a")`` on the class and run in Service CI's report step.
This file tests the stage 0 side: a walker whose every test is tagged is reported and never refuses the push, and only when surefire's
test failure is the one thing Maven reports wrong.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import stage0_checks as s0
from tests.scripts.test_stage0_fixround import WALKERS, _all_ran, _class_line, _java, _java_ctx


# ---- stage 0: a demoted walker runs but never refuses ------------------------------------------------------------------------------------

def _tag(ctx: s0.Ctx, name: str, text: str) -> None:
    (ctx.repo / "service/src/test/java/dev/nexus/service/db" / f"{name}.java").write_text(text, encoding="utf-8")


CLASS_TAGGED = 'import org.junit.jupiter.api.Tag;\n@Tag("class_a")\nclass X {\n  @Test void a() {}\n  @Test void b() {}\n}\n'
PARTLY_TAGGED = 'class X {\n  @Test @Tag("class_a") void a() {}\n  @Test void b() {}\n}\n'


def _failing(name: str) -> str:
    return (_class_line(name, run=4, failures=1).replace("[INFO]", "[ERROR]").rstrip("\n") + " <<< FAILURE!\n"
            f"[ERROR]   {name}.theGate:88 3 statements in an unlisted file\n")


#: Maven's own line when a test failed and nothing else went wrong (the real text of a seven-walker run with one seeded failure).
GOAL_FAILURE = ("[ERROR] Failed to execute goal org.apache.maven.plugins:maven-surefire-plugin:3.5.2:test (default-test) on project nexus-service: "
                "There are test failures.\n")


def _out(*failing: str, tail: str = GOAL_FAILURE) -> str:
    return "".join(_failing(n) if n in failing else _class_line(n) for n in WALKERS) + "[ERROR] BUILD FAILURE\n" + tail


def test_a_walker_tagged_class_a_that_fails_is_reported_and_not_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _java_ctx(tmp_path)
    _tag(ctx, "SqlStringLiteralGateTest", CLASS_TAGGED)
    result, _seen = _java(ctx, monkeypatch, _out("SqlStringLiteralGateTest"), code=1)
    assert result.ok and result.reported and not result.unverified, result.detail
    assert "SqlStringLiteralGateTest failed" in result.detail and "SqlStringLiteralGateTest.theGate:88" in result.detail, "its failing items print"
    assert s0.verdict({"java-walkers": result}, enforce=True) == 0
    text = s0.render_report(ctx, {"java-walkers": result}, {}, 1.0, "enforce", [])
    assert "PUSH_STAGE0_REPORTED java-walkers" in text and "PUSH_STAGE0_RED" not in text and "SqlStringLiteralGateTest.theGate:88" in text


@pytest.mark.parametrize("what, tags, out, code", [
    ("a walker that is not tagged", {}, _out("SqlStringLiteralGateTest"), 1),
    ("a walker tagged on only some of its methods", {"SqlStringLiteralGateTest": PARTLY_TAGGED}, _out("SqlStringLiteralGateTest"), 1),
    ("a tagged walker and an untagged one fail together", {"SqlStringLiteralGateTest": CLASS_TAGGED}, _out("SqlStringLiteralGateTest", "RawSqlGateTest"), 1),
    ("a failure that names no class (a compile error)", {"SqlStringLiteralGateTest": CLASS_TAGGED}, "[ERROR] COMPILATION ERROR\n", 1),
    ("a Maven exit other than 1", {"SqlStringLiteralGateTest": CLASS_TAGGED}, _out("SqlStringLiteralGateTest"), 2),
    ("a tagged walker's failure beside a class that never ran", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     "".join(_failing(n) if n == "SqlStringLiteralGateTest" else _class_line(n) for n in WALKERS if n != "RawSqlGateTest") + GOAL_FAILURE, 1),
    ("a tagged walker's failure and a forked VM that crashed", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     _out("SqlStringLiteralGateTest", tail="[ERROR] Crashed tests:\n[ERROR] dev.nexus.service.db.RawSqlGateTest\n"
          "[ERROR] org.apache.maven.surefire.booter.SurefireBooterForkException: The forked VM terminated without properly saying goodbye. VM crash or System.exit called?\n"
          + GOAL_FAILURE), 1),
    ("a tagged walker's failure and a fork timeout", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     _out("SqlStringLiteralGateTest", tail="[ERROR] There was a timeout or other error in the fork\n" + GOAL_FAILURE), 1),
    ("a tagged walker's failure and another plugin's goal failure", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     _out("SqlStringLiteralGateTest", tail=GOAL_FAILURE + "[ERROR] Failed to execute goal org.apache.maven.plugins:maven-enforcer-plugin:3.5.0:enforce "
          "(enforce-versions) on project nexus-service: Some Enforcer rules have failed.\n"), 1),
    ("a tagged walker's failure and no surefire goal failure at all", {"SqlStringLiteralGateTest": CLASS_TAGGED}, _out("SqlStringLiteralGateTest", tail=""), 1),
    ("a tagged walker's failure and a failing Tests run line in a format the class reader does not read", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     _out("SqlStringLiteralGateTest", tail="[ERROR] Tests run: 3, Failures: 1, Errors: 0, Skipped: 0, Time elapsed: 0.2 s <<< FAILURE! - in dev.nexus.service.OtherTest\n"
          + GOAL_FAILURE), 1),
    ("a tagged walker's failure under ANSI colour and a crashed fork", {"SqlStringLiteralGateTest": CLASS_TAGGED},
     _out("SqlStringLiteralGateTest", tail="\x1b[1;31m[ERROR]\x1b[m Crashed tests:\n" + GOAL_FAILURE), 1),
])
def test_everything_else_that_fails_stays_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, tags: dict[str, str], out: str, code: int) -> None:
    ctx = _java_ctx(tmp_path)
    for name, text in tags.items():
        _tag(ctx, name, text)
    result, _seen = _java(ctx, monkeypatch, out, code=code)
    assert not result.ok and not result.reported, what


def test_a_demoted_failure_beside_a_walker_class_with_no_source_stays_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The class is absent from the source tree, so the Maven run names only six: without the ``not problems`` guard the six look complete and the leg is reported."""
    ctx = _java_ctx(tmp_path)
    _tag(ctx, "SqlStringLiteralGateTest", CLASS_TAGGED)
    (ctx.repo / "service/src/test/java/dev/nexus/service/db/RawSqlGateTest.java").unlink()
    result, _seen = _java(ctx, monkeypatch, _out("SqlStringLiteralGateTest"), code=1)
    assert not result.ok and not result.reported
    assert "RawSqlGateTest has no source" in result.detail


def test_a_reported_failure_survives_ansi_colour_and_the_real_goal_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _java_ctx(tmp_path)
    _tag(ctx, "SqlStringLiteralGateTest", CLASS_TAGGED)
    coloured = _out("SqlStringLiteralGateTest").replace("[ERROR]", "\x1b[1;31m[ERROR]\x1b[m").replace("[INFO]", "\x1b[1;34m[INFO]\x1b[m")
    result, _seen = _java(ctx, monkeypatch, coloured, code=1)
    assert result.ok and result.reported, result.detail


def test_a_tagged_walker_that_passes_is_green_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _java_ctx(tmp_path)
    _tag(ctx, "SqlStringLiteralGateTest", CLASS_TAGGED)
    result, _seen = _java(ctx, monkeypatch, _all_ran())
    assert result.ok and not result.reported, result.detail
