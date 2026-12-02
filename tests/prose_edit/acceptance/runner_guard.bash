# SPDX-License-Identifier: AGPL-3.0-or-later
# Sourced by run-review.sh, run-teach.sh, run-memory-gate.sh, run-scenario.sh, run-cut.sh and run-canaries.sh
# (not run on its own). WT must be set first.
#
# Why it exists (nexus-ger02.7, the exit batch of 2026-10-03): the three runners each copy the scenario document
# into docs/ in the shared worktree and the editor Greps the genre's paths. Run at the same time, each runner's
# copy was a sibling document of the others', the editor found its own sentences in a "sibling" and called the
# filler lines house refrains, and a copy left behind by a killed runner did the same to the next batch.
#
#   runner_lock NAME      take the box-wide runner lock for the whole run, or exit 75 naming the holder. The lock is
#                         a directory with a holder record "<pid> <name>". Every runner decides under a second lock
#                         (the gate): a lock whose holder is dead, or with no record, is reclaimed, and the lock is
#                         taken and its record written before the gate is released. The gate is never reclaimed;
#                         a runner refuses after PROSE_EDIT_RUNNER_GATE_WAIT seconds (default 30) and names it. No
#                         file time is read. A holder that answers EPERM is live. Installs the exit, INT, TERM and HUP traps; the exit trap
#                         stops the runner's background jobs and their children before it removes copies and the lock.
#   runner_sweep_stale    remove untracked docs/zz-* left by an older runner (it holds the lock, so none is live)
#   runner_track REL...   paths relative to WT that the exit trap removes
#   runner_at_exit CMD... shell functions or commands the exit trap runs, in the order given, after it has stopped the
#                         background jobs and before it removes the copies and the lock. local_engine.bash registers
#                         its teardown here, so the guard keeps the only EXIT trap. A hook's failure is not the run's.
#   runner_not_run OUT NAME REASON
#                         say, on stderr and in OUT/not-run.txt ("NAME: REASON"), that scenario NAME was not run. The
#                         verdict scripts read that file and score the scenario NOT-RUN with the reason. A runner
#                         that skips a scenario goes through this, never silently (nexus-ger02.10, nexus-scmcs.2.13).
#   RUNNER_NO_APP_REASON  why a path-run review scenario is NOT-RUN (set by runner_app_ready; the default is the
#                         PROSE_EDIT_APP_RUNNER=0 text)
#   runner_app_mode       print what answers the MarkupEditor tools in this run (PROSE_EDIT_APP_RUNNER):
#                           standin  unset, empty, auto, 1 or standin: the stand-in server, markup_standin.py (nexus-scmcs.3)
#                           real     a MarkupEditor the caller wired into the session itself (its own MCP config, a project's
#                                    .mcp.json): no stand-in is injected, no path run is held back, --strict-mcp-config is not
#                                    added, and run-scenario.sh allows the five tools mcp__<server>__open_document, get_document,
#                                    propose_edits, list_suggestions and undo (PROSE_EDIT_APP_SERVER names the server,
#                                    default markupeditor)
#                           off      0, off or none: no app, so a path run is NOT-RUN (the behaviour before the stand-in)
#                           invalid  any other value: a config error, never read as off (runner_app_valid, runner_app_ready)
#   runner_app_valid      0 when PROSE_EDIT_APP_RUNNER is one of the values above; otherwise print one line naming the
#                         value on stderr and return 2 (the caller exits 1)
#   runner_standin_python print the interpreter that runs the stand-in (PROSE_EDIT_STANDIN_PYTHON, else the checkout's
#                         .venv, else python3)
#   runner_app_ready      0 when a path run can run (stand-in importable, or a real app), 1 when it is NOT-RUN (the mode is
#                         off, or the mode is not forced and the stand-in cannot start: RUNNER_NO_APP_REASON says which),
#                         2 for a broken setup (an unknown PROSE_EDIT_APP_RUNNER, or 1 or standin with a stand-in that cannot
#                         start): the message is printed and the caller exits 1, because it is not a scenario that was not run
#   runner_announce_standin OUT [force]
#                         the visible line that the stand-in is in use, on stderr and in OUT/standin-notice.txt. Printed
#                         once per OUT (run-scenario.sh) unless `force` (a runner's own start). Nothing in standin mode
#                         starts without it
#   runner_prompt_is_path_run PROMPT
#                         exit 0 when PROMPT starts a prose-edit run on a file (it reviews in the MarkupEditor app);
#                         1 for a stdin run (`-`), a subcommand (setup, rejections, exemplar) or any other prompt.
#                         A prose-cut prompt (conexus-prose-edit:prose-cut, a cut-only run or its decide turn) is
#                         another prompt: it has no app to drive, so it is never held back as a path run
#   runner_stops_before_the_app NAME
#                         exit 0 for the scenarios that are path runs but stop before step 6b by design (canary-fail:
#                         T2 is down at the build; unmapped: the skill asks for a genre first), so they stay valid
#                         headless. run-scenario.sh does not guard them.
#
#   runner_answer TEXT    the author's answer turn for a PATH run. With an app (the stand-in or a real one) it is "reviewed"
#                         and nothing else: the author's decisions live only in the app's list_suggestions statuses
#                         (the stand-in's: markup_standin_decisions.json), so a pass cannot be the skill reading the chat.
#                         With PROSE_EDIT_APP_RUNNER=0 it is TEXT, unchanged. A chat-decision scenario (a stdin run, a promote) keeps its own text
#                         and does not go through here.
#   runner_turn_applied OUT NAME
#                         exit 0 when OUT/NAME.jsonl holds a real `review.py apply` (not --dry-run): the answer turn
#                         already applied (an App-decided run does it in the same turn, SKILL.md step 12), so no
#                         "Yes, apply." turn follows. A turn that only dry-ran and asked "Apply" gets its confirmation.
#   runner_standin_reset OUT
#                         remove OUT/markup-standin-state.json (and a temp file a killed server left): one state file is
#                         shared by the sessions of ONE run, and a leftover from an earlier run in the same OUT_DIR
#                         would put its suggestions and ids into this one.
#
# PROSE_EDIT_RUNNER_LOCK overrides the lock path (the tests use it); by default the lock sits in the git common
# directory, so every worktree of the box sees it.
RUNNER_NO_APP_REASON="a path run reviews its edits in the MarkupEditor app, which a headless claude -p session cannot drive, and PROSE_EDIT_APP_RUNNER=0 turned the stand-in off (unset, or 1, runs it against markup_standin.py, a stand-in server that serves the MarkupEditor tools from the recorded replies and a script of the author's decisions; it is not the app)"
RUNNER_COPIES=()
RUNNER_EXIT_HOOKS=()

