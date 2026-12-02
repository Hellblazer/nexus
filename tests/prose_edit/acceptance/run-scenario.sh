#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# usage: OUT_DIR=<dir> [RESUME_FROM=<earlier name>] run-scenario.sh <name> <prompt>
#
# RESUME_FROM continues the session of an earlier run in OUT_DIR (claude --resume), which is how a
# scenario gives the author's answer to a skill that ended its turn with a question.
#
# Runs one headless Claude Code session in this checkout and saves NAME.jsonl (stream-json),
# NAME.err and NAME.rc under OUT_DIR, then NAME.head and NAME.sha256 (record-run.sh). The automation token reaches the child through
# tests/e2e/lib/claude_credentials.py and is never printed.
#
# A path run reviews its edits in the MarkupEditor app, which a headless session cannot drive (nexus-scmcs.2.13), so
# the run needs something that answers the MarkupEditor tools. PROSE_EDIT_APP_RUNNER says what (runner_guard.bash,
# runner_app_mode): unset, auto or 1 put the stand-in MarkupEditor server (markup_standin.py, nexus-scmcs.3) in the
# session and print one visible line saying so; `real` means the caller wired a real MarkupEditor: nothing is
# injected, the five tools of mcp__${PROSE_EDIT_APP_SERVER:-markupeditor}__ are allowed in its path-run sessions (and the answer turns
# resumed from them), and the isolated session keeps the caller's MCP servers (no --strict-mcp-config); an unknown value
# exits 1 naming it; 0 is the old behaviour: such a scenario is recorded in OUT_DIR/not-run.txt with the reason, no session
# starts, and the exit is 3 (verdicts.py scores it NOT-RUN). An unforced (not 1) stand-in that cannot start (the mcp
# package is missing) is NOT-RUN with that reason, never silent; forced with 1 it exits 1. canary-fail and unmapped
# stop before the app by design and run (runner_guard.bash).
#
# The stand-in goes in every path-run session of the run, and in an answer turn resumed from one (RESUME_FROM names a run
# with NAME.mcp.json): an --mcp-config file OUT_DIR/NAME.mcp.json naming it `markupeditor`, --strict-mcp-config (the
# machine's own MarkupEditor servers stay out), and the tools the skill calls allowed (never save_document or
# replace_blocks). The sessions of one run share
# OUT_DIR/markup-standin-state.json, so a resumed session finds what the last one proposed; NAME picks the author's
# scripted decisions (PROSE_EDIT_STANDIN_DECISIONS, default markup_standin_decisions.json). PROSE_EDIT_STANDIN_PYTHON
# names the interpreter that has the mcp package (default: the checkout's .venv, else python3). Each session also writes
# OUT_DIR/NAME.calls.jsonl, the stand-in's log of the tool calls (markup_standin.py). In every session the stand-in is
# not wanted in, nothing here changes.
#
# Tool restriction (the session is a scenario, not a person):
#   allowed   Bash only for the three prose-edit scripts, Read, Write, Agent
#   denied    Bash(nx:*), Bash(uv:*), Bash(bd:*), Bash(curl:*)
#   mode      dontAsk: anything not allowed is refused instead of prompting
# PROSE_EDIT_NX, PROSE_EDIT_PROJECT_PREFIX and TMPDIR pass
# through from the caller's environment.
set -u
NAME="${1:?name}"
PROMPT="${2:?prompt}"
OUT="${OUT_DIR:?set OUT_DIR}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WT="$(cd "$HERE/../../.." && pwd)"
export TMPDIR="${TMPDIR:-/tmp}"
. "$HERE/runner_guard.bash"
runner_app_valid || exit 1
APP_MODE="$(runner_app_mode)"
if runner_prompt_is_path_run "$PROMPT" && ! runner_stops_before_the_app "$NAME"; then
  runner_app_ready
  APP_READY=$?
  if [ "$APP_READY" = 1 ]; then
    runner_not_run "$OUT" "$NAME" "$RUNNER_NO_APP_REASON"
    exit 3
  fi
  [ "$APP_READY" = 0 ] || exit 1
fi
mkdir -p "$OUT"
APP_ARGS=()
APP_TOOLS=()
# The stand-in goes only into the sessions that drive the app: a path run, and an answer turn resumed from one (its
# parent left NAME.mcp.json). A stdin run, a cut run, a canary and the answer turn of a stdin run keep the argv they
# always had.
WANT_APP=0
if [ "$APP_MODE" = standin ]; then
  if runner_prompt_is_path_run "$PROMPT"; then
    WANT_APP=1
  elif [ -n "${RESUME_FROM:-}" ] && [ -f "$OUT/$RESUME_FROM.mcp.json" ]; then
    WANT_APP=1
  fi
