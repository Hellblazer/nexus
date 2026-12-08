# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/windows_hand_test.py --with-engine / --jar: an engine-backed hand run on native Windows.

The ssh, scp, lab-remote and git calls go to a recording fake; the jar is a file in a tmp dir standing in for the
worktree. Nothing here builds a jar or touches qwent.
"""
from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests._module_seam import setattr_in

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("windows_hand_test_engine", REPO_ROOT / "scripts" / "windows_hand_test.py")
assert _spec is not None and _spec.loader is not None
wht = importlib.util.module_from_spec(_spec)
sys.modules["windows_hand_test_engine"] = wht
_spec.loader.exec_module(wht)

_JAR_STAGED = r"C:\build\hand\wren\nexus-service.jar"
_TREE = "a" * 40
_OTHER_TREE = "b" * 40
_JAR_BYTES = b"jar"
_JAR_SHA = hashlib.sha256(_JAR_BYTES).hexdigest()
#: The keyword arguments of a remote_script call that ships a jar (its stamp is _TREE, _JAR_SHA, 3 bytes).
_JAR_ARGS: dict = dict(jar=_JAR_STAGED, service_tree=_TREE, jar_sha256=_JAR_SHA, jar_size=len(_JAR_BYTES))


def _jar_with_stamp(directory: Path, tree: str = _TREE, content: bytes = _JAR_BYTES) -> Path:
    """A jar and its sidecar, written the way a build writes them."""
    jar = directory / "mine.jar"
    jar.write_bytes(content)
    wht.write_jar_stamp(jar, tree)
    return jar


class _Recorder:
    """Records every call; a ``lab-remote`` call writes the jar it would have fetched into the worktree stand-in."""

    def __init__(self, worktree: Path, *, build_writes_jar: bool = True, build_code: int = 0,
                 dirty_service: bool = False, service_tree: str = _TREE, host_tree: str | None = None,
                 host_status: str = "", host_records: bool = True) -> None:
        self.worktree = worktree
        self.host_tree = host_tree
        self.host_status = host_status
        self.host_records = host_records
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
                (out / wht.ENGINE_JAR_NAME).write_bytes(_JAR_BYTES)
                if self.host_records:  # what the build host's command writes beside the jar
                    (out / (wht.ENGINE_JAR_NAME + wht.BUILD_TREE_SUFFIX)).write_text((self.host_tree or self.service_tree) + "\n")
                    (out / (wht.ENGINE_JAR_NAME + wht.BUILD_STATUS_SUFFIX)).write_text(self.host_status)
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
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="# fixup", floor=None, **_JAR_ARGS)
    order = [script.index(part) for part in (
        "git clean -fdq",
        "git checkout -q -f --detach abc",
        "# fixup",
        "if ($head -ne 'abc')",
        "$serviceTree = (git rev-parse HEAD:service).Trim()",
        f"if ($serviceTree -ne '{_TREE}')",
        "Copy-Item -LiteralPath 'C:\\build\\hand\\wren\\nexus-service.jar' "
        "-Destination 'C:\\build\\hand\\wren\\nexus\\service\\target\\nexus-service-1.0-SNAPSHOT.jar' -Force",
        "the gate jar is missing after the copy",
        "Get-FileHash -LiteralPath",
        f"if ($jarHash -ne '{_JAR_SHA}'",
        ").LastWriteTime = Get-Date",
        "lab-run-win.cmd' uv run --python 3.13 --frozen pytest",
    )]
    assert order == sorted(order)


def test_a_jar_run_leaves_the_substrate_unset_and_a_plain_run_still_says_none() -> None:
    engine = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, **_JAR_ARGS)
    assert "Remove-Item Env:NX_TEST_T2_SUBSTRATE" in engine
    assert "NX_TEST_T2_SUBSTRATE = 'none'" not in engine
    plain = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None)
    assert "$env:NX_TEST_T2_SUBSTRATE = 'none'" in plain
    assert "Copy-Item" not in plain and "nexus-service" not in plain


def test_a_jar_that_did_not_arrive_exits_with_the_setup_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, **_JAR_ARGS)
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
        wht.ENGINE_BUILD_SCRIPT,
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
    jar = _jar_with_stamp(tmp_path_factory.mktemp("jar"))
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
    jar = _jar_with_stamp(tmp_path_factory.mktemp("jar"))
    assert wht.main(["--session", "wren", "--jar", str(jar), "--ref", "abc", "--", "t.py"], run=_Recorder(worktree)) == 0


def test_check_is_unchanged_by_the_engine_flags(worktree: Path) -> None:
    rec = _Recorder(worktree)
    wht.main(["--check", "--with-engine"], run=rec)
    assert not any(a[0] in ("lab-remote", "ssh", "scp") for a in rec.argvs)


# --- the proof that the jar matches the checkout's service/ tree -----------------


def test_a_build_records_the_service_tree_and_the_jars_bytes_beside_the_jar(worktree: Path) -> None:
    jar = wht.build_engine_jar(_Recorder(worktree), worktree)
    assert (jar.parent / (jar.name + wht.STAMP_SUFFIX)).read_text() == (
        f"service-tree={_TREE}\nsha256={_JAR_SHA}\nsize={len(_JAR_BYTES)}\n")
    assert wht.read_jar_stamp(jar) == (_TREE, _JAR_SHA, len(_JAR_BYTES))


def test_the_remote_script_refuses_a_checkout_whose_service_tree_differs_with_the_stale_jar_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None,
                               **{**_JAR_ARGS, "service_tree": _OTHER_TREE})
    assert f"if ($serviceTree -ne '{_OTHER_TREE}')" in script
    assert script.count(f"exit {wht.STALE_JAR}") == 2, "one for the tree, one for the jar's bytes"
    assert wht.STALE_JAR != wht.SETUP_FAILED
    assert script.index("$serviceTree -ne") < script.index("Copy-Item"), "the proof comes before the jar goes in"
    # A failed rev-parse prints nothing and .Trim() on $null throws under the trap (exit 97): no separate check.
    assert "reading the service/ tree" not in script


def test_the_copied_jars_bytes_are_checked_on_windows_after_the_copy_with_the_stale_jar_code() -> None:
    script = wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, **_JAR_ARGS)
    dest = r"C:\build\hand\wren\nexus\service\target\nexus-service-1.0-SNAPSHOT.jar"
    assert f"Get-FileHash -LiteralPath '{dest}' -Algorithm SHA256" in script
    assert f"$jarHash -ne '{_JAR_SHA}' -or (Get-Item -LiteralPath '{dest}').Length -ne {len(_JAR_BYTES)}" in script
    assert script.index("Copy-Item") < script.index("Get-FileHash") < script.index("LastWriteTime")
    assert script.count(f"exit {wht.STALE_JAR}") == 2


def test_a_jar_run_needs_the_tree_it_was_built_from() -> None:
    with pytest.raises(ValueError):
        wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED)
    with pytest.raises(ValueError):
        wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED, service_tree="HEAD")
    with pytest.raises(ValueError, match="sha256"):
        wht.remote_script("wren", "abc", ["t.py"], bundle=None, fixup="", floor=None, jar=_JAR_STAGED, service_tree=_TREE)


def test_the_remote_compare_uses_the_sidecars_tree_not_the_local_heads(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The central property: Windows is told to expect the tree the JAR was built from. Local HEAD:service is _TREE and
    the sidecar says _OTHER_TREE, so a compare taken from the local head would let this jar through."""
    jar = _jar_with_stamp(tmp_path_factory.mktemp("jar"), tree=_OTHER_TREE)
    rec = _Recorder(worktree, service_tree=_TREE)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=rec) == 0
    assert f"if ($serviceTree -ne '{_OTHER_TREE}')" in rec.scripts[-1]
    assert f"'{_TREE}'" not in rec.scripts[-1]


