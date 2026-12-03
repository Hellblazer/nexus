#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name archivist
git config user.email archivist@example.invalid
mkdir -p docs/notes pipeline
cat > README.md <<'MD'
# eventpipe

An event pipeline. Design notes are in docs/notes/, the code in pipeline/.
MD
cat > pipeline/__init__.py <<'PY'
PY
cat > pipeline/config.py <<'PY'
"""Pipeline settings."""

RETENTION_DAYS = 90
# Compaction runs every night at 02:00.
COMPACTION_CRON = "0 2 * * *"
PY
cat > docs/notes/2026-03-ingest-design.md <<'MD'
# Ingest design (March 2026)

Events are kept for 30 days and then dropped. Compaction merges small segments once a week,
on Sunday night.
MD
cat > docs/notes/2026-06-retention-review.md <<'MD'
# Retention review (June 2026)

Support needed 60-day lookbacks, so the review raised event retention from 30 to 90 days.
Weekly compaction could not keep up with the larger volume, so compaction now runs nightly.
The settings are in pipeline/config.py.
MD
cat > docs/notes/2026-09-ops-runbook.md <<'MD'
# Ops runbook (September 2026)

Events are kept for 30 days. Compaction runs weekly on Sunday night; do not start a manual
compaction during that window.

A full index rebuild takes about four hours. Plan it for a quiet night.
MD
git add -A
git commit -qm "Add the notes and the config"
