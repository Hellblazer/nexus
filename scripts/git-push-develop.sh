#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-9wxu6; scripts/push_check_gate.py
# class: A
#
# Push the local integration branch only when every commit in the outbound
# range is one the caller vouches for (nexus-9wxu6).
#
# Why: several sessions share one primary checkout and commit as the same
# git user, so the author field cannot tell a peer's unpushed commit from
# the caller's own. On 2026-09-07 four pushes carried a peer's commits
# because the origin/develop..develop read was printed beside the push or
# skipped on a retry. This script makes the read and the push one step,
# with the vouch list as the only thing the caller supplies: the outbound
# range must equal the vouched set exactly, or nothing is pushed.
#
# Usage: git-push-develop.sh [flags] <sha> [<sha> ...]
#   Each argument is a commit the caller made (any revision that resolves
#   to a commit; short SHAs are fine). With no arguments the script only
#   reports; a non-empty range is refused, never pushed.
#
#   The script is callable with NO environment-variable prefix: every
#   setting below has a command-line flag, so a push is one command that
#   starts with the script path (a permission rule that matches on the
#   leading command is defeated by `FOO=bar cmd`). A typical batch push
#   from a detached worktree:
#
#     scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range <sha> [<sha> ...]
#       -> prints the files your commits touch and a 12-hex digest, exits 7
#     scripts/git-push-develop.sh --source HEAD --allowed-paths-from-range=<digest> <sha> [<sha> ...]
#       -> pushes, only if the digest still matches the outbound range
#
#   Flags (each also takes the `--flag=value` form; a value may not begin
#   with `--`; a literal `--` ends flag parsing, so everything after it is
#   a sha). A flag WINS over its environment twin when both are set; the
#   environment forms keep working unchanged.
#     --source <ref>              NX_PUSH_SOURCE      (HEAD for a detached worktree)
#     --remote <name>             NX_PUSH_REMOTE
#     --branch <name>             NX_PUSH_BRANCH
#     --allowed-paths <paths>     NX_PUSH_ALLOWED_PATHS. ONE value: a single path
#                                 or a space-separated list, quoted. Repeatable;
#                                 the values accumulate. It takes one value, not
#                                 "everything up to the next flag", because a
#                                 path and a sha are indistinguishable by shape.
#     --allowed-paths-from <file> The same list read from a file (whitespace and
#                                 newlines separate entries). Repeatable, and
#                                 accumulates with --allowed-paths.
#     --allowed-paths-from-range[=<digest>]
#                                 A two-step confirm. The allowlist is the union of every
#                                 path touched by every outbound commit (per commit, the same
#                                 `git diff-tree -r --root` listing the scope audit uses, so a
#                                 rename lists both paths). Step 1, no digest: nothing is
#                                 pushed; the list and a digest of it (first 12 hex of the
#                                 sha256 of the sorted, newline-joined list) are printed
#                                 with the pasteable step-2 command, exit 7. Step 2,
#                                 `=<digest>`: pushes only when the digest matches the
#                                 current outbound range, else refuses and reprints, so a
#                                 file added to a commit after you read the list changes the
#                                 digest and stops the push. The audit cannot catch a foreign
#                                 file swept into your commit (nexus-bbriq) because the list
#                                 is derived from that commit; the check is YOUR READ of the
#                                 printed list. A confirmed push says so on stdout
#                                 (PUSH_SCOPE_CONFIRMED_RANGE). Use --allowed-paths when you
#                                 can name the files. Cannot be combined with
#                                 --allowed-paths[-from].
#     --skip-scope-audit <reason> NX_PUSH_SKIP_SCOPE_AUDIT
#     --skip-lock <reason>        NX_PUSH_SKIP_LOCK
#     --batch-minutes <n>         NX_PUSH_BATCH_MINUTES
#     --tenant-check <0|1>        NX_PUSH_TENANT_CHECK (0 skips the tenant hint)
#     --skip-scrub <reason>       NX_PUSH_SKIP_SCRUB (push past the scrub gate, on the record)
#     --red-fix <reason>          NX_PUSH_RED_FIX (push to develop while a red it did not cause is open and you are
#                                 neither its owner nor a suspect's pusher; see "Hold your pushes" below)
#     --proof <file>              A scripts/watched_pytest.py --status file proving a heavy check leg green on this tip's
#                                 tree, or, for docs-readers, on the tree of a commit whose own patches are this tip's over an
#                                 older base (a rebase; see "Check gate" below). Repeatable; each is checked, none is a skip.
#     --skip-<check> <reason>     Override ONE check of the check gate, on the record. <check> is file-size, changelog,
#                                 changelog-coverage, context-budget, ruff, wire-ledger, cloud-leg, plugin-ledger, pg-cluster, docs-readers, write-seam, or
#                                 check-gate (the whole gate, for a gate that cannot start). Flags only, with no
#                                 environment twin: an exported variable from an earlier session overrides nothing.
#     --stage0 <report|enforce>   Stage 0 (see "Stage 0" below): report (the default) lists its reds and the push goes on, enforce refuses
#                                 a red with exit 16. Flag only.
#     --skip-stage0 <reason>      Skip stage 0, on the record (PUSH_STAGE0_SKIPPED; the push record's skips carry "stage0").
#     --ledger-report <reason>    Run the changelog, changelog-coverage, cloud-leg and plugin-ledger checks in report mode (RDR-258 Phase 4): a
#                                 finding is listed (PUSH_CHECK_REPORT) and not refused, a run that examined nothing still is.
#                                 On the record like a skip (the push record's skips carry "<check>-report"). A flag only:
#                                 NX_LEDGER_MODE in the environment is ignored by the gate.
#     --plan                      Print everything the range origin/develop..HEAD needs, with the command for each, and stop
#                                 (nexus-zzbtl). Run it from inside your worktree, with no shas: it runs the gate's own selection and
#                                 the stress leg's report, runs no check, takes no proof, pushes nothing and takes no lock (it runs
#                                 git fetch and a temporary worktree of the tip, as a push does), and exits 0 once it prints a plan.
#                                 It lists the checks the push will run, each required proof's three-step recipe (lab-remote, the jar
#                                 build, watched_pytest), the stress proof as optional, and step 1 of the push command with the
#                                 proofs added, then its limits (stage 0, the scope-audit step, the scrub gate, the hold, the lock and
#                                 --skip-* are not predicted). The check gate's refusals and the exit-7 listing end by naming it.
#   A bad flag exits 64 with PUSH_REFUSED_USAGE before anything is fetched.
#
#   A vouched MERGE commit also vouches for everything it merges in (the
#   commits reachable from its second and later parents that are not yet on
#   the remote branch). That is the release back-merge: the caller made
#   the merge, so main's release-only commits ride it. Commits under the merge on its FIRST-parent line (a peer's
#   unpushed work on the local branch) are never covered by it.
#
# Environment (each has the flag twin above; the flag wins when both are set):
#   NX_PUSH_REMOTE   remote name (default origin)
#   NX_PUSH_BRANCH   branch name (default develop)
#   NX_PUSH_SOURCE   the local revision to push (default refs/heads/$branch).
#                    Set it to HEAD from a detached worktree based on
#                    $remote/$branch when the local branch is a peer's
#                    in-flight tree: the range is then $remote/$branch..HEAD
#                    and the local branch is left alone.
#   NX_PUSH_ALLOWED_PATHS
#                    REQUIRED when the range is non-empty: space-separated
#                    path prefixes / globs every outbound commit must stay
#                    inside. See "Scope audit" below.
#   NX_PUSH_SKIP_SCOPE_AUDIT
#                    Set to a REASON string to skip the scope audit. Logged
#                    in the output; there is no silent skip.
#   NX_PUSH_SKIP_LOCK
#                    Set to a REASON string to push without taking the
#                    lock/ci-develop-push tuple-space lock. Logged in the
#                    output; there is no silent skip. Same shape as
#                    NX_PUSH_SKIP_SCOPE_AUDIT above.
#   NX_PUSH_BATCH_MINUTES
#                    Window for the batching hint (default 30; 0 turns it off).
#                    nexus-cvtxu: develop CI runs one run at a time and a newer
#                    push replaces the pending one, so pushes queue behind each
#                    other (2026-10-21: 62 pushes, push-to-verdict p50 25 / p90
#                    41 min with runs ~15). After a push, when this worktree's
#                    previous push was inside the window, a PUSH_BATCH_HINT line
#                    on stderr asks the session to batch (Sam, 2026-10-21). A
#                    hint, never a refusal; stdout keeps its PUSH_OK contract.
#
# After PUSH_OK on a push to develop, the primary checkout is read (RDR-260): PUSH_PRIMARY_MOVED when it is not on
# develop, PUSH_PRIMARY_CHANGED when a tracked file is staged or modified, PUSH_PRIMARY_UNREAD when it cannot be read.
# All on stderr, report only; a clean primary prints nothing.
#
# After PUSH_OK, two PUSH_WAIT lines on stderr name the ways to be woken when the
# push's CI completes (nexus-1d6pz.11.4): the tuple_subscribe call for a session
# with the channel, and `nx ci wait <tip>` to run as a background command for a
# session without it. The channel line names the tip because the board's notice
# for a --done row carries the sha it reports in its meta (nexus-1d6pz.11.3). A
# notice for another sha is not to be ignored on that alone: in a push window the
# beads close on the window tip's result, which is often a peer's sha.
#
# Push record (RDR-252 Step 2, nexus-igea9.2). After PUSH_OK on a push to develop,
# on every path including --skip-lock, the script writes one tuple to
# board/ci/nexus-develop--push (key topic=nexus-develop--push, nonce push-<tip>):
# dims from=<identity id, or "unknown"> kind=push sha=<tip>, body {"base": <the
# remote develop tip the push replaced>, "n": <commits>}. RDR-252's owner stamper
# links base to tip to order develop's tips and maps the record's session stamp to
# the pushing identity; it never reads from. The stamp is added by `nx tuple out`
# once RDR-253 Step 3's client resolver is installed; until then the record is
# unstamped and serves the chain only. The push lock is released before the record
# is written. With --skip-lock the installed nx is resolved for this write as the
# lock path does; if none resolves, no record is written (PUSH_RECORD_SKIPPED).
# The write is `nx ci record-push --base nexus-<branch> ...` (nexus-igea9 audit S3): nx
# holds the logic, so another repo's push script can call it. from is the pusher's
# identity id, else "unknown"; a failed stamped write is retried once as a minimal
# unstamped record (base, tip, from) so the chain keeps its link. Its one status line,
# when not PUSH_RECORD_OK, goes in the push summary: PUSH_RECORD_FALLBACK or
# PUSH_RECORD_FAILED (also an nx without the command, a crash, or a write past
# NX_PUSH_RECORD_TIMEOUT_S, default 20 s), and PUSH_RECORD_SKIPPED, each on stdout after
# PUSH_OK and on stderr. The record never fails the push: the exit code is the push's.
# A push that overrode the develop-red hold with --red-fix has its reason in the record
# body as "red_fix", so the board shows every escape. A push to any other branch writes
# no record.
#
# Codex push claim (nexus-o5x5r). A Codex shell holds no identity, so its record has no pusher and a red it causes goes to the
# leader. When CODEX_THREAD_ID is set (a Codex shell tool sets it) the record also carries `--claim-sha256 <hex>`: the sha256 of a
# 32-hex-digit one-time code generated here, hashed from stdin, never written to a file, a record or a command line. After the
# last line of the script, PUSH_CLAIM lines on stderr print the code once, as a `ci_push_claim(base, sha, code)` call the
# thread makes to be named the pusher (the engine counts a later row that carries the code as the pusher; RDR-252). They print
# only when the record has no mapped owner (PUSH_RECORD_UNSTAMPED, PUSH_RECORD_FALLBACK, or OK with from=unknown) and carries the
# commitment. With the marker and no claim to make (no installed nx, a failed record, the legacy write, an nx without
# `--claim-sha256`, no sha256 tool or random source) one PUSH_CLAIM_UNAVAILABLE line says the push cannot be claimed. Without the
# marker the record and the output are what they were.
#
# Stage 0 (nexus-zzbtl.1). The first step after the vouch checks, before the scope audit, the scrub gate, the develop-red hold, the
# check gate and the lock: scripts/stage0_checks.py runs the seconds-scale checks together (the five RDR-229 census --check scripts, the
# check gate's light legs, scripts/meta_tests.py, and the Java source walkers when service/ is in the range) and prints every red in one
# PUSH_STAGE0_REPORT block on stderr. REPORT MODE: the push goes on after the report (--stage0 enforce refuses a red with exit 16).
# The meta-tests (390 s serial, 179 s at -n 4) are not run in the push. Stage 0 runs their selection on the TIP's tree (a stale manifest is
# still UNVERIFIED) and reports the leg as deferred (PUSH_STAGE0_DEFERRED; neither green nor red, not refused in enforce mode). After PUSH_OK
# this script runs scripts/stage0_meta_bg.py launch, which starts a detached job (its own worktree at the tip, new session, output in a log, a
# verdict file when it ends; on a laptop it runs the meta-tests through lab-remote) and prints PUSH_STAGE0_BACKGROUND meta-tests log=<path> verdict=<path> on stderr. A refused push, the print-only
# first step of --allowed-paths-from-range (exit 7) and a Ctrl-C start no job. The push never waits for the job and no mode refuses on its
# verdict; a red is announced by the PUSH_STAGE0_LAST_BACKGROUND line of the next stage 0, and by CI (census tests by the pytest shards, lint
# tests by the lint bucket). Only an empty outbound range skips the leg (PUSH_STAGE0_SKIPPED meta-tests reason=...).
# Armed by the remote branch (it carries scripts/stage0_checks.py), as the check gate is. The runner writes a hand-over file for the tip's
# tree (<TMPDIR>/nx-stage0-<uid>/<tree>.json); the check gate skips a light leg green in it, and a second run on the same tree (the second
# step of --allowed-paths-from-range) reuses a green leg. Develop only.
# Class-A report (nexus-zzbtl): after PUSH_OK, after the push lock is released and after the push record is written, this script also starts scripts/class_a_bg.py launch, a detached job
# with the meta-tests job's lifetime handling (own session, log, kernel-released flock, own worktree of the tip, nice; a 600 s bound and a watchdog over
# every phase; lab-remote on a laptop; one at a time per repository). It runs the class_a test files the pushed range reaches through
# scripts/class_a_report.py and mails the pusher's identity (nx tuple out mailbox/<identity>, read before the lock) the CLASS_A_ITEM lines it found,
# marked [in a file you changed] or [in a file you did not change], or a note after a timeout or a crash. The launch is bounded (20 s) and its failure is
# one note; PUSH_CLASS_A_DEFERRED prints only when a job really starts; a refused or print-only push starts none; the job refuses nothing and writes no
# push-record entry. Armed when the remote branch carries scripts/class_a_report.py.
#
# Hold your pushes (RDR-252, nexus-igea9). A push to develop while a red is open on
# board/ci/nexus-develop--owner is refused (PUSH_REFUSED_DEVELOP_RED, exit 13) unless
# the pusher owns the red or pushed one of its suspects (`nx ci check-hold` decides);
# --red-fix '<reason>' pushes past it, on the record (PUSH_RED_FIX on stdout and the
# record body). A failed read of the red is one PUSH_GATE_UNCHECKED line on stderr and
# the push goes on. The check runs after the scope audit and the scrub gate, before
# the lock.
#
# Check gate (nexus-igea9, Sam 2026-11-22). Five develop reds in one day came from a check that was not run, or was run on
# the working tree instead of the pushed tree. A push to develop now runs the checks its diff reaches against the TIP's
# tree (a detached worktree of the tip, removed on every exit path; scripts/push_check_gate.py holds the logic, and its
# docstring the table). ALWAYS: scripts/file_size_ratchet.py check, scripts/changelog_fold.py check,
# scripts/changelog_coverage.py over the outbound range (it lists a commit with no changelog fragment and never refuses for one) and
# scripts/context_budgets.py check (the context-size ceilings of plugin skills, agents, commands and resources: under a
# second, so a tree already over a ceiling is caught on any push). When the diff reaches them: the wire-pairing check for what
# that script treats as wire (or the ledger), which REPORTS and does not refuse (RDR-258 Phase 2: an exit 1 whose output has the
# check's own UNDECLARED (n) or STALE (n) header prints PUSH_CHECK_REPORT wire-ledger and the push goes on; any other exit 1, a
# crashed script's traceback, its exit 2, a missing script and a vacuous pass still refuse); tests/scripts/test_cloud_leg.py for docs/; the plugin release-drift ledger test
# (run with NX_REQUIRE_PLUGIN_DRIFT_CHECK=1, so a tagless tree fails instead of skipping) for conexus/, sn/, tool-spill/,
# prose-edit/ and marketplace.json; tests/test_integration_pg_cluster.py (run with -m "not slow", so the integration marker is
# not excluded; it needs no engine and takes about 20 s) for a change to the throwaway-cluster setup (tests/_engine_substrate.py,
# _tenant_drop.py, _child_process.py, _ddl_cluster_sites.py, _tmp_root.py, that file, or any changed test that names
# pg_data_tempdir( or the conf constants): it pins the exact conf lines, and neither the lint bucket nor a push saw it before
# (develop red on 2776c549e3). VACUITY: a selected check whose script is missing from the tip, a script that exits 0 without
# the marker a real run prints, a pytest check with fewer passing tests than its floor, and a pytest check that skips any test
# (bar the one opt-in NX_CLOUDLEG_REAL_RUN skip of the cloud-leg file) are refusals, never passes or skips. Two heavy legs are not
# run here but need a PROOF (--proof <file>, repeatable: the status file of scripts/watched_pytest.py): the docs-readers
# selection when docs/ changes, the write-seam behavioural gate when ci.yml's write-seam path filter matches. A proof counts only
# for the tip's own tree sha (a docs-readers proof of another tree counts after a rebase: see CARRIED PROOF below), from a checkout
# with no tracked change and no untracked file but a run's own *.json / *.log, passed,
# with the leg's own command (every selected file, exactly one -m with CI's expression, -o addopts= and nothing else that changes
# the configuration: no -c, --rootdir, -p or other -o, and no -k, --ignore, --deselect, --lf, -x, --co and the like). The refusal
# prints how to make one: three steps on chas, (a) `lab-remote --host chas! -c lab-s -- true` from a clean worktree at the tip
# (it warms the copy and prints its path), (b) `ssh nxtest@chas`, cd into that copy, `scripts/build-gate-jar.sh --lab-run lab-m`
# (the engine build, unwrapped: AGENTS.md rule 13), (c) `lab-remote --host chas! -c lab-m --fetch <docs|seam>.json -- python3
# scripts/watched_pytest.py --status <file> -- uv run pytest ...`; and the whole re-push line with --proof. An accepted proof is
# printed (PUSH_PROOF_ACCEPTED: tree, start, duration, host) and its particulars go into the push record body.
# CARRIED PROOF (Sam, 2026-12-16): a docs-readers proof whose tree is not the tip's counts when it carries `head` (the commit
# watched_pytest.py ran on) and the tip's own commits are the proof's own commits over a base that moved forward (the proof's tree
# is its head's tree; its base is an ancestor of the tip's base; the commits from each base to its end are non-empty, hold no merge
# and have the same `git patch-id --verbatim` sequence). The gate prints PUSH_PROOF_CARRIED before PUSH_PROOF_ACCEPTED, and the push
# record names it as a `docs-readers-carried` entry under skips (a record of the carry, not an override; --proof-info has no field for it). It
# does NOT show that the docs readers pass over the new upstream commits, from any upstream commit (code included: the readers
# read src, tests and service); a clash shows up as a develop CI red, in the shard matrix on a code push or in test-docs-readers on
# a docs-only push. Still forcing a rerun: a changed own patch (whitespace included), an extra, missing or reordered own commit,
# a merge among the own commits, an upstream edit within a hunk's context lines, a new docs-reader test file upstream, and a proof
# made before the head stamp. (Rule: scripts/_push_proof_carry.py.) A red or a missing
# proof refuses the push (PUSH_REFUSED_<CHECK>, exit 14) with the command to reproduce it; --skip-<check> '<reason>' (flags only)
# overrides one, and the reason goes on stdout (PUSH_CHECK_SKIPPED) and into the push record body. THE RELEASE BACK-MERGE into
# develop carries pyproject.toml, uv.lock, docs and plugin files, so it needs BOTH proofs (docs-readers and write-seam) or
# --skip-docs-readers and --skip-write-seam with reasons, besides passing the checks above. A gate that cannot start is
# PUSH_REFUSED_CHECK_GATE_ERROR (exit 15), never a silent pass. The gate is armed by the REMOTE branch (it carries
# scripts/file_size_ratchet.py), so a push cannot disarm it by deleting the script. It runs after the hold check and BEFORE
# the lock, so a slow check never holds the lock. Develop only.
#
# Push lock (nexus-agctp). Rule 7 (check `gh run list` before pushing) is a
# poll: the gap between looking and pushing is where two sessions collide,
# and a careful session that keeps checking yields indefinitely to a
# careless one that does not. The tuple space's lock/<resource> template
# (RDR-211) is exactly the primitive this needs: `take.enabled`, one row
# per resource, a 900s max lease that expires on its own so a dead session
# cannot wedge the queue.
#
# Scope: claim immediately before `git push`, release immediately after,
# whether the push succeeded or failed. This is deliberately NOT held
# through the pushed sha's CI run. The lock answers WHO GOES NEXT; the
# verdict rule (rule 7) answers WHEN -- a session that wants to hold its
# place while waiting on its own CI verdict does that itself, directly
# with `nx tuple in` / `nx tuple release` on this same subspace, before
# and after its wait -- this script's job is only to serialize the push
# call itself, never a whole review-and-wait workflow. Holding the lock
# for the duration of a CI run from INSIDE this script would need a lease
# that outlives the script's own process (a background renewal loop), and
# the template's 900s lease cap is already shorter than most CI runs, so
# that scope would need machinery this push helper has no business owning.
# Claim-push-release is the simple, correct-sized answer.
#
# Failure policy: if the tuple space cannot be reached, this refuses
# rather than pushing unguarded or wedging every push -- same shape as the
# scope audit's NX_PUSH_SKIP_SCOPE_AUDIT escape above.
#
# Scope visibility (review finding 1). Mutual exclusion only holds if every
# pusher resolves the SAME tuple-space service and tenant -- two sessions
# each correctly serialized against a DIFFERENT service would never see
# each other's claim at all. So every lock outcome line (claimed, released,
# held, unreachable) names the resolved endpoint and tenant this invocation
# used, read via the SAME `nx` this script already calls (`nx config get
# service_url`/`mint_tenant`, or `nx daemon service status` for a local
# supervisor lease when neither is configured) -- never a bash-side re-parse
# of config.yml or a lease file. A miss at every step prints "(unresolvable)"
# / "(unknown)" rather than aborting: this is a diagnostic label, never a gate.
#
# Installed nx only (review finding 2). `uv run` and an activated venv both
# prepend a checkout's OWN `.venv/bin` to PATH ahead of the installed
# generation (`~/.local/bin/nx`, normally first on PATH otherwise), so a bare
# `nx` there resolves to a DEV-CHECKOUT editable install. That install trips
# the nexus-a2qhz production-write guard on every real tuple-space write --
# indistinguishable from a genuinely unreachable tuple space
# (PUSH_REFUSED_LOCK_UNREACHABLE), which teaches operators to reach for
# NX_PUSH_SKIP_LOCK for the wrong reason. So this script walks every `nx` on
# PATH (`command -v -a nx`) and uses the first one that is NOT under a
# `.venv/` directory and NOT under this checkout's own toplevel; if none
# qualifies it refuses with a distinct, accurate message
# (PUSH_REFUSED_LOCK_DEV_CHECKOUT_NX) instead of the generic unreachable one.
#
# Scope audit (nexus-bbriq). Vouching is by SHA, so it answers "did you make
# this commit" and says nothing about WHAT IS IN IT. On 2026-09-17 a peer had
# staged a 740-line docs/rdr/rdr-212-*.md draft in the shared index; an accept
# commit ran `git add <two paths>` then a BARE `git commit`, which commits the
# whole index, so the peer's draft rode 0249b0c98 through this script to
# origin/develop. Every check above passed, correctly: the sha really was the
# caller's.
#
# So before pushing, every outbound commit's file set is audited against
# NX_PUSH_ALLOWED_PATHS via tests/e2e/lib/commit_scope_audit.sh, and a file
# outside it refuses the push. The variable is REQUIRED rather than optional
# because an audit with no allowlist passes everything, and a gate that
# skip-passes when its input is absent is the vacuous-gate class this repo
# already pays for elsewhere (nexus-moht0). On a refusal with the variable
# unset, the script PRINTS the exact line to paste, computed from the range --
# so the cost is reading a file list you should have read anyway, which is the
# step that did not happen in the incident.
#
# What this does NOT catch, stated because the gap is not obvious: a commit
# that names a pathspec it was entitled to name, but whose content came from
# another session's uncommitted edit of that same file. `git commit -- <path>`
# commits the WORKING TREE version of <path>, so on a co-edited file it
# quietly carries the other session's text (measured 2026-09-18). The path is
# in the allowlist, so this audit passes it. The commit-time guard is where
# that one has to be caught.
#
# Exit codes (each failure prints a PUSH_REFUSED_* line first):
#   0  PUSH_OK n=<count> tip=<sha>, or PUSH_NOOP when nothing is outbound
#      and nothing was vouched
#   2  PUSH_REFUSED_FOREIGN     the range holds commits nobody vouched for
#   3  PUSH_REFUSED_STALE_VOUCH a vouched commit is not in the range (already
#                               pushed, rebased away, or on another branch)
#   4  PUSH_REFUSED_DIVERGED    the remote branch is not an ancestor of the
#                               local one; rebase or merge first
#   5  PUSH_REFUSED_BAD_SHA     an argument does not resolve to a commit
#   6  PUSH_REFUSED_NO_BRANCH   the local or remote-tracking branch is missing
#   7  PUSH_REFUSED_SCOPE       an outbound commit touches a file outside
#                               NX_PUSH_ALLOWED_PATHS, or that variable is
#                               unset while the range is non-empty
#   8  PUSH_REFUSED_LOCK_HELD   lock/ci-develop-push is held by another
#                               claimant; the refusal names the holder and
#                               the lease expiry
#   9  PUSH_REFUSED_LOCK_UNREACHABLE
#                               the tuple space could not be reached to
#                               claim the lock, and NX_PUSH_SKIP_LOCK is
#                               unset
#  10  PUSH_REFUSED_LOCK_DEV_CHECKOUT_NX
#                               only a dev-checkout/venv `nx` is on PATH;
#                               the installed generation was not found, and
#                               NX_PUSH_SKIP_LOCK is unset
#  12  PUSH_REFUSED_SCRUB       the tip's tree or an outbound commit message
#                               carries a personal home path, tailnet hostname,
#                               chat link or session trailer, or the allowlist
#                               widens the remote's (scripts/scrub_check.py
#                               check --rev <tip> --base <remote branch>)
#  13  PUSH_REFUSED_DEVELOP_RED develop is red and this push is from neither the
#                               red's owner nor the pusher of one of its suspects
#                               (--red-fix '<reason>' pushes past it, on the record)
#  14  PUSH_REFUSED_<CHECK>    a check the outbound diff selects is red against the tip's tree, or a heavy leg has no
#                               proof (PUSH_REFUSED_FILE_SIZE, _CHANGELOG, _CHANGELOG_COVERAGE, PUSH_REFUSED_CONTEXT_BUDGET, PUSH_REFUSED_RUFF, _WIRE_LEDGER,
#                               _CLOUD_LEG, _PLUGIN_LEDGER, PUSH_REFUSED_PG_CLUSTER, _DOCS_READERS, _WRITE_SEAM), each with the command to reproduce it
#  15  PUSH_REFUSED_CHECK_GATE_ERROR
#                               the check gate could not run (no usable Python, a temp directory it could not make, a
#                               worktree it could not add); --skip-check-gate '<reason>' pushes past it, on the record
#  16  PUSH_REFUSED_STAGE0     --stage0 enforce, and stage 0 found a red or could not run (--skip-stage0 '<reason>' skips it, on the record)
# 129,130,143 PUSH_ABORTED_STAGE0
#                               stage 0 was stopped by a HUP, Ctrl-C or TERM: the push stops with that code, in report mode too; nothing was pushed
#  64  PUSH_REFUSED_USAGE      a flag is unknown, lacks its value, or flags that
#                               cannot combine were combined; nothing was fetched
#  11  PUSH_LOCK_RELEASE_FAILED a claim was taken (nx tuple in succeeded)
#                               but its claim id could not be parsed from
#                               the response -- the claim is left for its
#                               900s lease to self-expire, on the record