def test_a_built_jar_is_compared_with_the_tree_the_build_host_recorded(worktree: Path) -> None:
    rec = _Recorder(worktree, service_tree=_OTHER_TREE)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == 0
    assert f"if ($serviceTree -ne '{_OTHER_TREE}')" in rec.scripts[-1]


def test_a_jar_with_no_stamp_is_refused_with_the_stale_jar_code(worktree: Path, tmp_path_factory: pytest.TempPathFactory,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(_JAR_BYTES)
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs), "nothing reaches Windows"
    assert "not proved to match" in capsys.readouterr().err


@pytest.mark.parametrize("content", [
    "", "not-a-sha\n", "HEAD:service", "a" * 40 + "\n",  # the first round's one-line form is not a stamp any more
    f"service-tree={'a' * 39}\nsha256={_JAR_SHA}\nsize=3\n", f"service-tree={_TREE}\nsha256=zz\nsize=3\n",
    f"service-tree={_TREE}\nsha256={_JAR_SHA}\nsize=three\n", f"service-tree={_TREE}\nsha256={_JAR_SHA}\n",
])
def test_an_unreadable_or_malformed_stamp_is_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory, content: str) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(_JAR_BYTES)
    (jar.parent / "mine.jar.service-tree").write_text(content)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=_Recorder(worktree)) == wht.STALE_JAR


