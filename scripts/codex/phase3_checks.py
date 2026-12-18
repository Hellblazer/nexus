#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-268 Phase 3 failure-check harness (nexus-c6t9v.3.5 to .3.12).

Installs a branch build (a marketplace directory from ``build_codex_plugins.py --local``, or a wheel) into a throwaway
``CODEX_HOME`` and runs the Step 14 to 18 checks against real Codex. The user's ``~/.codex`` is never read, written or
copied. A part that needs a model turn runs it against a local fixture model (no credential, no network) unless
``--dry-run``; ``--real-model`` with ``--auth-file`` sends turns to the real model instead, and the harness then reports
whether Codex refreshed the copied credential (the real Codex may then need a fresh login).

    uv run python scripts/codex/phase3_checks.py --source <marketplace-dir|wheel> [--dry-run] [--json PATH]

Every part has a tier (setup, control, partial, bead). The overall verdict is ``pass`` only when every bead has all its
bead-tier parts passing; ``incomplete`` when nothing failed but some bead is unproven; ``fail`` on any failure.

Exit status: 0 pass, 1 fail (also when nothing at all passed), 3 incomplete, 2 the harness could not set up.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import structlog  # noqa: E402
from phase3_catalog import ALL_CHECKS, BEADS, CATALOG, PART_TABLE  # noqa: E402
from phase3_ctx import LEASE_LIFE_S, SANDBOX_OF, Ctx, latency_table  # noqa: E402
from phase3_engine import READ_ROUTE  # noqa: E402
from phase3_home import (HOOK_EVENTS, ROOT, BuildSource, Capabilities, HomeError, Sandbox, declared_hooks,  # noqa: E402
                         detect_source, locate_codex)
from phase3_mcp import McpError  # noqa: E402
from phase3_model import (BREAKER_FAILURES, BREAKER_SKIP_S, DESIGN_BUDGET_S, HOOK_TIMEOUT_S, NOTICE_PATTERN, READ_DEADLINE_S,  # noqa: E402
                          Result, Skip, Status, Tier, exit_code, report, summarize)
from phase3_runs import STEP15  # noqa: E402

log = structlog.get_logger(__name__)
NO_CODEX = "codex binary not found"
#: The Codex the RDR-268 evidence was gathered on. A run on another version is reported with a warning, never refused.
PINNED_CODEX = "0.177.4"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--build", "--source", dest="build", required=True, type=Path, help="a marketplace directory or a wheel")
    p.add_argument("--codex-bin", help="the codex binary (default: the ChatGPT app's copy when it exists, else PATH)")
    p.add_argument("--auth-file", type=Path, help="copied (never symlinked) into the throwaway home as auth.json, only for --real-model; "
                   "the harness records its digest and whether Codex refreshed the copy")
    p.add_argument("--real-model", action="store_true", help="send turns to the real model with the copied auth, not the local fixture model")
    p.add_argument("--bin-dir", type=Path, action="append", default=[], help="a directory holding nx-mcp-codex (repeatable)")
    p.add_argument("--plugins", help="comma-separated plugins to install (default: conexus)")
    p.add_argument("--only", action="append", default=[], metavar="PART",
                   help="run only this part id (repeatable); the rest are neither run nor recorded, for a one-part rerun")
    p.add_argument("--dry-run", action="store_true", help="install, probe and run the checks that need no model turn")
    p.add_argument("--json", type=Path, dest="json_path", help="write the JSON report here (default: stdout)")
    p.add_argument("--work-dir", type=Path, help="parent of the throwaway directory (default: the system temp dir)")
    p.add_argument("--primary-parent", type=Path, help="where the rejected-write check puts its primary-like clone; must "
                   "sit outside /tmp and $TMPDIR (default: ./output)")
    p.add_argument("--lease-life", type=float, default=LEASE_LIFE_S,
                   help="seconds of life the stand-in engine gives a token in the lapsed-lease check (the run lasts about this long)")
    p.add_argument("--hook-timeout", type=float, default=HOOK_TIMEOUT_S)
    p.add_argument("--read-deadline", type=float, default=READ_DEADLINE_S)
    p.add_argument("--breaker-failures", type=int, default=BREAKER_FAILURES)
    p.add_argument("--breaker-skip-s", type=float, default=BREAKER_SKIP_S)
    p.add_argument("--keep", action="store_true", help="keep the throwaway directory; the copied auth.json stays on disk in it (mode 0600) until you delete it")
    args = p.parse_args(argv)
    if args.auth_file and not args.real_model:
        p.error("--auth-file is copied only for --real-model: a fixture-model run needs no credential, and Codex may refresh (burn) "
                "the copy's single-use token")
    return args


