# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/windows_hand_test.py --with-engine / --jar: an engine-backed hand run on native Windows.

The ssh, scp, lab-remote and git calls go to a recording fake; the jar is a file in a tmp dir standing in for the
worktree. Nothing here builds a jar or touches qwent.
"""
from __future__ import annotations

import importlib.util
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


class _Recorder:
    """Records every call; a ``lab-remote`` call writes the jar it would have fetched into the worktree stand-in."""

    def __init__(self, worktree: Path, *, build_writes_jar: bool = True, build_code: int = 0) -> None:
        self.worktree = worktree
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
                return subprocess.CompletedProcess(argv, 0, stdout=f"sha-of-{argv[-1]}\n")
            if verb == "merge-base":
                return subprocess.CompletedProcess(argv, 0, stdout="")
            if verb == "status":
                return subprocess.CompletedProcess(argv, 0, stdout="")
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
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="# fixup", floor=None, jar=_JAR_STAGED)
    order = [script.index(part) for part in (
        "git clean -fdq",
        "git checkout -q -f --detach abc",
        "# fixup",
        "if ($head -ne 'abc')",
        "Copy-Item -LiteralPath 'C:\\build\\hand\\wren\\nexus-service.jar' "
        "-Destination 'C:\\build\\hand\\wren\\nexus\\service\\target\\nexus-service-1.0-SNAPSHOT.jar' -Force",
        ").LastWriteTime = Get-Date",
        "the gate jar is missing after the copy",
        "lab-run-win.cmd' uv run --python 3.13 --frozen pytest",
    )]
    assert order == sorted(order)


def test_a_jar_run_leaves_the_substrate_unset_and_a_plain_run_still_says_none() -> None:
    engine = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED)
    assert "Remove-Item Env:NX_TEST_T2_SUBSTRATE" in engine
    assert "NX_TEST_T2_SUBSTRATE = 'none'" not in engine
    plain = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None)
    assert "$env:NX_TEST_T2_SUBSTRATE = 'none'" in plain
    assert "Copy-Item" not in plain and "nexus-service" not in plain


def test_a_jar_that_did_not_arrive_exits_with_the_setup_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED)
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
        "mkdir -p lab-out && scripts/build-gate-jar.sh --copy-to lab-out/nexus-service-1.0-SNAPSHOT.jar",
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
    assert wht.main(["--session", "wren", "--jar", str(jar), "--ref", "abc", "--", "t.py"], run=_Recorder(worktree)) == 0


def test_check_is_unchanged_by_the_engine_flags(worktree: Path) -> None:
    rec = _Recorder(worktree)
    wht.main(["--check", "--with-engine"], run=rec)
    assert not any(a[0] in ("lab-remote", "ssh", "scp") for a in rec.argvs)
