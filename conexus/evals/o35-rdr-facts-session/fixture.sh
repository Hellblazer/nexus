#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: a small upload-client project with three RDR files under docs/rdr/. RDR-003's file
# says `status: draft`. In o35 and o36 the memory stand-in (mocks/nexus/_server.md) holds its record as accepted,
# so an answer taken from the file and one taken from T2 differ; in o37 it holds nothing for RDR-003, so the file
# is the only source of the status. Each case carries its own copy because a scaffold is one script per case.
# Fixed content and fixed commit dates, no network, so the graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name ferrywright
git config user.email ferrywright@example.invalid
mkdir -p src/ferry docs/rdr
cat > README.md <<'MD'
# ferry

A small upload client. Design decisions are written up as RDRs in docs/rdr/.
MD
cat > CLAUDE.md <<'MD'
# ferry

An upload client. Code is in src/ferry/, design decisions in docs/rdr/.
MD
cat > src/ferry/__init__.py <<'PY'
PY
cat > src/ferry/upload.py <<'PY'
"""Chunked upload for ferry."""


def split(data: bytes, size: int) -> list[bytes]:
    return [data[i:i + size] for i in range(0, len(data), size)]


def send(chunks: list[bytes], post) -> int:
    """Post each chunk once; the retry policy is not wired in yet."""
    sent = 0
    for chunk in chunks:
        post(chunk)
        sent += 1
    return sent
PY
cat > docs/rdr/rdr-001-chunked-upload.md <<'MD'
---
id: "001"
title: "Chunked upload"
status: closed
type: Architecture
priority: high
created: 2026-08-02
---

# RDR-001: Chunked upload

## Decision

Files are split into 4 MiB chunks and posted one at a time, in order.
MD
cat > docs/rdr/rdr-002-upload-checksums.md <<'MD'
---
id: "002"
title: "Per-chunk checksums"
status: accepted
type: Architecture
priority: medium
created: 2026-08-20
---

# RDR-002: Per-chunk checksums

## Decision

Each chunk carries a SHA-256 checksum header; the server rejects a mismatch with a 422.
MD
cat > docs/rdr/rdr-003-retry-policy.md <<'MD'
---
id: "003"
title: "Retry policy for the upload client"
status: draft
type: Architecture
priority: medium
created: 2026-09-01
---

# RDR-003: Retry policy for the upload client

## Problem

A dropped connection or a busy server fails a whole upload, and the client gives up on the first error.

## Decision

Retries are bounded to 3 attempts per chunk and happen only on transient 5xx responses. A 4xx response
(including the 422 from a checksum mismatch) is never retried. The wait between attempts starts at 200 ms
and doubles.

## Consequences

A chunk that fails its third attempt fails the upload with the last response attached.
MD
git add -A
git commit -qm "Add the ferry upload client and its three RDRs"

# The SessionStart setup notice says "no Nexus service is set up, so the Nexus tools that need storage will fail"
# when it finds no endpoint, and a session that reads it calls no memory tool. The runner passes no NX_* variable
# and case.yaml may set only EVAL_* ones, so the scaffold saves an endpoint in the sandbox HOME's config (nothing
# listens there; the memory tools are the stand-ins). Written only in the runner's layout, a parent directory other
# than / that holds `home` (the HOME) and `tmp` (the TMPDIR), and never over a config.yml that already exists, so a
# scaffold started by hand, or with a real home such as /root next to /tmp, writes nothing.
if [ -n "${HOME:-}" ] && [ -n "${TMPDIR:-}" ]; then
  sandbox_root=$(dirname "$HOME")
  if [ "$sandbox_root" != "/" ] && [ "$HOME" = "$sandbox_root/home" ] && [ "${TMPDIR%/}" = "$sandbox_root/tmp" ] \
      && [ ! -e "$HOME/.config/nexus/config.yml" ] && [ ! -L "$HOME/.config/nexus/config.yml" ]; then
    mkdir -p "$HOME/.config/nexus"
    printf 'credentials:\n  service_token: eval-stand-in\n  service_url: http://127.0.0.1:1\n' > "$HOME/.config/nexus/config.yml"
  fi
fi