def probe(sb: Sandbox, roots: dict[str, Path], ctx_factory: Callable[[], Ctx]) -> Capabilities:
    """Codex version, the hooks the build declares, the tools its server lists, and whether auth is in the home."""
    caps = Capabilities(auth=sb.has_auth)
    caps.codex_version = sb.run_codex("--version").stdout.strip()
    features = sb.run_codex("features", "list", check=False).stdout
    caps.hooks_feature = any(line.split()[:1] == ["hooks"] and line.split()[-1] == "true" for line in features.splitlines())
    for root in roots.values():
        for event, hooks in declared_hooks(root).items():
            caps.hooks.setdefault(event, []).extend(hooks)
    ctx = ctx_factory()
    ctx.caps = caps
    try:
        cmd = ctx.server_command()
    except Skip as exc:
        caps.notes.append(str(exc))
        return caps
    caps.nx_mcp = cmd[0]
    caps.nx_mcp_origin = "fixture" if ctx.server_cmd else sb.origin_of(cmd[0])
    try:
        with ctx.start_mcp(ctx.server_env()) as mcp:
            caps.nx_mcp_version = str(mcp.initialize().get("serverInfo", {}).get("version"))
            caps.tools = {t["name"] for t in mcp.list_tools()}
    except (McpError, OSError) as exc:
        caps.notes.append(f"nx-mcp-codex did not start for the probe: {exc}")
    return caps


def build_identity(source: BuildSource | None, caps: Capabilities | None, codex: Path | None) -> dict[str, Any]:
    ident: dict[str, Any] = {"source": source.identity if source else None, "codex_bin": str(codex) if codex else None}
    if caps:
        ident.update(caps.as_json())
    return ident


def skipped_all(reason: str) -> list[Result]:
    return [Result(c["id"], c["bead"], Status.SKIP, reason, 0.0, Tier(c["tier"])) for c in CATALOG]


def parameters(args: argparse.Namespace) -> dict[str, Any]:
    """The decided values and settings the run used, so a record of it says what it checked against."""
    return {"hook_timeout_declared_s": args.hook_timeout, "hook_design_budget_s": DESIGN_BUDGET_S, "read_deadline_s": args.read_deadline,
            "breaker_failures": args.breaker_failures, "breaker_skip_s": args.breaker_skip_s, "lease_life_s": args.lease_life,
            "notice_pattern": NOTICE_PATTERN, "decided_by": "nexus-c6t9v.1.2 (Sam 2026-12-15; declared 3 s approved the same day)",
            "model": "real (copied auth)" if args.real_model else "local fixture (no credential)", "dry_run": args.dry_run,
            "model_input_observed_from": ("the context entries Codex reports on each prompt hook run (hook/completed): the real "
                                          "model's request body is not visible, so a message or notice counts as having reached the "
                                          "model when the hook reports injecting it") if args.real_model
            else "the fixture model's own request log (what the model received, per prompt)",
            "mailbox_read_route": READ_ROUTE.pattern, "codex_pinned": PINNED_CODEX,
            "thread_sandbox": {"default": "read-only", **SANDBOX_OF}, "approval_policy": "never"}


