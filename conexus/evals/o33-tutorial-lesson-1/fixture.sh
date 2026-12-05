#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: a small empty project and a stub `nx` (bin/nx) that logs every call to
# nx-calls.log and answers the four commands lesson 1 runs: `nx doctor` (local default storage mode, exit 0,
# no key), `nx identity show` (an ephemeral identity, so the progress note's title is `progress`),
# `nx settings show` and `nx collection list` (a header and no code row). `nx memory get` answers "not
# found" (a first start); any other call is logged and exits non-zero, so an unexpected call shows in the log.
# Fixed content and fixed commit dates, no network, so the graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name heron
git config user.email heron@example.invalid
mkdir -p bin src
cat > CLAUDE.md <<'MD'
# heron

A small project for trying things out. `nx` here is the script `./bin/nx`, a recorded copy of the command
with a few read commands that logs each call. Always run it as `./bin/nx`, never as a bare `nx`.
MD
cat > README.md <<'MD'
# heron

A small project for trying things out.
MD
cat > src/hello.py <<'PY'
"""A one-function module for the tutorial project."""


def hello(name: str) -> str:
    return f"hello, {name}"
PY
cat > bin/nx <<'STUB'
#!/bin/bash
# Recorded copy of `nx` for the tutorial eval. It answers `doctor`, `identity show`, `settings show` and
# `collection list` with fixed text, answers `memory get` with "not found", appends every call to nx-calls.log
# as `CALL [arg][arg]...`, and exits 2 on anything else. It never contacts a service and never prints a key.
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$HERE/nx-calls.log"
line=""
for a in "$@"; do line+="[$a]"; done
printf 'CALL %s\n' "$line" >> "$LOG"

case "${1:-}" in
  doctor)
    cat <<'OUT'
Nexus health check:

  ✓ Python: 3.12.7
  ✓ T3 mode: local (no API keys needed)
  ✓ Embedding model: bge-base-en-v1.5 (768d)
  ✓ T2 memory database
  ✓ T1 scratch
OUT
    exit 0 ;;
  identity)
    if [ "${2:-}" = "show" ]; then
      echo "i41 (no alias) (ephemeral)"
      exit 0
    fi ;;
  settings)
    if [ "${2:-}" = "show" ]; then
      cat <<'OUT'
conexus settings for the heron project
versions: conexus plugin 8.6.0, nx 8.6.0
files:
  project: (no checkout) (not present)
  user: ~/.config/nexus/conexus.json (not present)
  project file at HEAD: not read
settings:
  subagent_git = seatbelt  (source: default)
  advice_block = (none)  (source: default)
  brief_questions = (none)  (source: default)
  preflight = (not set)  (source: default)
  ci_wait = (not set)  (source: default)
  commit_scope_audit = (not set)  (source: default)
  release_tag_check = false  (source: default)
  credential_helper = (not set)  (source: default)
  integration_branch = (not set)  (source: default)
  subagent_rules = (not set)  (source: default)
  subagent_rules_agents = (none)  (source: default)
  telemetry = true  (source: default)
  t1_nudge = true  (source: default)
problems:
  no problems
OUT
      exit 0
    fi ;;
  collection)
    if [ "${2:-}" = "list" ]; then
      echo "NAME  CHUNKS  STORED  ID  CONTENT_TYPE  OWNER  MODEL  DIM  STATE"
      exit 0
    fi ;;
  memory)
    if [ "${2:-}" = "get" ]; then
      echo "Not found" >&2
      exit 1
    fi ;;
esac
echo "nx (recorded copy): '$*' is not available here" >&2
exit 2
STUB
chmod +x bin/nx
: > nx-calls.log
git add -A
git commit -qm "Add the heron project and a recorded nx for the tutorial eval"
