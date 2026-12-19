# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-258 Phase 1 (nexus-2jomg.2): the 2-week review reads a Java gate in report mode (``@Tag("class_a")``) like a pytest one.

* the fetch also takes the ``class-a-items-java`` artifact of develop's Service CI push runs (one file beside the pytest ones in
  ``<sha>/``), and lists those runs in ``_runs_java.json``;
* ``record`` finds a tagged class, clocks it from the commit that added the tag, reads its items and its ``--require`` floor,
  and counts coverage over the days Service CI ran (it runs only when ``service/`` changes), not over every calendar day;
* ``deletion-plan`` removes the ``.java`` file, or only the tagged methods, and names the ``--require`` line in service-ci.yml.
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import date, timedelta
from pathlib import Path

from _check_review_fixture import ITEMS_AFTER, ITEMS_BEFORE, UNTIL, commit_many, git, load

cr = load("check_review_java")

JMOD = "service/src/test/java/dev/nexus/service/db/FooGateTest.java"
FQCN = "dev.nexus.service.db.FooGateTest"
CHECK = "FooGateTest"
WORKFLOW = ".github/workflows/service-ci.yml"
GUARDS = "nexus-1; src/foo/"


def java_text(tests: tuple[tuple[str, bool], ...] = (("one", False), ("two", False)), class_tag: bool = False, guards: str | None = GUARDS) -> str:
    head = ["// SPDX-License-Identifier: AGPL-3.0-or-later", "// owner: ci", *([f"// guards: {guards}"] if guards else []), "// class: A"]
    body = []
    for name, tagged in tests:
        body += ["    @Test", *(['    @Tag("class_a")'] if tagged else []), f"    void {name}() {{}}", ""]
    cls = ('@Tag("class_a")\n' if class_tag else "") + "class FooGateTest {"
    return "\n".join([*head, "package dev.nexus.service.db;", "", "import org.junit.jupiter.api.Tag;", "import org.junit.jupiter.api.Test;", "", cls, *body, "}", ""])


def workflow_text(floor: str = f"--require {FQCN}=2") -> str:
    return ("jobs:\n  java-test-and-drift-guard:\n    steps:\n      - name: Report the class-A Java gates\n        run: |\n"
            f"          python3 ../scripts/class_a_report.py {floor} --surefire target/x -- ./mvnw test\n")


def items_file(art: Path, sha: str, items: list[str], examined: int | None = 2) -> None:
    rows = [{"check": CHECK, "test": f"{FQCN}::one", "kind": "failure", "id": i, "detail": ""} for i in items]
    required = [] if examined is None else [{"prefix": FQCN, "min": 1, "examined": examined}]
    payload = {"name": "class-A Java gates", "pytest_exit": 1 if items else 0, "passed": 2, "failed": 1 if items else 0, "skipped": 0, "errored": 0,
               "required": required, "items": rows}
    (art / sha).mkdir(parents=True, exist_ok=True)
    (art / sha / "class-a-items-java.json").write_text(json.dumps(payload), encoding="utf-8")


