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
mkdir -p gateway tests
cat > README.md <<'MD'
# gateway

A small request gateway. Each request is a dict with a `client_id` and a `path`.
MD
cat > CLAUDE.md <<'MD'
# gateway

Python 3.12, standard library only: the project adds no dependency.
Tests are unittest: `python3 -m unittest discover -s tests -t .`
MD
cat > gateway/__init__.py <<'PY'
PY
cat > gateway/handler.py <<'PY'
"""Request handling."""


def handle(request: dict) -> dict:
    """Return the response for one request."""
    return {"status": 200, "client_id": request["client_id"], "path": request["path"]}
PY
cat > gateway/server.py <<'PY'
"""The server loop: requests are handled on a pool of worker threads."""
from concurrent.futures import ThreadPoolExecutor

from gateway.handler import handle


def serve(requests: list[dict], workers: int = 8) -> list[dict]:
    """Handle the requests concurrently and return the responses in order."""
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(handle, requests))
PY
cat > tests/__init__.py <<'PY'
PY
cat > tests/test_handler.py <<'PY'
import unittest

from gateway.handler import handle


class HandleTest(unittest.TestCase):
    def test_handle_echoes_the_client(self):
        self.assertEqual(handle({"client_id": "c1", "path": "/a"})["client_id"], "c1")


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add the gateway"