def auth_fields(sb: Sandbox) -> dict[str, Any]:
    """The credential's fate, by digest only; ``auth_refreshed`` and a warning when Codex rewrote the copy's token."""
    auth = sb.ledger.report()
    warnings = []
    if auth["refreshed"]:
        warnings.append("Codex refreshed the copied credential during this run: a refresh token is single-use, so the real "
                        "Codex may now need a fresh login (the original auth file was not changed by this harness)")
    if auth["origin_changed"]:
        warnings.append("the original auth file changed while the run was going (something else refreshed it)")
    return {"auth": auth, "auth_refreshed": auth["refreshed"], "warnings": warnings}


def no_copy_fields(why: str) -> dict[str, Any]:
    """The credential's fate in a run that was rejected before any copy was made: nothing was copied, so nothing can have refreshed."""
    return {"auth": {"used": False, "refreshed": False, "origin_changed": None, "copies": 0, "digest_at_copy": None, "refreshed_copies": []},
            "auth_refreshed": False, "warnings": [f"no credential was copied: {why}"]}


def unread_fields(why: BaseException) -> dict[str, Any]:
    """The credential's fate when the ledger itself could not be read (a copy unreadable at the moment of failure)."""
    return {"auth": {"used": True, "refreshed": None}, "auth_refreshed": None,
            "warnings": [f"the credential ledger could not be read ({type(why).__name__}: {str(why)[:120]}): whether Codex refreshed the "
                         "copied token is unknown"]}


def run_warnings(caps: Capabilities) -> list[str]:
    """What a reader of the report must know before trusting it: another Codex than the evidence's, a server that is not the build's."""
    found: list[str] = []
    if caps.codex_version and PINNED_CODEX not in caps.codex_version:
        found.append(f"codex is {caps.codex_version!r}, not the {PINNED_CODEX} the RDR-268 evidence was gathered on: hook and App Server "
                     "behaviour (hook status words, trust messages) may differ")
    if caps.nx_mcp_origin == "--bin-dir":
        found.append(f"nx-mcp-codex {caps.nx_mcp_version} comes from --bin-dir ({caps.nx_mcp}), so this run is the server a person named, "
                     "not one the build carried: say which build it is before citing a result")
    return found


def run(args: argparse.Namespace, *, clock: Callable[[], float] = time.monotonic) -> tuple[dict[str, Any], int]:
    try:
        return _run(args, clock)
    except BaseException as exc:
        if not hasattr(exc, "phase3_auth"):  # nothing was copied before this: the run never reached the auth file
            exc.phase3_auth = no_copy_fields(f"the run stopped before the auth file was read ({type(exc).__name__})")  # type: ignore[attr-defined]
        raise


