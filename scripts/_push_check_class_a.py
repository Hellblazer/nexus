# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/class_a_report.py, scripts/select_affected_tests.py, scripts/push_check_gate.py
# class: A
"""What the class-A report job selects, runs and says (nexus-zzbtl): the library of ``scripts/class_a_bg.py``. REPORT MODE only: it refuses nothing.

Develop CI's ``test-class-a-report`` job (RDR-258 report mode) prints ``CLASS_A_ITEM <check> <id>`` for each finding of the class-A checks that no
longer block, in an advisory job nobody reads; the offenders of one push's stdlib patches sat there on a develop tip. After a push lands,
``scripts/class_a_bg.py`` runs the same scan for that push's diff, detached, and mails the pusher what it found. CI's advisory job runs the same
scan after the push too. This module holds the parts that are not process handling:

1. :func:`reached`: ``scripts/select_affected_tests.py``'s ``select`` over the outbound paths (the selection a hand run uses) names the test files
   the diff reaches; the ones carrying a ``class_a`` mark (:func:`has_class_a_mark`: as pytest finds it, in ``pytestmark``, a decorator or
   ``marks=``) stay. The selection analyses the tip's own tree, which has no warm index (up to about 75 s), so it runs in the detached job.
2. :func:`floors` and :func:`floors_for`: the ``--require`` floors of the ``test-class-a-report`` step of the tip's ``.github/workflows/ci.yml``
   (read there, never copied), kept only for a file in the run and matched to it exactly (the reporter fails a floor whose tests it did not
   examine). Floors that cannot be read are a note, and the reporter still runs with ``--min-tests 1``.
3. :func:`command`: the reporter call, serial (a parallel pytest run is heavy and does not run on the laptop), the one place it is built, so the
   reproduce line is that command and not a paraphrase of it.
4. :func:`marked_items` and :func:`count_line`: each ``CLASS_A_ITEM`` line as the reporter wrote it, marked ``[in a file you changed]`` when the file the
   item names is among the outbound paths or a changed path is an exact token of the failure text of the test the item is (``CLASS_A_FAIL`` lines), and ``[in a file you did not change]`` when it is not (an inference: an edit can raise an item in a file it did not
   touch), and the count line ``PUSH_CHECK_CLASS_A items=N changed=K files=M [ids=a,b,c] [note=token]``.

Environment: the job pins ``NX_TEST_T2_SUBSTRATE=none``, as CI's report job does; collection resolves ``pg_bin_dir()``
(``tests/db/_service_fixture.py``) only for a selected file that imports it, from the ambient PG bundle cache, and a miss there is a collection
error, which the reporter reports as exit 2.
"""
from __future__ import annotations

import ast
import re
import shlex
import subprocess
import sys
from pathlib import Path

LEG = "class-a"
REPORTER = "scripts/class_a_report.py"
#: The line the reporter prints first (its ``START_LINE``): before it the remote run is queued or being prepared, after it the tests are running.
START_LINE = "CLASS_A_REPORT_START"
CI_WORKFLOW = ".github/workflows/ci.yml"
JOB = "test-class-a-report"
ITEM_PREFIX = "CLASS_A_ITEM "
#: The reporter's ``CLASS_A_FAIL <node id><TAB><assertion text><TAB><path tokens of the whole text>`` line (``scripts/class_a_report.py``), one per failing test,
#: in a block that starts with ``CLASS_A_FAIL_BLOCK <n>``.
FAIL_PREFIX = "CLASS_A_FAIL "
FAIL_BLOCK_PREFIX = "CLASS_A_FAIL_BLOCK "
#: The count line of a report: ``PUSH_CHECK_CLASS_A items=N changed=K files=M [ids=a,b,c] [note=<token>]``.
COUNT_TOKEN = "PUSH_CHECK_CLASS_A"
NOTHING_LINE = f"{LEG}: nothing reached"
IN_DIFF = "[in a file you changed]"
AT_BASE = "[in a file you did not change]"
MAX_NAMED_FILES = 5
MAX_RECORD_IDS = 3
MAX_ID_CHARS = 60
MAX_IDS_CHARS = 150
REPORT_NAME = "class-A (push)"
SUBSTRATE = "NX_TEST_T2_SUBSTRATE=none"


