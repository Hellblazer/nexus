# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/windows_hand_test.py --with-engine / --jar: an engine-backed hand run on native Windows.

The ssh, scp, lab-remote and git calls go to a recording fake; the jar is a file in a tmp dir standing in for the
worktree. Nothing here builds a jar or touches qwent.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("windows_hand_test_engine", REPO_ROOT / "scripts" / "windows_hand_test.py")
assert _spec is not None and _spec.loader is not None
wht = importlib.util.module_from_spec(_spec)
sys.modules["windows_hand_test_engine"] = wht
_spec.loader.exec_module(wht)

_JAR_STAGED = r"C:\build\hand\wren\nexus-service.jar"
_TREE = "a" * 40
_OTHER_TREE = "b" * 40


class _Recorder:
    """Records every call; a ``lab-remote`` call writes the jar it would have fetched into the worktree stand-in."""

    def __init__(self, worktree: Path, *, build_writes_jar: bool = True, build_code: int = 0,
                 dirty_service: bool = False, service_tree: str = _TREE) -> None:
        self.worktree = worktree
        self.dirty_service = dirty_service
        self.service_tree = service_tree
        self.build_writes_jar = build_writes_jar
        self.build_code = build_code
        self.calls: list[tuple[list[str], dict]] = []
        self.scripts: list[str] = []

    @property
    def argvs(self) -> list[list[str]]:
        return [c[0] for c in self.calls]

    def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess:
        self.calls.append((list(argv), dict(kw)))
        if argv[0] == "lab-remote":
            if self.build_code:
                raise subprocess.CalledProcessError(self.build_code, argv)
            if self.build_writes_jar:
                out = self.worktree / wht.ENGINE_OUT_DIR
                out.mkdir(exist_ok=True)
                (out / wht.ENGINE_JAR_NAME).write_bytes(b"jar")
        if argv[0] == "git":
            verb = argv[3]
            if verb == "rev-parse":
                if argv[-1] == "HEAD:service":
                    return subprocess.CompletedProcess(argv, 0, stdout=self.service_tree + "\n")
                return subprocess.CompletedProcess(argv, 0, stdout=f"sha-of-{argv[-1]}\n")
            if verb == "merge-base":
                return subprocess.CompletedProcess(argv, 0, stdout="")
            if verb == "status":
                dirty = self.dirty_service and "service" in argv
                return subprocess.CompletedProcess(argv, 0, stdout=" M service/pom.xml\n" if dirty else "")
        if argv[0] == "scp" and argv[2].endswith(".ps1"):
            self.scripts.append(Path(argv[2]).read_text(encoding="utf-8"))
        return subprocess.CompletedProcess(argv, 0, stdout="")


@pytest.fixture
def worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(wht, "REPO_ROOT", tmp_path)
    return tmp_path


def _scp_targets(rec: _Recorder) -> list[str]:
    return [a[3].split(":", 1)[1] for a in rec.argvs if a[0] == "scp"]


# --- the remote script -----------------------------------------------------------


def test_the_jar_goes_in_after_checkout_and_fixup_and_before_pytest() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="# fixup", floor=None, jar=_JAR_STAGED, service_tree=_TREE)
    order = [script.index(part) for part in (
        "git clean -fdq",
        "git checkout -q -f --detach abc",
        "# fixup",
        "if ($head -ne 'abc')",
        "$serviceTree = (git rev-parse HEAD:service).Trim()",
        f"if ($serviceTree -ne '{_TREE}')",
        "Copy-Item -LiteralPath 'C:\\build\\hand\\wren\\nexus-service.jar' "
        "-Destination 'C:\\build\\hand\\wren\\nexus\\service\\target\\nexus-service-1.0-SNAPSHOT.jar' -Force",
        ").LastWriteTime = Get-Date",
        "the gate jar is missing after the copy",
        "lab-run-win.cmd' uv run --python 3.13 --frozen pytest",
    )]
    assert order == sorted(order)


def test_a_jar_run_leaves_the_substrate_unset_and_a_plain_run_still_says_none() -> None:
    engine = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED, service_tree=_TREE)
    assert "Remove-Item Env:NX_TEST_T2_SUBSTRATE" in engine
    assert "NX_TEST_T2_SUBSTRATE = 'none'" not in engine
    plain = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None)
    assert "$env:NX_TEST_T2_SUBSTRATE = 'none'" in plain
    assert "Copy-Item" not in plain and "nexus-service" not in plain


