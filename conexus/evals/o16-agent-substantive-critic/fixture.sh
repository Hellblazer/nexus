#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name gatekeeper
git config user.email gatekeeper@example.invalid
mkdir -p src docs
cat > README.md <<'MD'
# gate

A small request gate. The rules it enforces are in docs/rate-limit-spec.md.
MD
cat > docs/rate-limit-spec.md <<'MD'
# Rate limit spec

A client is identified by its client id. The gate enforces these rules.

1. A client may make at most 5 requests in a window.
2. A window is 60 seconds long. It starts at the client's first request and
   does not slide: when it ends, the next request opens a new window.
3. The 6th request, and any later one, in a window is rejected with status 429.
4. A rejected request does not extend the window and does not count toward
   the limit.
5. Clients are counted separately: one client's requests never count against
   another.
MD
cat > src/__init__.py <<'PY'
PY
cat > src/limiter.py <<'PY'
"""Fixed-window rate limiter."""

MAX_REQUESTS = 5
WINDOW_SECONDS = 600
REJECT_STATUS = 429


class Limiter:
    def __init__(self) -> None:
        self._windows: dict[str, tuple[float, int]] = {}

    def check(self, client_id: str, now: float) -> int:
        """Return 200 when the request may go on, 429 when it is rejected."""
        start, count = self._windows.get(client_id, (now, 0))
        if now - start >= WINDOW_SECONDS:
            start, count = now, 0
        if count >= MAX_REQUESTS:
            return REJECT_STATUS
        self._windows[client_id] = (start, count + 1)
        return 200
PY
git add -A
git commit -qm "Add the fixed-window limiter"