# ── what the diff reaches ─────────────────────────────────────────────────────────────────────────────────────────────────

def has_class_a_mark(source: str) -> bool:
    """True when *source* applies ``pytest.mark.class_a`` anywhere (``pytestmark``, a decorator, ``marks=``); a docstring or a string
    that says it does not."""
    if "class_a" not in source:
        return False
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    return any(isinstance(n, ast.Attribute) and n.attr == "class_a"
               and ((isinstance(n.value, ast.Attribute) and n.value.attr == "mark") or (isinstance(n.value, ast.Name) and n.value.id == "mark"))
               for n in ast.walk(tree))


def cache_wanted(root: Path) -> bool:
    """Whether ``select`` may use (and refresh) its index cache in *root*: when the file is already there, or when git ignores its
    directory, so a cache written by this push cannot show up as an untracked file of a fixture or of a repository that does not
    ignore ``.pytest_cache``."""
    cache = ".pytest_cache/select_affected_index.json"
    if (root / cache).is_file():
        return True
    try:
        return subprocess.run(["git", "-C", str(root), "check-ignore", "-q", cache], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


def _marked_files(tree: Path, names: list[str]) -> list[str]:
    out = []
    for name in names:
        try:
            if has_class_a_mark((tree / name).read_text(encoding="utf-8", errors="replace")):
                out.append(name)
        except OSError:
            continue                                  # a selected test the tip's tree does not hold
    return out


def reached(repo: Path, base: str, tree: Path, paths: list[str] | set[str]) -> list[str]:
    """The class_a test files of *tree* that the outbound *paths* reach, sorted: ``select_affected_tests.select`` (the full closure, the
    meta-test and docs-reader selections, the service substrate, as the CLI's defaults but with no cap), then the ``class_a`` marker. A
    selection of everything (a changed root conftest, pyproject.toml, uv.lock) reaches every class_a file of the tree."""
    import select_affected_tests as sat  # noqa: PLC0415 -- the gate's own scripts directory; imported only once a range is examined

    root = tree      # the pushed tip's tree, never the pusher's checkout, which may have moved on
    # `select` loads the analysed checkout's own meta_tests.py and select_docs_reader_tests.py; their bytecode must not land in the
    # pusher's checkout as untracked files (the plan's dirty-worktree warning reads them as a dirty tree).
    keep, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        sel = sat.select(root, sorted(paths), base=base, use_cache=cache_wanted(root), service_substrate=True, cap_pct=None)
    finally:
        sys.dont_write_bytecode = keep
    if sel.everything:
        names = sorted(p.relative_to(tree).as_posix() for p in (tree / "tests").rglob("*.py") if sat.is_test_file(p.relative_to(tree).as_posix()))
    else:
        names = sorted(sel.files)
    return _marked_files(tree, [n for n in names if sat.is_test_file(n)])


# ── the floors ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def floors(tree: Path) -> list[tuple[str, int]]:
    """The ``--require PREFIX=N`` floors of the reporter call in the ``test-class-a-report`` job of *tree*'s ci.yml, in order. Raises
    ``ValueError`` naming what is missing when the job, the call or a well-formed floor is not there. The call must be in THAT job: the
    text is cut at the next job, so a reporter call in a later job is not borrowed."""
    try:
        text = (tree / CI_WORKFLOW).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"{CI_WORKFLOW} cannot be read ({exc})") from exc
    start = re.search(rf"^  {re.escape(JOB)}:\s*$", text, re.M)
    if start is None:
        raise ValueError(f"{CI_WORKFLOW} has no {JOB} job")
    block = text[start.end():]
    following = re.search(r"^  [A-Za-z0-9_-]+:\s*$", block, re.M)           # the next job at the same indent
    block = block[:following.start()] if following else block
    code = "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))
    flat = " ".join(code.replace("\\\n", " ").split())
    if REPORTER not in flat:
        raise ValueError(f"the {JOB} job of {CI_WORKFLOW} does not call {REPORTER}")
    argv = shlex.split(flat.split(REPORTER, 1)[1].split(" -- ", 1)[0])
    found: list[tuple[str, int]] = []
    for flag, value in zip(argv, argv[1:]):
        if flag != "--require":
            continue
        prefix, sep, number = value.rpartition("=")
        if not sep or not prefix or not number.isdigit() or int(number) < 1:
            raise ValueError(f"a --require of the {JOB} job is not PREFIX=N: {value!r}")
        found.append((prefix, int(number)))
    return found