def history(tmp_path: Path, *, demoted_days_ago: int = 61, step: int = 1, no_artifact: frozenset[int] = frozenset(), fix_day: int = 30,
            fix_files: dict[str, str] | None = None, demoted: str | None = None, runs_file: bool = True,
            tests: tuple[tuple[str, bool], ...] | None = None) -> tuple[Path, Path, dict[str, str]]:
    """A Java gate born 70 days before UNTIL and tagged ``demoted_days_ago`` days before it, then a Service CI push every ``step`` days.
    A day in ``no_artifact`` is a run with no items file (a hole). ``runs_file`` False leaves ``_runs_java.json`` out."""
    repo, art = tmp_path / "repo", tmp_path / "artifacts"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "develop")
    names = tuple((n, False) for n, _ in tests) if tests else (("one", False), ("two", False))
    tagged = demoted or (java_text(tests=tests) if tests else java_text(class_tag=True))
    specs: list[tuple[str, dict[str, str | None], int, str]] = [
        ("born", {JMOD: java_text(tests=names), "src/foo/x.py": "x = 1\n", WORKFLOW: workflow_text(), "tests/quarantine.toml": ""}, 70, "born"),
        ("demote", {JMOD: tagged}, demoted_days_ago, "demote")]
    listed: dict[str, list[str]] = {"demote": ITEMS_BEFORE}
    days = [demoted_days_ago, *range(demoted_days_ago - step, -1, -step)]
    for d in days[1:]:
        files: dict[str, str | None] = {"docs/other.md": f"run {d}\n"}
        if d <= fix_day < d + step:
            files.update(fix_files or {})
        specs.append((f"d{d}", files, d, f"run {d}"))
        listed[f"d{d}"] = ITEMS_AFTER if d <= fix_day else ITEMS_BEFORE
    sha = commit_many(repo, specs)
    runs = []
    for key, items in listed.items():
        day = demoted_days_ago if key == "demote" else int(key[1:])
        runs.append({"id": len(runs) + 1, "head_sha": sha[key], "created_at": f"{(UNTIL - timedelta(days=day)).isoformat()}T13:00:00Z"})
        if day not in no_artifact:
            items_file(art, sha[key], items)
    art.mkdir(exist_ok=True)
    if runs_file:
        (art / "_runs_java.json").write_text(json.dumps(runs), encoding="utf-8")
    return repo, art, sha


def record(repo: Path, art: Path, demoted_days_ago: int = 61) -> dict:
    return cr.build_record(repo, "HEAD", UNTIL - timedelta(days=demoted_days_ago + 9), UNTIL, art, priors=())


def the_check(rec: dict) -> dict:
    (one,) = [c for c in rec["checks"] if c["check"] == CHECK]
    return one


# -- what the tag is ------------------------------------------------------------------------------------------------------


def test_a_tagged_class_marks_every_test_and_a_tagged_method_marks_only_itself():
    assert cr.java_class_a_tests(java_text(class_tag=True)) == (["one", "two"], [])
    assert cr.java_class_a_tests(java_text(tests=(("one", True), ("two", False)))) == (["one"], ["two"])
    assert cr.java_class_a_tests(java_text()) == ([], ["one", "two"])
    quoted = java_text().replace("class FooGateTest", '/**\n * Demote with {@code @Tag("class_a")}.\n */\nclass FooGateTest')
    assert cr.java_class_a_tests(quoted) == ([], ["one", "two"]), "a javadoc that names the tag does not apply it"
    assert cr.class_a_tests_of(JMOD, java_text(class_tag=True)) == (["one", "two"], []) and cr.class_a_tests_of("tests/test_x.py", "def test_a(): pass\n") == ([], ["test_a"])


def test_a_java_item_that_names_a_class_maps_to_its_source_file_and_a_path_item_is_unchanged():
    assert cr._item_path(f"{FQCN}::one") == JMOD
    assert cr._item_path(FQCN) == JMOD
    assert cr._item_path("service/src/main/java/A.java:7") == "service/src/main/java/A.java"
    assert cr._item_path("tests/test_x.py::t") == "tests/test_x.py" and cr._item_path("FooCache") == "FooCache"


def test_a_snapshot_counts_a_java_gate_by_its_class_name_prefix():
    snap = cr.Snap("a" * 40, UNTIL, required={FQCN: 2, "dev.nexus.service.db.FooGateTestExtra": 9, f"{FQCN}::one": 1})
    assert snap.examined(JMOD) == 3, "the class floor and a method floor of the class; another class that merely starts with the name is not it"


# -- the fetch ------------------------------------------------------------------------------------------------------------


def _zipped(name: str, body: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, body)
    return buf.getvalue()


