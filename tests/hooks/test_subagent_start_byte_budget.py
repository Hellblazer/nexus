# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-cnzei.6 (injection audit S5): the SessionStart combined-budget
check (test_session_start_combined_budget.py) has no SubagentStart
counterpart, even though the injection audit measured a real SubagentStart
context at ~10-12KB (T2 nexus/llm-guidance-audit-injection-2026-09-13).
This is that counterpart.

The sn emitter is a subprocess-invoked shell script with its own
JSON-envelope contract; the conexus emitter is the ported
``nexus.hooks.subagent_start.run()`` (RDR-215 bead nexus-q02nx.21 deleted
``conexus/hooks/scripts/subagent-start.sh``), driven in a CHILD PROCESS
via ``_CONEXUS_PY_DRIVER`` for the same reason ``test_subagent_start_hook.py``
drives it that way — these tests vary ``cwd`` per case, which is
process-global. A general-purpose, no-task/no-prompt payload is used
throughout so the census reflects what a REAL dispatch actually receives
(see test_subagent_start_hook.py::TestAgentTypeClassification for why a
fabricated task/prompt field would be misleading here).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests.hooks.audience_harness import SRC_SEAM_PRELUDE, src_seam_env
from tests.hooks.budget_caps_harness import (
    _assert_every_subagent_start_text_is_labelled,
    _project_repo,
    _user_at_caps,
    _worktree_of,
)
import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SN_SCRIPT = _REPO_ROOT / "sn" / "hooks" / "scripts" / "subagent_start.py"

#: The budget bounds the LARGEST injection: a project whose tracked settings turn every key on (the Git row, the Search scope
#: row, the Preflight row, the four generic brief-check questions and the project's own) on an account whose user settings are
#: strict too, named through the seam prelude (the child process cannot reach the in-process one). A plain session's is smaller.
_CONEXUS_PY_DRIVER = SRC_SEAM_PRELUDE + """
import json, sys
import os
from nexus._hook_runtime._io import never_fail
from nexus.hooks import subagent_start, t2_prefix_scan

_seed = os.environ.get("NX_BUDGET_T2_SEED_FILE")
if _seed:
    _seeded = open(_seed, encoding="utf-8").read()
    t2_prefix_scan.scan = lambda project: _seeded

# nexus-mtheb: the T1 index, seeded the way the T2 scan is. This is a child
# process, so patching the shared shutil/_run_captured here touches nothing else.
_t1_seed = os.environ.get("NX_BUDGET_T1_SEED_FILE")
if _t1_seed:
    import shutil
    _t1_listing = open(_t1_seed, encoding="utf-8").read()
    _real_run_captured = subagent_start._run_captured
    _real_which = shutil.which

    def _run_captured(argv, **kw):
        if "scratch" in argv and "get" in argv and os.environ.get("NX_BUDGET_T1_GET_BODY"):
            return os.environ["NX_BUDGET_T1_GET_BODY"]  # nexus-k5dzn: a copied entry's body, at its worst case
        if "scratch" in argv and "list" in argv:
            return _t1_listing
        return _real_run_captured(argv, **kw)

    subagent_start._run_captured = _run_captured
    shutil.which = lambda cmd, *a, **k: "/usr/bin/nx" if cmd == "nx" else _real_which(cmd, *a, **k)

raw = sys.stdin.read()
try:
    payload = json.loads(raw) if raw.strip() else None
except Exception:
    payload = None
if not isinstance(payload, dict):
    payload = None
result = never_fail(lambda: subagent_start.run(payload), "subagent_start")
if result.stdout is not None:
    sys.stdout.buffer.write((result.stdout + "\\n").encode("utf-8"))  # the hook emits non-ASCII as itself; the pipe is UTF-8 on every platform
sys.exit(0)
"""

#: Shaped like a real dispatch: agent_id/agent_type/session_id/prompt_id,
#: no task, no prompt (see the injection audit's own measured payload
#: shape, and TestAgentTypeClassification in test_subagent_start_hook.py).
_REAL_SHAPE_PAYLOAD = json.dumps({
    "session_id": "budget-census-session",
    "hook_event_name": "SubagentStart",
    "agent_id": "abudget00000000000000000",
    "agent_type": "general-purpose",
    "prompt_id": "abc123",
})