def floors_for(all_floors: list[tuple[str, int]], files: list[str]) -> list[tuple[str, int]]:
    """The floors whose test file is in the run. The file part of a prefix (what precedes ``::``) names a file without ``.py`` and is
    matched EXACTLY against the files of the run, so ``tests/test_llm_backend`` does not keep a floor for ``test_llm_backend_contract``'s
    run, or the other way round. A file part that ends in ``/`` names a directory: it keeps a floor when some file in the run is under it.
    The reporter fails a floor whose tests it did not examine, and a file this push did not reach is not run."""
    stems = {f[:-3] if f.endswith(".py") else f for f in files}
    kept = []
    for prefix, n in all_floors:
        where = prefix.split("::", 1)[0]
        if where in stems or (where.endswith("/") and any(stem.startswith(where) for stem in stems)):
            kept.append((prefix, n))
    return kept


def floors_for_args(tree: Path, args: list[str]) -> list[tuple[str, int]]:
    """:func:`floors_for` for a hand run of *tree* whose command names *args*: the class_a test files among them, a directory (``tests``, what a
    selection of everything prints) standing for every file under it. The reproduce line of a mail asks for these (``--require-from-ci``), so
    that it does not list them. Raises what :func:`floors` raises."""
    names: list[str] = []
    for arg in args:
        if arg == "tests" or arg.startswith("tests/"):
            path = tree / arg
            names += [p.relative_to(tree).as_posix() for p in path.rglob("*.py")] if path.is_dir() else [arg]
    return floors_for(floors(tree), _marked_files(tree, names))


# ── the command ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def command(interpreter: list[str], pytest_base: tuple[str, ...], files: list[str], kept: list[tuple[str, int]], *,
            from_ci: bool = False) -> list[str]:
    """The reporter call the leg runs, with *interpreter* in front of the reporter and of pytest: the one place it is built, so the
    reproduce line of a note, of a report and of ``--plan`` is this command and not a paraphrase of it. *from_ci* has the reporter read the floors
    itself instead of taking *kept*."""
    return [*interpreter, REPORTER, "--name", REPORT_NAME, "--min-tests", "1", *[a for p, n in kept for a in ("--require", f"{p}={n}")],
            *(["--require-from-ci"] if from_ci else []), "--", *interpreter, *pytest_base, "-m", "class_a", *files]


def reproduce(pytest_base: tuple[str, ...], files: list[str], kept: list[tuple[str, int]], *, from_ci: bool = False) -> str:
    """The command that runs the job's scan by hand in a checkout at the tip, with the substrate pin the job sets."""
    return f"{SUBSTRATE} {shlex.join(command(['uv', 'run', 'python'], pytest_base, files, kept, from_ci=from_ci))}"


# ── the report ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def named(files: list[str]) -> str:
    return ", ".join(files[:MAX_NAMED_FILES]) + (f" and {len(files) - MAX_NAMED_FILES} more" if len(files) > MAX_NAMED_FILES else "")


