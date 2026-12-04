# SPDX-License-Identifier: AGPL-3.0-or-later
"""The native-build trip-wire's job gate (scripts/native_trip_wire_svc.py; suite audit item 8, Sam 2026-11-19).

The gate decides whether ci.yml's ``engine-service-build`` job starts at all. It may answer ``false`` only when it
can prove the change range touches none of the build's inputs AND the range's base is itself covered: on a push, the
base commit's own trip-wire check run concluded success or skipped (or is still queued or running). A superseded,
cancelled or missing run leaves the base uncovered, so a ``service/`` change inside a replaced pending run is never
skipped. Every doubt answers ``true``; an empty diff between two good commits fails (exit 1).
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import re
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "native_trip_wire_svc.py"
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"
ZERO = "0" * 40

_spec = importlib.util.spec_from_file_location("native_trip_wire_svc", SCRIPT)
gate = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules["native_trip_wire_svc"] = gate
_spec.loader.exec_module(gate)  # type: ignore[union-attr]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, path: str, text: str = "x") -> str:
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text + path)
    _git(repo, "add", path)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", path)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q")
    _commit(r, "README.md")
    return r


def _covered(*conclusions: str):
    """A check-run lookup that answers the given runs, as (status, conclusion) pairs."""
    runs = [("completed", c) if c not in ("queued", "in_progress") else (c, None) for c in conclusions]
    return lambda sha: runs


def _decide(repo: Path, **kw):
    kw.setdefault("event", "push")
    kw.setdefault("lookup", _covered("success"))
    return gate.decide(repo=repo, **kw)


def test_a_push_outside_the_inputs_with_a_covered_base_skips(repo: Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")
    _commit(repo, "src/nexus/a.py")
    svc, why = _decide(repo, before=before)
    assert svc is False, why
    assert "no build input" in why


@pytest.mark.parametrize("path", ["service/src/Main.java", ".github/workflows/ci.yml",
                                  ".github/actions/maven-cache/action.yml", "scripts/native_trip_wire_svc.py",
                                  "scripts/check_native_embedded_resources.py"])
def test_a_push_touching_an_input_runs(repo: Path, path: str) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")
    _commit(repo, path)
    svc, why = _decide(repo, before=before)
    assert svc is True and path in why, why


@pytest.mark.parametrize("conclusions", [(), ("cancelled",), ("cancelled", "cancelled"), ("failure",),
                                         ("timed_out",), ("neutral",), ("failure", "success"),
                                         ("skipped", "failure")])
def test_an_uncovered_base_runs_even_when_the_range_is_clean(repo: Path, conclusions: tuple[str, ...]) -> None:
    """The superseded-run hole: a replaced pending run never built its own commits, so its successor must."""
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")
    svc, why = _decide(repo, before=before, lookup=_covered(*conclusions))
    assert svc is True and "not covered" in why, why


@pytest.mark.parametrize("conclusions", [("success",), ("skipped",), ("cancelled", "success"), ("queued",),
                                         ("in_progress",)])
def test_a_covered_base_lets_a_clean_range_skip(repo: Path, conclusions: tuple[str, ...]) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")
    svc, why = _decide(repo, before=before, lookup=_covered(*conclusions))
    assert svc is False, why


def test_a_failed_lookup_runs(repo: Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")

    def broken(sha: str):
        raise OSError("api down")

    svc, why = _decide(repo, before=before, lookup=broken)
    assert svc is True and "could not read" in why, why


@pytest.mark.parametrize("before", [ZERO, "", "1234567890abcdef1234567890abcdef12345678"])
def test_an_unusable_push_base_runs(repo: Path, before: str) -> None:
    _commit(repo, "docs/x.md")
    svc, why = _decide(repo, before=before)
    assert svc is True and "base" in why, why


def test_a_pull_request_diffs_from_the_merge_base_and_needs_no_lookup(repo: Path) -> None:
    base = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")

    def never(sha: str):
        raise AssertionError("a pull request range is the PR's own; no run covers its base")

    assert _decide(repo, event="pull_request", base=base, lookup=never)[0] is False
    _commit(repo, "service/pom.xml")
    assert _decide(repo, event="pull_request", base=base, lookup=never)[0] is True
    assert _decide(repo, event="pull_request", base=ZERO, lookup=never)[0] is True


@pytest.mark.parametrize("src", ["service/src/Old.java", ".github/actions/maven-cache/action.yml"])
def test_a_rename_out_of_an_input_runs(repo: Path, src: str) -> None:
    """git's default rename detection lists only the destination; the source path must count."""
    _commit(repo, src, "a body long enough for git to call this a rename\n" * 4)
    before = _git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir(exist_ok=True)
    _git(repo, "mv", src, "docs/moved.txt")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "move")
    svc, why = _decide(repo, before=before)
    assert svc is True and src in why, why


def test_a_pull_request_diff_is_three_dot_from_the_merge_base(repo: Path) -> None:
    """A base that moved on after the branch point must not count its own changes (`..` would)."""
    fork = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "docs/x.md")
    _git(repo, "checkout", "-q", "-")
    base = _commit(repo, "service/landed-on-base.java")
    _git(repo, "checkout", "-q", "pr")
    assert _git(repo, "merge-base", base, "HEAD") == fork
    svc, why = _decide(repo, event="pull_request", base=base, lookup=None)
    assert svc is False, why