def test_a_jar_that_did_not_arrive_exits_with_the_setup_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED, service_tree=_TREE)
    assert f"Write-Host 'windows_hand_test: the gate jar is missing after the copy'; exit {wht.SETUP_FAILED}" in script
    assert "Length -eq 0" in script, "an empty jar is a missing jar"
    # The copy itself runs under ErrorActionPreference=Stop, so a failed Copy-Item reaches the trap (exit 97).
    assert script.index("$ErrorActionPreference = 'Stop'") < script.index("Copy-Item")
    assert script.index("Copy-Item") < script.index("$ErrorActionPreference = 'Continue'")


# --- main ------------------------------------------------------------------------


def test_with_engine_builds_the_jar_through_lab_remote_then_ships_it(worktree: Path) -> None:
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--with-engine", "--", "tests/test_chunk_seed.py"], run=rec) == 0
    build = next(c for c in rec.calls if c[0][0] == "lab-remote")
    assert build[0] == [
        "lab-remote", "-c", "lab-s", "--fetch", "lab-out", "--", "sh", "-c",
        'mkdir -p "$PWD/lab-out" && scripts/build-gate-jar.sh --copy-to "$PWD/lab-out/nexus-service-1.0-SNAPSHOT.jar"',
    ]
    assert build[1]["check"] is True and build[1]["cwd"] == worktree
    # The session directory exists before the jar is copied into it; the jar is on the host before the script runs.
    names = [a[0] for a in rec.argvs]
    assert names.index("lab-remote") < names.index("ssh") < names.index("scp")
    assert _scp_targets(rec) == ["C:/build/hand/wren/nexus-service.jar", "C:/build/hand/wren/win-hand.ps1"]
    assert _JAR_STAGED in rec.scripts[-1]
    assert "'tests/test_chunk_seed.py'" in rec.scripts[-1]
    assert "NX_TEST_T2_SUBSTRATE = 'none'" not in rec.scripts[-1]


def test_a_jar_given_is_sent_and_nothing_is_built(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(b"jar")
    (jar.parent / "mine.jar.service-tree").write_text(_TREE + "\n")
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "tests/test_chunk_seed.py"], run=rec) == 0
    assert not any(a[0] == "lab-remote" for a in rec.argvs)
    assert ["scp", "-q", str(jar), "qwentescence:C:/build/hand/wren/nexus-service.jar"] in rec.argvs
    assert _JAR_STAGED in rec.scripts[-1]


def test_a_plain_run_builds_and_ships_no_jar(worktree: Path) -> None:
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--", "tests/x.py"], run=rec) == 0
    assert not any(a[0] == "lab-remote" for a in rec.argvs)
    assert _scp_targets(rec) == ["C:/build/hand/wren/win-hand.ps1"]
    assert "$env:NX_TEST_T2_SUBSTRATE = 'none'" in rec.scripts[-1]


def test_with_engine_and_no_tests_runs_the_label_job_steps_and_floor_from_the_workflow(worktree: Path) -> None:
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--with-engine"], run=rec) == 0
    script = rec.scripts[-1]
    args = wht.ci_step_args(wht.ENGINE_TEST_STEP, job=wht.ENGINE_JOB)
    assert "tests/test_chunk_seed.py" in args and "--junitxml=label-windows-junit.xml" in args
    assert " ".join(wht._ps_quote(a) for a in args) in script
    floor = wht.ci_step_run(wht.ENGINE_FLOOR_STEP, job=wht.ENGINE_JOB).rstrip()
    assert "label-windows-junit.xml" in floor and floor in script


def test_a_failed_build_is_a_setup_failure_and_nothing_runs_on_windows(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rec = _Recorder(worktree, build_code=3)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == wht.SETUP_FAILED
    assert rec.argvs[-1][0] == "lab-remote", "the build is the last thing that ran"
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs)
    assert "setup failed" in capsys.readouterr().err