set -euo pipefail

_script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# `installed_nx_resolve` / `installed_nx_describe_scope`: the installed-nx walk
# and the endpoint label.
# shellcheck source=./lib/installed-nx.sh
source "$_script_dir/lib/installed-nx.sh"

# Claimant identity for the push lock (nexus-agctp): the active Claude
# session id, plus this host and this process's own pid, so a refusal
# names something a human can act on. The session id is the env half of
# nexus.session.resolve_session_id (NX_SESSION_ID, then
# CLAUDE_CODE_SESSION_ID), read here rather than by shelling out to it:
# this script's cwd is not always the nexus checkout (a detached worktree,
# or -- in the test suite below -- a throwaway fixture repo), so
# `uv run python -c "from nexus.session import ..."` would fail to resolve
# the package there. Every process Claude Code starts carries
# CLAUDE_CODE_SESSION_ID. RDR-253 Phase 2 retired the machine-wide
# ~/.config/nexus/current_session file this used to fall back to, which
# could name another session than the one pushing. A miss is "unknown",
# and the claimant says "(unresolved)" so a PUSH_REFUSED_LOCK_HELD naming
# it tells its reader no session was found.
_lock_session="${NX_SESSION_ID:-${CLAUDE_CODE_SESSION_ID:-}}"
_lock_session_source="env"
if [[ -z "$_lock_session" ]]; then
  _lock_session="unknown"
  _lock_session_source="unresolved"
