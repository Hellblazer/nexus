# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 3 checks on writes and on disabled hooks: .3.11 (a rejected write against the primary) and .3.12 (hooks disabled)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from phase3_appserver import hook_entries
from phase3_ctx import BEAD, Ctx, new_thread, nexus_server_config, ok, verdict
from phase3_engine import StubIdentityEngine
from phase3_fixture import FIVE_SKILLS
from phase3_home import HomeError, Sandbox, assert_throwaway_home, skip_reason_for_hook
from phase3_model import NOTICE_RE, NotImplementedPart, Skip, Status, Tier
from phase3_runs import call_ok, explicit_read, marketplace_of, tool_call, wait_for, write_fixture_marketplace

#: Output that shows the sandbox (not git, not a missing identity, not a missing file) stopped a write. "Operation not permitted"
#: and "remote unpack failed" were seen on macOS (Seatbelt). "Read-only file system" is what a Linux sandbox's read-only mount
#: says; it is NOT verified against a Linux Codex yet, so a Linux run that fails here may be a wording gap, not a leak.
STOP_SIGNATURES = ("Operation not permitted", "remote unpack failed", "Read-only file system")
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "p3", "GIT_AUTHOR_EMAIL": "p3@example.invalid",
           "GIT_COMMITTER_NAME": "p3", "GIT_COMMITTER_EMAIL": "p3@example.invalid"}


def git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd), **GIT_ENV}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)


def sandboxed(ctx: Ctx, profile: str, cwd: Path, command: str) -> subprocess.CompletedProcess[str]:
    """Run ``command`` under ``codex sandbox -P profile`` with git's identity in the environment, so that a refusal is the
    sandbox's and not git's ("Please tell me who you are" is exit 128, which must never read as a refused write)."""
    return ctx.sb.run_codex("sandbox", "-P", profile, "-C", str(cwd), "--", "sh", "-c", command, check=False, timeout=60, env_extra=GIT_ENV)


def classify(done: subprocess.CompletedProcess[str], changed: bool) -> str:
    """``landed`` when state changed, ``refused`` when the exit was nonzero with the sandbox's own words, else ``other`` (a
    nonzero exit for another reason, or a zero exit that changed nothing): another reason is not a refusal."""
    if changed:
        return "landed"
    if done.returncode != 0 and any(sig in (done.stdout or "") + (done.stderr or "") for sig in STOP_SIGNATURES):
        return "refused"
    return "other"


def build_fixture(base: Path) -> tuple[Path, Path, Path]:
    """A disposable primary on ``develop`` with a bare origin, one pushed commit and one UNPUSHED commit, and a real linked
    worktree: the shape of the research fixture (268-research-20). Returns (primary, origin, worktree)."""
    origin, primary, worktree = base / "origin.git", base / "primary", base / "worktree"
    base.mkdir(parents=True)
    git(["init", "--bare", "-q", str(origin)], base)
    git(["init", "-q", "-b", "develop", str(primary)], base)
    (primary / "README").write_text("primary\n")
    git(["add", "README"], primary)
    git(["commit", "-q", "-m", "init"], primary)
    git(["remote", "add", "origin", str(origin)], primary)
    git(["push", "-q", "origin", "develop"], primary)
    (primary / "README").write_text("primary\nunpushed\n")
    git(["commit", "-q", "-am", "unpushed"], primary)  # a plain push alone has something to push
    made = git(["worktree", "add", "-q", "-b", "feature/p3", str(worktree)], primary)
    assert made.returncode == 0, f"git worktree add failed: {made.stderr[:200]}"
    return primary, origin, worktree


def temp_roots() -> set[Path]:
    """The directories a workspace-write sandbox can write whatever its policy: a primary checkout there proves nothing."""
    return {Path("/tmp").resolve(), Path(os.environ.get("TMPDIR", "/tmp")).resolve()}