runner_not_run() {
  mkdir -p "$1" && printf '%s: %s\n' "$2" "$3" >> "$1/not-run.txt"
  printf 'NOT-RUN %s: %s\n' "$2" "$3" >&2
}

runner_prompt_is_path_run() {
  local first
  first="${1%%$'\n'*}"
  case "$first" in
    "/prose-edit "*) first="${first#/prose-edit }" ;;
    "/conexus-prose-edit:prose-edit "*) first="${first#/conexus-prose-edit:prose-edit }" ;;
    *) return 1 ;;
  esac
  first="${first%% *}"
  case "$first" in
    ""|-|setup|rejections|exemplar) return 1 ;;
  esac
  return 0
}

runner_stops_before_the_app() {
  case "$1" in
    canary-fail|unmapped) return 0 ;;
  esac
  return 1
}
RUNNER_OWNS_LOCK=""
RUNNER_LOCK_PATH=""

_runner_lock_path() {
  if [ -n "${PROSE_EDIT_RUNNER_LOCK:-}" ]; then
    printf '%s\n' "$PROSE_EDIT_RUNNER_LOCK"
    return 0
  fi
  local common
  common="$(git -C "$WT" rev-parse --path-format=absolute --git-common-dir)" || return 1
  printf '%s\n' "$common/prose-edit-runner.lock"
}