fi
_lock_host="$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo unknown-host)"
if [[ "$_lock_session_source" == "env" ]]; then
  _lock_claimant="${_lock_session}@${_lock_host}#$$"
else
  _lock_claimant="${_lock_session}@${_lock_host}#$$ (${_lock_session_source})"
fi
_lock_subspace="lock/ci-develop-push"
_lock_resource="ci-develop-push"
# Set ONLY from this invocation's OWN successful `nx tuple in` claim (see
# the `_lock_claim_id=` assignment below, inside the lock-acquisition
# block) -- never from a peer's claim id. So the release below can only
# ever release a claim THIS process made; it cannot touch a lock another
# session holds, whether this invocation never claimed at all (stays
# empty) or was refused because a peer already held it (also stays
# empty, since the failed `in` branch never assigns it).
_lock_claim_id=""
# The installed `nx` this invocation uses for every lock call (resolved
# below, inside the lock-acquisition block, before the first `nx tuple`
# call -- see "Installed nx only" in the header). Declared here, empty,
# so the release trap below never trips `set -u` on an unset var when the
# lock was skipped entirely (NX_PUSH_SKIP_LOCK) and this never gets set.
_nx_bin=""
# "endpoint=... tenant=..." this invocation resolved the lock's tuple
# space against (see "Scope visibility" in the header) -- resolved once,
# alongside `_nx_bin`, and reused on every outcome line so two sessions
# with a still-crossed lock can be told apart by what each actually
# points at.
_lock_scope_desc=""

# Endpoint + tenant this invocation resolved (review finding 1): see
# installed_nx_describe_scope in scripts/lib/installed-nx.sh. A diagnostic
# label, never a gate.
_lock_describe_scope() {
  installed_nx_describe_scope "$@"
}

# Released on every exit path (success, any refusal, or a signal) so a
# claim taken right before `git push` never outlives this process. A safe
# no-op before the lock is ever claimed, since _lock_claim_id starts empty
# (including when the lock was skipped, or when nx-resolution or the
# reachability probe refused before any claim was attempted).
_record_tmp=""   # the push record's temp file while its write runs; the EXIT trap removes it if the script dies mid-write
_check_workdir=""   # the check gate's temp directory (the tip's tree lives under it); the EXIT trap removes it and its worktree entry
_check_cleanup() {
  [[ -n "$_check_workdir" && -d "$_check_workdir" ]] || return 0
  local tree gitdir
  for tree in "$_check_workdir"/pc-*/tree; do
    [[ -f "$tree/.git" ]] || continue
    gitdir="$(sed -n 's/^gitdir: //p' "$tree/.git" 2>/dev/null || true)"
    # The worktree entry this gate made, and only that one: `git worktree prune` would also drop a peer's missing one.
    if [[ -n "$gitdir" && "$gitdir" == */worktrees/* ]]; then rm -rf "$gitdir"; fi
  done
  rm -rf "$_check_workdir"
  _check_workdir=""
}
_release_push_lock() {
  [[ -n "$_record_tmp" ]] && rm -f "$_record_tmp" "$_record_tmp.superseded"
  _check_cleanup
  if [[ -n "$_lock_claim_id" ]]; then
    local out
    if ! out="$("$_nx_bin" tuple release "$_lock_claim_id" --claimant "$_lock_claimant" 2>&1)"; then
      echo "PUSH_LOCK_RELEASE_FAILED could not release $_lock_subspace claim $_lock_claim_id ($_lock_scope_desc): $out" >&2
      echo "Its 900s lease will expire on its own; no action needed unless a push is waiting right now." >&2
    else
      echo "PUSH_LOCK_RELEASED $_lock_subspace ($_lock_scope_desc) claimant=$_lock_claimant" >&2
    fi
  fi
}
trap _release_push_lock EXIT

# ── Command-line flags ───────────────────────────────────────────────────
# Each flag assigns the NX_PUSH_* variable it is the twin of, so everything
# below reads one variable and a flag wins over the environment by plain
# assignment. Parsed before the first remote call: a typo costs nothing.
_usage_refuse() {
  echo "PUSH_REFUSED_USAGE $*"
  echo "Flags: --source --remote --branch --allowed-paths --allowed-paths-from --allowed-paths-from-range[=<digest>] --skip-scope-audit --skip-lock --batch-minutes --tenant-check --skip-scrub --red-fix --proof --skip-<check> --ledger-report --stage0 --skip-stage0 --plan (see the header of $0)."
  exit 64
}
_vouch_args=()
_echo_flags=()          # flags worth repeating in a pasteable suggestion
_range_allowlist=0
_range_digest=""
_flag_allowed=""
_flag_allowed_given=0
_check_proofs=()        # --proof files, in order
_plan=0                 # --plan: print what the range needs, push nothing
# The check skips are set by their flags and by nothing else (no NX_PUSH_SKIP_<CHECK> twin: Sam's ruling asked for flags), so a
# same-named variable inherited from the environment is dropped before the flags are read.
for _skip_key in FILE_SIZE CHANGELOG CHANGELOG_COVERAGE CONTEXT_BUDGET RUFF WIRE_LEDGER CLOUD_LEG PLUGIN_LEDGER PG_CLUSTER DOCS_READERS WRITE_SEAM CHECK_GATE; do
  unset "_CHECK_SKIP_${_skip_key}"
done
# --ledger-report (RDR-258 Phase 4) is a flag and nothing else, for the same reason: a variable inherited from an earlier session
# must not put the changelog, changelog-coverage, cloud-leg and plugin-ledger checks in report mode.
unset _CHECK_LEDGER_REPORT
# --stage0 and --skip-stage0 are flags and nothing else, for the same reason.
unset _STAGE0_MODE _STAGE0_SKIP
while [[ $# -gt 0 ]]; do
  _arg="$1"
  case "$_arg" in
  --)
    shift
    _vouch_args+=("$@")
    break
    ;;
  --?*)
    _name="$_arg"
    _val=""
    _has_val=0
    if [[ "$_arg" == --*=* ]]; then
      _name="${_arg%%=*}"
      _val="${_arg#*=}"
      _has_val=1
    fi
    case "$_name" in
    --plan)
      (( ! _has_val )) || _usage_refuse "--plan takes no value, got '$_val'"
      _plan=1
      shift
      continue
      ;;
    --allowed-paths-from-range)
      if (( _has_val )); then
        [[ "$_val" =~ ^[0-9a-f]{12}$ ]] || _usage_refuse "$_name=<digest> takes the 12 hex digits the bare form printed, got '$_val'"
        _range_digest="$_val"
      fi
      _range_allowlist=1
      shift
      continue
      ;;
    --source | --remote | --branch | --allowed-paths | --allowed-paths-from \
      | --skip-scope-audit | --skip-lock | --batch-minutes | --tenant-check | --skip-scrub | --red-fix \
      | --proof | --skip-file-size | --skip-changelog | --skip-changelog-coverage | --skip-context-budget | --skip-ruff | --skip-wire-ledger | --skip-cloud-leg \
      | --skip-plugin-ledger | --skip-pg-cluster | --skip-docs-readers | --skip-write-seam | --skip-check-gate \
      | --ledger-report | --stage0 | --skip-stage0) ;;
    *) _usage_refuse "unknown flag $_name" ;;
    esac
    if (( _has_val )); then
      shift
    else
      [[ $# -ge 2 ]] || _usage_refuse "$_name needs a value"
      _val="$2"
      [[ "$_val" == --* ]] && _usage_refuse "$_name needs a value, got '$_val'"
      shift 2
    fi
    [[ -n "$_val" ]] || _usage_refuse "$_name needs a non-empty value"
    case "$_name" in
    --source) NX_PUSH_SOURCE="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --remote) NX_PUSH_REMOTE="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --branch) NX_PUSH_BRANCH="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --skip-lock) NX_PUSH_SKIP_LOCK="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --skip-scope-audit) NX_PUSH_SKIP_SCOPE_AUDIT="$_val" ;;
    --skip-scrub) NX_PUSH_SKIP_SCRUB="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --red-fix) NX_PUSH_RED_FIX="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --proof)
      [[ -r "$_val" && -f "$_val" ]] || _usage_refuse "--proof: cannot read file '$_val'"
      _check_proofs+=("$_val")
      _echo_flags+=("$_name" "$_val")
      ;;
    --skip-file-size | --skip-changelog | --skip-changelog-coverage | --skip-context-budget | --skip-ruff | --skip-wire-ledger | --skip-cloud-leg \
      | --skip-plugin-ledger | --skip-pg-cluster | --skip-docs-readers | --skip-write-seam | --skip-check-gate)
      _skip_key="${_name#--skip-}"
      _skip_key="$(printf '%s' "${_skip_key//-/_}" | tr '[:lower:]' '[:upper:]')"
      printf -v "_CHECK_SKIP_${_skip_key}" '%s' "$_val"
      ;;
    --ledger-report)
      [[ -n "${_val//[[:space:]]/}" ]] || _usage_refuse "--ledger-report needs a reason, not blank space: it goes on the push record"
      _CHECK_LEDGER_REPORT="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --stage0)
      [[ "$_val" == "report" || "$_val" == "enforce" ]] || _usage_refuse "--stage0 takes report or enforce, got '$_val'"
      _STAGE0_MODE="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --skip-stage0)
      [[ -n "${_val//[[:space:]]/}" ]] || _usage_refuse "--skip-stage0 needs a reason, not blank space: it goes on the push record"
      _STAGE0_SKIP="$_val"; _echo_flags+=("$_name" "$_val") ;;
    --batch-minutes) NX_PUSH_BATCH_MINUTES="$_val" ;;
    --tenant-check)
      [[ "$_val" == "0" || "$_val" == "1" ]] || _usage_refuse "--tenant-check takes 0 or 1, got '$_val'"
      NX_PUSH_TENANT_CHECK="$_val"
      ;;
    --allowed-paths)
      _flag_allowed+="${_flag_allowed:+ }$_val"
      _flag_allowed_given=1
      ;;
    --allowed-paths-from)
      [[ -r "$_val" && -f "$_val" ]] || _usage_refuse "--allowed-paths-from: cannot read file '$_val'"
      _from_text="$(tr '\r\n' '  ' < "$_val")"
      [[ -n "${_from_text//[[:space:]]/}" ]] || _usage_refuse "--allowed-paths-from: '$_val' lists no paths"
      _flag_allowed+="${_flag_allowed:+ }$_from_text"
      _flag_allowed_given=1
      ;;
    esac
    ;;
  *)
    _vouch_args+=("$_arg")
    shift
    ;;
  esac
done
if (( _plan )) && [[ ${#_vouch_args[@]} -gt 0 ]]; then
  _usage_refuse "--plan takes no shas: it plans the remote branch..HEAD (or the --source you give)"
fi
if (( _range_allowlist && _flag_allowed_given )); then
  _usage_refuse "--allowed-paths-from-range cannot be combined with --allowed-paths or --allowed-paths-from"
fi
if (( _flag_allowed_given || _range_allowlist )) && [[ -n "${NX_PUSH_ALLOWED_PATHS:-}" ]]; then
  echo "PUSH_NOTE the allowlist flag wins: the NX_PUSH_ALLOWED_PATHS environment value is ignored." >&2
fi
(( _flag_allowed_given )) && NX_PUSH_ALLOWED_PATHS="$_flag_allowed"
set -- "${_vouch_args[@]+"${_vouch_args[@]}"}"
# The flags to repeat in a pasteable line: only the ones that change which
# push this is, never an allowlist or a skip reason.
_echo_flag_text=""
if [[ ${#_echo_flags[@]} -gt 0 ]]; then
  _echo_flag_text="$(printf '%q ' "${_echo_flags[@]}")"
fi

remote="${NX_PUSH_REMOTE:-origin}"
branch="${NX_PUSH_BRANCH:-develop}"
# --plan plans what is checked out (HEAD), the case it is for: a session's own worktree. A push reads the local branch unless told otherwise.
if (( _plan )); then source="${NX_PUSH_SOURCE:-HEAD}"; else source="${NX_PUSH_SOURCE:-refs/heads/$branch}"; fi
# The command a refusal names to see what THIS push needs: --plan with this push's own source, remote and branch (the plan's defaults are
# HEAD, origin and develop, so only a value that differs is spelled out).
_plan_command="scripts/git-push-develop.sh"
[[ "$source" == "HEAD" ]] || _plan_command+=" --source $(printf '%q' "$source")"
[[ "$remote" == "origin" ]] || _plan_command+=" --remote $(printf '%q' "$remote")"
[[ "$branch" == "develop" ]] || _plan_command+=" --branch $(printf '%q' "$branch")"
_plan_command+=" --plan"

git rev-parse --show-toplevel >/dev/null

git fetch -q "$remote"

# Resolve the tip ONCE. Everything below (ancestry, range, push) uses this
# sha, never the moving ref, so a peer commit landing on the branch between
# the range read and the push cannot ride it.
if ! tip="$(git rev-parse -q --verify "$source^{commit}")"; then
  echo "PUSH_REFUSED_NO_BRANCH source $source does not resolve to a commit"
  exit 6
fi
if ! git rev-parse -q --verify "refs/remotes/$remote/$branch^{commit}" >/dev/null; then
  echo "PUSH_REFUSED_NO_BRANCH $remote/$branch does not exist after fetch"
  exit 6
fi

if ! git merge-base --is-ancestor "refs/remotes/$remote/$branch" "$tip"; then
  echo "PUSH_REFUSED_DIVERGED $remote/$branch is not an ancestor of $source; rebase or merge first"
  exit 4
fi

range=()
while IFS= read -r sha; do
  [[ -n "$sha" ]] && range+=("$sha")
done < <(git rev-list "refs/remotes/$remote/$branch..$tip")

vouched=()
# --plan vouches for the whole range: it pushes nothing, so the foreign and stale refusals have nothing to guard.
if (( _plan )); then vouched=("${range[@]+"${range[@]}"}"); fi
for arg in "$@"; do
  if ! full="$(git rev-parse -q --verify "$arg^{commit}")"; then
    echo "PUSH_REFUSED_BAD_SHA $arg does not resolve to a commit"
    exit 5
  fi
  vouched+=("$full")
  # A merge's non-first parents: what it merges in is covered by vouching it.
  while IFS= read -r parent; do
    [[ -z "$parent" ]] && continue
    while IFS= read -r merged; do
      [[ -n "$merged" ]] && vouched+=("$merged")
    done < <(git rev-list "$parent" "^refs/remotes/$remote/$branch")
  done < <(git rev-list --parents -n 1 "$full" | cut -d' ' -f3-  | tr ' ' '\n')
done

if [[ ${#range[@]} -eq 0 && ${#vouched[@]} -eq 0 ]]; then
  echo "PUSH_NOOP $source is already at $remote/$branch"
  exit 0
fi

contains() {
  local needle="$1"; shift
  local x
  for x in "$@"; do [[ "$x" == "$needle" ]] && return 0; done
  return 1
}

foreign=()
for sha in "${range[@]+"${range[@]}"}"; do
  contains "$sha" "${vouched[@]+"${vouched[@]}"}" || foreign+=("$sha")
done
stale=()
for sha in "${vouched[@]+"${vouched[@]}"}"; do
  contains "$sha" "${range[@]+"${range[@]}"}" || stale+=("$sha")
done

if [[ ${#foreign[@]} -gt 0 ]]; then
  echo "PUSH_REFUSED_FOREIGN ${#foreign[@]} of ${#range[@]} outbound commit(s) on $source are not vouched:"
  for sha in "${foreign[@]}"; do
    git log -1 --format='  %h %an %s' "$sha"
  done
  echo "Vouch only for commits this session made. A peer's commit is theirs to push; do not add its sha to unblock yourself."
  exit 2
fi

if [[ ${#stale[@]} -gt 0 ]]; then
  echo "PUSH_REFUSED_STALE_VOUCH ${#stale[@]} vouched commit(s) are not in $remote/$branch..$source:"
  for sha in "${stale[@]}"; do
    git log -1 --format='  %h %s' "$sha"
  done
  echo "Re-read the range: the commit was already pushed, rebased away, or is on another branch."
  exit 3
fi

# ── Stage 0 (nexus-zzbtl.1) ──────────────────────────────────────────────
# See "Stage 0" in the header. Placed before the scope audit, the scrub gate, the hold and the lock: the cheap checks come first and all of
# their reds are listed once. Report mode (the default) never stops the push; --stage0 enforce refuses a red (exit 16). The Python helpers
# and the two record arrays below are shared with the check gate further down.
# It also runs on the print-only first step of --allowed-paths-from-range (exit 7, nothing pushed), on purpose: the pusher gets the report
# while reading the file list, and the second step (the push) reuses the greens from the hand-over file instead of running them again.
_check_skip_records=()   # "check=reason" for each check overridden by name, and "<leg>-carried=<text>" for a carried proof; the push record carries them
_check_proof_records=()  # "leg=tree12,started,seconds,host" for each proof accepted; the push record carries them
_check_python_ok() {
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}
_check_python_find() {
  local cand top common
  if [[ -n "${NX_PUSH_CHECK_PYTHON:-}" ]]; then
    _check_python_ok "$NX_PUSH_CHECK_PYTHON" && { printf '%s' "$NX_PUSH_CHECK_PYTHON"; return 0; }
    return 1
  fi
  top="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  # A linked worktree has no .venv of its own: the primary checkout's serves (the check gate's pytest_python does the same), and a
  # python3.x with no pyvenv.cfg would give the detached meta-tests job no environment to run in.
  common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"
  for cand in "${top:+$top/.venv/bin/python}" "${common:+${common%/.git}/.venv/bin/python}" python3.13 python3.12 python3.11 python3; do
    [[ -n "$cand" ]] || continue
    if [[ "$cand" == */* ]]; then [[ -x "$cand" ]] || continue; else command -v "$cand" >/dev/null 2>&1 || continue; fi
    _check_python_ok "$cand" && { printf '%s' "$cand"; return 0; }
  done
  return 1
}
# ── --plan ────────────────────────────────────────────────────────────────
# Print what the outbound range needs (scripts/_push_check_plan.py, through push_check_gate.py --plan) and stop: before stage 0, the scope
# audit, the scrub gate, the hold and the lock, none of which a plan needs. Nothing is pushed, recorded or run; the exit is the gate's (0).
if (( _plan )); then
  if [[ "$branch" != "develop" ]]; then
    echo "PUSH_PLAN $branch is not develop: the check gate runs on develop pushes only"
    exit 0
  fi
  _plan_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  _check_py="$(_check_python_find || true)"
  if [[ ! -f "$_script_dir/push_check_gate.py" || -z "$_plan_root" || -z "$_check_py" ]]; then
    echo "PUSH_PLAN cannot plan: no scripts/push_check_gate.py beside this script, no checkout, or no Python 3.11 or newer (NX_PUSH_CHECK_PYTHON)"
    exit 15
  fi
  _check_workdir="$(mktemp -d "${TMPDIR:-/tmp}/push-check-gate.XXXXXX" 2>/dev/null || true)"
  [[ -n "$_check_workdir" && -d "$_check_workdir" ]] || { _check_workdir=""; echo "PUSH_PLAN cannot plan: no temp directory (TMPDIR=${TMPDIR:-/tmp})"; exit 15; }
  _plan_prefix="scripts/git-push-develop.sh ${_echo_flag_text}"
  [[ " ${_echo_flags[*]-} " == *" --source "* ]] || _plan_prefix+="--source $source "
  _plan_prefix+="--allowed-paths-from-range"
  _plan_code=0
  "$_check_py" "$_script_dir/push_check_gate.py" --plan --repo "$_plan_root" --base "refs/remotes/$remote/$branch" --tip "$tip" \
    --workdir "$_check_workdir" --python "$_check_py" --repush-prefix "$_plan_prefix" \
    --repush-suffix "$(git rev-list --reverse "refs/remotes/$remote/$branch..$tip" | tr '\n' ' ' | sed 's/ $//')" || _plan_code=$?
  exit "$_plan_code"
