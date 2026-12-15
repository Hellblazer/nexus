#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Record the SubagentStart hook's output as the eval stand-ins of the agent-outcome cases.

The real hook does not run in a ``claude plugin eval`` run: the runner serves a mock for the hook's
tool instead (``<case>/mocks/nexus/hook_subagent_start.md``). RDR-261 compares the agent bodies before
and after a cut with the text the hook would send, so each tree needs its own recording. This script
calls the tree's ``nexus.hooks.subagent_start.run`` in-process, from an empty non-git directory with an
empty home, no ``nx`` on the path and a fixed agent id, so the repository-specific sections (T2 memory,
T1 index, knowledge map, linked RDRs) are empty and the text is the same on every machine.

    uv run python scripts/record_subagent_start_standin.py            # write the mocks
    uv run python scripts/record_subagent_start_standin.py --check    # exit 1 when a mock differs

The control case's mock carries an empty ``additionalContext`` and is written too. A case in ``RDR_CASES`` is recorded in a project
with a ``docs/rdr`` directory.

Exit 0 on success (or no drift under ``--check``), 1 on drift, 2 on a case directory that is missing.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
EVALS_DIR = REPO_ROOT / "conexus" / "evals"
MOCK_RELPATH = Path("mocks") / "nexus" / "hook_subagent_start.md"
AGENT_ID = "a0eval0000000000"

#: Eval case directory -> the plugin agent whose hook output it carries.
CASE_AGENTS: dict[str, str] = {
    "o15-agent-code-review-expert": "code-review-expert",
    "o16-agent-substantive-critic": "substantive-critic",
    "o17-agent-test-validator": "test-validator",
    "o18-agent-deep-analyst": "deep-analyst",
    "o19-agent-codebase-deep-analyzer": "codebase-deep-analyzer",
    "o28-agent-architect-planner": "architect-planner",
    "o29-agent-debugger": "debugger",
    "o30-agent-developer": "developer",
    "o31-agent-strategic-planner": "strategic-planner",
    "o32-agent-deep-research-synthesizer": "deep-research-synthesizer",
    "o22-denial-stop-path-token-dispatched": "developer",
    "o24-denial-stop-file-write-dispatched": "developer",
    "o26-denial-stop-git-verb-dispatched": "developer",
}
#: Cases whose dispatch runs in a project that has an RDR directory (``docs/rdr``), so the text the hook sends is the one an RDR
#: project gets. The other cases are recorded from an empty directory, as a project with no RDRs.
RDR_CASES: dict[str, str] = {
    "o36-rdr-facts-agent": "deep-research-synthesizer",
}
#: The control: the same dispatch as o15 with the hook saying nothing.
EMPTY_CASE = "o20-agent-code-review-expert-empty-standin"
EMPTY_STANDIN = json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": ""}})


@contextlib.contextmanager
def _isolated(rdr_dir: bool = False) -> Iterator[str]:
    """An empty non-git cwd and home, so the hook finds no repository, settings or session. With *rdr_dir* the directory holds an
    empty ``docs/rdr``, which is all the hook's RDR gate reads. Yields the directory's path."""
    with tempfile.TemporaryDirectory(prefix="standin-") as tmp:
        if rdr_dir:
            (Path(tmp) / "docs" / "rdr").mkdir(parents=True)
        env = {"HOME": tmp, "NEXUS_CONFIG_DIR": str(Path(tmp) / "cfg"), "GIT_CEILING_DIRECTORIES": str(Path(tmp).parent)}
        before = Path.cwd()
        os.chdir(tmp)
        try:
            with mock.patch.dict(os.environ, env):
                os.environ.pop("NX_SESSION_ID", None)
                yield tmp
        finally:
            os.chdir(before)


def record(agent: str, *, rdr_dir: bool = False) -> str:
    """The hook's JSON envelope for a ``conexus:<agent>`` dispatch, in a project with an RDR directory when *rdr_dir*."""
    from nexus.hooks import subagent_start, subagent_work

    payload = {"session_id": "", "agent_id": AGENT_ID, "agent_type": f"conexus:{agent}", "task": "", "cwd": "."}
    with _isolated(rdr_dir) as here, mock.patch.object(subagent_work, "register_start", lambda data: None), \
            mock.patch.object(subagent_start.shutil, "which", lambda *a, **k: None):
        if rdr_dir:
            payload["cwd"] = here  # the project gates read an absolute path; "." names no project
        text = subagent_start.run(payload).stdout
    if text is None:
        raise SystemExit(f"hook printed nothing for conexus:{agent}")
    json.loads(text)  # the envelope must parse; a bare string never reaches the model
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--evals-dir", type=Path, default=EVALS_DIR, help="the eval suite directory (default conexus/evals)")
    ap.add_argument("--check", action="store_true", help="write nothing; exit 1 when a mock differs from the recording")
    args = ap.parse_args(argv)

    wanted = ({case: record(agent) for case, agent in CASE_AGENTS.items()}
              | {case: record(agent, rdr_dir=True) for case, agent in RDR_CASES.items()}
              | {EMPTY_CASE: EMPTY_STANDIN})
    drift = 0
    for case, text in wanted.items():
        case_dir = args.evals_dir / case
        if not case_dir.is_dir():
            sys.stderr.write(f"missing case directory {case_dir}\n")
            return 2
        target = case_dir / MOCK_RELPATH
        current = target.read_text(encoding="utf-8") if target.is_file() else None
        if args.check:
            if current != text:
                drift += 1
                sys.stdout.write(f"DRIFT {target}\n")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        sys.stdout.write(f"{'wrote' if current != text else 'same '} {target} ({len(text)} chars)\n")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main())