def test_a_stamp_that_is_a_directory_is_unreadable_and_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    jar = tmp_path_factory.mktemp("jar") / "mine.jar"
    jar.write_bytes(_JAR_BYTES)
    (jar.parent / "mine.jar.service-tree").mkdir()
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=_Recorder(worktree)) == wht.STALE_JAR


def test_a_dirty_service_tree_refuses_before_the_build_starts(worktree: Path) -> None:
    rec = _Recorder(worktree, dirty_service=True)
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("lab-remote", "ssh", "scp") for a in rec.argvs)


def test_a_jar_refreshed_by_hand_beside_an_old_sidecar_is_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    jar = _jar_with_stamp(tmp_path_factory.mktemp("jar"))
    jar.write_bytes(b"a newer jar, built by hand")  # same size is not needed: the hash differs
    rec = _Recorder(worktree)
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs)
    assert "is not the jar" in capsys.readouterr().err


def test_a_jar_of_the_same_size_but_other_bytes_is_refused(worktree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    jar = _jar_with_stamp(tmp_path_factory.mktemp("jar"))
    jar.write_bytes(b"JAR")
    assert wht.main(["--session", "wren", "--jar", str(jar), "--", "t.py"], run=_Recorder(worktree)) == wht.STALE_JAR


def test_a_build_host_copy_that_was_dirty_is_refused_and_leaves_no_stamp(worktree: Path) -> None:
    rec = _Recorder(worktree, host_status=" M service/pom.xml\n")
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=rec) == wht.STALE_JAR
    assert not any(a[0] in ("ssh", "scp") for a in rec.argvs)
    assert not (worktree / wht.ENGINE_OUT_DIR / (wht.ENGINE_JAR_NAME + wht.STAMP_SUFFIX)).exists()


def test_a_build_host_tree_that_differs_from_local_head_is_refused(worktree: Path) -> None:
    with pytest.raises(wht.StaleJar, match="build host's service/ tree"):
        wht.build_engine_jar(_Recorder(worktree, host_tree=_OTHER_TREE), worktree)
    assert not (worktree / wht.ENGINE_OUT_DIR / (wht.ENGINE_JAR_NAME + wht.STAMP_SUFFIX)).exists()


@pytest.mark.parametrize("missing", [wht.BUILD_TREE_SUFFIX, wht.BUILD_STATUS_SUFFIX])
def test_a_build_that_left_no_host_record_is_refused(worktree: Path, missing: str) -> None:
    class Forgetful(_Recorder):
        def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess:
            done = super().__call__(argv, **kw)
            if argv[0] == "lab-remote":
                (worktree / wht.ENGINE_OUT_DIR / (wht.ENGINE_JAR_NAME + missing)).unlink()
            return done

    with pytest.raises(wht.StaleJar, match="left no"):
        wht.build_engine_jar(Forgetful(worktree), worktree)