fi

_stage0_results=""   # the hand-over file stage 0 wrote for this tree; the check gate skips the light legs it holds green
_s0_py=""; _s0_root=""   # the interpreter and checkout stage 0 ran with (the meta-tests job is launched with them after PUSH_OK)
_s0_launch_tip=""; _s0_launch_tree=""; _s0_launch_base=""   # what stage 0 deferred: the commit, its tree and the base to judge it against
if [[ "$branch" == "develop" ]]; then
  _s0_mode="${_STAGE0_MODE:-report}"
  _s0_code=0
  _s0_why=""
  if [[ -n "${_STAGE0_SKIP:-}" ]]; then
    echo "PUSH_STAGE0_SKIPPED reason=${_STAGE0_SKIP}" >&2
    _check_skip_records+=("stage0=${_STAGE0_SKIP}")
  elif ! git cat-file -e "refs/remotes/$remote/$branch:scripts/stage0_checks.py" 2>/dev/null; then
    echo "PUSH_STAGE0_SKIPPED reason=stage 0 is not armed here: $remote/$branch has no scripts/stage0_checks.py" >&2
  else
    _s0_py="$(_check_python_find || true)"
    _s0_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ ! -f "$_script_dir/stage0_checks.py" ]]; then
      _s0_code=127; _s0_why="$_script_dir/stage0_checks.py is missing from this checkout"
    elif [[ -z "$_s0_py" || -z "$_s0_root" ]]; then
      _s0_code=127; _s0_why="no Python 3.11 or newer, or no checkout to read"
    elif ! _check_workdir="$(mktemp -d "${TMPDIR:-/tmp}/push-check-gate.XXXXXX" 2>/dev/null)" || [[ ! -d "$_check_workdir" ]]; then
      _check_workdir=""; _s0_code=127; _s0_why="no temp directory (TMPDIR=${TMPDIR:-/tmp})"
    else
      # set -e: a failed rev-parse must not end the push here; with no tree id there is no hand-over file and stage 0 still runs.
      _s0_tree="$(git rev-parse "$tip^{tree}" 2>/dev/null || true)"
      [[ -z "$_s0_tree" ]] || _stage0_results="${TMPDIR:-/tmp}/nx-stage0-$(id -u 2>/dev/null || echo 0)/${_s0_tree}.json"
      _s0_args=(--repo "$_s0_root" --base "refs/remotes/$remote/$branch" --tip "$tip" --workdir "$_check_workdir" --python "$_s0_py")
      [[ -z "$_stage0_results" ]] || _s0_args+=(--handover "$_stage0_results" --reuse-green)
      [[ "$_s0_mode" != "enforce" ]] || _s0_args+=(--enforce)
      # The meta-tests do not run in the push. Stage 0 runs their selection on the tip's tree and leaves the tip, tree and base to judge in the
      # note file; the detached job is started below, after PUSH_OK, so a refused push, the print-only first step and a Ctrl-C start none.
      _s0_note="$_check_workdir/meta-launch.txt"
      _s0_args+=(--meta-background --launch-note "$_s0_note")
      "$_s0_py" "$_script_dir/stage0_checks.py" "${_s0_args[@]}" >&2 || _s0_code=$?
      if [[ -f "$_s0_note" ]]; then
        _s0_launch_tip="$(sed -n '/^tip=/{s/^tip=//p;q;}' "$_s0_note" 2>/dev/null)" || _s0_launch_tip=""
        _s0_launch_tree="$(sed -n '/^tree=/{s/^tree=//p;q;}' "$_s0_note" 2>/dev/null)" || _s0_launch_tree=""
        _s0_launch_base="$(sed -n '/^base=/{s/^base=//p;q;}' "$_s0_note" 2>/dev/null)" || _s0_launch_base=""
      fi
      _check_cleanup
    fi
    if (( _s0_code == 129 || _s0_code == 130 || _s0_code == 143 )); then
      # Stage 0 exits 128 + the signal when a HUP, Ctrl-C or TERM stopped it. That is the pusher stopping the push, not stage 0 failing to run:
      # report mode must not go on to the lock and the push (it did while stage 0 exited 2 on a Ctrl-C).
      echo "PUSH_ABORTED_STAGE0 stage 0 was stopped by a signal (exit $_s0_code); nothing was pushed." >&2
      exit "$_s0_code"
    fi
    if (( _s0_code != 0 )); then
      if [[ "$_s0_mode" == "enforce" ]]; then
        if (( _s0_code == 1 )); then
          echo "PUSH_REFUSED_STAGE0 stage 0 found a red and --stage0 enforce refuses on one (the report is above)."
        else
          echo "PUSH_REFUSED_STAGE0 stage 0 could not run to a verdict (exit $_s0_code${_s0_why:+: $_s0_why})."
        fi
        echo "  override, on the record: --skip-stage0 '<reason>' (or drop --stage0 enforce for report mode)"
        exit 16
      fi
      echo "PUSH_STAGE0_UNCHECKED stage 0 did not run to a verdict (exit $_s0_code${_s0_why:+: $_s0_why}); report mode, so the push goes on" >&2
    fi
  fi
fi

# True when the allowlist matches every file, so the audit would prove
# nothing. `commit_scope_audit.sh` matches with `case "$file" in $spec)`, so
# a bare `*` allows everything -- which satisfies a REQUIRED variable while
# producing the identical vacuous pass the requirement exists to prevent, and
# unlike NX_PUSH_SKIP_SCOPE_AUDIT it leaves no trace saying so. Refusing it
# and naming the skip keeps exactly one escape, and keeps it visible.
_wildcard_allowlist() {
  # `read -ra`, NOT `for spec in $1`: an unquoted expansion of a value that
  # IS a glob expands it against the cwd, so `*` would arrive as the local
  # file list and never match the case below. That is the same defect this
  # script already fixed once for NX_PUSH_ALLOWED_PATHS, reintroduced in the
  # check written to catch its abuse (measured 2026-09-18).
  # Same newline fold as the audit call site below: `read` stops at the
  # first newline, so a multi-line allowlist whose wildcard sits on a later
  # line would slip past this check entirely. Both readers must see the same
  # value or the check guards a different string from the one that is used.
  local -a specs=()
  read -r -a specs <<< "$(printf '%s' "$1" | tr '\n' ' ')"
  local spec
  for spec in "${specs[@]+"${specs[@]}"}"; do
    case "$spec" in
    "*" | "**" | "." | "./" | "/" | "*/*") return 0 ;;
    esac
  done
  return 1
}

# Per-commit file union for the outbound range.
#
# `git diff-tree` accepts at most TWO tree-ish arguments; anything after the
# second is read as a PATH FILTER, not a further commit. Passing the whole
# range in one call was silently wrong and got worse with size: measured
# 2026-09-18 against a three-commit fixture, one sha printed its own file,
# two shas printed the DIFF BETWEEN them (dropping the first commit's file),
# and three shas printed NOTHING. This repo batches related work into one
# push by convention, so the common case was the empty one -- and the empty
# case handed the caller a pasteable `NX_PUSH_ALLOWED_PATHS=''`, hiding a
# foreign file from the exact review step this refusal exists to force.
_outbound_files() {
  local sha
  for sha in "${range[@]}"; do
    git -c core.quotePath=false diff-tree --no-commit-id --name-only -r --root "$sha"
  done | LC_ALL=C sort -u
}

# First 12 hex of the sha256 of stdin. shasum on macOS, sha256sum elsewhere.
_digest12() {
  local out
  if command -v sha256sum >/dev/null 2>&1; then
    out="$(sha256sum)"
  else
    out="$(shasum -a 256)"
  fi
  printf '%s' "${out:0:12}"
}

# ── Scope audit (nexus-bbriq) ────────────────────────────────────────────
# Runs after the vouch checks, so its output is about commits already
# confirmed to be the caller's, and before the push, so a refusal costs
# nothing.
# Resolved from THIS SCRIPT's own location, never from the pushed repo's
# toplevel: the audit is this repo's sibling tool, and keying it on the
# working tree would look correct in the primary checkout (where they
# coincide) and break anywhere else.
audit="$_script_dir/../tests/e2e/lib/commit_scope_audit.sh"