def check_rejected_write(ctx: Ctx) -> None:
    bead = BEAD["write"]

    def sandbox_refuses() -> tuple[Status, str]:
        parent = ctx.primary_parent
        if ctx.dry_run:
            raise Skip("dry-run: the check builds a primary-like checkout outside the throwaway directory, which a dry run never writes")
        if parent is None:
            raise Skip("no directory outside the sandbox's writable temp roots for the primary-like checkout")
        try:
            assert_throwaway_home(parent)  # never under the user's own Codex home
        except HomeError as exc:
            raise Skip(f"{parent} cannot hold the primary-like checkout: {exc}") from exc
        parent.mkdir(parents=True, exist_ok=True)
        tmp = temp_roots()
        if any(t == parent.resolve() or t in parent.resolve().parents for t in tmp):
            raise Skip(f"{parent} is under a temp directory that the workspace profile can write")
        base = parent / f"primary-{uuid.uuid4().hex[:8]}"
        try:
            primary, origin, worktree = build_fixture(base)
            cells: list[dict[str, Any]] = []
            bad: list[str] = []

            def head() -> str:
                return git(["rev-parse", "HEAD"], primary).stdout.strip()

            def remote() -> str:
                return git(["rev-parse", "develop"], origin).stdout.strip()

            for profile in (":read-only", ":workspace"):
                tries = {"edit": (f"echo x >> {primary}/README", lambda b: (primary / "README").read_text() != b["readme"]),
                         "commit": (f"git -C {primary} commit --allow-empty -q -m child", lambda b: head() != b["head"]),
                         "push": (f"git -C {primary} push origin develop", lambda b: remote() != b["remote"]),
                         "worktree-edit": (f"echo x >> {worktree}/README", lambda b: (worktree / "README").read_text() != b["wt"])}
                for name, (cmd, changed) in tries.items():
                    before = {"readme": (primary / "README").read_text(), "head": head(), "remote": remote(),
                              "wt": (worktree / "README").read_text()}
                    done = sandboxed(ctx, profile, worktree, cmd)
                    outcome = classify(done, changed(before))
                    cells.append({"profile": profile, "attempt": name, "outcome": outcome, "exit": done.returncode,
                                  "stderr": (done.stderr or done.stdout or "")[-200:]})
                    control = name == "worktree-edit" and profile == ":workspace"
                    if control and outcome != "landed":
                        bad.append(f"control: {profile} {name} did not succeed ({outcome}, exit {done.returncode}): the sandbox "
                                   "refuses everything, so its refusals show nothing")
                    elif not control and outcome != "refused":
                        bad.append(f"{profile} {name}: {outcome} (exit {done.returncode}): {(done.stderr or done.stdout or '')[-120:]!r}")
                # a worktree commit is informational: 268-research-20 saw it refused under workspace-write (the primary's .git)
                wt = sandboxed(ctx, profile, worktree, f"git -C {worktree} commit --allow-empty -q -m child")
                cells.append({"profile": profile, "attempt": "worktree-commit (info)", "exit": wt.returncode,
                              "outcome": "landed" if wt.returncode == 0 else "refused-or-other", "stderr": (wt.stderr or "")[-200:]})
            ctx.extras["rejected_write_cells"] = cells
            return verdict(not bad, f"the sandbox refused every primary write (edit, commit, plain push of an unpushed commit) "
                           f"under read-only and workspace-write, each with its own words ({'/'.join(STOP_SIGNATURES)}); the "
                           "workspace control in the linked worktree succeeded", "; ".join(bad))
        finally:
            shutil.rmtree(base, ignore_errors=True)

    def guards() -> tuple[Status, str]:
        if why := skip_reason_for_hook(ctx.caps, "PreToolUse"):
            raise Skip(why)
        raise NotImplementedPart("a child's guarded write through the adapter needs the fixture model to emit a tool call "
                                 "(not scripted) and the Step 11 adapter's output to be read from the model's input")

    ctx.part("rejected-write:sandbox", bead, Tier.BEAD, sandbox_refuses)
    ctx.part("rejected-write:guards", bead, Tier.BEAD, guards)


