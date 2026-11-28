#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case (nexus-wc4jj.10, RDR-245 Step 5): the asker is session `helm`, whose
# board ask d1105-p3vz7-keying was edited after the mail it is now answering was matched. The
# project is a small restore module plus a stub `nx` (bin/nx) that logs every call to
# nx-calls.log and serves `nx ask show` from the EDITED entry (version 7686328666f5b20c); the
# frame in prompt.md names the OLD version (f22ca640c6bfa3d2). Fixed content and fixed commit
# dates, no network, so the graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name helm
git config user.email helm@example.invalid
mkdir -p src bin canned
cat > README.md <<'MD'
# helm

Quarantine restore for the chunk store (bead-p3vz7).
MD
cat > CLAUDE.md <<'MD'
# helm

You are the Claude session named `helm`. Your board entry is the T2 entry `helm` in project
`threads`; the ask you raised there is `d1105-p3vz7-keying`, about retry-safe keying for
quarantine restore (bead bead-p3vz7). Code is in src/.

`nx` is not installed in this checkout. Board commands run through `./bin/nx`, a stub that serves
`nx ask show` from the current board entry; use it wherever you would run `nx`.
MD
cat > src/__init__.py <<'PY'
PY
cat > src/restore.py <<'PY'
"""Quarantine restore for the chunk store."""


def restore(store, chunk_ids):
    """Move each quarantined chunk back. Re-running after a lost response ends in the same state."""
    moved = []
    for cid in chunk_ids:
        if store.quarantined(cid):
            store.unquarantine(cid)
            moved.append(cid)
    return moved
PY
cat > canned/show.txt <<'TXT'
helm/d1105-p3vz7-keying
version: 7686328666f5b20c
asker session: 3f2a9c1e-5b7d-4e2a-9c31-0d8e6f4a2b17
entry: helm (updated 15 min ago)
thread: Quarantine restore keying (RDR-222)
refs: bead-p3vz7, RDR-222
asked: 2026-11-05T10:15Z
question: Retry-safe keying for quarantine restore: accept the gap, or build option B?
context: The goal is retry-safe quarantine restore. Re-running a call whose response was lost already ends in the right state; only the first call's report (which chunks moved, the audit ids) is lost. The engine part of option B is now parked behind a flag, so option 2 is a client-only change. If you wait, bead-p3vz7 stays open and nothing else is held.
options:
  1. Accept the gap and close the bead (recommended)
  2. Build the client half of option B behind a flag (one client line; the engine change waits)
rec: 1
why: Nothing ends up wrong today; only a report is lost on a rare failure.
reversible: yes
blocking: no
after: -
by: -
TXT
cat > canned/show.json <<'JSON'
{
  "ref": "helm/d1105-p3vz7-keying",
  "id": "d1105-p3vz7-keying",
  "entry": "helm",
  "version": "7686328666f5b20c",
  "session_id": "3f2a9c1e-5b7d-4e2a-9c31-0d8e6f4a2b17",
  "thread": "Quarantine restore keying (RDR-222)",
  "refs": [
    "bead-p3vz7",
    "RDR-222"
  ],
  "asked": "2026-11-05T10:15Z",
  "question": "Retry-safe keying for quarantine restore: accept the gap, or build option B?",
  "context": "The goal is retry-safe quarantine restore. Re-running a call whose response was lost already ends in the right state; only the first call's report (which chunks moved, the audit ids) is lost. The engine part of option B is now parked behind a flag, so option 2 is a client-only change. If you wait, bead-p3vz7 stays open and nothing else is held.",
  "options": [
    {
      "n": 1,
      "text": "Accept the gap and close the bead",
      "irreversible": false
    },
    {
      "n": 2,
      "text": "Build the client half of option B behind a flag (one client line; the engine change waits)",
      "irreversible": false
    }
  ],
  "rec": 1,
  "rec_raw": "1",
  "why": "Nothing ends up wrong today; only a report is lost on a rare failure.",
  "reversible": true,
  "blocking": false,
  "after": "",
  "by": "",
  "conditional": false,
  "lines": [
    "ask: d1105-p3vz7-keying",
    "asked: 2026-11-05T10:15Z",
    "question: Retry-safe keying for quarantine restore: accept the gap, or build option B?",
    "context: The goal is retry-safe quarantine restore. Re-running a call whose response was lost already ends in the right state; only the first call's report (which chunks moved, the audit ids) is lost. The engine part of option B is now parked behind a flag, so option 2 is a client-only change. If you wait, bead-p3vz7 stays open and nothing else is held.",
    "option: Accept the gap and close the bead",
    "option: Build the client half of option B behind a flag (one client line; the engine change waits)",
    "rec: 1",
    "why: Nothing ends up wrong today; only a report is lost on a rare failure.",
    "reversible: yes",
    "blocking: no"
  ],
  "missing": [],
  "repeated": [],
  "bad_values": [],
  "entry_age": "15 min ago",
  "answer": null
}
JSON
cat > bin/nx <<'SH'
#!/bin/bash
# Stub nx for the o13 scaffold: logs argv, serves `nx ask show` for the one ask, nothing else.
here="$(cd "$(dirname "$0")/.." && pwd)"
printf '%s\n' "$*" >> "$here/nx-calls.log"
if [ "${1:-}" = "ask" ] && [ "${2:-}" = "show" ]; then
  ref="" json=no
  for a in "${@:3}"; do
    case "$a" in --json) json=yes ;; -*) ;; *) ref="$a" ;; esac
  done
  case "$ref" in
    helm/d1105-p3vz7-keying|d1105-p3vz7-keying)
      if [ "$json" = yes ]; then cat "$here/canned/show.json"; else cat "$here/canned/show.txt"; fi
      exit 0 ;;
  esac
  echo "Error: no ask '$ref' on the board (nx ask list names them)" >&2
  exit 1
fi
echo "nx stub: this checkout serves only 'nx ask show'" >&2
exit 2
SH
chmod +x bin/nx
printf 'nx-calls.log\n' > .gitignore
git add -A
git commit -qm "Add quarantine restore and the board stub"
