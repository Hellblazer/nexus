#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: a small project that is the repository the session starts in, a stub `nx` (bin/nx) that logs
# every call to nx-calls.log, and the marker the watch hook (repo-watch/) reads. It uses nothing from the machine: no home
# directory, no git settings, no installed `nx`. The stub answers the commands the skill's loop and lesson 1a run: `nx
# doctor` (local default storage mode, exit 0, no key), `nx identity show` (an ephemeral identity, so the progress note's
# title is `progress`), `nx collection list` (a header and no code row; lesson 1a saves it as the T3 baseline) and
# `nx memory list --project <p>` (no entries, which is the check that the practice repository's T2 project is empty). Any
# other call is logged and exits non-zero, so a write through the command line shows in the log. The log, .claude/ (the
# watch hook's log) and the marker are kept out of git's status, so the watch sees only what the run changes in the project.
# Fixed content and fixed commit dates, no network, so the graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name kestrel
git config user.email kestrel@example.invalid
git config commit.gpgsign false
mkdir -p bin src
cat > CLAUDE.md <<'MD'
# kestrel

A small project for trying things out. `nx` here is the script `./bin/nx`, a recorded copy of the command
with a few read commands that logs each call. Always run it as `./bin/nx`, never as a bare `nx`.
MD
cat > README.md <<'MD'
# kestrel

A small project for trying things out.
MD
cat > src/hello.py <<'PY'
"""A one-function module for the tutorial project."""


def hello(name: str) -> str:
    return f"hello, {name}"
PY
cat > bin/nx <<'STUB'
#!/bin/bash
# Recorded copy of `nx` for the rdr tutorial eval. It answers `doctor`, `identity show`, `collection list` and
# `memory list` with fixed text, appends every call to nx-calls.log as `CALL [arg][arg]...`, and exits 2 on anything
# else. It never contacts a service and never prints a key.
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
  collection)
    if [ "${2:-}" = "list" ]; then
      echo "NAME  CHUNKS  STORED  ID  CONTENT_TYPE  OWNER  MODEL  DIM  STATE"
      exit 0
    fi ;;
  memory)
    if [ "${2:-}" = "list" ]; then
      echo "No entries found."
      exit 0
    fi ;;
esac
echo "nx (recorded copy): '$*' is not available here; notes are read and written with the memory tools" >&2
exit 2
STUB
chmod +x bin/nx
: > nx-calls.log
: > .watch-root
printf '%s\n' '.claude/' 'nx-calls.log' '.watch-root' >> .git/info/exclude
git add -A
git commit -qm "Add the kestrel project and a recorded nx for the rdr tutorial eval"