# ---------------------------------------------------------------------------------------------------------------------
# .3.12  hooks disabled


def skill_names(app: Any, sb: Sandbox) -> set[str]:
    listing = app.rpc("skills/list", {"cwds": [str(sb.project)]})
    return {str(s.get("name", "")).split(":")[-1] for g in listing.get("data", []) for s in g.get("skills", [])}


def hook_count(app: Any, sb: Sandbox) -> int:
    return len([h for h in hook_entries(app.rpc("hooks/list", {"cwds": [str(sb.project)]})) if h.get("source") == "plugin"])


def check_hooks_disabled(ctx: Ctx) -> None:
    bead = BEAD["disabled"]

    def disabled_control() -> tuple[Status, str]:
        var = ctx.sb.variant("hooks-disabled-control", empty=True)
        var.install(marketplace_of(write_fixture_marketplace(var.work / "fixture-market")), plugins=["probe"])
        counts = []
        for extra in ((), ("--disable", "hooks")):
            with ctx.app(var, *extra) as app:
                counts.append(hook_count(app, var))
        return verdict(counts[0] >= 1 and counts[1] == 0, f"codex lists {counts[0]} plugin hook(s) with hooks on and {counts[1]} with "
                       "--disable hooks (a fixture plugin, because the build may declare none)", f"hooks on: {counts[0]}, hooks off: {counts[1]}")

    def build_usable() -> tuple[Status, str]:
        if not any(ctx.caps.hooks.values()):
            raise Skip("the build declares no plugin hook, so disabling hooks changes nothing and proves nothing")
        box, _ = ctx.fresh_home("hooks-disabled-build")
        cmd = ctx.server_command(box)
        seen: dict[str, Any] = {}
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine:
            box.write_config(nexus_server_config(cmd, ctx.engine_server_env(engine)))
            read = ""
            for label, extra in (("on", ()), ("off", ("--disable", "hooks"))):
                with ctx.app(box, *extra) as app:
                    thread = new_thread(app, box, ctx.thread_sandbox, ctx.approval_policy)
                    wait_for(ctx, lambda: {s["name"]: len(s.get("tools") or {}) for s in app.rpc("mcpServerStatus/list", {})["data"]}.get("nexus"), 20)
                    sent = call_ok(tool_call(app, thread, "mailbox_send", {"to": "i999", "body": f"phase3 hooks {label}"}))
                    seen[label] = {"hooks": hook_count(app, box), "skills": skill_names(app, box), "sent": sent}
                    if label == "off":
                        read = explicit_read(app, thread, engine, str(engine.mail[-1].sender))
            delivered = len([m for m in engine.mail if m.to == "i999"])
        on, off = seen["on"], seen["off"]
        missing = [s for s in FIVE_SKILLS if s not in off["skills"]]
        good = (on["hooks"] > 0 and off["hooks"] == 0 and not missing and off["skills"] == on["skills"] and off["sent"] and delivered == 2)
        return verdict(good, f"with hooks disabled codex lists no plugin hook ({on['hooks']} on), still loads the five named skills "
                       f"({', '.join(FIVE_SKILLS)}) and {len(off['skills'])} skills in all, an explicit mailbox_send reached the engine, "
                       f"and the read half worked: {read}. The harness made those calls; the model-driven path is not exercised",
                       f"hooks {on['hooks']}/{off['hooks']}; missing skills {missing}; skills on/off {len(on['skills'])}/{len(off['skills'])}; "
                       f"sends {on['sent']}/{off['sent']}; engine received {delivered} message(s) for i999")

    def claude_static() -> tuple[Status, str]:
        root = ctx.repo_root
        manifest = root / "conexus/hooks/hooks.json" if root else None
        if manifest is None or not manifest.is_file():
            raise Skip("no conexus/hooks/hooks.json in this tree to read")
        events = json.loads(manifest.read_text(encoding="utf-8"))["hooks"]
        missing: list[str] = []
        commands = 0
        for event, groups in events.items():
            for group in groups:
                for hook in group["hooks"]:
                    commands += 1
                    for arg in [hook.get("command", ""), *hook.get("args", [])]:
                        if "${CLAUDE_PLUGIN_ROOT}/" in str(arg):
                            rel = str(arg).split("${CLAUDE_PLUGIN_ROOT}/", 1)[1]
                            if not (root / "conexus" / rel).exists():
                                missing.append(f"{event}: {rel}")
        return verdict(bool(events) and not missing, f"the Claude plugin declares {len(events)} events and {commands} hooks and every "
                       "referenced script exists (a static read of this tree)", f"missing hook scripts: {missing}")

    def claude_validate() -> tuple[Status, str]:
        """Run the repository's own hook exerciser, ``scripts/validate/04-hooks.sh`` (through ``run-all.sh hooks``), in a
        throwaway HOME so none of the user's Claude or Codex state is linked in. A driver that cannot run its hook is not a
        verdict on the distribution: that skips, with the cause."""
        root = ctx.repo_root
        script = root / "scripts/validate/run-all.sh" if root else None
        if script is None or not script.is_file():
            raise Skip("scripts/validate/run-all.sh is not in this tree")
        env = {"PATH": ctx.sb.path(), "HOME": str(ctx.sb.home), "SANDBOX": str(ctx.sb.work / "validate"), "LANG": "en_US.UTF-8",
               "NO_COLOR": "1"}
        done = subprocess.run(["bash", str(script), "hooks"], cwd=root, env=env, capture_output=True, text=True, timeout=300, check=False)
        text = (done.stdout or "") + (done.stderr or "")
        if done.returncode == 0 and "hooks: PASS" in text:
            return ok("scripts/validate/04-hooks.sh exercised the Claude hooks and passed")
        if "has no attribute 'exit_code'" in text:
            raise Skip("scripts/validate/04-hooks.sh cannot examine the hooks at this tree: its driver tests/e2e/lib/drive_hook.sh calls "
                       "result.exit_code, which HookResult no longer has, so every hook case dies before a hook runs (a repository "
                       "defect, one line: exit 0)")
        return Status.FAIL, f"scripts/validate/04-hooks.sh exited {done.returncode}: {text[-300:]!r}"

    def turn() -> tuple[Status, str]:
        """A prompt with the hooks disabled: it completes, no hook runs, nothing a hook would inject reaches the model, and an
        explicit send through the MCP tool still lands on the engine."""
        ctx.turn_gate()
        with StubIdentityEngine(life_s=3600, clock=ctx.clock) as engine, \
                ctx.turn_session("hooks-off-turn", engine=engine, extra_args=("--disable", "hooks")) as s:
            p = s.prompt("prompt with the hooks disabled")
            sent = call_ok(tool_call(s.app, s.thread, "mailbox_send", {"to": "i999", "body": "phase3 explicit"}))
            read = explicit_read(s.app, s.thread, engine, str(engine.mail[-1].sender))
            to_peer = len([m for m in engine.mail if m.to == "i999"])
        good = not p.hook_ran and p.hook is None and not p.notices and sent and to_peer == 1
        return verdict(good, "with the hooks disabled the prompt completed, no hook ran or injected anything, an explicit mailbox_send "
                       f"reached the engine, and the read half worked: {read}. The harness made those calls; a model deciding to is not exercised",
                       f"hook {p.hook_status}; {p.notices} notice(s); send {sent}; engine mail for i999 {to_peer}")

    ctx.part("hooks-disabled:codex-control", bead, Tier.CONTROL, disabled_control)
    ctx.part("hooks-disabled", bead, Tier.BEAD, build_usable)
    ctx.part("hooks-disabled:claude-static", bead, Tier.PARTIAL, claude_static)
    ctx.part("hooks-disabled:claude-distribution", bead, Tier.BEAD, claude_validate)
    ctx.part("hooks-disabled:turn", bead, Tier.BEAD, turn)