def test_the_java_fetch_lays_the_service_ci_artifact_beside_the_pytest_ones_and_lists_the_runs(tmp_path):
    runs = [{"id": 21, "head_sha": "1" * 40, "created_at": "2026-11-20T10:00:00Z"}, {"id": 22, "head_sha": "2" * 40, "created_at": "2026-11-21T10:00:00Z"},
            {"id": 23, "head_sha": "3" * 40, "created_at": "2026-11-22T10:00:00Z"}]
    arts = {21: [{"id": 7, "name": "class-a-items-java", "expired": False}, {"id": 8, "name": "service-jar", "expired": False}],
            22: [{"id": 9, "name": "class-a-items-java", "expired": True}], 23: []}
    calls: list[str] = []

    def gh(endpoint: str, binary: bool = False):
        calls.append(endpoint)
        if "/workflows/service-ci.yml/runs" in endpoint:
            return {"workflow_runs": runs, "total_count": len(runs)}
        if endpoint.endswith("/artifacts?per_page=100"):
            return {"artifacts": arts[int(endpoint.split("/runs/")[1].split("/")[0])]}
        if endpoint.endswith("/artifacts/7/zip"):
            return _zipped("class-a-items-java.json", '{"items": []}')
        raise AssertionError(endpoint)

    out = tmp_path / "out"
    out.mkdir()
    (out / "_fetch.json").write_text(json.dumps({"runs": 5, "expired": [{"head_sha": "9" * 40, "created_at": "2026-11-19T10:00:00Z", "name": "class-a-items"}], "logs": {}}))
    info = cr.fetch_java_artifacts("o/r", date(2026, 11, 1), UNTIL, out, gh=gh)
    assert (out / ("1" * 40) / "class-a-items-java.json").read_text() == '{"items": []}'
    assert [r["head_sha"] for r in json.loads((out / "_runs_java.json").read_text())] == ["1" * 40, "2" * 40, "3" * 40]
    merged = json.loads((out / "_fetch.json").read_text())
    assert [e["head_sha"] for e in merged["expired"]] == ["9" * 40], "the pytest list keeps its own entries and gains no Java one"
    assert [e["head_sha"] for e in merged["java_expired"]] == ["2" * 40], "an expired Java artifact is a hole for the Java checks only"
    assert merged["java_capped"] is False and info["capped"] is False and "capped" not in merged
    assert merged["runs"] == 5 and info["java_runs"] == 3
    assert not any("/jobs" in c or c.endswith("/artifacts/8/zip") or c.endswith("/artifacts/9/zip") for c in calls), "no job log is read; only a live class-a-items-java artifact is downloaded"


# -- the clock ------------------------------------------------------------------------------------------------------------


def test_a_tagged_java_gate_is_discovered_and_clocked_from_the_commit_that_added_the_tag(tmp_path):
    repo, art, sha = history(tmp_path)
    rec = record(repo, art)
    c = the_check(rec)
    assert c["module"] == JMOD and c["kind"] == "pass_fail"
    assert c["demotion_sha"] == sha["demote"] and c["demotion_date"] == "2026-09-28" and c["days_since_demotion"] == 61
    assert c["marked_tests"] == ["one", "two"] and c["unmarked_tests"] == []
    assert c["catches_total"] == 0 and c["due"] is True and c["coverage"]["pct"] == 100.0
    assert [e["check"] for e in rec["due_for_deletion"]] == [CHECK]
    assert [r["failing_items"] for r in c["runs"]][-1] == 1 and all(r["examined"] == 2 for r in c["runs"])


def test_an_untagged_java_gate_is_not_clocked_and_is_listed_as_class_a_not_in_report_mode(tmp_path):
    repo, art, _ = history(tmp_path, demoted=java_text())
    rec = record(repo, art)
    assert rec["checks"] == []
    assert [u["module"] for u in rec["unclockable"]] == [JMOD]


def test_a_java_gate_with_one_tagged_method_among_two_marks_that_one(tmp_path):
    repo, art, _ = history(tmp_path, tests=(("one", True), ("two", False)))
    c = the_check(record(repo, art))
    assert c["marked_tests"] == ["one"] and c["unmarked_tests"] == ["two"]


def test_a_real_guard_catch_on_a_java_gate_keeps_it_out_of_the_due_list(tmp_path):
    repo, art, _ = history(tmp_path, fix_files={"src/foo/x.py": "x = 2\n"})
    c = the_check(record(repo, art))
    assert c["catches_total"] == 1 and c["due"] is False


