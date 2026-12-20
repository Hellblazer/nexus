# SPDX-License-Identifier: AGPL-3.0-or-later
"""The GitHub Actions fetch ``scripts/check_review.py`` reads its evidence through (RDR-258 Phase 1, nexus-2jomg.2).

Read-only: one GET per call, the caller pages. gh 2.102 refuses a response that holds terminal escape sequences (every job
log does) unless it is given ``--allow-escape-sequences``, and an older gh rejects that flag as unknown. ``supports_escape_flag``
reads ``gh api --help`` once for the flag and the log fetch adds it only where it is listed, so neither gh generation loses
the log. The alternative, retrying a refused call with the flag, costs a second API call per log and keys on message text.

A numeric row is only as good as the job logs behind it, so the fetch keeps a ledger of them (``info["logs"]``): the jobs it
expected, attempted, read and found value lines in, the jobs it counted but did not ask for (skipped, or dropped as cancelled
or timed out), and the runs with artifacts but no gate job. ``lost_logs`` turns the ledger and the error list into the runs
whose data the record is missing, for the record to say so.
"""
from __future__ import annotations

import functools
import io
import json
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from _check_review_java import JAVA_ARTIFACT_PREFIX, JAVA_RUNS_FILE

Row = dict[str, Any]
ESCAPE_FLAG = "--allow-escape-sequences"
RUN_LIST_CAP = 1000
JOB_PAGES = 10
ARTIFACT_PREFIX = "class-a-items"
LOG_JOB = "pytest-gate"
#: A numeric check that runs inside the blocking lint legs (the walk-site ratchet, RDR-258 Phase 0 step 5) prints its
#: value line in those jobs' logs, not the gate's: the two ``pytest (lint markers, group N/2)`` jobs.
LINT_LOG_JOB_PREFIX = "pytest (lint markers"
LINT_LOG_NAME = "test-lint"
#: A numeric check marked ``class_a`` (the collection-name parse census, the skip-bound lint) left those legs: it prints its line in
#: the report job's log. The value is ci.yml's ``name:`` of the ``test-class-a-report`` job.
CLASS_A_LOG_JOB = "class-A report (lint-marked checks)"
CLASS_A_LOG_NAME = "test-class-a-report"
#: Only a job that ran has a log: a skipped one answers 404, and so does one whose logs expired.
LOG_CONCLUSIONS = ("success", "failure")
VALUE_RE = re.compile(r"\b(\w+) value=(-?\d+(?:\.\d+)?)\b.*?\balarm_line=(-?\d+(?:\.\d+)?)")
#: A CSI colour or cursor code. A coloured summary line would otherwise key as ``1mstorage_touch``.
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


class ReviewError(Exception):
    """A failure of the tool's input or the repository, not a refusal of a plan."""


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def is_not_found(error: str) -> bool:
    return "HTTP 404" in error


@functools.cache
def supports_escape_flag() -> bool:
    """Whether the installed gh lists ``--allow-escape-sequences`` in ``gh api --help`` (False when gh cannot be run)."""
    try:
        done = subprocess.run(["gh", "api", "--help"], capture_output=True, check=False)
    except OSError:
        return False
    return ESCAPE_FLAG.encode() in done.stdout + done.stderr