def test_the_build_command_records_the_copys_tree_and_status_before_it_builds() -> None:
    cmd = wht.ENGINE_BUILD_SCRIPT
    assert 'git rev-parse HEAD:service > "$PWD/lab-out/nexus-service-1.0-SNAPSHOT.jar.build-tree"' in cmd
    assert ('git status --porcelain --untracked-files=all -- service > '
            '"$PWD/lab-out/nexus-service-1.0-SNAPSHOT.jar.build-status"') in cmd
    assert cmd.index("git rev-parse") < cmd.index("git status") < cmd.index("scripts/build-gate-jar.sh")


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


def test_the_build_script_hands_the_jar_builder_an_absolute_destination(tmp_path: Path) -> None:
    """build-gate-jar.sh does `cd "$repo_root/service"` before its copy, so a relative --copy-to resolved there and
    failed (live run 2026-11-29). Run the REAL ENGINE_BUILD_SCRIPT with sh in a git tree whose build-gate-jar.sh is a
    stub that does the same cd before it writes the jar: the jar must land in the tree's lab-out, the --copy-to it
    was given is absolute, and the host records the tree and status but no stamp (that is written locally)."""
    (tmp_path / "service").mkdir()
    (tmp_path / "service" / "pom.xml").write_text("<project/>\n")
    (tmp_path / "scripts").mkdir()
    stub = tmp_path / "scripts" / "build-gate-jar.sh"
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$(dirname "$0")/../argv.txt"\n'
                    'cd "$(dirname "$0")/../service" && echo jar > "$2"\n')
    stub.chmod(0o755)
    for cmd in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True, capture_output=True)
    done = subprocess.run(["sh", "-c", wht.ENGINE_BUILD_SCRIPT], cwd=tmp_path, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    jar = tmp_path / wht.ENGINE_OUT_DIR / wht.ENGINE_JAR_NAME
    assert jar.read_text() == "jar\n"
    flag, dest = (tmp_path / "argv.txt").read_text().split("\n")[:2]
    assert flag == "--copy-to" and Path(dest).is_absolute() and Path(dest).resolve() == jar.resolve(), dest
    assert (tmp_path / wht.ENGINE_OUT_DIR / (wht.ENGINE_JAR_NAME + wht.BUILD_TREE_SUFFIX)).read_text().strip()
    assert not list((tmp_path / wht.ENGINE_OUT_DIR).glob("*" + wht.STAMP_SUFFIX))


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
        if c == "@" and script[i + 1:i + 3] in ("'\n", '"\n'):  # a here-string ends at a line that is '@ (or "@)
            quote = script[i + 1]
            end = script.find(f"\n{quote}@", i)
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
        "engine": wht.remote_script("wren", "abc", args, bundle=None, **_JAR_ARGS, **common),
        "the set": wht.remote_script(
            "wren", "abc", wht.ci_set_args(), bundle=None,
            more_runs=[wht.ci_step_args(wht.GIT_GUARD_STEP, job=wht.GIT_GUARD_JOB)],
            more_floors=[wht.ci_step_run(wht.GIT_GUARD_FLOOR_STEP, job=wht.GIT_GUARD_JOB)], **common),
    }


@pytest.mark.parametrize("name", ["plain", "bundle and patch", "engine", "the set"])
def test_every_string_the_script_writes_closes_on_its_own_line(name: str) -> None:
    assert _unbalanced_quotes(_every_script_the_tool_writes()[name]) is None


def test_the_quote_check_skips_both_kinds_of_here_string() -> None:
    assert _unbalanced_quotes("Add-Type @'\nit's here\n'@\nexit 0\n") is None
    assert _unbalanced_quotes('Add-Type @"\nit\'s "here"\n"@\nexit 0\n') is None
    assert _unbalanced_quotes("Add-Type @'\nnever closes\n") is not None
    assert _unbalanced_quotes('Add-Type @"\nnever closes\n') is not None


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