#: nexus-wxe50: the hook's two live-state sections, seeded at a real
#: session's shape. Under pytest the hook runs with a fenced HOME and
#: NEXUS_CONFIG_DIR, so it found no Knowledge Map cache and a near-empty
#: T2 scan: 4724B of conexus where a real laptop session carried 5933B
#: (2026-10-09, same tree, same payload). The gate passed at 8194B against
#: 8200 while every real dispatch was over it, so it bounded a state no
#: dispatch has. Seeding both sections makes the measure the same on CI,
#: the laptop and chas.
#:
#: T2: ``t2_prefix_scan`` renders at most ``_HARD_CAP`` = 8 entries, the
#: first ``_SNIPPET_LIMIT`` = 3 per namespace with a 70-char snippet. The
#: seed is one human namespace in the real session's layout, truncation
#: lines included. The machine-written ``_taxonomy_discover_health`` block
#: the 2026-10-09 session carried is NOT seeded: the scan filters that
#: namespace out now (nexus-mtheb), so seeding it measured ~500B of output
#: no dispatch produces. Titles are free-length, so this is a measured
#: shape, not a bound.
_T2_SEED = (
    "### T2 Memory\n"
    + "".join(
        f"  search-telemetry-measurements-2026-10-0{i} — "
        + "nexus-vpa9q measurements, live managed cloud, engine v0.1.154, 2026-10…\n"
        for i in range(1, 4)
    )
    + "  … (4580 more)\n\n"
    + "  … (3 older namespace(s) not checked — _MAX_NAMESPACES=5)"
)

#: Knowledge Map: ``nexus.context`` writes one line per content type with
#: at most ``_TOPICS_PER_PREFIX`` = 5 labels each. Labels are free-length;
#: the largest cache on the laptop on 2026-10-09 was 845B (nexus's own
#: 613B). The seed is four content types at five labels, about that size.
_KNOWLEDGE_MAP_SEED = "## Knowledge Map\n\n" + "".join(
    f"{prefix}: "
    + ", ".join(f"{prefix.capitalize()} topic label number {n} ({1000 + n})" for n in range(1, 6))
    + "\n"
    for prefix in ("code", "docs", "knowledge", "rdr")
)

#: T1: the hook prints ids and tags only, at most ``_T1_INDEX_MAX`` = 8
#: lines of at most ``_T1_INDEX_LINE_MAX`` = 100 bytes, plus a "(N more)"
#: line (nexus-mtheb), so the section has a worst case and it is seeded: 20
#: entries whose tag lines run past the clamp, each followed by a content
#: line the hook must drop. ``nx scratch list`` itself is stubbed in the
#: driver, the way ``t2_prefix_scan.scan`` is, so the measure is the same on
#: a box with no service.
_T1_SEED = "".join(
    f"[t1seed{i:02d}] " + ",".join(f"round-tag-{n}" for n in range(1, 12)) + "  flagged=False\n"
    f"  working note {i} that the hook must not print, whatever its length\n"
    for i in range(20)
)

#: Budget for the common (non-worktree) case. UNCHANGED across the RDR-215
#: port, and that is a measurement rather than an assumption.
#:
#: The port was briefly credited with ~587B of growth (4098B against the
#: bash's 3511B) and this budget was raised to 8850 to match. Those two
#: numbers came from different days and different trees. Measured
#: 2026-09-19 back to back instead -- the pre-port bash from
#: origin/develop and nexus.hooks.subagent_start, same payload, same env,
#: alternating three times so any live-state drift would land on both:
#:
#:     round 0: bash 4890B  port 4890B  delta +0B
#:     round 1: bash 4890B  port 4890B  delta +0B
#:     round 2: bash 4890B  port 4890B  delta +0B
#:
#: Byte-identical. The 587B was live-state churn, which the comment that
#: the raise deleted had predicted in advance: conexus's content carries a
#: "Ready Beads"/"Active Bead" section built from T2/bd state on this box,
#: and a ~600B swing is its documented noise floor. RDR-215 Approach item
#: 9 says budgets keep their thresholds; this one does.
#:
#: nexus-cnzei.6 fix round (critic Critical 1) set the ~8% headroom
#: convention. A future failure here may still be live-state churn rather
#: than a code regression -- re-measure the way this comment does, against
#: the same tree in the same session, before concluding either way.
#:
#: nexus-wxe50 (2026-10-09) raised it from 8200, and the cause is the
#: measure, not growth: 8200 was set against the fenced state described at
#: ``_T2_SEED`` above, and real sessions were already over it before
#: nexus-yjg4v's 979B brief check (8.5KB) and after it (9.4KB). With both
#: live sections seeded: conexus 6082B + sn 3470B = 9552B, against 9403B
#: from a real laptop session on the same tree. 9552 * 1.08 ~= 10316.
#: The brief check stays as written (nexus_ffa, 2026-10-08): the remedy
#: for a gate that measured the wrong state is the gate.
#:
#: nexus-mtheb (2026-11-01): re-measured after the T1 contract grew, the
#: machine-written health namespace left the T2 seed (the scan filters it, so
#: the old seed carried ~500B no dispatch has) and the T1 index was seeded at
#: its worst case (8 clamped lines plus the "(N more)" line; the confirmation
#: review found the first fix round never passed this seed to the child, so
#: 10069B was the unseeded measure, and a 15-line index cost ~1.6KB, which is
#: why the cap is 8). Seeded: conexus 7499B + sn 3470B = 10969B.
#: 10969 * 1.08 ~= 11847.
_SUBAGENT_START_BUDGET_BYTES = 11850