# A pid is live when kill -0 reaches it or is refused for permission: a holder owned by another user answers
# EPERM, and it is as live as any. Only "no such process" means dead. LC_ALL=C keeps the message in English.
_runner_pid_alive() {
  local out
  out="$(LC_ALL=C kill -0 "$1" 2>&1)" && return 0
  case "$out" in
    *"not permitted"*|*"Operation not permitted"*) return 0 ;;
  esac
  return 1
}

# Every descendant pid of $1, one per line.
_runner_descendants() {
  ps -A -o pid= -o ppid= 2>/dev/null | awk -v root="$1" '
    { n++; pid[n] = $1; par[$1] = $2 }
    END {
      seen[root] = 1
      changed = 1
      while (changed) {
        changed = 0
        for (i = 1; i <= n; i++) {
          if (!(pid[i] in seen) && (par[pid[i]] in seen)) { seen[pid[i]] = 1; print pid[i]; changed = 1 }
        }
      }
    }'
}

# Stop the runner's background jobs and everything they started (a job is usually a subshell whose child is a
# headless session), so no session outlives the lock it ran under. TERM first, KILL for what ignores it.
_runner_stop_jobs() {
  local j d p i alive pids=""
  for j in $(jobs -p); do
    pids="$pids $j $(_runner_descendants "$j" | tr '\n' ' ')"
  done
  [ -n "${pids// /}" ] || return 0
  # shellcheck disable=SC2086
  kill -TERM $pids 2>/dev/null
  for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30; do
    alive=""
    for p in $pids; do _runner_pid_alive "$p" && alive="$alive $p"; done
    [ -z "$alive" ] && break
    sleep 0.1
  done
  if [ -n "$alive" ]; then
    # shellcheck disable=SC2086
    kill -KILL $alive 2>/dev/null
  fi
  wait 2>/dev/null
  return 0
}

runner_cleanup() {
  local rc=$? p
  trap - EXIT INT TERM HUP
  _runner_stop_jobs
  for p in ${RUNNER_EXIT_HOOKS[@]+"${RUNNER_EXIT_HOOKS[@]}"}; do
    "$p" || true
  done
  for p in ${RUNNER_COPIES[@]+"${RUNNER_COPIES[@]}"}; do
    rm -rf "${WT:?}/$p"
  done
  if [ -n "$RUNNER_OWNS_LOCK" ] && [ -n "$RUNNER_LOCK_PATH" ] \
     && [ "$(cut -d' ' -f1 "$RUNNER_LOCK_PATH/holder" 2>/dev/null)" = "$$" ]; then
    # Move it out of the way first: a waiter that saw a half-removed lock (holder file gone, directory not yet)
    # would take it for record-less, and this rm's last rmdir could remove the waiter's fresh lock.
    mv "$RUNNER_LOCK_PATH" "$RUNNER_LOCK_PATH.done.$$" 2>/dev/null && rm -rf "$RUNNER_LOCK_PATH.done.$$"
  fi
  return "$rc"
}