def test_the_check_run_lookup_reads_githubs_payload_by_name(tmp_path: Path) -> None:
    """check_runs_lookup against a local server speaking the REST shape: the path, the check_name filter, the
    bearer, and the ``check_runs`` list. A wrong key or parameter here would make every push build forever."""
    seen: dict[str, str] = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlparse(self.path)
            seen.update(path=u.path, name=urllib.parse.parse_qs(u.query).get("check_name", [""])[0],
                        auth=self.headers.get("Authorization", ""))
            body = json.dumps({"total_count": 2, "check_runs": [
                {"name": gate.TRIP_WIRE_CHECK, "status": "completed", "conclusion": "skipped"},
                {"name": gate.TRIP_WIRE_CHECK, "status": "in_progress", "conclusion": None}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # noqa: D401
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        lookup = gate.check_runs_lookup("o/r", "tok-123", api=f"http://127.0.0.1:{srv.server_address[1]}")
        assert lookup("abc123") == [("completed", "skipped"), ("in_progress", None)]
    finally:
        srv.shutdown()
    assert seen == {"path": "/repos/o/r/commits/abc123/check-runs", "name": gate.TRIP_WIRE_CHECK,
                    "auth": "Bearer tok-123"}


def test_an_empty_diff_between_two_good_commits_fails(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(gate.MalformedRange):
        _decide(repo, before=head)


def test_the_cli_writes_only_true_or_false_to_the_output_file(repo: Path, tmp_path: Path) -> None:
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "service/x.java")
    out = tmp_path / "out"
    cp = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo), "--event", "push", "--before", before,
                         "--output", str(out), "--no-lookup-for-test"], capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr
    assert out.read_text() == "svc=true\n"
    cp = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo), "--event", "push",
                         "--before", _git(repo, "rev-parse", "HEAD"), "--output", str(out), "--no-lookup-for-test"],
                        capture_output=True, text=True)
    assert cp.returncode == 1 and "::error::" in cp.stdout + cp.stderr


# ── ci.yml wiring: the gate runs before the job, so a skip starts no runner ──

def _ci() -> dict:
    return yaml.safe_load(CI_YML.read_text())


def test_the_trip_wire_job_is_gated_at_job_level_on_the_changes_output() -> None:
    job = _ci()["jobs"]["engine-service-build"]
    needs = job["needs"] if isinstance(job["needs"], list) else [job["needs"]]
    assert "changes" in needs
    # a changes job that did not succeed BUILDS (never a skip): only the script's own decision can produce
    # `skipped`, which is what lets a later push read a skipped base as covered
    assert job["if"].strip() == ("!cancelled() && (needs.changes.result != 'success' "
                                 "|| needs.changes.outputs.svc == 'true')")
    steps = job["steps"]
    assert not any("paths-filter" in str(s.get("uses", "")) for s in steps), "the dorny step-level gate is gone"
    assert not any("steps.changes.outputs.svc" in str(s.get("if", "")) for s in steps)
    # the job keeps its name: release evidence and history read it verbatim
    assert job["name"] == "engine-service native build (PR trip-wire)"


@pytest.fixture
def ci_job_runs():
    """A check-run lookup backed by a local server speaking GitHub's REST shape, where every job of ci.yml (found by
    the name the workflow gives it) has one successful run; the endpoint filters on the ``check_name`` the gate asks for."""
    names = sorted({j["name"] for j in _ci()["jobs"].values() if "name" in j})

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            asked = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("check_name", [""])[0]
            runs = [{"name": n, "status": "completed", "conclusion": "success"} for n in names if n == asked]
            body = json.dumps({"total_count": len(runs), "check_runs": runs}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):  # noqa: D401
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield gate.check_runs_lookup("o/r", "tok", api=f"http://127.0.0.1:{srv.server_address[1]}")
    finally:
        srv.shutdown()


def test_the_predicate_finds_the_trip_wire_job_by_its_ci_name_and_selects_it_for_every_input_it_runs(
        repo: Path, ci_job_runs) -> None:
    """Drive the predicate against the check runs ci.yml's own job names would produce.

    A clean push after a base whose trip-wire run succeeded must skip: that only happens when the name the gate looks
    up is the name the job carries (rename the job and the base reads uncovered, so every push builds forever). And a
    change under each input prefix, and to each script the job itself runs, must select the job."""
    before = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/x.md")
    svc, why = _decide(repo, before=before, lookup=ci_job_runs)
    assert svc is False, f"the base's trip-wire run was not found under {gate.TRIP_WIRE_CHECK!r}: {why}"
    ran = " ".join(str(st.get("run", "")) for st in _ci()["jobs"]["engine-service-build"]["steps"])
    scripts = sorted(set(re.findall(r"scripts/[\w./-]+\.py", ran)))
    assert scripts, "the trip-wire job runs no repository script, so there is nothing to select it for"
    changed = [p + "probe.txt" if p.endswith("/") else p for p in gate.INPUT_PREFIXES] + scripts
    for n, path in enumerate(changed):
        before = _git(repo, "rev-parse", "HEAD")
        _commit(repo, path, f"edit {n}")
        svc, why = _decide(repo, before=before, lookup=ci_job_runs)
        assert svc is True and path in why, f"a change to {path} would not select the native build: {why}"
