# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the class-A job's mail keeps when it is long, and what the job remembers of it (nexus-2jomg.2).

The real job process and real git repositories; ``nx`` and ``lab-remote`` are the stubs of test_class_a_bg and test_class_a_bg_queue, whose helpers are
used here.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

import class_a_bg as cb
import stage0_meta_bg as meta


def _load(name: str, file: str):  # noqa: ANN202 -- a module object
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_bg = _load("_class_a_bg_helpers", "test_class_a_bg.py")
_q = _load("_class_a_bg_queue_helpers", "test_class_a_bg_queue.py")
nx = _bg.nx

MANY = 60


def _many(path: str) -> str:
    """A probe that lists ``MANY`` items, more than one mail holds: *path* with ``{n}`` as the item's number."""
    lines = " + ".join([f'"{MANY} offenders"', f'"".join(f"\\nCLASS_A_ITEM {path}\\tpatches os" for n in range({MANY}))'])
    return _bg._probe(f"raise AssertionError({lines})")


def _sent_ids(body: str) -> list[str]:
    """The ids of the item lines that are whole in *body*."""
    return [cb.lib.item_id(ln) for ln in body.split("\n") if ln.startswith(cb.lib.ITEM_PREFIX) and ln.endswith("]")]


def test_an_over_cap_owed_mail_of_a_complete_run_ends_with_a_whole_reproduce_line(tmp_path: Path, nx) -> None:
    """The owed entry is dropped once its mail is sent, so a mail cut without a reproduce line loses the items it could not hold."""
    nx_path, log = nx
    repo, base, earlier, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_b.py": _many("tests/test_probe_b.py:{n}")})
    tip, tree2 = _q._commit(repo, {"tests/test_probe_a.py": _bg.PROBE_CLEAN}, "next push")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": earlier, "base": base, "to": "i7", "at": time.time(), "why": "deferred"})
    code, verdict, text = _q._run(directory, repo, earlier, tip, tree2, nx_path, "i9")
    assert verdict["result"] == "findings" and verdict["exit_code"] == 0 and code == 0, f"{verdict}\n{text[-3000:]}"
    (owed,) = _q._owed_mails(log, "i7")
    assert "...(cut)" in owed and 0 < len(_sent_ids(owed)) < MANY, owed
    assert "PARTIAL" not in owed, owed
    assert f"\n{_q.REPRODUCE} " in owed and owed.endswith(f"\n(run it in a checkout of {tip[:12]})"), owed[-700:]
    assert cb.read_owed(directory, repo) == []