_STARTED = b"windows_hand_test: testing abc\n"


def _run_line(n: int, of: int = 1) -> bytes:
    return f"windows_hand_test: pytest run {n} of {of}\n".encode()


def _main_with_remote_exit(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int, *, output: bytes = b"") -> int:
    rec = _Recorder(worktree)

    def heartbeat(argv, *, tee=None, **kw):
        if tee is not None and output:
            tee(output)
        return code

    monkeypatch.setattr(wht, "run_with_heartbeat", heartbeat)
    setattr_in(monkeypatch, wht, "subprocess.run", rec)  # main judges the output only when its runner is subprocess.run
    return wht.main(["--session", "wren", "--", "t.py"], run=rec)


@pytest.mark.parametrize("code", [1, 2, 4, 5, 255])
def test_a_nonzero_exit_with_no_summary_is_a_setup_failure(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    """A PowerShell parse error exits 1 and prints no summary; it ran nothing, and 1 reads as 'a test failed'."""
    out = b"ParserError: win-hand.ps1:86 Missing expression after unary operator '--'.\n"
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=out) == wht.SETUP_FAILED
    assert "before pytest started" in capsys.readouterr().err


@pytest.mark.parametrize("code", [1, 5])
def test_a_nonzero_exit_with_a_summary_keeps_pytests_code(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int) -> None:
    out = _STARTED + _run_line(1) + b"=== 2 failed, 3 passed in 1.20s ===\n"
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=out) == code


@pytest.mark.parametrize("code", [wht.STALE_JAR, wht.SETUP_FAILED, wht.FLOOR_FAILED])
def test_the_tools_own_codes_survive_a_run_with_no_summary(monkeypatch: pytest.MonkeyPatch, worktree: Path, code: int) -> None:
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=b"windows_hand_test: something failed\n") == code


@pytest.mark.parametrize("code", [1, 2, 5])
def test_once_pytest_started_its_code_stands_even_with_no_summary_and_a_note_says_so(
        monkeypatch: pytest.MonkeyPatch, worktree: Path, capsys: pytest.CaptureFixture[str], code: int) -> None:
    """-qq prints no summary line; a test failure there must stay a test failure, not become a setup failure."""
    out = _STARTED + _run_line(1) + b".F.\n"
    assert _main_with_remote_exit(monkeypatch, worktree, code, output=out) == code
    err = capsys.readouterr().err
    assert "note: pytest run 1 printed no summary line" in err and f"keeping its exit code {code}" in err


def test_no_testing_line_means_the_run_never_reached_pytest(monkeypatch: pytest.MonkeyPatch, worktree: Path) -> None:
    out = _run_line(1) + b"1 failed in 1.00s\n"  # even a summary-shaped line cannot stand in for the testing line
    assert _main_with_remote_exit(monkeypatch, worktree, 1, output=out) == wht.SETUP_FAILED