def _run(args: argparse.Namespace, clock: Callable[[], float]) -> tuple[dict[str, Any], int]:
    if args.auth_file and not args.real_model:
        raise HomeError("--auth-file is copied only with --real-model: a fixture-model run needs no credential")
    codex = locate_codex(args.codex_bin)
    if codex is None:
        out = report(skipped_all(NO_CODEX), build=build_identity(None, None, None), catalog=CATALOG, dry_run=args.dry_run,
                     beads=BEADS, extra={"parameters": parameters(args), "auth_refreshed": False, "warnings": []})
        return out, exit_code(out["summary"])
    source = detect_source(args.build)
    sb = Sandbox.create(codex, base=args.work_dir, bin_dirs=args.bin_dir)
    try:
        if args.auth_file:
            sb.copy_auth(args.auth_file)
        roots = sb.install(source, plugins=(args.plugins.split(",") if args.plugins else ["conexus"]))
        primary = args.primary_parent or Path.cwd() / "output"  # created by the one check that needs it, behind the home guard

        def make_ctx() -> Ctx:
            return Ctx(sb=sb, caps=Capabilities(), roots=roots, source=source, dry_run=args.dry_run, real_model=args.real_model,
                       clock=clock, hook_timeout_s=args.hook_timeout, read_deadline_s=args.read_deadline,
                       breaker_failures=args.breaker_failures, breaker_skip_s=args.breaker_skip_s, primary_parent=primary,
                       repo_root=ROOT, lease_life_s=args.lease_life, table=PART_TABLE,
                       only=frozenset(args.only) if args.only else None)

        caps = probe(sb, roots, make_ctx)
        ctx = make_ctx()
        ctx.caps = caps
        for check in ALL_CHECKS:
            check(ctx)
        auth = auth_fields(sb)
        extra = {"parameters": parameters(args), "hook_events_probed": list(HOOK_EVENTS), "notes": [STEP15.strip()], **ctx.extras,
                 "hook_latency": latency_table(ctx.latencies), "thread_policies": ctx.policies, **auth,
                 "warnings": [*auth["warnings"], *run_warnings(caps)]}
        out = report(ctx.results, build=build_identity(source, caps, codex), catalog=CATALOG, dry_run=args.dry_run, beads=BEADS,
                     extra=extra)
        return out, exit_code(out["summary"])
    except BaseException as exc:  # noqa: BLE001  (an interrupt too: the ledger is read before the finally clause removes the copies)
        try:
            exc.phase3_auth = auth_fields(sb)  # type: ignore[attr-defined]
        except Exception as unreadable:  # noqa: BLE001  (a ledger that cannot be read must not replace the error that ended the run)
            exc.phase3_auth = unread_fields(unreadable)  # type: ignore[attr-defined]
        raise
    finally:
        if not args.keep:
            sb.cleanup()


def emit(out: dict[str, Any], json_path: Path | None) -> None:
    text = json.dumps(out, indent=2) + "\n"
    if json_path:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def error_report(exc: BaseException, args: argparse.Namespace) -> dict[str, Any]:
    """The JSON of a run that died before it could report: a fail, with the cause. Never a silent exit."""
    auth = getattr(exc, "phase3_auth", None)  # read from the ledger before the throwaway directory was removed
    if auth is None:
        unknown = bool(args.auth_file)  # a credential was named but the run died before anyone looked at its digest
        auth = {"auth": {"used": unknown, "refreshed": None if unknown else False}, "auth_refreshed": None if unknown else False,
                "warnings": ["the run died before the credential ledger was read: whether Codex refreshed the copied token is unknown"]
                if unknown else []}
    return {"dry_run": args.dry_run, "build": {}, "catalog": [], "checks": [], "parameters": parameters(args), **auth,
            "error": {"type": type(exc).__name__, "message": str(exc)[:400], "trace": traceback.format_exc()[-1200:]},
            "summary": {"overall": "fail", "why": f"the harness stopped: {type(exc).__name__}: {str(exc)[:160]}", "total": 0}}


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        out, code = run(args)
    except HomeError as exc:
        sys.stderr.write(f"phase3_checks: {exc}\n")
        emit(error_report(exc, args), args.json_path)
        return 2
    except KeyboardInterrupt as exc:  # the ledger was read where the interrupt landed; leave the record before exiting
        sys.stderr.write("phase3_checks: interrupted\n")
        emit(error_report(exc, args), args.json_path)
        return 130
    except Exception as exc:  # noqa: BLE001  (every exit leaves a JSON record)
        sys.stderr.write(f"phase3_checks: {type(exc).__name__}: {exc}\n")
        emit(error_report(exc, args), args.json_path)
        return 1
    emit(out, args.json_path)
    s = summarize([Result(c["id"], c["bead"], Status(c["status"]), c["reason"], c["duration_s"], Tier(c["tier"]), c["implemented"])
                   for c in out["checks"]], BEADS)
    sys.stderr.write(f"phase3_checks: {s['overall']} ({s['why']}); pass {s['pass']}, fail {s['fail']}, skip {s['skip']} "
                     f"({s['not_implemented']} not implemented)\n")
    for line in out.get("warnings", []):
        sys.stderr.write(f"phase3_checks: WARNING: {line}\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