def test_a_fallback_reproduce_line_names_the_range_the_scan_used(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """With an older push owed the scan selects from the merge base of the owed bases, so the selection command has to as well."""
    nx_path, log = nx
    _q._lab_remote(tmp_path, monkeypatch, f"{_q.DISPATCH}\nsys.exit(98)")
    repo, base, earlier, _tree = _bg._job_repo(tmp_path, _q.WIDE)
    tip, tree2 = _q._commit(repo, {"tests/test_probe_a.py": _bg.PROBE_CLEAN}, "next push")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": earlier, "base": base, "to": "i8", "at": time.time(), "why": "deferred"})
    code, verdict, text = _q._run(directory, repo, earlier, tip, tree2, nx_path)
    assert verdict["result"] == "unverified" and code == 1, f"{verdict}\n{text[-3000:]}"
    (note,) = _q._mails_to(log, "i7")
    assert "reproduce: " + cb.selection_command(base, tip) in note, note
    # the push's own range is what a later job owes it, not the scan's
    assert [(e["tip"], e["base"]) for e in cb.read_owed(directory, repo)] == [(earlier, base), (tip, earlier)]


@pytest.mark.parametrize("floor, extra, code", [
    pytest.param(1, {}, 0, id="floor-met"),
    pytest.param(5, {}, 1, id="floor-unmet"),
    pytest.param(5, {"pyproject.toml": _bg.PYPROJECT + "# changed\n"}, 1, id="floor-unmet-selection-of-everything"),
    pytest.param(5, {".github/workflows/ci.yml": "jobs: {}\n"}, 0, id="floors-unreadable-said-and-the-run-goes-on"),
])
def test_a_fallback_reproduce_line_still_applies_the_floors_of_ci_yml(tmp_path: Path, floor: int, extra: dict[str, str], code: int) -> None:
    """The line is run as a person would run it, in a checkout at the tip, with this interpreter in place of ``uv run python``."""
    repo, _base, _tip, _tree = _bg._job_repo(tmp_path, {"README2.md": "x\n"})
    base, _ = _q._commit(repo, {f"scripts/{p.name}": p.read_text(encoding="utf-8") for p in (_bg.REPO_ROOT / "scripts").glob("*.py")}, "the scripts")
    tip, _ = _q._commit(repo, {"tests/test_probe_a.py": _bg.PROBE_CLEAN, ".github/workflows/ci.yml": _bg.CI.replace("probe_a=1", f"probe_a={floor}"),
                               **extra}, "the push")
    said = cb.reproduce_text("x" * (cb.REPRODUCE_BYTES + 1), base, tip)
    line = said.splitlines()[0]
    assert len(said.encode()) <= cb.REPRODUCE_BYTES, said
    env = {k: v for k, v in cb.gate._env().items() if k != "GITHUB_STEP_SUMMARY"}
    done = subprocess.run(["sh", "-c", line.replace("uv run python", shlex.quote(sys.executable))], cwd=repo, env=env, capture_output=True,
                          text=True, timeout=200, check=False)
    assert done.returncode == code, f"{line}\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}"
    assert "1 passed" in done.stdout and (f"under its floor of {floor}" in done.stdout) is bool(code), done.stdout[-3000:]
    assert ("floors cannot be read" in done.stdout) is (extra.get(".github/workflows/ci.yml") is not None), done.stdout[-3000:]


#: An nx that puts a directory where the owed file is, so it cannot be rewritten, as it delivers a mail that holds *needle*.
_BLOCKS_THE_OWED_FILE = '''\
#!{python}
import os, sys
if sys.argv[1:3] == ["tuple", "out"] and {needle!r} in sys.argv[sys.argv.index("--body") + 1] and os.path.isfile({owed!r}):
    os.remove({owed!r})
    os.mkdir({owed!r})
os.execv({nx!r}, [{nx!r}, *sys.argv[1:]])
'''


@pytest.mark.parametrize("age_days, needle", [
    pytest.param(4, "no report will be made", id="told-it-is-no-longer-owed"),
    pytest.param(0, "for your push", id="told-its-items"),
])
def test_a_told_push_that_cannot_be_removed_from_the_owed_file_is_in_the_verdict(tmp_path: Path, nx, age_days: int, needle: str) -> None:
    """A later job sends that mail again, so the job says so rather than repeating it with no trace."""
    nx_path, log = nx
    repo, base, earlier, _tree = _bg._job_repo(tmp_path, {"tests/test_probe_b.py": _bg.PROBE_FAILS.replace("test_probe_a.py:2", "test_probe_b.py:2")})
    tip, tree2 = _q._commit(repo, {"tests/test_probe_a.py": _bg.PROBE_CLEAN}, "next push")
    directory = _bg._private(tmp_path)
    cb.add_owed(directory, repo, {"tip": earlier, "base": base, "to": "i8", "at": time.time() - age_days * 24 * 3600, "why": "deferred"})
    blocker = tmp_path / "blocking-nx"
    blocker.write_text(_BLOCKS_THE_OWED_FILE.format(python=sys.executable, needle=needle, owed=str(cb.owed_path(directory, repo)), nx=nx_path))
    blocker.chmod(0o755)
    code, verdict, text = _q._run(directory, repo, earlier, tip, tree2, str(blocker))
    assert cb.owed_path(directory, repo).is_dir() and len(_q._mails_to(log, "i8")) == 1, f"{verdict}\n{text[-3000:]}"
    assert "1 owed push(es) NOT removed from the owed file" in verdict.get("owed_error", ""), f"{verdict}\n{text[-3000:]}"
    assert "NOT removed from the owed file" in text


def test_only_the_items_a_mail_held_are_remembered_as_told_and_the_rest_are_mailed_next(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    directory = _bg._private(tmp_path)
    repo, base, tip1, tree1 = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _many("mod_{n}.py:1")})
    code, verdict, text = _q._run(directory, repo, base, tip1, tree1, nx_path)
    assert verdict["result"] == "findings" and code == 0, f"{verdict}\n{text[-3000:]}"
    (first,) = _q._mails_to(log, "i7")
    held = set(_sent_ids(first))
    assert "...(cut)" in first and 0 < len(held) < MANY, first
    seen = json.loads(cb.seen_path(directory, repo, "i7").read_text())
    assert set(seen["others"]) == held, "an item the mail cut away was remembered as told"
    assert meta.class_a_at_base_line(directory, repo).startswith(f"{MANY} class-A items at base"), "the count is of the items, not of those mailed"
    tip2, tree2 = _q._commit(repo, {"tests/test_probe_a.py": _many("mod_{n}.py:1") + "# touched\n"}, "touch")
    code, verdict, text = _q._run(directory, repo, tip1, tip2, tree2, nx_path)
    assert verdict["mail"] == "mailed", f"{verdict}\n{text[-3000:]}"
    later = set(_sent_ids(_q._mails_to(log, "i7")[1]))
    assert later - held, "the items the first mail cut away never come"
    assert set(json.loads(cb.seen_path(directory, repo, "i7").read_text())["others"]) == held | later


def test_a_note_too_long_for_a_mail_keeps_the_last_lines_of_the_output(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """A crash says what broke at the end of its output."""
    nx_path, log = nx
    _q._lab_remote(tmp_path, monkeypatch, f"""\
        {_q.DISPATCH}
        for n in range(40):
            out("frame %d " % n + "x" * 280)
        out("the last line of the crash")
        sys.exit(98)
        """)
    repo, base, tip, tree = _bg._job_repo(tmp_path, {"tests/test_probe_a.py": _bg.PROBE_CLEAN})
    code, verdict, text = _q._run(_bg._private(tmp_path), repo, base, tip, tree, nx_path)
    assert verdict["result"] == "unverified" and code == 1, f"{verdict}\n{text[-3000:]}"
    (note,) = _q._mails_to(log, "i7")
    assert len(note.encode()) <= cb.MAIL_BYTES and "...(cut)" in note, note
    assert note.endswith("\nframe 39 " + "x" * 280 + "\nthe last line of the crash"), note[-900:]
    assert f"\n{_q.REPRODUCE} " in note and f"\n(run it in a checkout of {tip[:12]})" in note and "did not finish (unverified)" in note, note