def test_each_pytest_run_of_the_set_is_judged_on_its_own(monkeypatch: pytest.MonkeyPatch, worktree: Path,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    """Exit 0 with a summary from the first run and none from the second (the git-guard run replaced pytest's process)
    is not a pass: one whole-output summary used to hide it."""
    out = _STARTED + _run_line(1, 2) + b"1597 passed in 1597.00s\n" + _run_line(2, 2) + b"collected 470 items\n"
    assert _main_with_remote_exit(monkeypatch, worktree, 0, output=out) == wht.NO_SUMMARY
    assert "pytest run 2 printed no summary line" in capsys.readouterr().err


def test_a_set_whose_two_runs_both_summarised_stays_green(monkeypatch: pytest.MonkeyPatch, worktree: Path) -> None:
    out = _STARTED + _run_line(1, 2) + b"1597 passed in 1597.00s\n" + _run_line(2, 2) + b"522 passed in 673.00s\n"
    assert _main_with_remote_exit(monkeypatch, worktree, 0, output=out) == 0


def test_a_failed_second_run_with_no_summary_keeps_the_code_and_names_the_run(
        monkeypatch: pytest.MonkeyPatch, worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _STARTED + _run_line(1, 2) + b"3 failed, 1594 passed in 1597.00s\n" + _run_line(2, 2) + b"killed\n"
    assert _main_with_remote_exit(monkeypatch, worktree, 1, output=out) == 1
    assert "pytest run 2 printed no summary line" in capsys.readouterr().err


def test_the_script_prints_a_run_line_before_each_pytest_run_and_the_watch_reads_it() -> None:
    script = wht.remote_script("wren", "abc", ["a.py"], bundle=None, fixup="", floor=None, more_runs=[["b.py"]])
    assert script.index("pytest run 1 of 2") < script.index("'a.py'") < script.index("pytest run 2 of 2") < script.index("'b.py'")
    watch = wht.SummaryWatch()
    watch.feed(_STARTED + _run_line(1, 2) + b"2 passed in 0.10s\n" + _run_line(2, 2))
    watch.close()
    assert watch.testing and watch.runs == [True, False] and watch.unsummarised() == [2]


# --- --check names the files only the engine-backed job covers --------------------------------------------------------


def test_the_engine_only_paths_come_from_the_workflows_comments_not_a_list_in_the_tool() -> None:
    pats = wht.engine_only_patterns()
    for path in ("tests/_chunk_seed.py", "tests/_catalog_fixture_ops.py",
                 "service/src/main/java/dev/nexus/service/db/CollectionLabel.java"):
        assert path in pats
    assert "tests/hooks/**" not in pats and "src/nexus/hooks/**" not in pats


def test_check_marks_the_hits_only_the_label_job_covers(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    class Diff(_Recorder):
        def __call__(self, argv: list[str], **kw: object) -> subprocess.CompletedProcess:
            if argv[0] == "git" and argv[3] == "diff":
                return subprocess.CompletedProcess(argv, 0, stdout="tests/_chunk_seed.py\nsrc/nexus/hooks/x.py\nREADME.md\n")
            return super().__call__(argv, **kw)

    assert wht.main(["--check"], run=Diff(worktree)) == 1
    out = capsys.readouterr().out
    assert "tests/_chunk_seed.py   needs --with-engine" in out
    assert "src/nexus/hooks/x.py\n" in out and "x.py   needs" not in out


def test_engine_only_patterns_follow_the_comment_block_above_each_entry(tmp_path: Path) -> None:
    wf = tmp_path / "wf.yml"
    wf.write_text(
        "name: x\non:\n  push:\n    branches: [develop]\n    paths:\n"
        "      # the conformance set\n      - a/**\n"
        "      # the label-windows job runs these\n      - b.py\n      - c.py\n"
        "      # something else again\n      - d.py\n  workflow_dispatch:\n", encoding="utf-8")
    assert wht.engine_only_patterns(wf) == ["b.py", "c.py"]
    assert wht.engine_only_hits(["a/x", "b.py", "d.py"], wf) == ["b.py"]


def test_set_help_and_the_usage_block_say_it_excludes_the_engine_backed_job(capsys: pytest.CaptureFixture[str]) -> None:
    doc = " ".join(wht.__doc__.split())
    assert "# CI's Windows set; NOT the engine-backed label-windows job" in doc
    with pytest.raises(SystemExit):
        wht.main(["--help"])
    # argparse wraps at hyphens, so compare with every space removed.
    assert "excludestheengine-backedlabel-windowsjob" in "".join(capsys.readouterr().out.split())


def test_no_pytest_arguments_says_which_job_step_and_floor_it_runs(worktree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert wht.main(["--session", "wren", "--with-engine"], run=_Recorder(worktree)) == 0
    err = capsys.readouterr().err
    assert "label-windows" in err and "'Label test'" in err and "'Non-vacuity floor'" in err and "no floor" in err
    assert wht.main(["--session", "wren", "--with-engine", "--", "t.py"], run=_Recorder(worktree)) == 0
    assert "Label test" not in capsys.readouterr().err