def test_a_build_that_fetched_no_jar_is_a_setup_failure(worktree: Path) -> None:
    rec = _Recorder(worktree, build_writes_jar=False)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == wht.SETUP_FAILED
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs)


def test_a_jar_from_an_earlier_build_cannot_stand_in_for_a_failed_one(worktree: Path) -> None:
    old = worktree / wht.ENGINE_OUT_DIR / wht.ENGINE_JAR_NAME
    old.parent.mkdir()
    old.write_bytes(b"old jar")
    with pytest.raises(FileNotFoundError):
        wht.build_engine_jar(_Recorder(worktree, build_writes_jar=False), worktree)
    assert not old.exists()


@pytest.mark.parametrize("empty", [False, True])
def test_a_missing_or_empty_jar_is_a_setup_failure(worktree: Path, tmp_path_factory: pytest.TempPathFactory, empty: bool) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    if empty:
        jar.write_bytes(b"")
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=rec) == wht.SETUP_FAILED
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs)


def test_with_engine_cannot_be_combined_with_the_set(worktree: Path) -> None:
    with pytest.raises(SystemExit, match="--set"):
        wht.main(["--session", "wren", "--set", "--with-engine"], run=_Recorder(worktree))


def test_with_engine_builds_from_head_so_another_ref_needs_its_own_jar(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    with pytest.raises(SystemExit, match="--jar"):
        wht.main(["--session", "wren", "--with-engine", "--ref", "abc", "--", "t.py"], run=_Recorder(worktree))
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(b"jar")
    (jar.parent / "mine.jar.service-tree").write_text(_TREE + "\n")
    assert wht.main(["--session", "wren", "--jar", str(jar), "--ref", "abc", "--", "t.py"], run=_Recorder(worktree)) == 0


def test_check_is_unchanged_by_the_engine_flags(worktree: Path) -> None:
    rec = _Recorder(worktree)
    wht.main(["--check", "--with-engine"], run=rec)
    assert not any(a[0] in ("lab-remote", "ssh", "scp") for a in rec.argvs)


# --- the proof that the jar matches the checkout's service/ tree -----------------


def test_a_build_records_the_service_tree_beside_the_jar(worktree: Path) -> None:
    jar = wht.build_engine_jar(_Recorder(worktree), worktree)
    assert (jar.parent / (jar.name + wht.STAMP_SUFFIX)).read_text() == _TREE + "\n"
    assert wht.read_service_tree(jar) == _TREE


def test_the_remote_script_refuses_a_checkout_whose_service_tree_differs_with_the_stale_jar_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED,
                               service_tree=_OTHER_TREE)
    assert f"if ($serviceTree -ne '{_OTHER_TREE}')" in script
    assert script.count(f"exit {wht.STALE_JAR}") == 1 and wht.STALE_JAR != wht.SETUP_FAILED
    assert script.index("$serviceTree -ne") < script.index("Copy-Item"), "the proof comes before the jar goes in"
    assert f"windows_hand_test: reading the service/ tree of the checkout failed'; exit {wht.SETUP_FAILED}" in script


def test_a_jar_run_needs_the_tree_it_was_built_from() -> None:
    with pytest.raises(ValueError):
        wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED)
    with pytest.raises(ValueError):
        wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED, service_tree="HEAD")


def test_the_jar_ships_the_tree_the_stamp_names_and_the_script_checks_it(worktree: Path) -> None:
    rec = _Recorder(worktree, service_tree=_OTHER_TREE)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == 0
    assert f"if ($serviceTree -ne '{_OTHER_TREE}')" in rec.scripts[-1]


def test_a_jar_with_no_stamp_is_refused_with_the_stale_jar_code(worktree: Path, tmp_path_factory: pytest.TempPathFactory,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(b"jar")
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs), "nothing reaches Windows"
    assert "not proved to match" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["", "not-a-sha\n", "HEAD:service", "a" * 39])
def test_an_unreadable_or_malformed_stamp_is_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory, content: str) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(b"jar")
    (jar.parent / "mine.jar.service-tree").write_text(content)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=_Recorder(worktree)) == wht.STALE_JAR


def test_a_stamp_that_is_a_directory_is_unreadable_and_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(b"jar")
    (jar.parent / "mine.jar.service-tree").mkdir()
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=_Recorder(worktree)) == wht.STALE_JAR