def item_id(line: str) -> str:
    """The ``<id>`` of a ``CLASS_A_ITEM <check> <id>[<TAB><detail>]`` line."""
    return line[len(ITEM_PREFIX):].split("\t", 1)[0].partition(" ")[2].strip()


def item_path(ident: str) -> str:
    """The file an item id names: the part before ``::`` (a node id) and before a ``:<line>`` suffix (a ``path:line`` id)."""
    return re.sub(r":\d+$", "", ident.split("::", 1)[0].strip())


_PATH_TOKEN = re.compile(r"[A-Za-z0-9_./\-]+")


def fail_texts(output: str) -> dict[str, str]:
    """``{node id: the path tokens of its failure text}`` from a reporter's *output*: the ``n`` ``CLASS_A_FAIL`` lines right after the LAST
    ``CLASS_A_FAIL_BLOCK n`` line, and no others (a failing test's own output can print a line that starts like one, but before the block). The value
    is the third field, the tokens of the whole text; a reporter that printed two fields gives the clipped text instead. Nothing from a reporter that
    prints no block."""
    lines = output.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith(FAIL_BLOCK_PREFIX)]
    if not starts:
        return {}
    count = lines[starts[-1]][len(FAIL_BLOCK_PREFIX):].strip()
    if not count.isdigit():
        return {}
    found: dict[str, str] = {}
    for line in lines[starts[-1] + 1:starts[-1] + 1 + int(count)]:
        if line.startswith(FAIL_PREFIX):
            node, _tab, rest = line[len(FAIL_PREFIX):].partition("\t")
            text, _tab, tokens = rest.partition("\t")
            found[node.strip()] = tokens or text
    return found


def changed_file_item(item: str, paths: set[str], texts: dict[str, str] | None = None) -> bool:
    """Whether the item is in a file the push changed. PATH-BASED: it says nothing about whether this diff caused the item, only that the file the
    item names is among the outbound *paths*, or that a changed path is an exact token of the failure text of the test the item is (an item that is
    a test's own node id names the test's file; the offender is in the text, e.g. a scanner test that lists the files it flags). Exact tokens only:
    ``tests/a.py`` is not found in ``tests/a.py.bak`` or ``mytests/a.py``."""
    ident = item_id(item)
    if item_path(ident) in paths:
        return True
    text = (texts or {}).get(ident)
    return bool(text) and any(token in paths for token in _PATH_TOKEN.findall(text))


def count_line(items: list[str], files: int, paths: set[str], note: str = "", texts: dict[str, str] | None = None) -> tuple[str, int]:
    """``(the PUSH_CHECK_CLASS_A line, the number of items in a file the push changed)``: the count, the count of items that :func:`changed_file_item`
    finds in a changed file, up to three item ids (those first, each cut) and the note token, if any."""
    ids = [(changed_file_item(ln, paths, texts), item_id(ln)) for ln in items]
    ordered = [i for _hit, i in sorted(ids, key=lambda p: not p[0])]
    shown = ",".join(i[:MAX_ID_CHARS] for i in ordered[:MAX_RECORD_IDS])[:MAX_IDS_CHARS]
    in_diff = sum(1 for hit, _ in ids if hit)
    parts = [f"items={len(items)}", f"changed={in_diff}", f"files={files}"]
    if shown:
        parts.append(f"ids={shown}")
    if note:
        parts.append(f"note={note}")
    return f"{COUNT_TOKEN} {' '.join(parts)}", in_diff


def marked_items(items: list[str], paths: set[str], texts: dict[str, str] | None = None) -> list[str]:
    """Each ``CLASS_A_ITEM`` line of *items* followed by two spaces and ``[in a file you changed]`` or ``[in a file you did not change]``."""
    return [f"{item}  {IN_DIFF if changed_file_item(item, paths, texts) else AT_BASE}" for item in items]