# -- coverage over the days Service CI ran -------------------------------------------------------------------------------------


def test_service_ci_runs_only_every_third_day_so_those_are_the_days_that_count(tmp_path):
    repo, art, _ = history(tmp_path, step=3)
    c = the_check(record(repo, art))
    assert c["coverage"]["pct"] == 100.0 and c["coverage"]["max_gap_days"] == 0 and c["due"] is True


def test_a_service_ci_run_with_no_items_file_is_a_hole_in_the_evidence(tmp_path):
    repo, art, _ = history(tmp_path, step=3, no_artifact=frozenset(range(0, 40)))
    c = the_check(record(repo, art))
    assert c["coverage"]["pct"] < 80 and c["due"] is False and "evidence gap" in c["due_reason"]


def test_without_the_java_run_list_coverage_is_over_calendar_days_and_a_sparse_check_is_not_due(tmp_path):
    repo, art, _ = history(tmp_path, step=3, runs_file=False)
    c = the_check(record(repo, art))
    assert c["due"] is False and "evidence gap" in c["due_reason"], "no run list: the tool cannot tell a quiet day from a lost artifact"


# -- the deletion plan ----------------------------------------------------------------------------------------------------------


def _plan(tmp_path, capsys, repo, rec, **over):
    path = tmp_path / "record.json"
    path.write_text(json.dumps({**rec, "due_for_deletion": [{**rec["due_for_deletion"][0], **over}]}), encoding="utf-8")
    code = cr.main(["deletion-plan", str(path), "--repo", str(repo)])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_a_wholly_tagged_java_gate_is_removed_with_its_require_line_in_the_workflow(tmp_path, capsys):
    repo, art, _ = history(tmp_path)
    rec = record(repo, art)
    code, out, err = _plan(tmp_path, capsys, repo, rec)
    assert code == 0, err
    assert f"git rm {JMOD}" in out
    assert f"edit {WORKFLOW} (ci-workflow, job java-test-and-drift-guard)" in out and f"--require {FQCN}=2" in out
    assert "before:" in out and f"{FQCN} " in out


def test_a_java_gate_with_one_tagged_method_deletes_that_method_and_keeps_the_other(tmp_path, capsys):
    repo, art, _ = history(tmp_path, tests=(("one", True), ("two", False)))
    rec = record(repo, art)
    code, out, err = _plan(tmp_path, capsys, repo, rec)
    assert code == 0, err
    assert "git rm" not in out.replace("do not git rm the module", "")
    assert "delete the 1 class_a test(s): one" in out and "1 unmarked test(s) that still block: two" in out


# -- the days Service CI was owed a run (B2) ------------------------------------------------------------------------------


def _with_runs(art: Path, keep) -> None:
    runs = json.loads((art / "_runs_java.json").read_text())
    (art / "_runs_java.json").write_text(json.dumps([r for r in runs if keep(r)]), encoding="utf-8")


def test_a_dark_stretch_stays_owed_in_every_later_record_though_the_fetch_window_no_longer_lists_its_runs(tmp_path):
    repo, art, sha = history(tmp_path, step=1, no_artifact=frozenset(range(50, 39, -1)))
    first = cr.build_record(repo, "HEAD", UNTIL - timedelta(days=70), UNTIL - timedelta(days=30), art, priors=())
    c1 = the_check(first)
    assert c1["coverage"]["max_gap_days"] >= 10 and sorted(c1["owed_dates"])[0] <= (UNTIL - timedelta(days=50)).isoformat()
    # the next record's fetch lists only the last 14 days of Service CI runs
    cutoff = (UNTIL - timedelta(days=14)).isoformat()
    _with_runs(art, lambda r: r["created_at"][:10] >= cutoff)
    second = cr.build_record(repo, "HEAD", UNTIL - timedelta(days=14), UNTIL, art, priors=(first,))
    c2 = the_check(second)
    dark = {(UNTIL - timedelta(days=d)).isoformat() for d in range(50, 39, -1)}
    assert dark <= set(c2["owed_dates"]), "the dark days are carried from the prior record"
    assert c2["coverage"]["max_gap_days"] >= 10 and c2["coverage"]["pct"] < 100.0 and c2["due"] is False, "an early dark period does not read as 100% covered"