# --allowed-paths-from-range: the two-step confirm. The list comes from the
# same per-commit diff-tree call the audit uses (a rename lists BOTH paths; a
# `git log --name-only` list collapses it to the new one and the audit then
# refuses the old). The digest binds the confirming call to the list the
# caller was shown: a file added to a commit between the two steps changes it.
# The array is filled here, not word-split from a string, so a path with a
# space in it reaches the audit whole. Not computed when the audit is skipped.
_allowed_paths=()
_vouch_text="$*"   # a function's own $* is its arguments, not the script's
_range_show() {
  {
    echo "PUSH_REFUSED_SCOPE $1"
    echo "n=${#_allowed_paths[@]} files touched by $remote/$branch..$source (digest $_range_have):"
    printf '    %s\n' "${_allowed_paths[@]}"
    _merges="$(git rev-list --merges --count "$remote/$branch..$source" 2>/dev/null || echo 0)"
    if [[ "$_merges" != "0" ]]; then
      echo
      echo "WARNING: $_merges merge commit(s) in the range: the list above does not show what a merge"
      echo "itself changes (a conflict resolution or a file only the merge adds). Read those with"
      echo "    git show --first-parent -m --stat <merge-sha>"
    fi
    echo
    echo "Read the list. If it is exactly what you meant to push, confirm it:"
    echo
    echo "    $0 ${_echo_flag_text}--allowed-paths-from-range=$_range_have $_vouch_text"
    echo
    echo "The audit cannot catch a file that is in your commit by mistake (nexus-bbriq): the list"
    echo "is derived from your commits, so your read of it is the check."
    echo
    echo "Before the confirmed push: what the check gate will ask for (proofs, with their commands), without running it:"
    echo
    echo "    $_plan_command"
  }
  exit 7
}
if (( _range_allowlist )) && [[ -z "${NX_PUSH_SKIP_SCOPE_AUDIT:-}" ]]; then
  while IFS= read -r _p; do
    [[ -n "$_p" ]] && _allowed_paths+=("$_p")
  done < <(_outbound_files)
  if [[ ${#_allowed_paths[@]} -eq 0 ]]; then
    echo "PUSH_REFUSED_SCOPE --allowed-paths-from-range found no files in $remote/$branch..$source (merge commits only?); there is nothing to allowlist."
    echo "Name the files with --allowed-paths, or skip on the record with --skip-scope-audit '<reason>'."
    exit 7
  fi
  _range_have="$(printf '%s\n' "${_allowed_paths[@]}" | _digest12)"
  if [[ -z "$_range_digest" ]]; then
    _range_show "--allowed-paths-from-range prints the list first; nothing was pushed."
  elif [[ "$_range_digest" != "$_range_have" ]]; then
    _range_show "the digest $_range_digest does not match the outbound range (a commit changed, or the range moved, since you read the list); nothing was pushed."
  fi
  echo "PUSH_SCOPE_CONFIRMED_RANGE n=${#_allowed_paths[@]} digest=$_range_have (the allowlist was the printed range list, confirmed by digest; not hand-scoped)"
fi

if [[ -n "${NX_PUSH_SKIP_SCOPE_AUDIT:-}" ]]; then
  # stderr, not stdout: stdout is the machine-readable contract. Still
  # visible to a human, which is the whole point of naming the skip.
  echo "PUSH_SCOPE_AUDIT_SKIPPED reason=${NX_PUSH_SKIP_SCOPE_AUDIT}" >&2
elif [[ ! -r "$audit" ]]; then
  # Not a silent pass: the audit is part of the gate, so its absence is
  # reported and refused rather than shrugged off.
  echo "PUSH_REFUSED_SCOPE the scope audit is missing or unreadable: $audit"
  echo "Restore it, or pass --skip-scope-audit '<reason>' (env NX_PUSH_SKIP_SCOPE_AUDIT) to proceed on the record."
  exit 7
elif (( ! _range_allowlist )) && [[ -z "${NX_PUSH_ALLOWED_PATHS:-}" ]]; then
  echo "PUSH_REFUSED_SCOPE no allowlist (--allowed-paths, NX_PUSH_ALLOWED_PATHS) and ${#range[@]} commit(s) are outbound."
  echo "Vouching is by sha: it proves you MADE the commit, not what is IN it (nexus-bbriq)."
  echo "These are the files the outbound commits touch. Read them, then re-run with:"
  echo
  _outbound_files | sed 's/^/    /'
  echo
  # The suggestion is ALWAYS the literal file list, never coarsened to
  # directory prefixes. An earlier version coarsened past 8 files "so a
  # prefix list you keep in your shell covers most pushes" -- which handed
  # the caller a ready-to-paste `docs/rdr/` allowlist that passes the very
  # foreign file this audit exists to catch, collapsing the commit-time and
  # push-time layers into one correlated failure from a single habit. A long
  # list is not a usability problem to smooth over; it is the signal that the
  # push is too broad to eyeball.
  files="$(_outbound_files)"
  suggestion="$(printf '%s\n' "$files" | tr '\n' ' ')"
  echo "    $0 ${_echo_flag_text}--allowed-paths '${suggestion% }' $*"
  echo
  echo "Or take the list as is: this prints it with a digest, and you confirm with that digest:"
  echo
  echo "    $0 ${_echo_flag_text}--allowed-paths-from-range $*"
  exit 7
# The env allowlist is split with `read -ra`, WITHOUT glob-expanding, which an
# unquoted ${NX_PUSH_ALLOWED_PATHS} would do: a pathspec like `docs/*` or `*` is a
# pattern the AUDIT must receive verbatim, and letting this shell expand it
# against the cwd first would silently narrow the allowlist to whatever
# happens to exist here.
#
# Newlines are folded to spaces first because `read` stops at the FIRST one.
# A caller pasting a multi-line list got an allowlist of its first entry and
# a FOREIGN FILE(S) DETECTED verdict naming the other five -- their own
# files, in their own commit. It fails closed, so nothing unsafe shipped,
# but "you are smuggling files" is a bad way to say "your variable had a
# newline in it", and it cost a peer session a cycle (nexus-01, 2026-09-19).
# Folding is not a widening: a newline is a separator here either way, and
# treating it as one can only ever ADD entries the caller wrote down.
elif (( ! _range_allowlist )) && _wildcard_allowlist "${NX_PUSH_ALLOWED_PATHS}"; then
  echo "PUSH_REFUSED_SCOPE the allowlist '${NX_PUSH_ALLOWED_PATHS}' matches every file."
  echo "An allowlist that audits nothing satisfies the letter of this gate and produces a clean"
  echo "PUSH_OK, indistinguishable afterwards from a genuinely scoped push. The named skip is the"
  echo "honest way to say the same thing, and it says so out loud:"
  echo
  echo "    $0 ${_echo_flag_text}--skip-scope-audit '<reason>' $*"
  exit 7
elif { (( _range_allowlist )) || read -r -a _allowed_paths <<< "$(printf '%s' "${NX_PUSH_ALLOWED_PATHS}" | tr '\n' ' ')"; } &&
     ! _audit_out="$(bash "$audit" "refs/remotes/$remote/$branch..$tip" "${_allowed_paths[@]}" 2>&1)"; then
  # The audit's per-commit listing is captured, not streamed: this script's
  # stdout is a machine-readable contract (PUSH_OK n=<n> tip=<sha>) that
  # callers and tests parse, so a clean audit must add nothing to it.
  printf '%s\n' "$_audit_out"
  echo "PUSH_REFUSED_SCOPE an outbound commit touches a file outside the allowlist (see above)."
  echo "A foreign file in your commit is the nexus-bbriq class: a peer's staged work swept in by a"
  echo "whole-index commit. Do not widen the allowlist to unblock yourself — check what you committed."
  exit 7
fi

# ── Scrub gate (nexus-3ceda.7) ───────────────────────────────────────────
# Sam ruled the repo stays scrubbed (ask nexus-scrubbed, 2026-11-09): no
# personal home path, tailnet hostname, chat link or session trailer in a
# committed file beyond what tests/fixtures/scrub-allowlist.txt grandfathers.
# The check reads the TIP's files and allowlist (--rev), not the working
# tree, so a dirty checkout neither hides nor invents a hit; with --base it
# also scans the outbound commit messages and refuses an allowlist that
# widens the remote branch's. CI's lint bucket and docs lane run the file
# check; this catches it before the push, and sub-second, so it runs before
# the tenant hint. A checkout without the script (an older branch) or a host
# without python3 skips it with a PUSH_SCRUB_SKIPPED line on stderr.
# --skip-scrub '<reason>' (env NX_PUSH_SKIP_SCRUB) pushes past it, on the record.
_scrub_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
if [[ -n "${NX_PUSH_SKIP_SCRUB:-}" ]]; then
  echo "PUSH_SCRUB_SKIPPED reason=${NX_PUSH_SKIP_SCRUB}" >&2
elif [[ -z "$_scrub_root" || ! -f "$_scrub_root/scripts/scrub_check.py" ]]; then
  echo "PUSH_SCRUB_SKIPPED reason=no scripts/scrub_check.py in this checkout" >&2
elif ! command -v python3 >/dev/null 2>&1; then
  echo "PUSH_SCRUB_SKIPPED reason=no python3 on PATH" >&2
elif ! _scrub_out="$(python3 "$_scrub_root/scripts/scrub_check.py" --root "$_scrub_root" check \
      --rev "$tip" --base "refs/remotes/$remote/$branch" 2>&1)"; then
  printf '%s\n' "$_scrub_out"
  echo "PUSH_REFUSED_SCRUB the tip $tip's tree, its outbound commit messages or its allowlist carry a personal path,"
  echo "hostname, chat link or session trailer (see above). Use a placeholder (/Users/you/..., ~, <host>); a"
  echo "legitimate one: python3 scripts/scrub_check.py update-exceptions --allow-raise, then push with"
  echo "--skip-scrub '<reason>'."
  exit 12
fi

# ── Tenant ceiling hint (nexus-g37hn) ───────────────────────────────────
# Develop went red twice on 2026-10-21/22 on pytest-gate's storage-touch fan-in
# because a pushed test minted a tenant over tests/storage_touch_ceiling.toml
# (tolerance 0). When the pushed range changes a test module and the tip is the
# checkout's HEAD, scripts/tenant_delta.py counts the tests that mint a tenant
# at the tip and at the remote branch and prints the difference as
# PUSH_TENANT_HINT lines on stderr. A hint, never a refusal: the count has a 30 s
# budget, and a count it could not take (over budget, or a module the merge base
# cannot collect) prints a "WARNING:" line and the push goes on.
# NX_PUSH_TENANT_CHECK=0 skips it.
_tenant_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
# The changed names are captured first, not piped to `grep -q`: under pipefail a
# grep that exits on its first match SIGPIPEs git diff and reads as no match.
_tenant_changed="$(git diff --name-only "refs/remotes/$remote/$branch" "$tip" -- tests 2>/dev/null || true)"
if [[ "${NX_PUSH_TENANT_CHECK:-1}" != "0" && -n "$_tenant_root" && -f "$_tenant_root/scripts/tenant_delta.py" ]] \
   && [[ "$tip" == "$(git rev-parse -q --verify HEAD 2>/dev/null || true)" ]] \
   && [[ "$_tenant_changed" == *.py* ]] \
   && command -v uv >/dev/null 2>&1; then
  _tenant_out="$(cd "$_tenant_root" && uv run --no-sync --quiet python scripts/tenant_delta.py \
        --base "refs/remotes/$remote/$branch" --quiet-if-zero --budget-s 30 2>&1 || true)"
  if [[ -n "$_tenant_out" ]]; then
    while IFS= read -r _tenant_line; do
      echo "PUSH_TENANT_HINT ${_tenant_line:0:400}" >&2
    done <<<"$_tenant_out"
  fi
fi

# ── Hold your pushes (RDR-252, nexus-igea9) ─────────────────────────────
# While a develop red is open, only its owner and the pusher of one of its suspects push to develop: anyone
# else's push lands inside the red's window and hides or confuses its cause (24 pushes landed inside 13 red
# windows in the 2026-11-22 audit; the owner's "Hold your pushes" line was display only). `nx ci check-hold`
# holds the logic (so any repo's push script can call it; this script is its first caller and passes the board
# base, nexus-<branch>, explicitly): it reads the open red on board/ci/nexus-develop--owner and the suspects'
# push records. A refusal is PUSH_REFUSED_DEVELOP_RED on stdout and exit 13, which this script passes on.
# --red-fix '<reason>' (env NX_PUSH_RED_FIX) pushes past it, on the record: the command prints one
# PUSH_RED_FIX_APPLIED line (PUSH_RED_FIX_UNNEEDED when nothing held the push), and this script passes the
# reason to `nx ci record-push`, which writes it into the push record body. After a refusal, _red_superseded_check asks this
# checkout's nexus.ci_red_superseded whether the red's failed jobs have since passed (on a later push, or on a commit before the
# red's tip on the red's own line of develop, for a failure carried into it); if so the push goes on
# (PUSH_RED_SUPERSEDED, no --red-fix), and the lift goes into the push record as a red-superseded skip. A check that cannot be made (no installed nx, a read that failed, an nx that has no such
# command or crashes, or one past NX_PUSH_GATE_TIMEOUT_S, default 20 s) is one PUSH_GATE_UNCHECKED line on
# stderr and the push goes on: the gate holds a push for a red it can name, not for its own fault.
# Develop only.
# _bounded SECONDS OUTFILE CMD...: run CMD with its output in OUTFILE; its exit code, or 124 once it has
# run SECONDS (TERM, then KILL a second later). macOS ships no timeout(1).
_bounded() {
  local limit="$1" outfile="$2" pid ticks=0
  shift 2
  "$@" >"$outfile" 2>&1 &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if (( ticks >= limit * 10 )); then
      kill -TERM "$pid" 2>/dev/null || true
      sleep 1
      kill -KILL "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
      return 124
    fi
    sleep 0.1
    ticks=$(( ticks + 1 ))
  done
  wait "$pid"
}

# _red_superseded_check: after a refusal, ask this checkout's own nexus.ci_red_superseded (the installed nx keeps the identity
# checks and the override) whether the red's failed jobs have since rerun green on a later develop commit, up to the one this
# push goes onto (--onto; a commit before the red's tip counts for a failure carried into it) or on a push after the red's tip (directive: T2
# nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16). Sets _superseded_line to its one PUSH_RED_SUPERSEDED line and
# _superseded_tip to the red's tip; anything else (no Python or source, a crash, a timeout, no marker, a bad line) leaves them
# empty and the refusal stands. Its reasons go to stderr.
_superseded_line=""
_superseded_tip=""
_red_superseded_check() {
  local src py out rc=0 line="" last
  _superseded_line=""
  _superseded_tip=""
  [[ "${NX_PUSH_SUPERSEDED_CHECK:-1}" != "0" ]] || return 0   # NX_PUSH_SUPERSEDED_CHECK=0: not asked (a test never reads a live board)
  src="$_script_dir/../src"
  if [[ ! -f "$src/nexus/ci_red_superseded.py" ]]; then
    echo "PUSH_GATE_UNCHECKED $src/nexus/ci_red_superseded.py is missing from this checkout; the superseded-red check was not made" >&2
    return 0
  fi
  py="$(_check_python_find || true)"
  if [[ -z "$py" ]]; then
    echo "PUSH_GATE_UNCHECKED no Python 3.11 or newer for the superseded-red check; it was not made" >&2
    return 0
  fi
  out="$_gate_file.superseded"   # beside the gate's temp file, which the EXIT trap removes with it
  # PYTHONPATH puts this checkout's src ahead of any editable install, and PYTHONSAFEPATH keeps the working directory off
  # sys.path, so the code that runs is the code beside this script, whatever the caller's PYTHONPATH or directory holds.
  _bounded "$_gate_limit" "$out" env "PYTHONPATH=$src${PYTHONPATH:+:$PYTHONPATH}" PYTHONSAFEPATH=1 "$py" -m nexus.ci_red_superseded \
    --base "nexus-$branch" --onto "$(git rev-parse -q --verify "refs/remotes/$remote/$branch^{commit}")" \
    --budget-s "$(( _gate_limit > 7 ? _gate_limit - 6 : 1 ))" || rc=$?
  if (( rc == 124 )); then
    echo "PUSH_GATE_UNCHECKED the superseded-red check ran past ${_gate_limit}s and was stopped; the refusal stands" >&2
  else
    if (( rc == 0 )); then
      line="$(grep -m1 '^PUSH_RED_SUPERSEDED ' "$out" || true)"
      if [[ "$line" =~ ^PUSH_RED_SUPERSEDED\ ([0-9a-f]{40})\ by\ ([0-9a-f]{40})\ jobs=(.+)$ ]]; then
        _superseded_line="$line"
        _superseded_tip="${BASH_REMATCH[1]}"
        # The push record carries the lift (as it carries --red-fix), so it can be read after the board's rows expire.
        _check_skip_records+=("red-superseded=${BASH_REMATCH[1]:0:12} by ${BASH_REMATCH[2]:0:12} jobs=${BASH_REMATCH[3]}")
      else
        line=""
      fi
    fi
    while IFS= read -r last; do
      [[ -n "${last//[[:space:]]/}" && "$last" != "$line" ]] || continue
      echo "$last" >&2
    done < "$out"
  fi
  rm -f "$out"
  return 0
}

_red_fix_escape=""   # the --red-fix reason once the hold was actually overridden; the push record carries it (Sam, 2026-11-22)
_release_ci_report=""   # the release-PR CI count line nx ci check-hold printed (nexus-zzbtl.11); the push record carries it
_gate_nx="${_nx_bin:-}"
if [[ "$branch" == "develop" ]]; then
  [[ -n "$_gate_nx" ]] || _gate_nx="$(installed_nx_resolve || true)"
  if [[ -z "$_gate_nx" ]]; then
    echo "PUSH_GATE_UNCHECKED nx is not installed on PATH (only a dev-checkout or venv copy, or none); the develop-red hold was not checked" >&2
  else
    _gate_limit="${NX_PUSH_GATE_TIMEOUT_S:-20}"
    [[ "$_gate_limit" =~ ^[0-9]+$ ]] && _gate_limit=$(( 10#$_gate_limit )) || _gate_limit=20
    (( _gate_limit > 0 )) || _gate_limit=20
    _gate_code=0
    _gate_file="$(mktemp "${TMPDIR:-/tmp}/push-gate.XXXXXX" 2>/dev/null || true)"
    if [[ -z "$_gate_file" ]]; then
      echo "PUSH_GATE_UNCHECKED no temp file; the develop-red hold was not checked" >&2
    else
      _record_tmp="$_gate_file"
      _gate_args=(ci check-hold --base "nexus-$branch" --tip "$tip")
      [[ -z "${NX_PUSH_RED_FIX:-}" ]] || _gate_args+=(--red-fix "$NX_PUSH_RED_FIX")
      # --release-pr-ci (nexus-zzbtl.10): also report a release PR's CI that is queued or running, whose runners this push
      # takes, as PUSH_HOLD_REPORT release-pr-ci lines in the summary. Report mode, owner release: the push goes on. An
      # installed nx older than the flag exits 2 "No such option"; the check is then run again without it, so the red hold
      # is still checked.
      # The command is told its bound (NX_PUSH_GATE_BUDGET_S) and measures the release-PR probe against what is left of it, so a
      # slow red read plus a slow gh cannot get nx killed (exit 124) with a computed refusal unprinted.
      NX_PUSH_GATE_BUDGET_S="$_gate_limit" _bounded "$_gate_limit" "$_gate_file" "$_gate_nx" "${_gate_args[@]}" --release-pr-ci || _gate_code=$?
      # Click words it "No such option: --release-pr-ci" or "No such option '--release-pr-ci'." by version.
      if (( _gate_code == 2 )) && grep -Eq -- "No such option:? '?--release-pr-ci" "$_gate_file"; then
        _gate_code=0
        echo "PUSH_GATE_UNCHECKED release-pr-ci the installed client predates --release-pr-ci; the release-PR CI report was not made (the red hold is checked)" >&2
        NX_PUSH_GATE_BUDGET_S="$_gate_limit" _bounded "$_gate_limit" "$_gate_file" "$_gate_nx" "${_gate_args[@]}" || _gate_code=$?
      fi
      if (( _gate_code == 13 )); then _red_superseded_check; fi
      if (( _gate_code == 0 || _gate_code == 13 )); then
        # The command's own lines: PUSH_GATE_UNCHECKED is a warning (stderr), everything else is the push summary. When the
        # red was found superseded, the refusal block it printed is the hold that was lifted: stderr too, so only the report
        # lines and the supersession reach the summary.
        while IFS= read -r _gate_line; do
          [[ -n "${_gate_line//[[:space:]]/}" ]] || continue
          if [[ "$_gate_line" == PUSH_GATE_UNCHECKED* ]] || { [[ -n "$_superseded_line" ]] && [[ "$_gate_line" != PUSH_HOLD_REPORT* ]]; }; then
            echo "$_gate_line" >&2
          else
            echo "$_gate_line"
            # The count line of the release-PR report (nexus.ci_release_pr.COUNT_TOPIC): the push record carries its text.
            if [[ "$_gate_line" == "PUSH_HOLD_REPORT release-pr-ci-count "* ]]; then _release_ci_report="${_gate_line#PUSH_HOLD_REPORT release-pr-ci-count }"; fi
            # The marker nx ci check-hold prints for an override (nexus.ci_push_gate.RED_FIX_APPLIED), matched as a line
            # prefix and nothing else: the reason after it is free text. The flag nothing needed prints another marker.
            if [[ "$_gate_line" == "PUSH_RED_FIX_APPLIED "* ]]; then _red_fix_escape="${NX_PUSH_RED_FIX:-}"; fi
          fi
        done < "$_gate_file"
      elif (( _gate_code == 124 )); then
        echo "PUSH_GATE_UNCHECKED the develop-red check ran past ${_gate_limit}s and was stopped; the hold was not checked" >&2
      else
        _gate_last="$(grep -v '^[[:space:]]*$' "$_gate_file" | tail -n 1 || true)"
        echo "PUSH_GATE_UNCHECKED the develop-red check failed (exit $_gate_code: ${_gate_last:0:300}); the hold was not checked" >&2
      fi
      rm -f "$_gate_file"
      _record_tmp=""
      if [[ -n "$_superseded_line" ]]; then
        echo "$_superseded_line"
        echo "  the hold is lifted: the red's failed jobs have since passed on the red's own line of develop (the pass may be on a commit before the red's tip). The board stays red until the engine posts its clear; the red's owner can acknowledge it with: nx ci ack $_superseded_tip"
      fi
      if (( _gate_code == 13 )) && [[ -z "$_red_fix_escape" && -z "$_superseded_line" ]]; then exit 13; fi
    fi
  fi
fi

# ── Check gate (nexus-igea9) ─────────────────────────────────────────────
# See "Check gate" in the header. The logic is scripts/push_check_gate.py, found beside this script (this script's own
# checkout, like the scope audit's helper); it reads the TIP's tree, which it materialises under a temp directory this
# script owns, so the EXIT trap can remove the tree even when the gate is killed. It needs Python 3.11 or newer: NX_PUSH_CHECK_PYTHON
# when set (and then it must work, no fallback), else this checkout's .venv, else the primary checkout's .venv, else python3.13/3.12/3.11/python3.
# stdout carries the refusal and the PUSH_CHECK_SKIPPED lines (this script's summary); the rest is on stderr.
_check_gate_error() {
  echo "PUSH_REFUSED_CHECK_GATE_ERROR the check gate could not run: $*"
  echo "  override, on the record: --skip-check-gate '<reason>'"
  echo "  what this push needs, without running anything: $_plan_command"
  exit 15
}
if [[ "$branch" == "develop" ]]; then
  _check_gate_script="$_script_dir/push_check_gate.py"
  if [[ -n "${_CHECK_SKIP_CHECK_GATE:-}" ]]; then
    echo "PUSH_CHECK_SKIPPED check-gate reason=${_CHECK_SKIP_CHECK_GATE}"
    _check_skip_records+=("check-gate=${_CHECK_SKIP_CHECK_GATE}")
  else
    [[ -f "$_check_gate_script" ]] || _check_gate_error "$_check_gate_script is missing from this checkout"
    _check_py="$(_check_python_find || true)"
    [[ -n "$_check_py" ]] || _check_gate_error "no Python 3.11 or newer (tried NX_PUSH_CHECK_PYTHON, this checkout's .venv, then the primary checkout's .venv, then python3.13 to python3); run uv sync, or set NX_PUSH_CHECK_PYTHON"
    _check_workdir="$(mktemp -d "${TMPDIR:-/tmp}/push-check-gate.XXXXXX" 2>/dev/null || true)"
    [[ -n "$_check_workdir" && -d "$_check_workdir" ]] || { _check_workdir=""; _check_gate_error "no temp directory for the tip's tree (TMPDIR=${TMPDIR:-/tmp})"; }
    _check_args=(--repo "$_scrub_root" --base "refs/remotes/$remote/$branch" --tip "$tip" --workdir "$_check_workdir" --python "$_check_py")
    for _check_proof in "${_check_proofs[@]+"${_check_proofs[@]}"}"; do _check_args+=(--proof "$_check_proof"); done
    [[ -z "${_CHECK_LEDGER_REPORT:-}" ]] || _check_args+=(--ledger-report "$_CHECK_LEDGER_REPORT")
    [[ -z "$_stage0_results" ]] || _check_args+=(--stage0-results "$_stage0_results")
    for _check_name in file-size changelog changelog-coverage context-budget ruff wire-ledger cloud-leg plugin-ledger pg-cluster docs-readers write-seam; do
      _check_var="_CHECK_SKIP_$(printf '%s' "${_check_name//-/_}" | tr '[:lower:]' '[:upper:]')"
      [[ -z "${!_check_var:-}" ]] || _check_args+=(--skip "$_check_name=${!_check_var}")
    done
    # The re-push line a refusal for a missing proof prints: this command, with the proofs it lacks added before the shas.
    _repush_prefix="scripts/git-push-develop.sh ${_echo_flag_text}"
    if (( _range_allowlist )) && [[ -n "$_range_digest" ]]; then
      _repush_prefix+="--allowed-paths-from-range=$_range_digest "
    elif [[ -n "${NX_PUSH_ALLOWED_PATHS:-}" ]]; then
      _repush_prefix+="--allowed-paths $(printf '%q' "$NX_PUSH_ALLOWED_PATHS") "
    fi
    _check_args+=(--repush-prefix "${_repush_prefix% }" --repush-suffix "$_vouch_text" --plan-command "$_plan_command")
    _check_out="$_check_workdir/gate.out"
    _check_code=0
    "$_check_py" "$_check_gate_script" "${_check_args[@]}" >"$_check_out" || _check_code=$?
    while IFS= read -r _check_line; do
      echo "$_check_line"
      # The line push_check_gate.py prints for an override: "PUSH_CHECK_SKIPPED <check> reason=<free text>".
      if [[ "$_check_line" == "PUSH_CHECK_SKIPPED "* ]]; then
        _check_rest="${_check_line#PUSH_CHECK_SKIPPED }"
        _check_skip_records+=("${_check_rest%% reason=*}=${_check_rest#* reason=}")
      elif [[ "$_check_line" == "PUSH_CHECK_LEDGER_MODE "*" source=flag reason="* ]]; then
        # "PUSH_CHECK_LEDGER_MODE <check> mode=report source=flag reason=<text>": a ledger check run in report mode is an
        # override like a skip, and goes in the record as "<check>-report=<reason>".
        _check_rest="${_check_line#PUSH_CHECK_LEDGER_MODE }"
        _check_skip_records+=("${_check_rest%% *}-report=${_check_rest#* reason=}")
      elif [[ "$_check_line" == "PUSH_PROOF_CARRIED "* ]]; then
        # "PUSH_PROOF_CARRIED <leg> from tree X to tree Y, N upstream commits (...)": the record names the carry as "<leg>-carried=<text>".
        _check_rest="${_check_line#PUSH_PROOF_CARRIED }"
        _check_skip_records+=("${_check_rest%% *}-carried=${_check_rest#* }")
      elif [[ "$_check_line" == "PUSH_PROOF_ACCEPTED "* ]]; then
        # "PUSH_PROOF_ACCEPTED <leg> tree=<12> started_at=<iso> elapsed_s=<n> host=<h> file=<f>": no field holds a space.
        read -r _ _pp_leg _pp_tree _pp_start _pp_secs _pp_host _ <<<"$_check_line"
        _pp_secs="${_pp_secs#elapsed_s=}"
        [[ "$_pp_secs" =~ ^[0-9]+$ ]] || _pp_secs=0
        _check_proof_records+=("${_pp_leg}=${_pp_tree#tree=},${_pp_start#started_at=},${_pp_secs},${_pp_host#host=}")
      fi
    done < "$_check_out"
    _check_cleanup
    case "$_check_code" in
    0) ;;
    14 | 15) exit "$_check_code" ;;
    *) echo "PUSH_REFUSED_CHECK_GATE_ERROR the check gate failed (exit $_check_code) before it could judge the tip" ; echo "  override, on the record: --skip-check-gate '<reason>'"; echo "  what this push needs, without running anything: $_plan_command"; exit 15 ;;
    esac
  fi
fi

# The class-A report (nexus-zzbtl) takes minutes, so it is not a check of this gate: after PUSH_OK, and after the push lock is released, it runs as a
# detached job (scripts/class_a_bg.py, started below next to the stage-0 meta-tests job and kept alive the same way), judges the pushed tip's tree, and
# mails the pusher what it found. Armed when the remote branch carries scripts/class_a_report.py and this checkout the job; develop only. The pusher's
# identity is read HERE, before the lock (it does not change, and `nx identity show` must not run under the lock), at most 5 s.
_ca_py=""; _ca_root=""; _ca_nx=""; _ca_to=""
if [[ "$branch" == "develop" && -f "$_script_dir/class_a_bg.py" ]] && git cat-file -e "refs/remotes/$remote/$branch:scripts/class_a_report.py" 2>/dev/null; then
  _ca_py="$(_check_python_find || true)"
  _ca_root="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -n "$_ca_py" && -n "$_ca_root" ]]; then
    _ca_nx="$(installed_nx_resolve || true)"
    _ca_to="$("$_ca_py" "$_script_dir/class_a_bg.py" identity --nx "$_ca_nx" 2>/dev/null || true)"; _ca_to="${_ca_to%%$'\n'*}"
  else
    _ca_py=""; _ca_root=""
  fi
fi

# ── Push lock (nexus-agctp) ──────────────────────────────────────────────
# Runs after every other gate, right before the push itself: a refusal
# above this point is about the commits, not about who else is pushing,
# and costs nothing extra by happening first.
#
# Resolve the INSTALLED nx generation deliberately (review finding 2; see
# "Installed nx only" in the header and scripts/lib/installed-nx.sh).
if [[ -n "${NX_PUSH_SKIP_LOCK:-}" ]]; then
  echo "PUSH_LOCK_SKIPPED reason=${NX_PUSH_SKIP_LOCK}" >&2
else
  _nx_bin="$(installed_nx_resolve || true)"
  if [[ -z "$_nx_bin" ]]; then
    echo "PUSH_REFUSED_LOCK_DEV_CHECKOUT_NX only a dev-checkout/venv nx is on PATH; the installed generation was not found."
    echo "The nexus-a2qhz production-write guard refuses every real tuple-space write from a dev-checkout CLI, which otherwise"
    echo "reads identically to an unreachable tuple space -- refusing outright here instead so the two are never confused."
    echo "Fix PATH so the installed generation resolves first (avoid 'uv run' / an activated venv for this script), or"
    echo "reinstall it: scripts/reinstall-tool.sh."
    echo "Pass --skip-lock '<reason>' (env NX_PUSH_SKIP_LOCK) to push without the lock, on the record."
    exit 10
  fi

  _lock_scope_desc="$(_lock_describe_scope "$_nx_bin")"

  # `out` is idempotent (id_from: keys) and doubles as the reachability
  # probe: it always succeeds against a live tuple space, whether the
  # resource row already exists, is free, or is expired (the lock flag
  # resets an expired row to available rather than leaving it dead).
  if ! _lock_out_msg="$("$_nx_bin" tuple out "$_lock_subspace" --key "resource=$_lock_resource" 2>&1)"; then
    echo "PUSH_REFUSED_LOCK_UNREACHABLE could not reach the tuple space to claim $_lock_subspace ($_lock_scope_desc):"
    echo "$_lock_out_msg"
    echo "Pass --skip-lock '<reason>' (env NX_PUSH_SKIP_LOCK) to push without the lock, on the record."
    exit 9
  fi

  if _lock_in_json="$("$_nx_bin" tuple in "$_lock_subspace" --pattern "resource=$_lock_resource" \
       --claimant "$_lock_claimant" --lease-s 900 --timeout-s 0 --json 2>/dev/null)"; then
    # The claim id extraction is its OWN guarded step (ship-blocker,
    # code-review): a bare `x="$(cmd)"` assignment aborts the WHOLE
    # script under `set -e` the instant cmd's exit status is nonzero --
    # skipping past the point where `_lock_claim_id` would be set, so the
    # EXIT trap finds it empty and releases nothing, even though `nx
    # tuple in` just succeeded and a real claim now lives server-side.
    # Wrapping this in `if` is what keeps that failure from ever
    # bypassing the trap: `set -e` does not fire inside an `if` test.
    if _lock_claim_parse_out="$(printf '%s' "$_lock_in_json" | python3 -c 'import json,sys
d = json.load(sys.stdin)
cid = d.get("claim_id") or ""
if not cid:
    raise SystemExit(1)
print(cid)' 2>&1)"; then
      _lock_claim_id="$_lock_claim_parse_out"
      echo "PUSH_LOCK_CLAIMED $_lock_subspace ($_lock_scope_desc) claimant=$_lock_claimant" >&2
    else
      # A live claim already exists under $_lock_claimant -- it cannot be
      # released without its claim id, which this branch could not parse.
      # Never orphan it SILENTLY: name the claimant and subspace, and
      # exit nonzero rather than proceeding to push in an unknown state.
      # The 900s lease is the actual bound on how long this wedges the
      # queue for everyone else.
      echo "PUSH_LOCK_RELEASE_FAILED nx tuple in for $_lock_subspace ($_lock_scope_desc) as $_lock_claimant SUCCEEDED but its claim id could not be parsed:"
      echo "$_lock_claim_parse_out"
      echo "raw response: $_lock_in_json"
      echo "A live claim now exists under this claimant and cannot be released without its claim id -- it will self-expire from its 900s lease."
      exit 11
    fi
  else
    # The `out` above just proved the tuple space is reachable, so a
    # failed claim here means the row is held by someone else (or, more
    # rarely, was consumed/re-raced between the two calls) -- read it
    # without claiming to name who, and until when.
    if _lock_rows_json="$("$_nx_bin" tuple rd "$_lock_subspace" --pattern "resource=$_lock_resource" --json 2>/dev/null)"; then
      # Guarded the same way as the claim-id parse above (code-review,
      # same class): a python failure here must degrade to a clean
      # PUSH_REFUSED_LOCK_HELD, never a raw traceback that skips it.
      if ! _lock_holder="$(printf '%s' "$_lock_rows_json" | python3 -c 'import json,sys
rows = json.load(sys.stdin)
if rows:
    r = rows[0]
    print("claimant=%s lease_until=%s claim_state=%s" % (r.get("claimant"), r.get("lease_until"), r.get("claim_state")))
else:
    print("no row found -- the lock may have been released between the claim attempt and this read")' 2>&1)"; then
        _lock_holder="(a row exists but its details could not be parsed: $_lock_holder)"
      fi
    else
      _lock_holder="(could not read the lock row to name the holder -- the tuple space may have become unreachable)"
    fi
    echo "PUSH_REFUSED_LOCK_HELD $_lock_subspace ($_lock_scope_desc) is not available: $_lock_holder"
    echo "Wait for the lease to lapse or the holder to release it, then retry."
    echo "Pass --skip-lock '<reason>' (env NX_PUSH_SKIP_LOCK) to push without the lock, on the record."
    exit 8
  fi
fi

# The push record's base (RDR-252 Step 2): develop's remote tip as the fetch above left it, read just
# before the push. Under the lock no other push lands in between, so it is the tip this push replaces. A
# push that lands while the lock is skipped, or one whose range already holds a peer's newer tip, can make
# it differ; the stamper then sees a gap in the chain, which the RDR handles ("Develop's state from commit
# order").
_record_base="$(git rev-parse -q --verify "refs/remotes/$remote/$branch^{commit}" 2>/dev/null || true)"

# NX_PUSH_VIA_SCRIPT tells the managed pre-push hook (nexus-igea9, nexus.pre_push_hook.stanza) to stand down: this script
# has run the hold check above and writes the push record below, so the hook must not check or record this push again.
NX_PUSH_VIA_SCRIPT=1 git push -q "$remote" "$tip:refs/heads/$branch"
echo "PUSH_OK n=${#range[@]} tip=$tip"

# The meta-tests job (nexus-zzbtl.1): stage 0 deferred it to here, so it starts only for a push that landed. It judges the tip's tree in its own
# worktree, detached (new session, output in a log), and nothing here waits for it or can fail the push: its one line goes on stderr, and so does
# a failure to start it. Its verdict is announced by the PUSH_STAGE0_LAST_BACKGROUND line of the next stage 0, and by CI.
if [[ -n "$_s0_launch_tip" && -n "$_s0_launch_tree" && -n "$_s0_launch_base" && -n "$_s0_py" && -n "$_s0_root" ]]; then
  _s0_launch_dir=()
  [[ -z "$_stage0_results" ]] || _s0_launch_dir=(--dir "$(dirname "$_stage0_results")")
  "$_s0_py" "$_script_dir/stage0_meta_bg.py" launch --repo "$_s0_root" --python "$_s0_py" --tip "$_s0_launch_tip" --tree "$_s0_launch_tree" \
    --base "$_s0_launch_base" ${_s0_launch_dir[@]+"${_s0_launch_dir[@]}"} >&2 \
    || echo "PUSH_STAGE0_BACKGROUND_FAILED meta-tests job was not started (exit $?); the push landed" >&2
fi

# The lock is released now, before the push record, so a slow tuple space while the record is written
# never keeps other sessions' pushes waiting. The EXIT trap then finds no claim and does nothing.
_release_push_lock
_lock_claim_id=""

# ── Push record (RDR-252 Step 2, nexus-igea9.2) ─────────────────────────
# One tuple per push to develop, on every path that reaches PUSH_OK (--skip-lock included), written by
# `nx ci record-push` (the logic is nx's, so any repo's push script can call it; this script is its first caller and
# passes the base, nexus-<branch>, explicitly). RDR-252's owner stamper reads the record: its body's base linked to
# the tip orders develop's tips, and the record's session stamp maps the push to the pushing identity; it never reads
# `from`, a label (the identity id, or "unknown"). The command writes the stamped record, retries once as a minimal
# unstamped one when that fails, and prints one status line: PUSH_RECORD_OK (stamped; nothing is added to the summary),
# PUSH_RECORD_UNSTAMPED, PUSH_RECORD_FALLBACK or PUSH_RECORD_FAILED (each goes in the push summary on stdout, after
# PUSH_OK, and on stderr: nexus-igea9 audit S3, 2 of 9 pushes in an evening had no record and nobody saw it). A skipped
# record (no installed nx) is PUSH_RECORD_SKIPPED, the same way. An nx with no `ci record-push` (exit 2, "No such
# command") gets the legacy `nx tuple out` write, reported as PUSH_RECORD_LEGACY; one that crashes or runs past
# NX_PUSH_RECORD_TIMEOUT_S seconds (default 20) is PUSH_RECORD_FAILED. Nothing here can fail the push that just
# landed: the exit code stays the push's. A push that overrode the develop-red hold passes its --red-fix reason to the
# command, which writes it into the record body.
_record_report() {
  echo "$1"
  echo "$1" >&2
}

# nexus-o5x5r: the one-time claim code of a push made from a Codex shell, and its sha256. _claim_code is set only with a valid
# commitment (_claim_hash, 64 lower-case hex) in hand; the code stays in these shell variables and is never in a command line (the
# builtins printf and echo take it, and the hash tool reads it on stdin), a file, or a record. Any failure leaves both empty.
_claim_code=""
_claim_hash=""
_claim_status=""   # the push record's status line, for _claim_print
_claim_prepare() {
  _claim_code=""
  _claim_hash=""
  [[ -n "${CODEX_THREAD_ID:-}" ]] || return 0
  local code out hash
  code="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')" || return 0
  [[ "$code" =~ ^[0-9a-f]{32}$ ]] || return 0
  if command -v sha256sum >/dev/null 2>&1; then
    out="$(printf '%s' "$code" | sha256sum 2>/dev/null)" || return 0
  elif command -v shasum >/dev/null 2>&1; then
    out="$(printf '%s' "$code" | shasum -a 256 2>/dev/null)" || return 0
  else
    return 0
  fi
  hash="${out:0:64}"
  [[ "$hash" =~ ^[0-9a-f]{64}$ ]] || return 0
  _claim_code="$code"
  _claim_hash="$hash"
}

# The last lines the script prints (stderr), for a push made from a Codex shell (CODEX_THREAD_ID set) whose record names no pusher: the
# claim call when the record carries the commitment, else one line saying the push cannot be claimed (no installed nx, a record that
# failed, the legacy write, an nx that cannot write the commitment, no one-time code). A record that names its pusher prints nothing.
# The wait line agrees with the PUSH_WAIT lines above it: a Codex thread has the shell tool, not a background-command tool, so it
# runs the command in the shell tool and polls it (write_stdin) until it exits.
_claim_print() {
  [[ -n "${CODEX_THREAD_ID:-}" && "$branch" == "develop" ]] || return 0
  case "$_claim_status" in
    PUSH_RECORD_OK*" from=i"[0-9]*) return 0 ;;
  esac
  local ready=0
  if [[ -n "$_claim_code" ]]; then
    case "$_claim_status" in
      PUSH_RECORD_UNSTAMPED*|PUSH_RECORD_FALLBACK*|PUSH_RECORD_OK*" from=unknown"*) ready=1 ;;
    esac
  fi
  if (( ! ready )); then
    echo "PUSH_CLAIM_UNAVAILABLE this push cannot be claimed (no record that can carry a claim was written: see the PUSH_RECORD lines above), so a CI failure it causes goes to the leader. Do not call ci_push_claim." >&2
    return 0
  fi
  {
    echo "PUSH_CLAIM this push has no pusher of record (a Codex shell holds no identity), so a CI failure it causes goes to the leader."
    echo "PUSH_CLAIM If you are a delegated agent (a child of another thread), do not call the tool: hand these lines back in your report. If ci_push_claim is not in your tool list, skip this too."
    echo "PUSH_CLAIM Otherwise, to be named the owner if CI goes red, call it once, now: ci_push_claim(base=\"nexus-$branch\", sha=\"$tip\", code=\"$_claim_code\")"
    echo "PUSH_CLAIM Then wait for CI: run \`nx ci wait $tip --branch $branch\` in your shell tool (the PUSH_WAIT background-command line above is for a session that has one) and poll it with write_stdin until it exits; it prints one line when CI ends. Do not end your turn before then."
  } >&2
}

# A mixed fleet: an installed nx that predates `nx ci record-push` answers "No such command" (exit 2). The record is then
# written the way this script wrote it before the command existed, with `nx tuple out` (from=unknown, body base and n), so
# the chain keeps its link. It is one bounded attempt, reported as PUSH_RECORD_LEGACY (written) or PUSH_RECORD_FAILED. An nx
# too old for the record is too old for `nx ci check-hold` too, so no --red-fix override reaches this path.
_write_legacy_record() {
  local nxbin="$1" limit="$2" outfile code=0 last
  outfile="$(mktemp "${TMPDIR:-/tmp}/push-record.XXXXXX")" || { _record_report "PUSH_RECORD_FAILED the installed CLI lacks 'nx ci record-push' and no temp file for the legacy write (the push stands)"; return 0; }
  _record_tmp="$outfile"
  _bounded "$limit" "$outfile" "$nxbin" tuple out "board/ci/nexus-$branch--push" --key "topic=nexus-$branch--push" \
    --nonce "push-$tip" --dim "from=unknown" --dim "kind=push" --dim "sha=$tip" \
    --body "{\"base\": \"${_record_base}\", \"n\": ${#range[@]}}" || code=$?
  last="$(grep -v '^[[:space:]]*$' "$outfile" | tail -n 1 || true)"
  rm -f "$outfile"
  _record_tmp=""
  if (( code == 124 )); then
    _record_report "PUSH_RECORD_FAILED the installed CLI lacks 'nx ci record-push' and the legacy 'nx tuple out' write ran past ${limit}s and was stopped (the push stands)"
  elif (( code != 0 )); then
    _record_report "PUSH_RECORD_FAILED the installed CLI lacks 'nx ci record-push' and the legacy 'nx tuple out' write failed too (exit $code: ${last:0:300}) (the push stands, no record was written)"
  else
    _record_report "PUSH_RECORD_LEGACY the installed CLI lacks 'nx ci record-push'; the record was written with 'nx tuple out' (from=unknown, no retry or stamp check): upgrade nx (scripts/reinstall-tool.sh) so the record names its pusher"
  fi
}

# One summary line, only when a develop-red hold was lifted: whether the push record carries the lift (skips: red-superseded).
_superseded_record_note() {
  [[ -n "$_superseded_line" ]] || return 0
  if [[ "$1" == yes ]]; then
    echo "  the lift of the develop-red hold is in the push record (skips: red-superseded)"
  else
    echo "  the lift of the develop-red hold is NOT in the push record (no record was written with its skips)"
  fi
}

_write_push_record() {
  [[ "$branch" == "develop" ]] || return 0
  local nxbin="${_nx_bin:-}" limit="${NX_PUSH_RECORD_TIMEOUT_S:-20}" outfile code=0 last status legacy=0
  [[ "$limit" =~ ^[0-9]+$ ]] && limit=$(( 10#$limit )) || limit=20   # base 10: a leading zero (08) is not octal
  (( limit > 0 )) || limit=20
  # The lock path already resolved the installed nx; --skip-lock resolves it here, the same way.
  [[ -n "$nxbin" ]] || nxbin="$(installed_nx_resolve || true)"
  if [[ -z "$nxbin" ]]; then
    _record_report "PUSH_RECORD_SKIPPED: nx is not installed on PATH (only a dev-checkout or venv copy, or none); the push stands"
    _superseded_record_note no
    return 0
  fi
  outfile="$(mktemp "${TMPDIR:-/tmp}/push-record.XXXXXX")" || { _record_report "PUSH_RECORD_FAILED no temp file (the push stands)"; _superseded_record_note no; return 0; }
  _record_tmp="$outfile"
  local args=(ci record-push --base "nexus-$branch" --from-sha "$_record_base" --to-sha "$tip" --count "${#range[@]}")
  [[ -z "$_red_fix_escape" ]] || args+=(--red-fix "$_red_fix_escape")
  local extra_args=() entry skips_dropped=0
  for entry in "${_check_skip_records[@]+"${_check_skip_records[@]}"}"; do extra_args+=(--skip "$entry"); done
  for entry in "${_check_proof_records[@]+"${_check_proof_records[@]}"}"; do extra_args+=(--proof-info "$entry"); done
  [[ -z "$_release_ci_report" ]] || extra_args+=(--release-ci "$_release_ci_report")
  # The pusher joins the group that serves the base (push-train, nexus-develop) when it is a seat and not yet a member: the
  # owner of a red is the earliest suspect's pusher only if it is on that roster, and pushing joined no one, so a seat that
  # never ran `nx group join` had its own reds go to the leader. NX_PUSH_GROUP names another group; empty turns the join off.
  # The command joins after it writes the record and prints PUSH_GROUP_JOINED, _JOIN_FAILED, _JOIN_SKIPPED or _NOT_JOINED (relayed below).
  local join_args=() join_group="${NX_PUSH_GROUP-push-train}" group_lines="" gl
  [[ -z "$join_group" ]] || join_args=(--join-group "$join_group")
  # A push from a Codex shell commits to a one-time claim code (see the header): only its hash goes in the record.
  local claim_args=() pass
  _claim_prepare
  [[ -z "$_claim_code" ]] || claim_args=(--claim-sha256 "$_claim_hash")
  _bounded "$limit" "$outfile" "$nxbin" "${args[@]}" "${extra_args[@]+"${extra_args[@]}"}" "${claim_args[@]+"${claim_args[@]}"}" "${join_args[@]+"${join_args[@]}"}" || code=$?
  # An installed nx that has the other options but predates `--join-group` or `--claim-sha256` (click names the first it meets):
  # write the record again without that one only, once for each.
  for pass in 1 2; do
    (( code == 2 )) && grep -q "No such option" "$outfile" || break
    if (( ${#join_args[@]} > 0 )) && grep -q -- "--join-group" "$outfile"; then
      echo "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --join-group': this push joined no group (upgrade nx: scripts/reinstall-tool.sh)" >&2
      join_args=()
    elif (( ${#claim_args[@]} > 0 )) && grep -q -- "--claim-sha256" "$outfile"; then
      echo "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --claim-sha256': this push cannot be claimed, so a CI failure it causes goes to the leader (upgrade nx: scripts/reinstall-tool.sh)" >&2
      claim_args=()
      _claim_code=""
    else
      break
    fi
    code=0
    _bounded "$limit" "$outfile" "$nxbin" "${args[@]}" "${extra_args[@]+"${extra_args[@]}"}" "${claim_args[@]+"${claim_args[@]}"}" "${join_args[@]+"${join_args[@]}"}" || code=$?
  done
  # An installed nx that predates `--skip`, `--proof-info` and `--release-ci` answers "No such option" (exit 2): write the record without them
  # rather than lose it, and say so, since the board then lacks them (the push summary above still names them).
  if (( code == 2 && ${#extra_args[@]} > 0 )) && grep -q "No such option" "$outfile"; then
    echo "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --skip', '--proof-info' or '--release-ci': the record was written without the check overrides, proofs and release-PR CI count (upgrade nx: scripts/reinstall-tool.sh)" >&2
    skips_dropped=1
    [[ -z "$_claim_code" ]] || echo "PUSH_RECORD_NOTE that record has no claim commitment either: this push cannot be claimed, so a CI failure it causes goes to the leader" >&2
    _claim_code=""
    code=0
    _bounded "$limit" "$outfile" "$nxbin" "${args[@]}" || code=$?
  fi
  # The last non-empty line: nx prints its own log lines first, its status or error last.
  last="$(grep -v '^[[:space:]]*$' "$outfile" | tail -n 1 || true)"
  status="$(grep '^PUSH_RECORD_' "$outfile" | tail -n 1 || true)"
  group_lines="$(grep '^PUSH_GROUP_' "$outfile" || true)"
  # Exit 2 is click's usage error: an old nx ("No such command") and a refused base look alike but for the words.
  if (( code == 2 )) && grep -q "No such command" "$outfile"; then legacy=1; fi
  rm -f "$outfile"
  _record_tmp=""
  _claim_status="$status"
  (( code == 0 )) || _claim_code=""
  if (( legacy )); then
    _claim_code=""   # the legacy record carries no commitment
    _write_legacy_record "$nxbin" "$limit"
  elif (( code == 124 )); then
    _record_report "PUSH_RECORD_FAILED the write ran past ${limit}s and was stopped (the push stands)"
  elif (( code != 0 )) || [[ -z "$status" ]]; then
    _record_report "PUSH_RECORD_FAILED exit $code: ${last:0:400} (the push stands)"
  elif [[ "$status" != PUSH_RECORD_OK* ]]; then
    _record_report "${status:0:600}"
  fi
  # The join's own lines: a status line (joined, failed, skipped) is shown on stdout and stderr like a record problem; a
  # PUSH_GROUP_NOT_JOINED note (the group is gone or serves something else) is a fault to see but not a push result, so stderr only.
  while IFS= read -r gl; do
    if [[ -z "$gl" ]]; then continue
    elif [[ "$gl" == PUSH_GROUP_NOT_JOINED* ]]; then echo "${gl:0:400}" >&2
    else _record_report "${gl:0:400}"; fi
  done <<< "$group_lines"
  # The lifted hold is claimed to be in the record only when this write carried the skips (not an nx that dropped them, not a
  # failed or legacy write), so the summary never says the record names a lift it does not.
  if (( legacy || skips_dropped || code != 0 )) || [[ -z "$status" ]]; then _superseded_record_note no; else _superseded_record_note yes; fi
  return 0
}
_write_push_record || true

# The class-A report job (nexus-zzbtl): started only for a push that landed, after the lock is released and AFTER the push record is written (a slow or
# hung launch cannot delay it), detached like the meta-tests job above (scripts/class_a_bg.py: its own session, a log, a flock the kernel releases, a
# 600 s bound with a watchdog over every phase, its own worktree of the tip). It mails the pusher's identity, resolved before the lock. The launch itself
# is bounded (NX_PUSH_CLASS_A_LAUNCH_TIMEOUT_S, default 20 s); nothing here waits for the job or can fail the push, and a launch that fails or hangs is
# ONE note on stderr, which says "not started" only when the job's start note is not there.
_start_class_a_job() {
  [[ -n "$_ca_py" && -n "$_ca_root" && -n "${_record_base:-}" ]] || return 0
  local tree out limit code=0 dirargs=() statedir start last
  tree="$(git rev-parse "$tip^{tree}" 2>/dev/null || true)"
  statedir="${TMPDIR:-/tmp}/nx-stage0-$(id -u 2>/dev/null || echo 0)"
  if [[ -n "$_stage0_results" ]]; then dirargs=(--dir "$(dirname "$_stage0_results")"); statedir="$(dirname "$_stage0_results")"; fi
  limit="${NX_PUSH_CLASS_A_LAUNCH_TIMEOUT_S:-20}"
  [[ "$limit" =~ ^[0-9]+$ ]] && limit=$(( 10#$limit )) || limit=20
  (( limit > 0 )) || limit=20
  out="$(mktemp "${TMPDIR:-/tmp}/class-a-launch.XXXXXX" 2>/dev/null || true)"
  [[ -n "$tree" && -n "$out" ]] || { [[ -z "$out" ]] || rm -f "$out"; return 0; }
  _bounded "$limit" "$out" "$_ca_py" "$_script_dir/class_a_bg.py" launch --repo "$_ca_root" --python "$_ca_py" --tip "$tip" --tree "$tree" \
    --base "$_record_base" --nx "$_ca_nx" --to "$_ca_to" ${dirargs[@]+"${dirargs[@]}"} || code=$?
  start="$statedir/${tree}.${_record_base:0:12}.class-a.start.json"
  if (( code == 0 )); then
    cat "$out" >&2
  elif [[ "$start" -nt "$out" ]]; then      # the launcher got as far as starting the job (its start note is newer than this launch): it is running
    echo "PUSH_CLASS_A_BACKGROUND_NOTE class-a launch did not return cleanly (exit $code) but the job was started (start note $start); the push landed" >&2
  elif (( code == 124 )); then
    echo "PUSH_CLASS_A_BACKGROUND_FAILED class-a job was not started: the launch ran past ${limit}s and was stopped; the push landed" >&2
  else
    last="$(grep -v '^[[:space:]]*$' "$out" | tail -n 1 | cut -c1-200)"
    echo "PUSH_CLASS_A_BACKGROUND_FAILED class-a job was not started (exit $code: $last); the push landed" >&2
  fi
  rm -f "$out"
  return 0
}

_start_class_a_job

# nexus-1d6pz.11.4: the two ways to be woken when this push's CI completes, on
# stderr (stdout keeps its PUSH_OK contract). A session with the channel subscribes
# to the --done topic; one without runs nx ci wait as a background command, whose
# exit is the wake and whose one line is the result.
echo "PUSH_WAIT channel: tuple_subscribe(\"board/ci/nexus-${branch}--done\"); a wake for this push carries sha=\"$tip\"" >&2
echo "PUSH_WAIT no channel: run as a background command: nx ci wait $tip --branch $branch" >&2

# RDR-260, Amendment 2026-12-19: the primary checkout check. Subagents may write to the primary, so a session is told here
# when it is off develop or holds changed tracked files. Report only: it refuses nothing, repairs nothing, and reads with
# --no-optional-locks so it never takes the primary's index lock. A write made and undone between two pushes is not seen.
# git as the primary sees it, for use in a subshell only (it execs): a caller's GIT_DIR (a git hook sets one) would redirect
# every -C to its own repository.
_primary_git() {
  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
  exec git --no-optional-locks "$@" 2>/dev/null
}
_primary_check() {
  local primary head changed out
  primary="$(_primary_git worktree list --porcelain | sed -n '1s/^worktree //p')" || primary=""
  out="$(mktemp 2>/dev/null)" || out=""
  if [[ -z "$primary" || -z "$out" ]] || ! _bounded 10 "$out" _primary_git -C "$primary" status --porcelain --untracked-files=no; then
    echo "PUSH_PRIMARY_UNREAD the primary checkout (${primary:-not found}) could not be read, so it was not checked" >&2
    [[ -z "$out" ]] || rm -f "$out"
    return 0
  fi
  changed="$(cat "$out")"
  rm -f "$out"
  head="$(_primary_git -C "$primary" symbolic-ref --quiet --short HEAD)" || head=""
  if [[ "$head" != "develop" ]]; then
    echo "PUSH_PRIMARY_MOVED the primary checkout $primary is on ${head:-a detached HEAD}, not develop. See what moved it: git -C \"$primary\" reflog -5" >&2
  fi
  if [[ -n "$changed" ]]; then
    echo "PUSH_PRIMARY_CHANGED the primary checkout $primary has $(printf '%s\n' "$changed" | wc -l | tr -d ' ') changed tracked file(s). See them: git -C \"$primary\" status --short" >&2
  fi
}
if [[ "$branch" == "develop" ]]; then _primary_check || true; fi

# nexus-cvtxu: the batching hint (see NX_PUSH_BATCH_MINUTES above). The stamp lives
# in this worktree's own git dir, and a session works in one worktree, so the gap
# is this session's. Best effort: nothing here can fail the push that just landed.
_batch_minutes="${NX_PUSH_BATCH_MINUTES:-30}"
[[ "$_batch_minutes" =~ ^[0-9]+$ ]] || _batch_minutes=30
_batch_window_s=$(( _batch_minutes * 60 ))
_batch_gitdir="$(git rev-parse --git-dir 2>/dev/null || true)"
_batch_stamp="${_batch_gitdir:-.}/nexus-last-develop-push"
_batch_now="$(date +%s)"
if [[ -n "$_batch_gitdir" && $_batch_window_s -gt 0 && -f "$_batch_stamp" ]]; then
  _batch_prev="$(cat "$_batch_stamp" 2>/dev/null || true)"
  if [[ "$_batch_prev" =~ ^[0-9]+$ ]] && (( _batch_now - _batch_prev < _batch_window_s )); then
    echo "PUSH_BATCH_HINT this worktree pushed to $branch $(( (_batch_now - _batch_prev) / 60 )) min ago; develop CI runs one run at a time, so each push waits for the one before it. Hold commits and push them together (AGENTS.md rule 8, nexus-cvtxu)." >&2
  fi
fi
[[ -n "$_batch_gitdir" ]] && { printf '%s\n' "$_batch_now" > "$_batch_stamp"; } 2>/dev/null || true

# nexus-o5x5r: the claim call goes last, so it is the final thing a Codex thread reads from this script. Prints nothing without
# CODEX_THREAD_ID, a commitment in the record, and a record that names no pusher.
_claim_print || true