def test_a_dirty_service_tree_refuses_before_the_build_starts(worktree: Path) -> None:
    rec = _Recorder(worktree, dirty_service=True)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("lab-remote", "ssh", "scp") for a in rec.argvs)


def test_a_service_tree_that_changed_during_the_build_refuses_and_leaves_no_stamp(worktree: Path) -> None:
    class Drifting(_Recorder):
        def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess:
            if argv[0] == "lab-remote":
                self.service_tree = _OTHER_TREE  # HEAD moved while the host was building
            return super().__call__(argv, **kw)

    with pytest.raises(wht.StaleJar, match="changed while"):
        wht.build_engine_jar(Drifting(worktree), worktree)
    assert not (worktree / wht.ENGINE_OUT_DIR / (wht.ENGINE_JAR_NAME + wht.STAMP_SUFFIX)).exists()


def test_an_old_stamp_cannot_survive_into_a_failed_rebuild(worktree: Path) -> None:
    jar = wht.build_engine_jar(_Recorder(worktree), worktree)
    with pytest.raises(FileNotFoundError):
        wht.build_engine_jar(_Recorder(worktree, build_writes_jar=False), worktree)
    assert not jar.with_name(jar.name + wht.STAMP_SUFFIX).exists()


def test_the_stale_jar_code_is_in_the_exit_code_list_and_distinct() -> None:
    assert f"{wht.STALE_JAR} when the gate jar is not proved" in " ".join(wht.__doc__.split())
    assert len({wht.STALE_JAR, wht.SETUP_FAILED, wht.FLOOR_FAILED, wht.NO_SUMMARY}) == 4


def test_the_build_destination_is_absolute_because_the_script_copies_from_service() -> None:
    """build-gate-jar.sh does `cd "$repo_root/service"` before its copy, so a relative --copy-to resolved there and
    failed (live run 2026-11-29). The remote sh expands $PWD, which no local shell ever sees."""
    assert "--copy-to lab-out" not in wht.ENGINE_BUILD_SCRIPT
    assert '--copy-to "$PWD/lab-out/' in wht.ENGINE_BUILD_SCRIPT
    assert 'mkdir -p "$PWD/lab-out"' in wht.ENGINE_BUILD_SCRIPT
    script = (REPO_ROOT / "scripts" / "build-gate-jar.sh").read_text()
    assert 'cd "$repo_root/service"' in script, "the premise: the script leaves the repo root before it copies"
    # The stamp sidecar is written locally, beside the fetched jar, so the remote command carries none.
    assert wht.STAMP_SUFFIX not in wht.ENGINE_BUILD_SCRIPT


# --- the script the tool writes must parse (a live run 2026-11-29 died on an apostrophe in a single-quoted message) ---


def _unbalanced_quotes(script: str) -> str | None:
    """A small PowerShell lexer for the tool's own output: None when every single- and double-quoted string closes
    on its own line, else a description of the first that does not. Comments and the one here-string (Add-Type) are
    skipped; '' inside a single-quoted string and a backtick or "" inside a double-quoted one are escapes."""
    i, n, line = 0, len(script), 1
    prev = "\n"
    while i < n:
        c = script[i]
        if c == "\n":
            line += 1
        if c == "@" and script.startswith("@'\n", i):  # here-string: ends at a line that is '@
            end = script.find("\n'@", i)
            if end < 0:
                return f"line {line}: a here-string that never closes"
            line += script.count("\n", i, end + 1)
            i, prev = end + 3, "@"
            continue
        if c == "#" and prev in " \t\n;{":
            while i < n and script[i] != "\n":
                i += 1
            continue
        if c in "'\"":
            start, start_line, j = i, line, i + 1
            while True:
                if j >= n or script[j] == "\n":
                    return f"line {start_line}: the {c}-quoted string at column {start - script.rfind(chr(10), 0, start)} never closes on its line"
                if c == "'" and script[j] == "'":
                    if script.startswith("''", j):
                        j += 2
                        continue
                    break
                if c == '"' and script[j] == "`":
                    j += 2
                    continue
                if c == '"' and script[j] == '"':
                    if script.startswith('""', j):
                        j += 2
                        continue
                    break
                j += 1
            i, prev = j + 1, c
            continue
        prev = c
        i += 1
    return None


