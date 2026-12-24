# SPDX-License-Identifier: AGPL-3.0-or-later
"""The catalog of every Phase 3 part: its id, bead, tier and what it does. One table, used three ways: ``Ctx.part`` refuses a
part that is not in it (or has another bead or tier), the report prints it, and a test ties it to the ids a run produces."""
from __future__ import annotations

from collections.abc import Callable

from phase3_ctx import BEAD, PHASE, Ctx
from phase3_model import Tier
from phase3_runs import (check_base, check_cold_start, check_dropped_role, check_mcp_reload, check_modified_hook,
                         check_never_ready, check_nexus_unavailable, check_restart, check_resume)
from phase3_runs_hook import check_hook_timeout, check_lapsed_lease
from phase3_runs_write import check_hooks_disabled, check_rejected_write


def row(ident: str, bead: str, tier: Tier, title: str, would_do: str) -> dict[str, str]:
    return {"id": ident, "bead": bead, "tier": tier.value, "title": title, "would_do": would_do}


S, C, P, B = Tier.SETUP, Tier.CONTROL, Tier.PARTIAL, Tier.BEAD
CATALOG: list[dict[str, str]] = [
    row("base.config-load", PHASE, S, "config load", "codex mcp list in the throwaway home"),
    row("base.declaration-parse", PHASE, S, "plugin, mcp and hook declarations parse", "parse plugin.json, mcp.json, hooks.json; the count of declared hooks equals codex's hooks/list; skips with no declared hook"),
    row("base.server-start", PHASE, S, "server start", "start nx-mcp-codex with no engine; initialize and tools/list"),
    row("mcp-reload", BEAD["reload"], P, "MCP reload with unchanged configuration, no prompt (Step 14)", "against a stand-in engine: explicit send, config/mcpServer/reload, every nx-mcp process kept, explicit send again as the same identity, both tool results non-error"),
    row("mcp-reload:turn", BEAD["reload"], B, "delivery after the reload (Step 14, must pass)", "in a workspace-write thread, hooks trusted, fixture model: a peer's message before and after the reload both reach the model through the prompt hook, and every mailbox read after the reload carries the Codex thread's own identity (the peer's is ignored)"),
    row("app-restart", BEAD["restart"], B, "App Server restart (Step 15)", "not implemented; the bead and RDR Step 15 disagree about the expected behaviour (the RDR governs); blocked on nexus-c6t9v.2.20 and .2.17"),
    row("resume-compact-fork:thread-scope", BEAD["resume"], P, "threads scope separately", "two threads get distinct sessions, one keeps its own"),
    row("resume-compact-fork:compaction", BEAD["resume"], B, "the prompt read after compaction (Step 16)", "thread/compact/start, then a new peer message reaches the model and every mailbox read after it carries the Codex thread's own identity"),
    row("resume-compact-fork:resume", BEAD["resume"], B, "the prompt read after resume, loaded and unloaded (Step 16)", "a loaded thread resumed in place, then an unloaded one (its App Server ended and a new one started, checked against thread/loaded/list) resumed with thread/resume: each keeps its identity, mints none, and a message sent after each resume reaches the next prompt through reads by that identity"),
    row("resume-compact-fork:fork-second-thread", BEAD["resume"], B, "a second thread and a fork are denied (Step 16)", "a second thread and a thread/fork of the first each read as their own identity, a message sent to the first thread's identity after the second thread or the fork started never reaches them, and the first thread still gets its mail"),
    row("resume-compact-fork:stale-binding", BEAD["resume"], B, "a superseded binding yields no data (Step 16)", "a mailbox read is held after its token check, the identity's seat is taken over by another process, and the final check answers 409 generation_superseded with no rows; the prompt shows a notice, the mail stays pending, and a takeover reads it back"),
    row("resume-compact-fork:stale-revoked", BEAD["resume"], B, "an ended identity yields no data (Step 16)", "a mailbox read is held after its token check, the identity's seat ends, and the final check answers 409 identity_not_held with no rows; the prompt shows a notice, the mail stays pending, and a takeover reads it back"),
    row("resume-compact-fork:interrupt", BEAD["resume"], B, "an interrupted or repeated prompt leaves mail recoverable (Step 16)", "turn/interrupt during a held read, and again after the hook's output with the model's reply held: the turn ends interrupted, the mail stays pending and is visible to a read by its identity, and the next prompt delivers it after the first interrupt"),
    row("resume-compact-fork:child-read-only", BEAD["resume"], P, "a harness-started thread under a read-only parent reaches its own identity (Step 16)", "a thread the harness starts under the parent's read-only policy reads as its own identity, not the parent's, and its prompt read delivers mail sent to that identity; a spawn_agent child is not checked here (Astra supplies a live spawn_agent run as bead evidence)"),
    row("nexus-unavailable", BEAD["fail"], P, "Nexus unavailable, server level (Step 17)", "no endpoint, a refused port and a silent port, called as a thread: the server stays responsive, the silent port accepted a connection"),
    row("nexus-unavailable:peek", BEAD["fail"], P, "mailbox_peek with Nexus unavailable (Step 17)", "the fixed notice as a non-error result inside the read deadline in all three states"),
    row("nexus-unavailable:turn", BEAD["fail"], B, "the prompt with Nexus down and hung (Step 17)", "a down and a hung engine each give the notice (counted per prompt) inside the read deadline, the turn completes, the mail is neither shown nor consumed, and the first healthy prompt after the outage delivers it"),
    row("cold-start", BEAD["fail"], P, "cold start of the server (Step 17)", "a fresh server's initialize and codex's reported ready time against the hook timeout"),
    row("cold-start:turn", BEAD["fail"], B, "the first prompt's hook latency (Step 17)", "a fresh thread with no identity, so the hook's mail check asks only the session index; measured in a fresh home because the Step 2 figures do not exist yet"),
    row("cold-start:unbound", BEAD["fail"], B, "a prompt creates no identity (nexus-fban1)", "a fresh thread takes two prompts and is issued no identity token; after its first tool call the next prompt shows a peer's mail"),
    row("modified-hook:codex-control", BEAD["fail"], C, "an edited fixture hook goes modified", "hooks/list untrusted, trust by exact hash, edit, modified"),
    row("modified-hook", BEAD["fail"], B, "the build's hook goes modified when edited (Step 17)", "the same lifecycle on the build's own hook"),
    row("modified-hook:turn", BEAD["fail"], B, "a prompt after the hook was edited (Step 17)", "the prompt completes, Codex does not run the hook (it reports failed with a zero duration, or nothing), the engine sees no mailbox read, and no notice or reference reaches the model"),
    row("never-ready", BEAD["fail"], P, "a never-ready MCP server, app server level (Step 17)", "codex reports it failed and the app server stays responsive"),
    row("never-ready:turn", BEAD["fail"], B, "the prompt with a never-ready server (Step 17)", "the turn completes and the hook ends inside the timeout"),
    row("dropped-role:codex-control", BEAD["fail"], C, "a role with a Claude-only key is dropped", "one stderr line; the valid role is not reported"),
    row("dropped-role", BEAD["fail"], B, "shipped role profiles carry no Claude-only key (Step 17)", "skips when the build ships no profile"),
    row("hook-timeout", BEAD["timeout"], P, "the declared hook timeout", "the mailbox_peek hook declares 3 s (the 2.5 s design budget, as Codex takes whole seconds)"),
    row("hook-timeout:breaker", BEAD["timeout"], B, "the hook timeout, read deadline and breaker against a hung engine (Step 17)", "a stand-in engine the hook's server really talks to hangs: reads end at 1.5 s with the notice, no engine request after the deadline (checked up to the next prompt and through a silent wait after the last hung one), 3 failures open a 60 s skip, mail stays pending and is delivered after the window; the end-of-window reading is reported"),
    row("lapsed-lease", BEAD["lapse"], P, "a lapsed lease recovers (Step 17)", "short token life: after the lapse the same identity is taken up again, never a stale token"),
    row("lapsed-lease:engine-down", BEAD["lapse"], P, "a lapsed lease with the engine down fails closed (Step 17)", "no send, a typed identity error"),
    row("lapsed-lease:turn", BEAD["lapse"], B, "the no-token notice and hook latency (Step 17)", "not implemented; the Step 6a notice is not in this tree"),
    row("rejected-write:sandbox", BEAD["write"], B, "the sandbox refuses a write to the primary (Step 17)", "edit, commit and push of an unpushed commit under :read-only and :workspace, each refused with the sandbox's own words; a worktree control succeeds; skips in a dry run (it writes a checkout outside the throwaway directory)"),
    row("rejected-write:guards", BEAD["write"], B, "the guards through the adapter (Step 17)", "skips without a PreToolUse hook; not implemented otherwise"),
    row("hooks-disabled:codex-control", BEAD["disabled"], C, "--disable hooks lists no plugin hook", "a fixture plugin, hooks on and off"),
    row("hooks-disabled", BEAD["disabled"], B, "hooks disabled: skills and explicit MCP workflow (Step 18)", "the build declares hooks; none listed with --disable hooks; the five named skills load; an explicit mailbox_send reaches the engine and tuple_rd, tuple_in and tuple_ack read, claim and consume a message (the harness makes the calls; the model-driven path is not exercised)"),
    row("hooks-disabled:claude-static", BEAD["disabled"], P, "the Claude hooks.json is intact", "every referenced script exists"),
    row("hooks-disabled:claude-distribution", BEAD["disabled"], B, "the Claude distribution still loads its hooks (Step 18)", "scripts/validate/run-all.sh hooks (04-hooks.sh) in a throwaway HOME"),
    row("hooks-disabled:turn", BEAD["disabled"], B, "a prompt with the hooks disabled (Step 18)", "no hook runs or injects, the prompt completes, an explicit send lands and the read half (tuple_rd, tuple_in, tuple_ack) works"),
]

#: The id to (bead, tier) map ``Ctx.part`` checks every part against.
PART_TABLE: dict[str, tuple[str, Tier]] = {c["id"]: (c["bead"], Tier(c["tier"])) for c in CATALOG}
#: The eight beads the run must prove; a run is complete only when every one has all its bead-tier parts passing.
BEADS: list[str] = sorted(BEAD.values())

ALL_CHECKS: list[Callable[[Ctx], None]] = [
    check_base, check_mcp_reload, check_restart, check_resume, check_nexus_unavailable, check_cold_start, check_modified_hook,
    check_never_ready, check_dropped_role, check_hook_timeout, check_lapsed_lease, check_rejected_write, check_hooks_disabled]