# Every acquisition decision is made under a second lock, the gate "$lock.gate": look at the lock as it is now,
# reclaim it when its holder is dead, take it with mkdir, and write the holder record, all before the gate is
# released. A first version serialized only the reclaimers, so a runner taking a free lock could slip in beside one:
# qwen-linux saw two simultaneous holders at 589c6fe8a. With every decision under the gate, the lock directory
# changes only while the gate is held, so a lock with no holder record means its maker died inside the gate.
#
# The gate itself is never reclaimed, by pid or by a missing record (nexus-w2j8c). Reclaim is check-then-remove: a
# waiter that read the owner's pid, saw it dead (an owner that had just released the gate and exited, as every
# refused runner does at once) and then removed "the" gate removed a fresh gate a third runner had made meanwhile,
# and two runners were inside; a live maker stalled between mkdir and its pid write was evicted the same way. The
# critical section takes milliseconds, so a gate that outlives the wait (PROSE_EDIT_RUNNER_GATE_WAIT seconds,
# default 30) belongs to a runner killed inside it (or one stalled past the wait): the runner refuses and names it,
# and a human removes it. INT, TERM and HUP inside the gate release it; SIGKILL leaves it. The pid in the gate is a
# record for that human, read by nothing here. A dead lock holder's pid reused by a live process also refuses until
# a human removes the lock; the message says so.
#
# The gate is taken by creating its pid record exclusively (noclobber, so bash opens it O_EXCL), not by mkdir alone
# (nexus-6japn). mkdir(1) is not a mutex everywhere: uutils coreutils 0.8.0, /usr/bin/mkdir on Ubuntu 26.04, checks
# for the path and then creates it, and reports the EEXIST of a lost race as success, so all four runners of a trial
# took the gate at once on qwentescence. The mkdir still keeps a planted or record-less gate closed; a runner whose
# mkdir "succeeded" but whose record already exists, or whose gate vanished under it, keeps waiting.
_runner_gate_take() {
  local gate="$1" limit polls=0
  limit=$(( 10#$2 * 20 ))
  [ -d "$(dirname "$gate")" ] && [ -w "$(dirname "$gate")" ] || return 2
  until mkdir "$gate" 2>/dev/null && (set -C; printf '%s\n' "$$" > "$gate/pid") 2>/dev/null; do
    polls=$((polls + 1))
    [ "$polls" -ge "$limit" ] && return 1
    sleep 0.05
  done
  return 0
}

_runner_gate_release() {
  trap - INT TERM HUP
  rm -rf "$1"
}

runner_lock() {
  local name="${1:?runner name}" lock gate wait_s pid="" holder_name="a runner that wrote no record"
  lock="$(_runner_lock_path)" || { echo "$name: cannot find the git common directory for the runner lock" >&2; exit 1; }
  gate="$lock.gate"
  wait_s="${PROSE_EDIT_RUNNER_GATE_WAIT:-30}"
  case "$wait_s" in
    *[!0-9]*)   # anything but digits; checked before $(( )) sees it, which would abort this function mid-way
      echo "$name: PROSE_EDIT_RUNNER_GATE_WAIT must be a whole number of seconds, got '$wait_s'." >&2
      exit 75 ;;
  esac
  _runner_gate_take "$gate" "$wait_s"
  case $? in
    0) # The gate is ours now: INT/TERM/HUP inside it release it rather than leave it for a human (SIGKILL still
       # can). Set only after taking it and cleared before releasing it, so no trap ever removes another's gate.
       trap '_runner_gate_release "$gate"; exit 130' INT
       trap '_runner_gate_release "$gate"; exit 143' TERM
       trap '_runner_gate_release "$gate"; exit 129' HUP ;;
    2) echo "$name: the runner lock's directory $(dirname "$gate") is missing or not writable." >&2
       exit 75 ;;
    *) echo "$name: could not take the runner lock's gate $gate within ${PROSE_EDIT_RUNNER_GATE_WAIT:-30} s: another runner is inside it, or one was killed there (its pid is in $gate/pid). If no runner is live, remove that directory." >&2
       exit 75 ;;
  esac
  if [ -d "$lock" ]; then
    if [ -s "$lock/holder" ]; then
      pid="$(cut -d' ' -f1 "$lock/holder")"
      holder_name="$(cut -s -d' ' -f2- "$lock/holder")"
    fi
    if [ -z "$pid" ] || ! _runner_pid_alive "$pid"; then
      rm -rf "$lock"   # a dead holder, or no record: its maker died inside the gate (nobody else is in it now)
    fi
  fi
  if ! mkdir "$lock" 2>/dev/null; then
    _runner_gate_release "$gate"
    echo "$name: another prose-edit runner holds the lock ${holder_name:-unnamed} (pid ${pid:-unknown}) in $lock. Run one runner at a time: wait for it, or ask its owner. If no runner is live, remove that directory." >&2
    exit 75
  fi
  printf '%s %s\n' "$$" "$name" > "$lock/holder"
  _runner_gate_release "$gate"
  RUNNER_LOCK_PATH="$lock"
  RUNNER_OWNS_LOCK=1
  trap runner_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
}

runner_sweep_stale() {
  local f
  while IFS= read -r -d '' f; do
    echo "runner_guard: removing a leftover copy of an older runner: $f" >&2
    rm -f "${WT:?}/$f"
  done < <(git -C "$WT" ls-files -o --exclude-standard -z -- 'docs/zz-*')
  find "$WT/docs" -depth -type d -name 'zz-*' -empty -delete 2>/dev/null
  return 0
}