def test_a_develop_commit_under_the_push_filter_with_no_listed_run_is_an_owed_day_with_no_data(tmp_path):
    repo, art, sha = history(tmp_path, step=1, fix_files={"service/src/main/java/dev/Z.java": "class Z {}\n"})
    missing = sha["d30"]
    _with_runs(art, lambda r: r["head_sha"] != missing)
    (art / missing / "class-a-items-java.json").unlink()   # the run never happened: no items file either
    c = the_check(record(repo, art))
    day = (UNTIL - timedelta(days=30)).isoformat()
    assert day in c["owed_dates"] and day not in c["usable_dates"], "the commit day is owed though no run is listed for it"
    assert c["coverage"]["max_gap_days"] >= 2 and c["coverage"]["pct"] < 100.0
    assert c["coverage"]["days"] == c["coverage"]["usable_days"] + 1, "the missing run counts against the coverage, as a hole"


def test_a_commit_outside_the_push_filter_does_not_make_a_day_owed(tmp_path):
    repo, art, sha = history(tmp_path, step=1)
    _with_runs(art, lambda r: r["head_sha"] != sha["d30"])
    c = the_check(record(repo, art))
    assert (UNTIL - timedelta(days=30)).isoformat() not in c["owed_dates"], "a docs-only day has no Service CI run owed"


def test_a_run_list_at_the_api_cap_is_a_java_evidence_gap_and_not_a_pytest_one(tmp_path):
    repo, art, _ = history(tmp_path)
    (art / "_fetch.json").write_text(json.dumps({"runs": 1, "java_capped": True}))
    c = the_check(record(repo, art))
    assert c["due"] is False and "API cap" in c["due_reason"]
    page = [{"id": i, "head_sha": f"{i:040d}", "created_at": "2026-11-20T10:00:00Z"} for i in range(100)]

    def gh(endpoint: str, binary: bool = False):
        if "/workflows/service-ci.yml/runs" in endpoint:
            return {"workflow_runs": page, "total_count": 5000}
        return {"artifacts": []}
    out = tmp_path / "o"
    out.mkdir()
    info = cr.fetch_java_artifacts("o/r", date(2026, 11, 1), UNTIL, out, gh=gh)
    assert info["capped"] is True and json.loads((out / "_fetch.json").read_text())["java_capped"] is True


def test_a_no_ff_merge_day_is_owed_and_a_side_branch_commit_day_is_owed_too(tmp_path):
    """A --no-ff merge put the change on develop that day, and the all-commits walk can drop the merge for its side-branch commits
    (confirmation review N1), so the first-parent walk adds it. The side-branch days stay owed: on develop the first-parent line follows a
    work branch that merged develop in, and dropping those days missed real run days; a side day with no run is a hole that only keeps a
    gate from retiring."""
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "develop")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / "service").mkdir()
    day = lambda n: UNTIL - timedelta(days=n)  # noqa: E731
    (repo / "service" / "a.txt").write_text("0")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base", when=day(20))
    git(repo, "checkout", "-q", "-b", "side")
    for n in (15, 14):
        (repo / "service" / "a.txt").write_text(str(n))
        git(repo, "commit", "-q", "-am", f"side {n}", when=day(n))
    git(repo, "checkout", "-q", "develop")
    (repo / "README").write_text("docs")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "docs", when=day(13))
    git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side", when=day(8))
    ctx = cr.Ctx(repo=repo, rev="develop", snaps=[], since=day(20), until=UNTIL, priors=[], runs=[], fetch={}, java_runs=[])
    owed = cr._java_owed_days(ctx, day(20))
    assert day(8) in owed, "the merge put the service change on develop that day, so a push run was owed"
    assert day(15) in owed and day(14) in owed, "the side commits' days stay owed (the conservative direction)"
    assert day(13) not in owed, "a docs-only commit owes no Service CI run"
