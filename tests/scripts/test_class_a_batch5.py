# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 step 7, batch 5 (nexus-2jomg.2, Sam 2026-12-20, board ask rdr258-batch5-and-stop, option 1): the first Java gates in report mode.

``SqlStringLiteralGateTest`` and ``DbStartClassificationGateTest`` carry ``@Tag("class_a")`` on the class. They leave the blocking surefire run and run in
Service CI's "Report the class-A Java gates" step under their own ``--require`` floors. Nothing else moved: ``TenantKeyedStateGateTest``,
``ManifestLessCensusSqlIdentityTest`` and ``TestRoleUniquenessScanTest`` stay blocking (Sam stopped the batches there), and so does every other Java test.
Stage 0 still runs a walker by name, but a walker whose every test is tagged is reported there and never refuses the push.
"""
from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

import stage0_checks as s0
from _check_review_java import applies_java_class_a, java_class_a_tests, java_fqcn
from tests.scripts.test_stage0_fixround import WALKERS, _all_ran, _class_line, _java, _java_ctx

REPO = Path(__file__).resolve().parents[2]
JAVA_TESTS = REPO / "service" / "src" / "test" / "java"
WORKFLOW = REPO / ".github" / "workflows" / "service-ci.yml"
STEP = "Report the class-A Java gates"

#: path under the test root -> (fully qualified class, the floor: its test methods).
DEMOTED = {
    "dev/nexus/service/db/SqlStringLiteralGateTest.java": ("dev.nexus.service.db.SqlStringLiteralGateTest", 4),
    "dev/nexus/service/DbStartClassificationGateTest.java": ("dev.nexus.service.DbStartClassificationGateTest", 9),
}
#: What Sam kept blocking in the same ruling; a tag on any of these is a move nobody approved.
KEPT_BLOCKING = ("dev/nexus/service/db/TenantKeyedStateGateTest.java", "dev/nexus/service/vectors/ManifestLessCensusSqlIdentityTest.java",
                 "dev/nexus/service/TestRoleUniquenessScanTest.java")


def _step_run() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["java-test-and-drift-guard"]["steps"]
    return next(s for s in steps if s.get("name", "").startswith(STEP))["run"]


def _requires(run: str) -> list[str]:
    argv = shlex.split(" ".join(run.replace("\\\n", " ").split()).split("scripts/class_a_report.py", 1)[1].split(" -- ", 1)[0])
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--require" and i + 1 < len(argv)]


def test_the_two_gates_are_tagged_on_the_class_and_every_test_is_in_the_group() -> None:
    for rel, (_fqcn, floor) in DEMOTED.items():
        text = (JAVA_TESTS / rel).read_text(encoding="utf-8")
        assert applies_java_class_a(text), rel
        tagged, untagged = java_class_a_tests(text)
        assert not untagged and len(tagged) == floor, (rel, tagged, untagged)


def test_no_other_java_test_is_in_the_class_a_group() -> None:
    """The count of tagged sources is the batch: two. A third, or a kept gate tagged, is not what Sam approved."""
    tagged = sorted(str(p.relative_to(JAVA_TESTS)) for p in JAVA_TESTS.rglob("*.java") if "class_a" in p.read_text(encoding="utf-8") and applies_java_class_a(p.read_text(encoding="utf-8")))
    assert tagged == sorted(DEMOTED), tagged
    for rel in KEPT_BLOCKING:
        assert (JAVA_TESTS / rel).is_file() and not applies_java_class_a((JAVA_TESTS / rel).read_text(encoding="utf-8")), rel


def test_the_report_step_carries_each_gates_floor() -> None:
    requires = _requires(_step_run())
    assert sorted(requires) == sorted(f"{fqcn}={floor}" for fqcn, floor in DEMOTED.values()), requires
    for rel, (fqcn, _floor) in DEMOTED.items():
        assert java_fqcn(f"service/src/test/java/{rel}") == fqcn


def test_the_report_step_selects_the_group_through_the_reporter_and_keeps_the_blocking_run_free_of_it() -> None:
    run = " ".join(_step_run().replace("\\\n", " ").split())
    assert "-Dgroups=class_a" in run and "-Dtest.excluded.groups=integration,measurement" in run and "--surefire target/surefire-reports-class-a" in run
    pom = (REPO / "service" / "pom.xml").read_text(encoding="utf-8")
    assert "<test.excluded.groups>integration,measurement,class_a</test.excluded.groups>" in pom, "the default run must leave the tag out"


# ---- stage 0: a demoted walker runs but never refuses ------------------------------------------------------------------------------------

def _tag(ctx: s0.Ctx, name: str, text: str) -> None:
    (ctx.repo / "service/src/test/java/dev/nexus/service/db" / f"{name}.java").write_text(text, encoding="utf-8")


CLASS_TAGGED = 'import org.junit.jupiter.api.Tag;\n@Tag("class_a")\nclass X {\n  @Test void a() {}\n  @Test void b() {}\n}\n'
PARTLY_TAGGED = 'class X {\n  @Test @Tag("class_a") void a() {}\n  @Test void b() {}\n}\n'


def _failing(name: str) -> str:
    return (_class_line(name, run=4, failures=1).replace("[INFO]", "[ERROR]").rstrip("\n") + " <<< FAILURE!\n"
            f"[ERROR]   {name}.theGate:88 3 statements in an unlisted file\n")


def _out(*failing: str) -> str:
    return "".join(_failing(n) if n in failing else _class_line(n) for n in WALKERS) + "[ERROR] BUILD FAILURE\n"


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
     "".join(_failing(n) if n == "SqlStringLiteralGateTest" else _class_line(n) for n in WALKERS if n != "RawSqlGateTest"), 1),
])
def test_everything_else_that_fails_stays_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, tags: dict[str, str], out: str, code: int) -> None:
    ctx = _java_ctx(tmp_path)
    for name, text in tags.items():
        _tag(ctx, name, text)
    result, _seen = _java(ctx, monkeypatch, out, code=code)
    assert not result.ok and not result.reported, what


def test_a_tagged_walker_that_passes_is_green_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _java_ctx(tmp_path)
    _tag(ctx, "SqlStringLiteralGateTest", CLASS_TAGGED)
    result, _seen = _java(ctx, monkeypatch, _all_ran())
    assert result.ok and not result.reported, result.detail
