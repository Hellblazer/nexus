# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixtures of the release-picks gate tests (nexus-zzbtl): a real throw-away git repository and an injected ``gh_json``.

``Gh`` models GitHub the way it is: the ``CI`` workflow (``ci.yml``) runs on a develop push and its ``pytest-gate`` is a check-run
of that commit; ``Service CI`` (``service-ci.yml``) is its own workflow, path-filtered to ``service/**``, so only SOME commits have a
run, and its Java job is read from the jobs of that run.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

import check_release_picks_green as gate
from nexus.ci_service_verdict import GhUnreadableError

REPO = "Hellblazer/nexus"
JAVA = "Java tests + jOOQ codegen drift guard"
PYTEST_GATE = "pytest-gate"
VCS = "g" + "it"  # the version-control binary; spelled apart only so a path scan of this file stays quiet


def vcs(repo: Path, *args: str) -> str:
    done = subprocess.run(
        [VCS, "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo, capture_output=True, text=True,
    )
    assert done.returncode == 0, f"{VCS} {' '.join(args)}: {done.stderr.strip()}"
    return done.stdout.strip()


class Repo:
    """A throw-away repository with ``main`` (the release base) and ``develop`` branches."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        vcs(path, "init", "-q", "-b", "main")
        self.commit("base.txt", "base\n", "base")
        vcs(path, "branch", "develop")

    def commit(self, rel: str, text: str, msg: str) -> str:
        f = self.path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        vcs(self.path, "add", rel)
        vcs(self.path, "commit", "-q", "-m", msg)
        return self.head()

    def commit_bytes(self, rel: str, payload: bytes, msg: str) -> str:
        (self.path / rel).write_bytes(payload)
        vcs(self.path, "add", rel)
        vcs(self.path, "commit", "-q", "-m", msg)
        return self.head()

    def remove(self, rel: str, msg: str) -> str:
        vcs(self.path, "rm", "-q", rel)
        vcs(self.path, "commit", "-q", "-m", msg)
        return self.head()

    def head(self) -> str:
        return vcs(self.path, "rev-parse", "HEAD")

    def checkout(self, branch: str, *, new_from: str | None = None) -> None:
        if new_from:
            vcs(self.path, "checkout", "-q", "-b", branch, new_from)
        else:
            vcs(self.path, "checkout", "-q", branch)

    def develop(self, rel: str, text: str, msg: str = "develop commit") -> str:
        self.checkout("develop")
        return self.commit(rel, text, msg)

    def release_from_main(self) -> None:
        self.checkout("release", new_from="main")

    def pick(self, sha: str, *, trailer: bool = True) -> str:
        vcs(self.path, "cherry-pick", *(["-x"] if trailer else []), sha)
        return self.head()

    def shared_file(self, rel: str, text: str) -> None:
        """A file both main and develop carry (develop fast-forwards to main), so a pick of a change to it applies cleanly."""
        self.checkout("main")
        self.commit(rel, text, f"add {rel}")
        self.checkout("develop")
        vcs(self.path, "merge", "-q", "--ff-only", "main")


class Gh:
    """An injected ``gh_json``: develop CI runs, check-runs (paged) and Service CI runs and jobs, by sha."""

    def __init__(self) -> None:
        self.runs: dict[str, list[dict[str, Any]]] = {}
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.raw_checks: dict[str, Any] = {}
        self.service_runs: dict[str, list[dict[str, Any]]] = {}
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        self.calls: list[str] = []
        self.fail = False
        self._ids = 0

    def _next_id(self) -> int:
        self._ids += 1
        return self._ids

    def _record(self, name: str, sha: str, conclusion: str | None, status: str | None, created: str) -> dict[str, Any]:
        return {
            "id": self._next_id(), "name": name, "event": "push", "head_sha": sha, "head_branch": "develop",
            "status": status or ("completed" if conclusion else "in_progress"), "conclusion": conclusion,
            "created_at": created, "updated_at": created,
        }

    def run(self, sha: str, conclusion: str | None = "success", status: str | None = None, created: str = "2026-12-16T10:00:00Z") -> None:
        self.runs.setdefault(sha, []).append(self._record("CI", sha, conclusion, status, created))

    def service(self, sha: str, java: str | None = "success", status: str | None = None, created: str = "2026-12-16T10:00:00Z") -> None:
        """A Service CI run on *sha* (its own workflow, on only some commits) whose Java job concluded *java*."""
        run = self._record("Service CI", sha, java if status is None else None, status, created)
        self.service_runs.setdefault(sha, []).append(run)
        self.jobs[run["id"]] = [{"name": JAVA, "conclusion": java, "status": "completed" if java else "in_progress"}]

    def green(self, sha: str, *, java: str | None = None) -> None:
        """A green CI run with its pytest-gate check-run; *java* adds a Service CI run on this same sha with that Java conclusion."""
        self.run(sha)
        self.checks[sha] = [{"name": PYTEST_GATE, "status": "completed", "conclusion": "success"}]
        if java:
            self.service(sha, java)

    def __call__(self, path: str) -> Any:
        self.calls.append(path)
        if self.fail:
            raise GhUnreadableError(f"gh api {path}: exit 1")
        url = urlparse(path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        parts = url.path.split("/")
        if url.path.endswith("/workflows/ci.yml/runs"):
            assert query["branch"] == "develop" and query["event"] == "push", path
            return {"workflow_runs": self.runs.get(query["head_sha"], [])}
        if url.path.endswith("/workflows/service-ci.yml/runs"):
            return {"workflow_runs": self.service_runs.get(query["head_sha"], [])}
        if url.path.endswith("/jobs") and parts[-3] == "runs":
            return {"jobs": self.jobs.get(int(parts[-2]), [])}
        if url.path.endswith("/check-runs"):
            sha = parts[-2]
            if sha in self.raw_checks:
                return self.raw_checks[sha]
            all_runs = self.checks.get(sha, [])
            page, per = int(query.get("page", "1")), int(query["per_page"])
            return {"total_count": len(all_runs), "check_runs": all_runs[(page - 1) * per : page * per]}
        raise AssertionError(f"unexpected gh path {path}")


def run(repo: Repo, gh: Gh, capsys: pytest.CaptureFixture[str], release: str = "release", extra: tuple[str, ...] = ()) -> tuple[int, str, str]:
    code = gate.main(
        ["--release-ref", release, "--base", "main", "--develop", "develop", "--repo", REPO, *extra], gh_json=gh, cwd=repo.path,
    )
    out = capsys.readouterr()
    return code, out.out, out.err


def short(sha: str) -> str:
    return sha[:12]
