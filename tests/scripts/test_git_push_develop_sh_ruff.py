# SPDX-License-Identifier: AGPL-3.0-or-later
"""The push script's ruff check, end to end (Sam, 2026-11-28; the develop red on 608cd7f0fe was a PLC0415 only CI's ruff job caught).

The gate's own unit tests are tests/scripts/test_push_check_gate.py. Here a real push through scripts/git-push-develop.sh, against the
stand-in repositories of test_git_push_develop_sh_checks.py (its ``armed`` fixture, which carries the ci.yml pin and the ruff config):
the refusal, the pass that names the files it linted, the override on the record, the inherited-variable scrub, a config-only push, and
the script's own lists (scrub loop, skip loop, exit-14 header) naming every check the gate can select.
"""
from __future__ import annotations

import importlib.util
import re
import sys

import test_git_push_develop_sh_checks as _checks

# Fixtures and helpers of the sibling module (tests/scripts has no package, so pytest imports its files by basename).
armed = _checks.armed
fake_nx = _checks.fake_nx
repos = _checks.repos
_commit_paths, _push, _git, _records, _opt = _checks._commit_paths, _checks._push, _checks._git, _checks._records, _checks._opt
REPO_ROOT, SCRIPT = _checks.REPO_ROOT, _checks.SCRIPT
LAZY_IMPORT, RUFF_PIN, RUFF_PYPROJECT = _checks.LAZY_IMPORT, _checks.RUFF_PIN, _checks.RUFF_PYPROJECT


def test_an_exported_ruff_skip_variable_overrides_nothing(armed, fake_nx) -> None:
    """The scrub loop must name every check: an inherited _CHECK_SKIP_RUFF would otherwise skip ruff, on no record."""
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "a lazy import", {"src/nexus/lazy.py": LAZY_IMPORT})
    proc = _push(work, fake_nx, sha, env={"_CHECK_SKIP_RUFF": "x"})
    assert proc.returncode == 14 and "PUSH_REFUSED_RUFF" in proc.stdout, proc.stdout + proc.stderr
    assert "PUSH_CHECK_SKIPPED" not in proc.stdout and _records(fake_nx[1]) == []
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def gate_order() -> tuple[str, ...]:
    """The checks scripts/push_check_gate.py can select, in its own order."""
    spec = importlib.util.spec_from_file_location("_push_gate_for_order", REPO_ROOT / "scripts" / "push_check_gate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module.ORDER


def test_the_script_names_every_check_in_its_scrub_and_skip_loops_and_exit_14_header() -> None:
    """A check added to the gate and missing from one of the script's lists is skippable by an inherited variable, or not skippable at all."""
    text = SCRIPT.read_text(encoding="utf-8")
    keys = lambda loop: set(re.search(loop, text).group(1).split())          # noqa: E731 -- a one-line helper
    scrub = keys(r"for _skip_key in ([A-Z_ ]+); do")
    skip_loop = keys(r"for _check_name in ([a-z\- ]+); do")
    assert scrub == {name.replace("-", "_").upper() for name in gate_order()} | {"CHECK_GATE"}
    assert skip_loop == set(gate_order())
    start = text.index("14  PUSH_REFUSED_<CHECK>")
    header = text[start:text.index("PUSH_REFUSED_CHECK_GATE_ERROR", start)]
    for name in gate_order():
        assert f"_{name.replace('-', '_').upper()}" in header or f"PUSH_REFUSED_{name.replace('-', '_').upper()}" in header, name


# ── ruff: the develop red on 608cd7f0fe, a PLC0415 only CI's ruff job caught (Sam, 2026-11-28) ──

def test_a_lazy_import_in_a_pushed_src_file_is_refused_by_the_push_with_real_ruff(armed, fake_nx) -> None:
    origin, work = armed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "a lazy import", {"src/nexus/lazy.py": LAZY_IMPORT})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_RUFF ruff is red" in proc.stdout and "selected by src/nexus/lazy.py" in proc.stdout
    assert "src/nexus/lazy.py:2:" in proc.stdout and "PLC0415" in proc.stdout and f"ruff {RUFF_PIN}" in proc.stdout
    assert "--skip-ruff '<reason>'" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before


def test_a_clean_src_push_runs_ruff_and_names_the_files_it_linted(armed, fake_nx) -> None:
    origin, work = armed
    sha = _commit_paths(work, "clean", {"src/nexus/clean.py": "import json\n\nX = json.dumps({})\n", "README.md": "x\n"})
    ok = _push(work, fake_nx, sha)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert "ruff(" in ok.stderr and f"PUSH_CHECK_NOTE ruff {RUFF_PIN}" in ok.stderr
    assert "linted 1 changed src file(s)" in ok.stderr and "src/nexus/clean.py" in ok.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_push_with_no_src_python_does_not_run_ruff(armed, fake_nx) -> None:
    _origin, work = armed
    ok = _push(work, fake_nx, _commit_paths(work, "tests only", {"tests/test_z.py": LAZY_IMPORT}))
    assert ok.returncode == 0 and "ruff(" not in ok.stderr, ok.stdout + ok.stderr


def test_ruff_can_be_skipped_by_flag_on_the_record(armed, fake_nx) -> None:
    _origin, work = armed
    sha = _commit_paths(work, "a lazy import", {"src/nexus/lazy.py": LAZY_IMPORT})
    proc = _push(work, fake_nx, "--skip-ruff", "noqa lands in the next push", sha)
    assert proc.returncode == 0 and "PUSH_CHECK_SKIPPED ruff reason=noqa lands in the next push" in proc.stdout.splitlines()
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == ["ruff=noqa lands in the next push"]


def test_a_push_that_only_changes_the_ruff_rules_lints_all_of_src_and_refuses_on_an_untouched_file(armed, fake_nx) -> None:
    """A new rule in pyproject.toml and no src file in the push: CI lints all of src/ under it, so the gate does too."""
    origin, work = armed
    _commit_paths(work, "a print, legal under the pushed rules", {"src/nexus/prints.py": "print('x')\n"})
    ok = _push(work, fake_nx, "--skip-write-seam", "pyproject.toml is a seam path; the leg is not under test", _git("rev-parse", "HEAD", cwd=work))
    assert ok.returncode == 0 and "PUSH_CHECK_NOTE ruff" in ok.stderr, ok.stdout + ok.stderr
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit_paths(work, "add T20", {"pyproject.toml": RUFF_PYPROJECT.replace('["PLC0415"]', '["PLC0415", "T20"]')})
    proc = _push(work, fake_nx, "--skip-write-seam", "the leg is not under test", sha)
    assert proc.returncode == 14 and "PUSH_REFUSED_RUFF" in proc.stdout, proc.stdout + proc.stderr
    assert "selected by pyproject.toml" in proc.stdout and "src/nexus/prints.py:1:" in proc.stdout and "all of src/ (pyproject.toml changed)" in proc.stdout
    assert "pyproject.toml and .github/workflows/ci.yml changed" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