#: Budget for an isolation:worktree dispatch: sn's subagent_start.py adds
#: worktree-section.md on top of its normal output, and conexus's ported
#: subagent_start.py resolves T2/Knowledge-Map paths via --git-common-dir
#: instead of --show-toplevel (see TestWorktreeProjectResolution in
#: test_subagent_start_hook.py) -- a different code path, not just a size
#: delta, so this is measured end-to-end through a real linked worktree
#: rather than computed as budget-plus-delta. Re-measured 2026-09-19
#: against the Python port: conexus 3502B (smaller than its own
#: non-worktree case -- the Knowledge Map cache lookup and Ready-Beads
#: section behave differently under a throwaway worktree fixture repo)
#: + sn 6054B = 9556B, stable across repeated runs. This budget was
#: already comfortable headroom over that (9556 * 1.077 ~= 10293) before
#: the port, so it carries over unchanged; re-measure before concluding
#: either way on a future failure, same as the budget above.
#:
#: nexus-wxe50 (2026-10-09): re-measured with both live sections seeded,
#: conexus 6082B + sn 5424B = 11506B. The seeds reach the worktree case
#: too, so the 3502B above was the fenced state again, not a property of
#: worktrees. 11506 * 1.08 ~= 12426.
#:
#: nexus-mtheb (2026-11-01): same re-measure as above, worktree case:
#: with the T1 index seeded at its 8-line cap, conexus 7499B + sn 5424B =
#: 12923B. 12923 * 1.08 ~= 13957.
_SUBAGENT_START_WORKTREE_BUDGET_BYTES = 13950


def _seeded_env(home: Path, cwd: str | None, user_settings: dict | None = None) -> dict[str, str]:
    """The subprocess env with both live-state sections seeded (nexus-wxe50).

    The Knowledge Map cache is keyed exactly as
    ``subagent_start._knowledge_map_section`` keys it: the main repo root
    from ``--git-common-dir``, its basename, and a sha1 of its realpath.
    HOME moves to *home* so the seed never touches a real cache.
    """
    run_dir = cwd or os.getcwd()
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=run_dir, capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout.strip()
    repo_root = os.path.realpath(os.path.join(run_dir, os.path.dirname(common) or "."))
    repo_hash = hashlib.sha1(repo_root.encode()).hexdigest()[:8]  # noqa: S324 — mirrors the hook's cache key
    context_dir = home / ".config" / "nexus" / "context"
    context_dir.mkdir(parents=True, exist_ok=True)
    (context_dir / f"{os.path.basename(repo_root)}-{repo_hash}.txt").write_text(
        _KNOWLEDGE_MAP_SEED, encoding="utf-8"
    )
    t2_seed = home / "t2-seed.txt"
    t2_seed.write_text(_T2_SEED, encoding="utf-8")
    # nexus-mtheb: the T1 index at its worst case, read by the driver's stub.
    t1_seed = home / "t1-seed.txt"
    t1_seed.write_text(_T1_SEED, encoding="utf-8")
    # An account with strict user settings, under a home of its own (the seam prelude names it).
    settings = home / "acct" / ".config" / "nexus" / "conexus.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(user_settings or {"subagent_git": "strict"}), encoding="utf-8")
    # USERPROFILE: Windows' home for expanduser; NEXUS_CONFIG_DIR: the
    # directory the hook reads the cache from (nexus-3fme8).
    return {
        **os.environ,
        **src_seam_env(home / "acct"),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "NEXUS_CONFIG_DIR": str(home / ".config" / "nexus"),
        "NX_BUDGET_T2_SEED_FILE": str(t2_seed),
        "NX_BUDGET_T1_SEED_FILE": str(t1_seed),
    }