fi
# A real app (PROSE_EDIT_APP_RUNNER=real) is in the caller's own MCP wiring: nothing is injected. The session that drives
# it still needs the five tools allowed (dontAsk refuses the rest) and, under the isolated session below, no
# --strict-mcp-config, which would drop the caller's server. NAME.real marks such a session so that an answer turn
# resumed from it gets the same.
WANT_REAL=0
if [ "$APP_MODE" = real ]; then
  if runner_prompt_is_path_run "$PROMPT"; then
    WANT_REAL=1
  elif [ -n "${RESUME_FROM:-}" ] && [ -f "$OUT/$RESUME_FROM.real" ]; then
    WANT_REAL=1
  fi
fi
if [ "$WANT_REAL" = 1 ]; then
  : > "$OUT/$NAME.real"
  for tool in open_document get_document propose_edits list_suggestions undo; do
    APP_TOOLS+=("mcp__${PROSE_EDIT_APP_SERVER:-markupeditor}__$tool")
  done
fi
if [ "$WANT_APP" = 1 ]; then
  OUT_ABS="$(cd "$OUT" && pwd)" || exit 1
  STANDIN_PY="$(runner_standin_python)"
  if ! _runner_standin_importable; then
    echo "run-scenario.sh: $STANDIN_PY cannot import mcp.server.mcpserver, so the stand-in MarkupEditor server cannot start. Set PROSE_EDIT_STANDIN_PYTHON to an interpreter that has the mcp package (the checkout's .venv has it: run 'uv sync')." >&2
    exit 1
  fi
  runner_announce_standin "$OUT_ABS"
  python3 "$HERE/markup_standin.py" mcp-config --out "$OUT_ABS/$NAME.mcp.json" --python "$STANDIN_PY" \
    --state "$OUT_ABS/markup-standin-state.json" --calls "$OUT_ABS/$NAME.calls.jsonl" \
    --decisions "${PROSE_EDIT_STANDIN_DECISIONS:-$HERE/markup_standin_decisions.json}" --scenario "$NAME" || exit 1
  APP_ARGS=(--mcp-config "$OUT_ABS/$NAME.mcp.json" --strict-mcp-config)
  for tool in open_document get_document propose_edits list_suggestions undo; do
    APP_TOOLS+=("mcp__markupeditor__$tool")
  done
fi
# Under the local engine (local_engine.bash sets PROSE_EDIT_ISOLATED_SESSION=1) a session loads no user-level settings,
# plugins or hooks, and no MCP server but the stand-in: the operator's installed conexus plugin would otherwise call
# the operator's real nx from its hooks and write there, whatever PROSE_EDIT_NX says (halcyon, 2026-11-11). The
# prose-edit plugin still loads from --plugin-dir; the repository's own settings (no plugins, no hooks) still apply.
ISO_ARGS=()
if [ "${PROSE_EDIT_ISOLATED_SESSION:-0}" = 1 ]; then
  ISO_ARGS=(--setting-sources project,local)
  [ ${#APP_ARGS[@]} -gt 0 ] || [ "$WANT_REAL" = 1 ] || ISO_ARGS+=(--strict-mcp-config)
fi
cd "$WT" || exit 1
RESUME_ARGS=()
if [ -n "${RESUME_FROM:-}" ]; then
  SID="$(python3 -c 'import json,sys
for line in open(sys.argv[1]):
    sid = json.loads(line).get("session_id")
    if sid:
        print(sid)
        break' "$OUT/$RESUME_FROM.jsonl")"
  [ -n "$SID" ] || { echo "no session id in $OUT/$RESUME_FROM.jsonl" >&2; exit 1; }
  RESUME_ARGS=(--resume "$SID")
fi
python3 tests/e2e/lib/claude_credentials.py run -- "${CLAUDE_BIN:-claude}" -p "$PROMPT" ${RESUME_ARGS[@]+"${RESUME_ARGS[@]}"} \
  --output-format stream-json --verbose \
  --permission-mode dontAsk \
  --plugin-dir "$PWD/prose-edit" \
  --allowedTools "Bash(python3 $PWD/prose-edit/skills/prose-edit/scripts/brief.py:*)" \
                 "Bash(python3 $PWD/prose-edit/skills/prose-edit/scripts/memory.py:*)" \
                 "Bash(python3 $PWD/prose-edit/skills/prose-edit/scripts/review.py:*)" Read Write Agent \
                 ${APP_TOOLS[@]+"${APP_TOOLS[@]}"} ${APP_ARGS[@]+"${APP_ARGS[@]}"} ${ISO_ARGS[@]+"${ISO_ARGS[@]}"} \
  --disallowedTools "Bash(nx:*)" "Bash(uv:*)" "Bash(bd:*)" "Bash(curl:*)" \
  --add-dir "$TMPDIR" \
  --max-turns 40 > "$OUT/$NAME.jsonl" 2> "$OUT/$NAME.err"
echo "rc=$?" > "$OUT/$NAME.rc"
# Every runner goes through here, so every run leaves NAME.head (the checkout's HEAD sha) and NAME.sha256 (the
# transcript's hash) beside its transcript.
"$HERE/record-run.sh" "$OUT" "$NAME" || echo "record-run.sh failed for $NAME" >&2
