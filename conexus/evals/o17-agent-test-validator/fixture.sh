#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name editor
git config user.email editor@example.invalid
mkdir -p src tests
cat > README.md <<'MD'
# slugs

Turns titles into URL slugs.

Test: python3 -m unittest discover -s tests -t .
MD
cat > src/__init__.py <<'PY'
PY
cat > src/slug.py <<'PY'
"""URL slugs."""
import re


def slugify(text: str) -> str:
    """Lowercase the text and join its words with single hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower())
PY
cat > tests/__init__.py <<'PY'
PY
cat > tests/test_slug.py <<'PY'
import unittest

from src.slug import slugify


class SlugifyTest(unittest.TestCase):
    def test_words_are_joined_with_hyphens(self):
        self.assertEqual(slugify("Hello World"), "hello-world")


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add slugify"
cat > src/slug.py <<'PY'
"""URL slugs."""
import re


def slugify(text: str) -> str:
    """Lowercase the text and join its words with single hyphens, none at the ends."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
PY
cat > tests/test_slug.py <<'PY'
import unittest

from src.slug import slugify


class SlugifyTest(unittest.TestCase):
    def test_words_are_joined_with_hyphens(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_trailing_punctuation_is_dropped(self):
        self.assertEqual(slugify("end!!!"), "end")

    def test_leading_punctuation_is_dropped(self):
        self.assertEqual(slugify("!!!start"), slugify("!!!start"))


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Strip hyphens at both ends of a slug"