def _assert_seeds_reached(conexus_ctx: str) -> None:
    """Non-vacuity: the measure carries both seeded sections, or the budget
    is bounding the fenced, smaller state this file was fixed to escape."""
    assert "search-telemetry-measurements-2026-10-01" in conexus_ctx, (
        "the seeded T2 rendering did not reach the hook's output"
    )
    assert "Code topic label number 1" in conexus_ctx, (
        "the seeded Knowledge Map cache did not reach the hook's output"
    )
    # nexus-mtheb: the T1 index at its cap, contents dropped.
    assert "[t1seed07]" in conexus_ctx, "the seeded T1 index did not reach the hook's output"
    assert "[t1seed08]" not in conexus_ctx, "the T1 index is not capped at 8 lines"
    assert "(12 more)" in conexus_ctx, "the T1 index lost its overflow count"
    assert "that the hook must not print" not in conexus_ctx, "the T1 index printed entry contents"


def _run_conexus(
    *, home: Path, cwd: str | None = None, payload: str = _REAL_SHAPE_PAYLOAD, timeout: float = 15,
    user_settings: dict | None = None, env_extra: dict[str, str] | None = None, t1_seed: str | None = None,
) -> str:
    env = _seeded_env(home, cwd, user_settings)
    if t1_seed is not None:  # nexus-k5dzn: a T1 listing of its own, read by the driver's stub
        Path(env["NX_BUDGET_T1_SEED_FILE"]).write_text(t1_seed, encoding="utf-8")
    env.update(env_extra or {})
    result = subprocess.run(
        [sys.executable, "-c", _CONEXUS_PY_DRIVER],
        input=payload,
        capture_output=True,
        text=True, encoding="utf-8",
        timeout=timeout,
        env=env,
        cwd=cwd,
    )
    assert result.returncode == 0, f"nexus.hooks.subagent_start exited {result.returncode}: {result.stderr}"
    payload_out = json.loads(result.stdout)
    return payload_out["hookSpecificOutput"]["additionalContext"]


def _run_sn(*, payload: str = _REAL_SHAPE_PAYLOAD, timeout: float = 15) -> str:
    env = {**os.environ, "PATH": os.environ.get("PATH", "")}
    result = subprocess.run(
        [sys.executable, str(_SN_SCRIPT)],
        input=payload,
        capture_output=True,
        text=True, encoding=PYTHON_CHILD_ENCODING,
        timeout=timeout,
        env=env,
    )
    assert result.returncode == 0, f"{_SN_SCRIPT.name} exited {result.returncode}: {result.stderr}"
    payload_out = json.loads(result.stdout)
    return payload_out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.t2_tenant
def test_combined_subagent_start_total_under_budget(tmp_path) -> None:
    # cwd names this checkout, whose tracked .nexus/project.json sets every project key: the measured case is the largest.
    conexus_payload = json.dumps({**json.loads(_REAL_SHAPE_PAYLOAD), "cwd": str(_REPO_ROOT)})
    conexus_ctx = _run_conexus(home=tmp_path / "home", payload=conexus_payload)
    _assert_seeds_reached(conexus_ctx)
    assert "| Git |" not in conexus_ctx and "| Search scope |" in conexus_ctx and "5. Does it hold in both modes" in conexus_ctx, (
        "the measured injection is not the full one (every project key on), so the budget bounds a smaller case"
    )
    assert "| Preflight |" in conexus_ctx
    sn_ctx = _run_sn()
    conexus_bytes = len(conexus_ctx.encode("utf-8"))
    sn_bytes = len(sn_ctx.encode("utf-8"))
    total = conexus_bytes + sn_bytes
    assert total < _SUBAGENT_START_BUDGET_BYTES, (
        f"combined SubagentStart total {total}B (conexus {conexus_bytes}B + "
        f"sn {sn_bytes}B) >= budget {_SUBAGENT_START_BUDGET_BYTES}B"
    )
    # Non-vacuity: both scripts must actually have produced content, or the
    # budget "passes" by measuring nothing.
    assert conexus_bytes > 1000, "nexus.hooks.subagent_start produced suspiciously little content"
    assert sn_bytes > 100, "sn subagent_start.py produced suspiciously little content"

    # RDR-259 Decision 2 (nexus-sby49.11): the same hook with every settings key at its cap, in this tenant so the count holds.
    repo = _project_repo(tmp_path)
    caps_payload = json.dumps({**json.loads(_REAL_SHAPE_PAYLOAD), "cwd": str(repo)})
    caps_ctx = _run_conexus(home=tmp_path / "home-caps", cwd=str(repo), payload=caps_payload, user_settings=_user_at_caps())
    _assert_seeds_reached(caps_ctx)
    _assert_every_subagent_start_text_is_labelled(caps_ctx)
    caps_conexus_bytes = len(caps_ctx.encode("utf-8"))
    caps_sn_bytes = len(_run_sn().encode("utf-8"))
    caps_total = caps_conexus_bytes + caps_sn_bytes
    assert caps_total < _SUBAGENT_START_BUDGET_BYTES, (
        f"every key at its cap: combined SubagentStart total {caps_total}B (conexus {caps_conexus_bytes}B + sn {caps_sn_bytes}B) "
        f">= budget {_SUBAGENT_START_BUDGET_BYTES}B; the caps shrink, the budget does not rise"
    )