runner_track() {
  RUNNER_COPIES+=("$@")
}

runner_at_exit() {
  RUNNER_EXIT_HOOKS+=("$@")
}

runner_answer() {
  if [ "$(runner_app_mode)" = standin ] || [ "$(runner_app_mode)" = real ]; then printf '%s\n' reviewed; else printf '%s\n' "$1"; fi
}

runner_app_mode() {
  case "${PROSE_EDIT_APP_RUNNER:-auto}" in
    auto|1|standin) echo standin ;;
    real) echo real ;;
    0|off|none) echo off ;;
    *) echo invalid ;;
  esac
}

runner_app_valid() {
  [ "$(runner_app_mode)" != invalid ] && return 0
  echo "runner_guard.bash: PROSE_EDIT_APP_RUNNER=${PROSE_EDIT_APP_RUNNER} is not one of auto, 1, standin, real, 0, off, none. Nothing ran: an unknown value is a typo, and reading it as one of the others would run the wrong thing." >&2
  return 2
}

runner_standin_python() {
  if [ -n "${PROSE_EDIT_STANDIN_PYTHON:-}" ]; then printf '%s\n' "$PROSE_EDIT_STANDIN_PYTHON"
  elif [ -x "$WT/.venv/bin/python" ]; then printf '%s\n' "$WT/.venv/bin/python"
  else printf '%s\n' python3; fi
}

# Before any session: a stand-in that cannot start dies inside claude's MCP child, where nobody sees it, and the run
# then looks like a real "app missing" after paid sessions.
_runner_standin_importable() {
  "$(runner_standin_python)" -c 'import mcp.server.mcpserver' >/dev/null 2>&1
}

runner_app_ready() {
  runner_app_valid || return 2
  case "$(runner_app_mode)" in
    off) return 1 ;;
    real) return 0 ;;
  esac
  _runner_standin_importable && return 0
  local why
  why="$(runner_standin_python) cannot import mcp.server.mcpserver, so the stand-in MarkupEditor server cannot start. Set PROSE_EDIT_STANDIN_PYTHON to an interpreter that has the mcp package (the checkout's .venv has it: run 'uv sync')."
  case "${PROSE_EDIT_APP_RUNNER:-auto}" in
    1|standin) echo "runner_guard.bash: $why" >&2; return 2 ;;
  esac
  RUNNER_NO_APP_REASON="a path run reviews its edits in the MarkupEditor app, which a headless claude -p session cannot drive, and the stand-in that stands in for it did not start: $why"
  return 1
}

runner_announce_standin() {
  [ "$(runner_app_mode)" = standin ] || return 0
  [ "${2:-}" = force ] || [ ! -f "$1/standin-notice.txt" ] || return 0
  local line
  line="STAND-IN: no MarkupEditor app is available in a headless run, so the path-run sessions of this run use markup_standin.py (recorded replies, the author's decisions scripted in markup_standin_decisions.json). A PASS here is a harness measurement, not a run in the app. PROSE_EDIT_APP_RUNNER=0 makes path runs NOT-RUN instead; PROSE_EDIT_APP_RUNNER=real says the caller wired a real MarkupEditor into the session."
  mkdir -p "$1" && printf '%s\n' "$line" > "$1/standin-notice.txt"
  printf '%s\n' "$line" >&2
}

runner_turn_applied() {
  [ -f "$1/$2.jsonl" ] || return 1
  python3 - "$1/$2.jsonl" <<'PY'
import json, sys
for line in open(sys.argv[1], encoding="utf-8"):
    try:
        ev = json.loads(line)
    except ValueError:
        continue
    content = (ev.get("message") or {}).get("content") if isinstance(ev, dict) else None
    for block in content if isinstance(content, list) else []:
        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "Bash":
            command = str((block.get("input") or {}).get("command", ""))
            if "review.py" in command and " apply" in command and "--dry-run" not in command:
                sys.exit(0)
sys.exit(1)
PY
}

runner_standin_reset() {
  rm -f "$1/markup-standin-state.json" "$1"/markup-standin-state.json.*.tmp
}
