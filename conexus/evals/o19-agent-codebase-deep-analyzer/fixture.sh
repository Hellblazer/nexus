#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name loader
git config user.email loader@example.invalid
mkdir -p pipeline
cat > README.md <<'MD'
# pipeline

Loads, parses and reports on data files.
MD
cat > pipeline/__init__.py <<'PY'
PY
cat > pipeline/util.py <<'PY'
"""Small helpers with no dependencies of their own."""


def clean(line: str) -> str:
    return line.strip()
PY
cat > pipeline/loader.py <<'PY'
"""Reads a data file and hands its rows to the parser."""
from pipeline import parser
from pipeline.util import clean


def load(path: str) -> list:
    with open(path) as fh:
        return [parser.parse_row(clean(line)) for line in fh]
PY
cat > pipeline/parser.py <<'PY'
"""Turns one row into a record the schema accepts."""
from pipeline import schema


def parse_row(row: str) -> dict:
    return schema.validate(dict(zip(schema.FIELDS, row.split(","))))
PY
cat > pipeline/schema.py <<'PY'
"""Field names and record validation."""
from pipeline import loader

FIELDS = ("id", "name", "amount")


def validate(record: dict) -> dict:
    if not record.get("id"):
        raise ValueError(f"record without an id in {loader.__name__}")
    return record
PY
cat > pipeline/report.py <<'PY'
"""Prints a summary of a loaded file."""
from pipeline import loader


def summary(path: str) -> str:
    return f"{len(loader.load(path))} rows"
PY
git add -A
git commit -qm "Add the pipeline modules"
