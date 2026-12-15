# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/check_review.py`` fetches job logs through the real ``gh`` argument shapes (nexus-2jomg.2).

gh 2.102 refuses a job-log response that holds terminal escape sequences unless it is given ``--allow-escape-sequences``;
an older gh rejects that flag as unknown. The fetch ran through a fake that took any argument list, so the refusal lost every
numeric row of the 2026-12-12 review record without a test noticing. These tests put a fake ``gh`` executable on ``PATH``
that checks its argument list the way each gh does, and run ``fetch_artifacts`` over it with ``run_gh`` itself.
"""
from __future__ import annotations

import json
import os
import stat
import sys
from datetime import date
from pathlib import Path

import pytest
from _check_review_fixture import UNTIL, check, history, load, numeric_repo, record

cr = load()
gh_module = sys.modules["_check_review_gh"]
SHA = "1" * 40
VALUE = "storage_touch value=5400 baseline=5394 alarm_line=5544 verdict: report"
JOBS = [{"id": 9, "name": "pytest-gate", "conclusion": "success"},
        {"id": 20, "name": "pytest (lint markers, group 1/2)", "conclusion": "success"}]

FAKE = '''#!{python}
import json, sys
args = sys.argv[1:]
open({calls!r}, "a").write(" ".join(args) + "\\n")
GENERATION = {generation!r}
RUNS = {{"workflow_runs": [{{"id": 11, "head_sha": {sha!r}, "created_at": "2026-11-20T10:00:00Z"}}], "total_count": 1}}
if args[:2] == ["api", "--help"]:
    print("Usage: gh api <endpoint> [flags]\\n  --method string\\n" + ("  --allow-escape-sequences   Allow printing terminal escape sequences\\n" if GENERATION == "new" else ""))
    sys.exit(0)
flag = "--allow-escape-sequences" in args
if flag and GENERATION == "old":
    sys.stderr.write("unknown flag: --allow-escape-sequences\\n")
    sys.exit(1)
endpoint = args[-1]
if "/workflows/ci.yml/runs" in endpoint:
    out = RUNS
elif endpoint.endswith("/artifacts?per_page=100"):
    out = {{"artifacts": []}}
elif endpoint.endswith("/jobs?per_page=100"):
    out = {{"jobs": {jobs!r}}}
elif endpoint.endswith("/logs"):
    if GENERATION == "broken":
        sys.stderr.write("gh: HTTP 500: Server Error\\n")
        sys.exit(1)
    if GENERATION == "new" and not flag:
        sys.stderr.write("the response contains terminal escape sequences; pass --allow-escape-sequences to output it anyway\\n")
        sys.exit(1)
    sys.stdout.write("\\x1b[36;1m" + {value!r} + "\\x1b[0m\\n")
    sys.exit(0)
else:
    sys.stderr.write("gh: Not Found (HTTP 404)\\n")
    sys.exit(1)
print(json.dumps(out))
'''


@pytest.fixture(autouse=True)
def _probe_cache():
    """The probe's answer belongs to one gh on one PATH: clear it around every test, so a fake gh never leaks into the next."""
    gh_module.supports_escape_flag.cache_clear()
    yield
    gh_module.supports_escape_flag.cache_clear()


def _install(tmp_path: Path, monkeypatch, generation: str, sha: str = SHA) -> Path:
    """A ``gh`` of the given generation (new: refuses a log without the flag; old: rejects the flag; broken: 500s the log) first on PATH."""
    calls = tmp_path / "gh-calls.txt"
    calls.write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE.format(python=sys.executable, calls=str(calls), generation=generation, sha=sha, jobs=JOBS, value=VALUE))
    gh.chmod(gh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return calls


def _fetch(tmp_path: Path) -> dict:
    return cr.fetch_artifacts("o/r", date(2026, 11, 1), UNTIL, tmp_path / "out")


@pytest.mark.parametrize("generation", ["new", "old"])
def test_the_job_log_is_read_through_a_gh_that_refuses_or_rejects_the_escape_flag(tmp_path, monkeypatch, generation) -> None:
    calls = _install(tmp_path, monkeypatch, generation)
    info = _fetch(tmp_path)
    assert info["log_errors"] == []
    assert "storage_touch value=5400" in (tmp_path / "out" / SHA / "pytest-gate.log").read_text()
    assert "storage_touch value=5400" in (tmp_path / "out" / SHA / "test-lint.log").read_text()
    seen = calls.read_text().splitlines()
    assert sum(1 for c in seen if c.endswith("--help")) == 1, "support is probed once, not per log"
    logs = [c for c in seen if c.endswith("/logs")]
    assert len(logs) == 2 and all(("--allow-escape-sequences" in c) == (generation == "new") for c in logs)


def test_a_log_fetch_that_fails_for_another_reason_is_counted_and_reaches_the_record(tmp_path, monkeypatch, capsys) -> None:
    _install(tmp_path, monkeypatch, "broken")
    info = _fetch(tmp_path)
    assert len(info["log_errors"]) == 2 and all("HTTP 500" in e["error"] for e in info["log_errors"])
    assert "2 unreadable job log(s)" in capsys.readouterr().err
    repo, art, _ = history(tmp_path / "h")
    (art / "_fetch.json").write_text((tmp_path / "out" / "_fetch.json").read_text())
    rec = record(cr, repo, art)
    assert any(f["kind"] == "artifact" and "2 job log(s)" in f["detail"] and "HTTP 500" in f["detail"] for f in rec["findings"])


def test_an_ansi_wrapped_value_line_from_gh_reaches_the_numeric_row_end_to_end(tmp_path, monkeypatch) -> None:
    """The fake gh wraps the value line in colour codes, as a coloured pytest summary does; fetch, snapshot and record all read it as ``storage_touch``."""
    repo, art, sha = numeric_repo(tmp_path / "r")
    for sub in list(art.iterdir()):
        for f in sub.iterdir():
            f.unlink()
    _install(tmp_path, monkeypatch, "new", sha=sha)
    cr.fetch_artifacts("o/r", date(2026, 11, 1), UNTIL, art)
    saved = (art / sha / "pytest-gate.log").read_text()
    assert "\x1b" not in saved and saved.startswith("storage_touch value=5400")
    rec = cr.build_record(repo, "HEAD", UNTIL.replace(month=9, day=19), UNTIL, art)
    values = check(rec, "_storage_touch_fan_in")["values"]
    assert values and values[-1]["value"] == 5400 and values[-1]["alarm_line"] == 5544