def run_gh(endpoint: str, binary: bool = False) -> Any:
    """``gh api --method GET <endpoint>``: JSON, or raw bytes. A job log is fetched with the escape flag where gh knows it."""
    flag = [ESCAPE_FLAG] if endpoint.endswith("/logs") and supports_escape_flag() else []
    done = subprocess.run(["gh", "api", "--method", "GET", *flag, endpoint], capture_output=True, check=False)
    if done.returncode != 0:
        raise ReviewError(f"gh api {endpoint}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout if binary else json.loads(done.stdout)


def _jobs(gh: Callable[..., Any], slug: str, run_id: int) -> tuple[list[Row], bool]:
    """A run's jobs over up to ``JOB_PAGES`` pages, and whether the last page was still full (the list was cut off)."""
    jobs: list[Row] = []
    for page in range(1, JOB_PAGES + 1):
        got = gh(f"repos/{slug}/actions/runs/{run_id}/jobs?per_page=100" + (f"&page={page}" if page > 1 else "")).get("jobs", [])
        jobs += got
        if len(got) < 100:
            return jobs, False
    return jobs, True


def fetch_artifacts(slug: str, since: date, until: date, out: Path, gh: Callable[..., Any] = run_gh,
                    log_job: str | None = LOG_JOB, workflow: str = "ci.yml") -> Row:
    """Download the ``class-a-items*`` artifacts of develop's push runs in the window into ``out/<head sha>/``, and (when
    ``log_job`` is set) that job's ``<name> value=...`` lines for the numeric checks, those of the lint legs and those of the class-A report job. Writes ``_runs.json`` (head sha and
    creation time of every run, for the clock) and ``_fetch.json`` (what could not be read: expired artifacts, runs with
    no artifact, a run list at the API's cap, the log ledger and every log that failed) and returns the second as a dict, also printed to stderr."""
    runs_seen: list[Row] = []
    ledger: Row = {"expected": 0, "attempted": 0, "read": 0, "with_values": 0, "skipped": 0, "dropped": [], "no_gate_job": [], "jobs_truncated": []}
    info: Row = {"runs": 0, "with_data": 0, "expired": [], "missing": [], "total_count": 0, "capped": False, "log_errors": [], "logs": ledger}
    page = 1
    while True:
        data = gh(f"repos/{slug}/actions/workflows/{workflow}/runs?branch=develop&event=push&status=completed"
                  f"&created={since.isoformat()}..{until.isoformat()}&per_page=100&page={page}")
        runs = data.get("workflow_runs", [])
        info["total_count"] = int(data.get("total_count", len(runs)) or 0)
        for run in runs:
            dest = out / run["head_sha"]
            row = {"id": run["id"], "head_sha": run["head_sha"], "created_at": run.get("created_at", "")}
            runs_seen.append(row)
            listing = gh(f"repos/{slug}/actions/runs/{run['id']}/artifacts?per_page=100")
            wrote = False
            ours = [a for a in listing.get("artifacts", []) if a["name"].startswith(ARTIFACT_PREFIX)]
            if not ours:
                info["missing"].append(row)
            for art in ours:
                if art.get("expired"):
                    info["expired"].append({**row, "name": art["name"]})
                    continue
                with zipfile.ZipFile(io.BytesIO(gh(f"repos/{slug}/actions/artifacts/{art['id']}/zip", binary=True))) as z:
                    for member in z.namelist():
                        if member.endswith(".json"):
                            dest.mkdir(parents=True, exist_ok=True)
                            (dest / Path(member).name).write_bytes(z.read(member))
                            wrote = True
            if log_job:
                jobs, cut = _jobs(gh, slug, run["id"])
                if cut:
                    ledger["jobs_truncated"].append(row)
                elif ours and not any(j.get("name") == log_job for j in jobs):
                    ledger["no_gate_job"].append(row)
                by_file: dict[str, list[str]] = {}
                for job in jobs:
                    name = job.get("name", "")
                    stem = log_job if name == log_job else LINT_LOG_NAME if name.startswith(LINT_LOG_JOB_PREFIX) \
                        else CLASS_A_LOG_NAME if name == CLASS_A_LOG_JOB else ""
                    if not stem:
                        continue
                    ledger["expected"] += 1
                    if job.get("conclusion") not in LOG_CONCLUSIONS:   # a skipped job (its name still the unexpanded matrix expression) has no log
                        if job.get("conclusion") == "skipped":
                            ledger["skipped"] += 1
                        else:   # cancelled or timed out: counted, and lost when its run still produced artifacts
                            ledger["dropped"].append({**row, "job": job["id"], "name": name, "conclusion": job.get("conclusion"), "has_artifacts": bool(ours)})
                        continue
                    ledger["attempted"] += 1
                    try:
                        log = gh(f"repos/{slug}/actions/jobs/{job['id']}/logs", binary=True).decode(errors="replace")
                    except ReviewError as exc:   # an expired or missing log costs that job's lines, not the review
                        info["log_errors"].append({**row, "job": job["id"], "name": name, "error": str(exc)})
                        continue
                    ledger["read"] += 1
                    lines = [ln for ln in map(strip_ansi, log.splitlines()) if VALUE_RE.search(ln)]
                    ledger["with_values"] += bool(lines)
                    by_file.setdefault(stem, []).extend(lines)
                for stem, lines in by_file.items():
                    if lines:
                        dest.mkdir(parents=True, exist_ok=True)
                        (dest / f"{stem}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
                        wrote = True
            info["with_data"] += wrote
        info["runs"] += len(runs)
        if len(runs) < 100:
            break
        if page * 100 >= RUN_LIST_CAP:
            info["capped"] = info["total_count"] > RUN_LIST_CAP
            break
        page += 1
    out.mkdir(parents=True, exist_ok=True)
    (out / "_runs.json").write_text(json.dumps(runs_seen), encoding="utf-8")
    (out / "_fetch.json").write_text(json.dumps(info), encoding="utf-8")
    sys.stderr.write(f"fetched {info['runs']} run(s) of {info['total_count']}: {info['with_data']} with data, "
                     f"{len(info['expired'])} expired artifact(s), {len(info['missing'])} run(s) with none, {len(info['log_errors'])} unreadable job log(s)"
                     f"{', RUN LIST CAPPED at ' + str(RUN_LIST_CAP) if info['capped'] else ''}; job logs: {ledger['read']} read of {ledger['attempted']} attempted "
                     f"({ledger['expected']} expected), {ledger['with_values']} with value lines, {ledger['skipped']} skipped, "
                     f"{len(ledger['dropped'])} dropped, {len(ledger['no_gate_job'])} run(s) with artifacts and no {log_job}, "
                     f"{len(ledger['jobs_truncated'])} job list(s) cut off at {JOB_PAGES} pages\n")
    return info


def fetch_java_artifacts(slug: str, since: date, until: date, out: Path, gh: Callable[..., Any] = run_gh, workflow: str = "service-ci.yml") -> Row:
    """Download the ``class-a-items-java*`` artifacts of develop's Service CI push runs in the window into ``out/<head sha>/`` (beside the
    pytest ones) and write ``_runs_java.json``, every such run's id, head sha and creation time: Service CI runs only when ``service/``
    changes, so a Java gate's evidence is owed only on those days. An expired artifact goes to ``_fetch.json``'s ``java_expired`` (a hole for
    the Java checks only, as ``expired`` is for the pytest ones), and a run list at the API cap sets ``java_capped``; the rest of that file is kept.
    No job log is read. Returns ``{"java_runs": n, "java_with_data": m, "capped": bool}``."""
    rows: list[Row] = []
    with_data = 0
    expired: list[Row] = []
    capped = False
    page = 1
    while True:
        data = gh(f"repos/{slug}/actions/workflows/{workflow}/runs?branch=develop&event=push&status=completed"
                  f"&created={since.isoformat()}..{until.isoformat()}&per_page=100&page={page}")
        runs = data.get("workflow_runs", [])
        for run in runs:
            rows.append({"id": run["id"], "head_sha": run["head_sha"], "created_at": run.get("created_at", "")})
            listing = gh(f"repos/{slug}/actions/runs/{run['id']}/artifacts?per_page=100")
            wrote = False
            for art in (a for a in listing.get("artifacts", []) if a["name"].startswith(JAVA_ARTIFACT_PREFIX)):
                if art.get("expired"):
                    expired.append({**rows[-1], "name": art["name"]})
                    continue
                with zipfile.ZipFile(io.BytesIO(gh(f"repos/{slug}/actions/artifacts/{art['id']}/zip", binary=True))) as z:
                    for member in z.namelist():
                        if member.endswith(".json"):
                            (out / run["head_sha"]).mkdir(parents=True, exist_ok=True)
                            (out / run["head_sha"] / Path(member).name).write_bytes(z.read(member))
                            wrote = True
            with_data += wrote
        if len(runs) < 100:
            break
        if page * 100 >= RUN_LIST_CAP:
            capped = int(data.get("total_count", 0) or 0) > RUN_LIST_CAP
            break
        page += 1
    out.mkdir(parents=True, exist_ok=True)
    (out / JAVA_RUNS_FILE).write_text(json.dumps(rows), encoding="utf-8")
    try:
        info = json.loads((out / "_fetch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    info["java_expired"] = expired
    info["java_capped"] = capped   # its own key: a capped Service CI list is no evidence gap for a pytest check
    (out / "_fetch.json").write_text(json.dumps(info), encoding="utf-8")
    sys.stderr.write(f"fetched {len(rows)} Service CI run(s): {with_data} with a {JAVA_ARTIFACT_PREFIX} artifact, {len(expired)} expired\n")
    return {"java_runs": len(rows), "java_with_data": with_data, "capped": capped}


def _inside(row: Row, since: date, until: date) -> bool:
    try:
        return since <= date.fromisoformat(str(row["created_at"])[:10]) <= until
    except (KeyError, ValueError):
        return True   # a run with no readable date is counted, not hidden


def lost_logs(fetch: Row, since: date, until: date) -> list[Row]:
    """The job logs the record is missing, each with its run: a fetch error that is not a 404 (any run), a 404 for a run inside the
    window (an older run's expired log costs the window nothing), a cancelled or timed-out job of a run that still had artifacts,
    a run with artifacts but no gate job, and a run whose job list ran past ``JOB_PAGES`` pages."""
    logs = fetch.get("logs", {})
    out = [{**e, "why": str(e.get("error", "")).split(": ", 1)[-1][:80]} for e in fetch.get("log_errors", [])
           if not is_not_found(str(e.get("error", ""))) or _inside(e, since, until)]
    out += [{**d, "why": f"job {d.get('conclusion')}"} for d in logs.get("dropped", []) if d.get("has_artifacts") and _inside(d, since, until)]
    out += [{**r, "name": LOG_JOB, "why": "no gate job in the run's job list"} for r in logs.get("no_gate_job", []) if _inside(r, since, until)]
    out += [{**r, "name": LOG_JOB, "why": f"job list truncated at {JOB_PAGES} pages"} for r in logs.get("jobs_truncated", []) if _inside(r, since, until)]
    return out


def lost_detail(lost: list[Row]) -> str:
    """One sentence naming the runs whose logs were lost: the count, the first three and why."""
    runs = {x["head_sha"] for x in lost}
    first = ", ".join(f"{x['head_sha'][:10]} {x.get('name', '')} ({x['why']})" for x in lost[:3])
    return f"{len(lost)} job log(s) lost in {len(runs)} run(s): {first}{f' and {len(lost) - 3} more' if len(lost) > 3 else ''}; numeric rows may be empty"


def fetch_findings(fetch: Row, since: date, until: date) -> list[Row]:
    """The record's findings about the fetch itself: no summary at all, no run listed, and the job logs lost."""
    found = [{"module": "", "kind": "artifact", "detail": d} for d in (
        "" if fetch else "no readable _fetch.json beside the artifacts: whether a job log, artifact or run was lost cannot be known",
        f"fetched 0 runs for {since.isoformat()} to {until.isoformat()}: every numeric row is empty" if fetch.get("runs") == 0 else "") if d]
    if lost := lost_logs(fetch, since, until):
        found.append({"module": "", "kind": "artifact", "detail": lost_detail(lost)})
    return found