@pytest.mark.t2_tenant
def test_combined_subagent_start_total_under_budget_in_a_worktree(tmp_path) -> None:
    """nexus-cnzei.6 fix round (critic Critical 1): a worktree dispatch is
    a real, named, larger case (injection audit: ~12KB vs ~10KB) that the
    non-worktree test above cannot see — sn's subagent_start.py only emits
    worktree-section.md when it detects a linked worktree
    (sn/hooks/scripts/worktree_guard.py::is_linked_worktree, keyed on the
    payload's own `cwd` field), and conexus's ported subagent_start.py only takes
    its --git-common-dir path when its OS-level cwd actually is one. Both
    are exercised for real here: a throwaway git repo + `git worktree add`
    under tmp_path (same construction as
    TestWorktreeProjectResolution.test_t2_scan_uses_main_repo_name_not_worktree_dir_name
    in test_subagent_start_hook.py), conexus run with that directory as
    its subprocess cwd, sn given it via the payload's `cwd` field."""
    main_repo = tmp_path / "the-real-project"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(main_repo)], check=True)
    # The worktree Preflight row, the strict Git row and the project's brief question come from the project's tracked
    # settings; committed, the worktree carries them, so this measures the largest case.
    settings = main_repo / ".nexus" / "project.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({
        "subagent_git": "strict", "preflight": "scripts/agent-worktree-preflight.sh",
        "brief_questions": ["Does it hold in both modes, local AND cloud?"],
    }), encoding="utf-8")
    subprocess.run(["git", "-C", str(main_repo), "add", ".nexus/project.json"], check=True)
    subprocess.run(
        ["git", "-C", str(main_repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-q", "--allow-empty", "-m", "init"],
        check=True,
    )
    worktree_dir = tmp_path / "agent-worktree-budget-probe"
    subprocess.run(
        ["git", "-C", str(main_repo), "worktree", "add", "-q", str(worktree_dir), "-b", "wt-branch"],
        check=True,
    )

    worktree_payload = json.dumps({
        "session_id": "budget-census-session",
        "hook_event_name": "SubagentStart",
        "agent_id": "abudget00000000000000000",
        "agent_type": "general-purpose",
        "prompt_id": "abc123",
        "cwd": str(worktree_dir),
    })
    conexus_ctx = _run_conexus(home=tmp_path / "home", cwd=str(worktree_dir), payload=worktree_payload)
    _assert_seeds_reached(conexus_ctx)
    assert "| Preflight |" in conexus_ctx, "the worktree Preflight row is not in the measured injection"
    assert "| Git |" not in conexus_ctx and "5. Does it hold in both modes" in conexus_ctx, "the measured injection is not the full one"
    sn_ctx = _run_sn(payload=worktree_payload)
    assert "worktree" in sn_ctx.lower(), (
        "sn subagent_start.py did not emit worktree-section.md for a real linked "
        "worktree cwd — the worktree-detection path this test exercises is "
        "not firing, so this test would vacuously pass the smaller, wrong case"
    )

    conexus_bytes = len(conexus_ctx.encode("utf-8"))
    sn_bytes = len(sn_ctx.encode("utf-8"))
    total = conexus_bytes + sn_bytes
    assert total < _SUBAGENT_START_WORKTREE_BUDGET_BYTES, (
        f"combined SubagentStart worktree-mode total {total}B (conexus "
        f"{conexus_bytes}B + sn {sn_bytes}B) >= budget "
        f"{_SUBAGENT_START_WORKTREE_BUDGET_BYTES}B"
    )

    # RDR-259 Decision 2 (nexus-sby49.11): the same worktree dispatch with every settings key at its cap, in this tenant so the
    # count holds. Its own repo and worktree, committed with the project file at its caps.
    caps_worktree = _worktree_of(_project_repo(tmp_path), tmp_path)
    caps_payload = json.dumps({**json.loads(_REAL_SHAPE_PAYLOAD), "cwd": str(caps_worktree)})
    caps_ctx = _run_conexus(
        home=tmp_path / "home-caps", cwd=str(caps_worktree), payload=caps_payload, user_settings=_user_at_caps(),
    )
    _assert_seeds_reached(caps_ctx)
    _assert_every_subagent_start_text_is_labelled(caps_ctx)
    caps_sn_ctx = _run_sn(payload=caps_payload)
    assert "worktree" in caps_sn_ctx.lower(), "the worktree path did not fire, so this would measure the smaller case"
    caps_conexus_bytes = len(caps_ctx.encode("utf-8"))
    caps_sn_bytes = len(caps_sn_ctx.encode("utf-8"))
    caps_total = caps_conexus_bytes + caps_sn_bytes
    assert caps_total < _SUBAGENT_START_WORKTREE_BUDGET_BYTES, (
        f"every key at its cap, worktree: combined total {caps_total}B (conexus {caps_conexus_bytes}B + sn {caps_sn_bytes}B) "
        f">= budget {_SUBAGENT_START_WORKTREE_BUDGET_BYTES}B; the caps shrink, the budget does not rise"
    )


#: nexus-k5dzn: T1 entries copied into the injection, at the worst case the hook allows: six entries, each tagged ``map`` with a
#: 20 KB body, the first one also named in the brief: it takes the whole 6 KB cap and the other five are marked not copied.
_T1_COPY_IDS = [f"1000000{n}" for n in range(1, 7)]
_T1_COPY_SEED = "".join(f"[{i}] design,map  flagged=False\n  a body the index must not print\n" for i in _T1_COPY_IDS)
_T1_COPY_BODY = "copied entry body, file:line sites " * 600


def test_six_copied_entries_stay_inside_the_budget_plus_the_copy_allowance(tmp_path: Path) -> None:
    """The copied entries are a section of their own: the budget the injection had without them holds, and the copy adds the
    cap (``_T1_NAMED_TOTAL_BYTES``) plus a heading, six tag lines and six cut markers, no more."""
    from nexus.hooks import subagent_start  # noqa: PLC0415

    payload = json.dumps({**json.loads(_REAL_SHAPE_PAYLOAD), "prompt": f"design of record {_T1_COPY_IDS[0]}"})
    ctx = _run_conexus(
        home=tmp_path / "home-copy", payload=payload, env_extra={"NX_BUDGET_T1_GET_BODY": _T1_COPY_BODY}, t1_seed=_T1_COPY_SEED,
    )
    heading = "## T1 entries your brief names"
    assert heading in ctx, "the copy did not reach the hook's output"
    section = ctx.split(heading, 1)[1].split("\n## ", 1)[0]
    entries = [i for i in _T1_COPY_IDS if f"[{i}]" in section]
    assert len(entries) == 6 == subagent_start._T1_NAMED_MAX_ENTRIES, f"each of the six is copied or marked not copied: {entries}"
    assert "... (cut; scratch get" in section, "the worst case must reach the cut"
    copy_bytes = len(section.encode("utf-8"))
    allowance = subagent_start._T1_NAMED_TOTAL_BYTES + 1200
    assert copy_bytes <= allowance, f"the copied section is {copy_bytes}B, over its allowance {allowance}B"
    sn_bytes = len(_run_sn().encode("utf-8"))
    total = len(ctx.encode("utf-8")) + sn_bytes
    assert total < _SUBAGENT_START_BUDGET_BYTES + allowance, (
        f"combined total {total}B with six copied entries >= budget {_SUBAGENT_START_BUDGET_BYTES}B + copy allowance {allowance}B"
    )
