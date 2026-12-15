#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-268 Phase 3 failure-check harness (nexus-c6t9v.3.5 to .3.12).

Installs a branch build (a marketplace directory from ``build_codex_plugins.py --local``, or a wheel) into a throwaway
``CODEX_HOME`` and runs the Step 14 to 18 checks against real Codex. The user's ``~/.codex`` is never read, written or
copied; no credential is copied unless ``--auth-file`` names one. A part that needs a model turn skips without it.

    uv run python scripts/codex/phase3_checks.py --build <marketplace-dir|wheel> [--auth-file PATH] [--dry-run] [--json PATH]

Exit status: 0 when at least one check passed and none failed, 1 otherwise (all skipped is a failure: it examined nothing).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import phase3_runs as runs  # noqa: E402
import structlog  # noqa: E402
from phase3_home import (HOOK_EVENTS, ROOT, BuildSource, Capabilities, HomeError, Sandbox,  # noqa: E402
                         declared_hooks, detect_source, locate_codex)
from phase3_mcp import McpError  # noqa: E402
from phase3_model import (BREAKER_FAILURES, BREAKER_SKIP_S, HOOK_TIMEOUT_S, READ_DEADLINE_S, Result, Status,  # noqa: E402
                          exit_code, report, summarize)

log = structlog.get_logger(__name__)
NO_CODEX = "codex binary not found"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--build", required=True, type=Path, help="a marketplace directory or a wheel")
    p.add_argument("--codex-bin", help="the codex binary (default: the ChatGPT app's copy when it exists, else PATH)")
    p.add_argument("--auth-file", type=Path, help="copied into the throwaway home as auth.json; never read")
    p.add_argument("--bin-dir", type=Path, action="append", default=[], help="a directory holding nx-mcp-codex (repeatable)")
    p.add_argument("--plugins", help="comma-separated plugins to install (default: conexus)")
    p.add_argument("--dry-run", action="store_true", help="install, probe and run the checks that need no model turn")
    p.add_argument("--json", type=Path, dest="json_path", help="write the JSON report here (default: stdout)")
    p.add_argument("--work-dir", type=Path, help="parent of the throwaway directory (default: the system temp dir)")
    p.add_argument("--primary-parent", type=Path, help="where the rejected-write check puts its primary-like clone; must "
                   "sit outside /tmp and $TMPDIR (default: ./output)")
    p.add_argument("--engine-pid", type=int, help="pid of a local engine the breaker check may stop and resume")
    p.add_argument("--lease-life", type=float, default=runs.LEASE_LIFE_S,
                   help="seconds of life the stand-in engine gives a token in the lapsed-lease check (the run lasts about this long)")
    p.add_argument("--hook-timeout", type=float, default=HOOK_TIMEOUT_S)
    p.add_argument("--read-deadline", type=float, default=READ_DEADLINE_S)
    p.add_argument("--breaker-failures", type=int, default=BREAKER_FAILURES)
    p.add_argument("--breaker-skip-s", type=float, default=BREAKER_SKIP_S)
    p.add_argument("--keep", action="store_true", help="keep the throwaway directory")
    return p.parse_args(argv)


def probe(sb: Sandbox, roots: dict[str, Path], ctx_factory: Callable[[], runs.Ctx]) -> Capabilities:
    """Codex version, the hooks the build declares, the tools its server lists, and whether auth is in the home."""
    caps = Capabilities(auth=sb.has_auth)
    caps.codex_version = sb.run_codex("--version").stdout.strip()
    features = sb.run_codex("features", "list", check=False).stdout
    caps.hooks_feature = any(line.split()[:1] == ["hooks"] and line.split()[-1] == "true" for line in features.splitlines())
    for root in roots.values():
        for event, hooks in declared_hooks(root).items():
            caps.hooks.setdefault(event, []).extend(hooks)
    exe = sb.which("nx-mcp-codex")
    caps.nx_mcp = exe
    if exe:
        ctx = ctx_factory()
        ctx.caps = caps
        try:
            with ctx.start_mcp(ctx.server_env()) as mcp:
                mcp.initialize()
                caps.tools = {t["name"] for t in mcp.list_tools()}
        except (McpError, OSError) as exc:
            caps.notes.append(f"nx-mcp-codex did not start for the probe: {exc}")
    else:
        caps.notes.append("nx-mcp-codex not found on PATH (pass --bin-dir)")
    return caps


def build_identity(source: BuildSource | None, caps: Capabilities | None, codex: Path | None) -> dict[str, Any]:
    ident: dict[str, Any] = {"source": source.identity if source else None, "codex_bin": str(codex) if codex else None}
    if caps:
        ident.update(caps.as_json())
    return ident


def skipped_all(reason: str) -> list[Result]:
    return [Result(c["id"], c["bead"], Status.SKIP, reason, 0.0) for c in runs.CATALOG]


def run(args: argparse.Namespace, *, clock: Callable[[], float] = time.monotonic) -> tuple[dict[str, Any], int]:
    codex = locate_codex(args.codex_bin)
    if codex is None:
        results = skipped_all(NO_CODEX)
        out = report(results, build=build_identity(None, None, None), catalog=runs.CATALOG, dry_run=args.dry_run)
        return out, exit_code(out["summary"])
    source = detect_source(args.build)
    sb = Sandbox.create(codex, base=args.work_dir, bin_dirs=args.bin_dir)
    try:
        if args.auth_file:
            sb.copy_auth(args.auth_file)
        roots = sb.install(source, plugins=(args.plugins.split(",") if args.plugins else ["conexus"]))
        primary = args.primary_parent or Path.cwd() / "output"
        primary.mkdir(parents=True, exist_ok=True)

        def make_ctx() -> runs.Ctx:
            return runs.Ctx(sb=sb, caps=Capabilities(), roots=roots, dry_run=args.dry_run, clock=clock,
                            hook_timeout_s=args.hook_timeout, read_deadline_s=args.read_deadline,
                            breaker_failures=args.breaker_failures, breaker_skip_s=args.breaker_skip_s,
                            primary_parent=primary, engine_pid=args.engine_pid, repo_root=ROOT,
                            lease_life_s=args.lease_life)

        caps = probe(sb, roots, make_ctx)
        ctx = make_ctx()
        ctx.caps = caps
        for check in runs.ALL_CHECKS:
            check(ctx)
        out = report(ctx.results, build=build_identity(source, caps, codex), catalog=runs.CATALOG, dry_run=args.dry_run)
        out["hook_events_probed"] = list(HOOK_EVENTS)
        return out, exit_code(out["summary"])
    finally:
        if not args.keep:
            sb.cleanup()


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        out, code = run(args)
    except HomeError as exc:
        sys.stderr.write(f"phase3_checks: {exc}\n")
        return 2
    text = json.dumps(out, indent=2) + "\n"
    if args.json_path:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    s = summarize([Result(c["id"], c["bead"], Status(c["status"]), c["reason"], c["duration_s"]) for c in out["checks"]])
    sys.stderr.write(f"phase3_checks: {s['overall']} ({s['why']}); pass {s['pass']}, fail {s['fail']}, skip {s['skip']}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