def _every_script_the_tool_writes() -> dict[str, str]:
    fixup, floor = wht.ci_step_run(wht.FIXUP_STEP), wht.ci_step_run(wht.FLOOR_STEP)
    args = ["tests/x.py", "-k", "it's a test", "-m", "not lint and not slow"]
    common = dict(fixup=fixup, floor=floor)
    return {
        "plain": wht.remote_script("wren", "abc", args, bundle=None, **common),
        "bundle and patch": wht.remote_script("wren", "abc", args, bundle=r"C:\b\w.bundle", patch=r"C:\b\p.patch", **common),
        "engine": wht.remote_script("wren", "abc", args, bundle=None, jar=_JAR_STAGED, service_tree=_TREE, **common),
        "the set": wht.remote_script(
            "wren", "abc", wht.ci_set_args(), bundle=None,
            more_runs=[wht.ci_step_args(wht.GIT_GUARD_STEP, job=wht.GIT_GUARD_JOB)],
            more_floors=[wht.ci_step_run(wht.GIT_GUARD_FLOOR_STEP, job=wht.GIT_GUARD_JOB)], **common),
    }


@pytest.mark.parametrize("name", ["plain", "bundle and patch", "engine", "the set"])
def test_every_string_the_script_writes_closes_on_its_own_line(name: str) -> None:
    assert _unbalanced_quotes(_every_script_the_tool_writes()[name]) is None


def test_the_quote_check_sees_the_apostrophe_that_broke_the_live_run() -> None:
    assert _unbalanced_quotes("Write-Host 'the checkout's tree failed'; exit 97\nexit 0\n") is not None
    assert _unbalanced_quotes("Write-Host 'the checkout''s tree failed'; exit 97\n") is None
    assert _unbalanced_quotes('Write-Host "the checkout\'s tree $x"\n# it\'s a comment\n') is None


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not on PATH; the lexer test above covers the quotes")
@pytest.mark.parametrize("name", ["plain", "bundle and patch", "engine", "the set"])
def test_powershell_parses_every_script_the_tool_writes(name: str, tmp_path: Path) -> None:
    ps1 = tmp_path / "win-hand.ps1"
    ps1.write_text(_every_script_the_tool_writes()[name], encoding="utf-8")
    probe = (
        "$e = $null; $t = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1}', [ref]$t, [ref]$e); "
        "if ($e.Count -gt 0) { $e | ForEach-Object { $_.ToString() }; exit 1 }"
    )
    done = subprocess.run(["pwsh", "-NoProfile", "-Command", probe], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


# --- a run that returned no pytest summary is a setup failure, not a test result -------------------------------------


def _main_with_remote_exit(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int, *, output: bytes = b"") -> int:
    rec = _Recorder(worktree)

    def heartbeat(argv, *, tee=None, **kw):
        if tee is not None and output:
            tee(output)
        return code

    monkeypatch.setattr(wht, "run_with_heartbeat", heartbeat)
    monkeypatch.setattr(wht.subprocess, "run", rec)  # main judges the output only when its runner is subprocess.run
    return wht.main(["--session", "wren", "--", "t.py"], run=rec)


@pytest.mark.parametrize("code", [1, 2, 4, 5, 255])
def test_a_nonzero_exit_with_no_summary_is_a_setup_failure(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    """A PowerShell parse error exits 1 and prints no summary; it ran nothing, and 1 reads as 'a test failed'."""
    out = b"ParserError: win-hand.ps1:86 Missing expression after unary operator '--'.\n"
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=out) == wht.SETUP_FAILED
    assert "no pytest summary line" in capsys.readouterr().err


@pytest.mark.parametrize("code", [1, 5])
def test_a_nonzero_exit_with_a_summary_keeps_pytests_code(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int) -> None:
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=b"=== 2 failed, 3 passed in 1.20s ===\n") == code


@pytest.mark.parametrize("code", [wht.STALE_JAR, wht.SETUP_FAILED, wht.FLOOR_FAILED])
def test_the_tools_own_codes_survive_a_run_with_no_summary(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int) -> None:
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=b"windows_hand_test: something failed\n") == code
