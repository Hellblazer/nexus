# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PG bundle's contrib set is vector, pg_trgm and pg_background (nexus-f3yqd.2), and a bundle
that lacks any of them is refused wherever the set is checked.

The set is asserted in four places that must agree: ``verify_and_mark`` in
``scripts/build_pg_bundle.sh`` (build time), the two ``for ctl in ...`` loops in the
engine-service-release and pg-bundle-cache-seed workflows (a cache hit skips the build, so these
are the only check on a restored prefix), and ``verify_layout`` in ``scripts/build_pg_bundle_windows.py``
(pinned per file in ``tests/test_pg_bundle_windows.py``). Here the shell function runs for real
against a staged tree, so "refuses" is shown, not read off the source.

pg_background has no ``shared_preload_libraries`` need, so nothing here (or in the bundle) touches
postgresql.conf.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import build_pg_bundle_windows as bw
from tests.test_pg_bundle_windows import LISTING_20, FakeSmokeRunner, _smoke, sm, stage_bundle

REPO = Path(__file__).resolve().parent.parent
SH = REPO / "scripts" / "build_pg_bundle.sh"
WORKFLOWS = REPO / ".github" / "workflows"
CONTRIB = {"vector", "pg_trgm", "pg_background"}
LICENSES = (
    "licenses/postgresql-COPYRIGHT.txt", "licenses/pgvector-LICENSE.txt",
    "licenses/pg_background-LICENSE.txt", "THIRD-PARTY-NOTICES.txt",
)
CHECKED_WORKFLOWS = ("engine-service-release.yml", "pg-bundle-cache-seed.yml")

_needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="verify_and_mark is a bash function; the Windows bundle's own check is tests/test_pg_bundle_windows.py",
)


def _function(text: str, name: str) -> str:
    """The body of a top-level ``name() { ... }`` shell function (closing brace in column 0)."""
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.DOTALL | re.MULTILINE)
    assert match, f"{name} not found in {SH.name}"
    return match.group(0)


def _stage(root: Path) -> Path:
    """A bundle tree that satisfies verify_and_mark: fake binaries, libs, controls and scripts."""
    darwin = sys.platform == "darwin"
    ext = "dylib" if darwin else "so"
    for d in ("bin", "lib/postgresql", "share/postgresql/extension"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for b in ("initdb", "pg_ctl", "postgres", "psql", "createdb", "pg_upgrade", "vacuumdb", "pg_controldata"):
        f = root / "bin" / b
        f.write_text('#!/bin/sh\necho "$0 (PostgreSQL) 17.5"\n')
        f.chmod(0o755)
    pg_config = root / "bin" / "pg_config"
    pg_config.write_text(
        "#!/bin/sh\n"
        f'case "$1" in --pkglibdir) echo "{root}/lib/postgresql";; '
        f'--sharedir) echo "{root}/share/postgresql";; --libdir) echo "{root}/lib";; esac\n'
    )
    pg_config.chmod(0o755)
    for lib in ("vector", "pg_background"):
        (root / "lib" / "postgresql" / f"{lib}.{ext}").write_bytes(b"x")
    extdir = root / "share" / "postgresql" / "extension"
    for ctl in sorted(CONTRIB):
        (extdir / f"{ctl}.control").write_text("comment = 'x'\ndefault_version = '3.1'\n")
        (extdir / f"{ctl}--3.1.sql").write_text("x")
    for lic in LICENSES:
        (root / lic).parent.mkdir(exist_ok=True)
        (root / lic).write_text("licence")
    return root


def _verify(root: Path, pg_version: str = "17.5") -> subprocess.CompletedProcess[str]:
    script = (
        "set -euo pipefail\n"
        f'PG_VERSION="{pg_version}"\nBUNDLE_PREFIX="{root}"\nuname_s="$(uname -s)"\nlog() {{ echo "=== $* ==="; }}\n'
        + _function(SH.read_text(), "control_default_version")
        + _function(SH.read_text(), "has_default_script")
        + _function(SH.read_text(), "verify_and_mark")
        + "verify_and_mark\n"
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)


@_needs_bash
def test_a_complete_tree_passes_verify_and_mark(tmp_path: Path) -> None:
    proc = _verify(_stage(tmp_path / "bundle"))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "pg_background" in proc.stdout  # the summary line names the new library


@_needs_bash
@pytest.mark.parametrize("control", sorted(CONTRIB))
def test_verify_and_mark_refuses_a_bundle_without_each_control_file(tmp_path: Path, control: str) -> None:
    root = _stage(tmp_path / "bundle")
    (root / "share" / "postgresql" / "extension" / f"{control}.control").unlink()
    proc = _verify(root)
    assert proc.returncode != 0
    assert f"{control}.control" in proc.stdout + proc.stderr


@_needs_bash
@pytest.mark.parametrize(
    "victim",
    ["lib/postgresql/pg_background.*", "share/postgresql/extension/pg_background--3.1.sql",
     "share/postgresql/extension/vector--3.1.sql", "share/postgresql/extension/pg_trgm--3.1.sql", *LICENSES],
)
def test_verify_and_mark_refuses_a_bundle_missing_a_library_script_or_licence(tmp_path: Path, victim: str) -> None:
    root = _stage(tmp_path / "bundle")
    gone = list(root.glob(victim))
    assert len(gone) == 1, f"non-vacuity: the staged tree holds {victim}"
    gone[0].unlink()
    proc = _verify(root)
    assert proc.returncode != 0
    assert Path(victim).name.split(".")[0] in proc.stdout + proc.stderr


@_needs_bash
def test_verify_and_mark_takes_the_script_name_from_the_control_file(tmp_path: Path) -> None:
    root = _stage(tmp_path / "bundle")
    control = root / "share" / "postgresql" / "extension" / "pg_background.control"
    control.write_text("comment = 'x'\ndefault_version = '4.2'\n")
    proc = _verify(root)
    assert proc.returncode != 0 and "pg_background--4.2.sql" in proc.stdout
    control.write_text("comment = 'x'\n")
    proc = _verify(root)
    assert proc.returncode != 0 and "names no default_version" in proc.stdout


def _ctl_loops(text: str) -> list[set[str]]:
    return [set(m.split()) for m in re.findall(r"for ctl in ([a-z_ ]+); do", text)]


@pytest.mark.parametrize("workflow", CHECKED_WORKFLOWS)
def test_the_workflow_contrib_checks_list_all_three_extensions(workflow: str) -> None:
    loops = _ctl_loops((WORKFLOWS / workflow).read_text())
    assert loops, f"non-vacuity: {workflow} has a contrib completeness loop"
    assert all(loop == CONTRIB for loop in loops), (workflow, loops)


def test_the_build_script_and_the_windows_builder_list_the_same_three(tmp_path: Path) -> None:
    assert _ctl_loops(SH.read_text()) == [CONTRIB]
    for ctl in sorted(CONTRIB):
        bundle = stage_bundle(tmp_path / ctl)
        (bundle / "share" / "postgresql" / "extension" / f"{ctl}.control").unlink()
        gone = bw.verify_layout(bundle, runtime=False)
        assert any(f"{ctl}.control" in p for p in gone), (ctl, gone)


def _shell_pin_probe(version: str | None) -> subprocess.CompletedProcess[str]:
    """Run the shell builder's own pin code, not its build: the script starts building when sourced, so lift the
    two pieces that decide the pin (the default-version line and ``pg_background_pinned_commit``) out of it and
    execute them in bash. Prints ``<default version>`` then the commit the shell pins for ``version``."""
    sh = SH.read_text()
    default = re.search(r'^PG_BACKGROUND_VERSION=.*$', sh, re.MULTILINE)
    func = re.search(r'^pg_background_pinned_commit\(\) \{.*?^\}$', sh, re.MULTILINE | re.DOTALL)
    assert default and func, "the shell builder's pg_background pin code moved: update this probe"
    script = f'{default.group(0)}\n{func.group(0)}\necho "$PG_BACKGROUND_VERSION"\npg_background_pinned_commit "$1"\n'
    return subprocess.run(["bash", "-c", script, "probe", version or ""], capture_output=True, text=True, check=False,
                          env={"PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(sys.platform == "win32", reason="the shell builder runs on Linux and macOS")
def test_the_pg_background_pin_is_one_value_in_both_builders() -> None:
    """Both builders must clone the same pg_background commit, or the Linux and Windows bundles differ. Execute the
    shell builder's pin lookup for every version the Python builder pins and compare the commits, check the two
    default versions agree, and check the shell still refuses a version nobody reviewed."""
    for version, commit in bw.PINNED_PG_BACKGROUND_COMMITS.items():
        probe = _shell_pin_probe(version)
        assert probe.returncode == 0, (version, probe.stderr)
        shell_default, shell_commit = probe.stdout.split()
        assert shell_commit == commit, f"the two builders pin different commits for {version}"
        assert shell_default == bw.DEFAULT_PG_BACKGROUND_VERSION, "the builders default to different versions"
    assert bw.DEFAULT_PG_BACKGROUND_VERSION in bw.PINNED_PG_BACKGROUND_COMMITS
    assert _shell_pin_probe("v0.0.0").returncode != 0, "the shell builder accepts an unpinned version"


def test_no_workflow_overrides_the_pg_background_pin() -> None:
    """The pin lives in the two scripts only; the cache keys carry it through the script hash (shell,
    ``hashFiles('scripts/build_pg_bundle.sh')``) and the ``-pgbg`` segment (Windows ``cache-key``). A workflow
    env that set it would move the build without moving the shell key."""
    for wf in WORKFLOWS.glob("*.yml"):
        text = wf.read_text()
        if wf.name == "engine-service-release.yml":
            text = text.replace("${{ matrix.variant != 'default' && '-e PG_BACKGROUND_VERSION' || '' }}", "")
        assert "PG_BACKGROUND_VERSION" not in text, wf.name
    keyed = [
        line
        for name in ("engine-service-release.yml", "pg-bundle-cache-seed.yml", "ci.yml", "local-service-gate-nightly.yml")
        for line in (WORKFLOWS / name).read_text().splitlines()
        if line.strip().startswith("key: pg-bundle-") and "-pgvector" in line
    ]
    assert len(keyed) == 6
    assert all(f"-pgbg{bw.DEFAULT_PG_BACKGROUND_VERSION}-" in k for k in keyed)
    assert all("hashFiles('scripts/build_pg_bundle.sh')" in k for k in keyed), keyed


def test_the_windows_cache_key_moves_with_the_pg_background_version() -> None:
    old = bw.cache_key(bw.Pins("19.0", "v1.0.0", "v2.0.4"), "r", "ab" * 32)
    new = bw.cache_key(bw.pins_from_env({}), "r", "ab" * 32)
    assert old != new and "-pgbgv2.0.5-" in new


def test_the_windows_pg_background_command_compiles_both_files_with_the_random_shim() -> None:
    """MSVC has no POSIX random(); v2.0.4 calls it, so the link fails without the define (nexus-f3yqd.2)."""
    dirs = {"includedir": "I", "includedir-server": "S", "libdir": "L", "pkglibdir": "P", "sharedir": "H"}
    cmd = bw.pg_background_cl_cmd(Path("src-root"), dirs)
    assert cmd[0] == "cl" and "/LD" in cmd and "/Drandom=rand" in cmd and "/DWIN32" in cmd
    assert [Path(a).name for a in cmd if a.endswith(".c")] == ["pg_background.c", "pg_background_worker.c"]
    assert cmd[-2:] == ["/link", "L\\postgres.lib"]


def _run_build_pg_background(tmp_path: Path, version: str, head: str) -> subprocess.CompletedProcess[str]:
    """build_pg_background for real, with the VCS and make commands replaced by shell functions."""
    text = SH.read_text()
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    script = (
        "set -euo pipefail\n"
        f'BUNDLE_PREFIX="{tmp_path}/bundle"\nWORK_DIR="{work}"\nPG_BACKGROUND_VERSION="{version}"\n'
        'log() { echo "=== $* ==="; }\n'
        'git() { case "$1" in clone) mkdir -p pg_background ;; rev-parse) echo "$FAKE_HEAD" ;; esac; }\n'
        'make() { echo "MAKE-CALLED $*"; }\n'
        + _function(text, "pg_background_pinned_commit")
        + _function(text, "build_pg_background")
        + "build_pg_background\n"
    )
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin", "FAKE_HEAD": head},
    )


PINNED_HEAD = "c1db2540408ce4626ea21bc97572ff43b1a19ff3"


@_needs_bash
def test_the_pinned_commit_builds_and_installs(tmp_path: Path) -> None:
    proc = _run_build_pg_background(tmp_path, "v2.0.4", PINNED_HEAD)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.count("MAKE-CALLED") == 2 and "install" in proc.stdout  # build, then install


@_needs_bash
def test_a_tag_that_resolves_to_another_commit_is_refused_before_make(tmp_path: Path) -> None:
    proc = _run_build_pg_background(tmp_path, "v2.0.4", "f" * 40)
    assert proc.returncode == 1
    assert "resolved to commit " + "f" * 40 in proc.stderr and "the pin is " + PINNED_HEAD in proc.stderr
    assert "MAKE-CALLED" not in proc.stdout


@_needs_bash
def test_a_version_without_a_pin_is_refused_before_it_is_cloned(tmp_path: Path) -> None:
    proc = _run_build_pg_background(tmp_path, "v0.0.0", PINNED_HEAD)
    assert proc.returncode == 1 and "no pinned commit for pg_background v0.0.0" in proc.stderr
    assert not (tmp_path / "work" / "pg_background").exists(), "nothing was cloned"


@_needs_bash
def test_an_upgrade_script_ending_at_the_default_version_is_enough(tmp_path: Path) -> None:
    """PostgreSQL's own pg_trgm ships a base script plus upgrade scripts and no <ext>--<default_version>.sql."""
    root = _stage(tmp_path / "bundle")
    ext = root / "share" / "postgresql" / "extension"
    (ext / "pg_trgm--3.1.sql").rename(ext / "pg_trgm--3.0--3.1.sql")
    proc = _verify(root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@_needs_bash
def test_qualification_worker_builds_only_from_the_reviewed_commit(tmp_path: Path) -> None:
    commit = "989b0b453a7c8d98ed07f6bc7baf95bc96bbee93"
    result = _run_build_pg_background(tmp_path, "v2.0.5", commit)
    assert result.returncode == 0, result.stderr
    assert "install" in result.stdout
    assert bw.PINNED_PG_BACKGROUND_COMMITS["v2.0.5"] == commit


@_needs_bash
@pytest.mark.parametrize("component", ["pg", "pgvector"])
@pytest.mark.parametrize("trusted", [True, False])
def test_only_trusted_sources_reach_extract_or_compile(tmp_path: Path, component: str, trusted: bool) -> None:
    text = SH.read_text()
    script = """set -euo pipefail
WORK_DIR="$PWD"
BUNDLE_PREFIX="$PWD/install"
PG_VERSION=17.12
PGVECTOR_VERSION=v1.0.0
uname_s=Linux
log() { :; }
curl() { echo fixture >pg.tar.bz2; }
tar() { echo EXTRACTED; exit 73; }
git() { case "$1" in clone) mkdir pgvector ;; rev-parse) echo "$FAKE_HEAD" ;; esac; }
make() { echo COMPILED; exit 74; }
"""
    head = bw.PINNED_PGVECTOR_COMMITS["v1.0.0"] if trusted else "f" * 40
    script += f"FAKE_HEAD={head}\n"
    lookup = _function(text, "source_pin")
    if trusted and component == "pg":
        # Exercise the real file hash without downloading a PostgreSQL tarball in a unit test.
        lookup = lookup.replace(bw.PINNED_PG_SHA256["17.12"], hashlib.sha256(b"fixture\n").hexdigest())
    script += lookup
    script += _function(text, "build_" + component) + "build_" + component
    proc = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=10)
    if trusted:
        code, marker = (73, "EXTRACTED") if component == "pg" else (74, "COMPILED")
        assert proc.returncode == code and marker in proc.stdout, proc.stderr
        return
    assert proc.returncode == 1 and "source mismatch" in proc.stderr
    assert "EXTRACTED" not in proc.stdout and "COMPILED" not in proc.stdout


def test_qualification_sources_match_measured_upstream_bytes() -> None:
    assert bw.PINNED_PG_SHA256["17.12"] == "9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55"
    assert bw.PINNED_PG_SHA256["19.0"] == "a89fd70efbad6a08c7dbed8d4872e3af30170d9e5ca9dc7906523be95b4e692d"
    assert bw.PINNED_PGVECTOR_COMMITS["v1.0.0"] == "5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc"


@_needs_bash
def test_both_builders_select_the_same_sources() -> None:
    lookup = _function(SH.read_text(), "source_pin") + 'source_pin "$1"'
    for name, pins in (("pg", bw.PINNED_PG_SHA256), ("pgvector", bw.PINNED_PGVECTOR_COMMITS)):
        for version, pin in pins.items():
            proc = subprocess.run(["bash", "-c", lookup, "--", f"{name}:{version}"],
                                  capture_output=True, text=True, timeout=10, check=True)
            assert proc.stdout.strip() == pin


def test_pg19_serializes_both_plan_advice_generators() -> None:
    additions = ["contrib/pg_plan_advice/pgpa_scanner.c", "contrib/pg_plan_advice/pgpa_parser.c"]
    listing = LISTING_20 + "".join(f"\n{name}: CUSTOM_COMMAND" for name in additions)
    targets = bw.generated_targets(listing, "19.0")
    assert len(targets) == 22 and targets[-2:] == additions
    for version in ("17.5", "17.12"):
        assert len(bw.generated_targets(LISTING_20, version)) == 20
        with pytest.raises(bw.BuildError):
            bw.generated_targets(listing, version)
    for name in additions:
        with pytest.raises(bw.BuildError):
            bw.generated_targets(listing.replace(name, "other/extra_scan.c"), "19.0")
    with pytest.raises(bw.BuildError):
        bw.generated_targets(LISTING_20, "19.0")


@pytest.mark.parametrize("version", ["17.5", "17.12", "19.0"])
def test_same_count_grammar_substitution_refused(version: str) -> None:
    listing = LISTING_20
    if version == "19.0":
        for suffix in ("scanner", "parser"):
            listing += f"\ncontrib/pg_plan_advice/pgpa_{suffix}.c: CUSTOM_COMMAND"
    with pytest.raises(bw.BuildError, match="src/backend/parser/gram.c"):
        bw.generated_targets(listing.replace("src/backend/parser/gram.c", "other/extra_scan.c"), version)


@pytest.mark.parametrize("version", ["17.5", "17.12", "19.0"])
def test_worker_compilation_matches_postgres_c_standard(version: str) -> None:
    dirs = {"includedir": "I", "includedir-server": "S", "libdir": "L"}
    cmd = bw.pg_background_cl_cmd(Path("worker"), dirs, version)
    assert ("/std:c11" in cmd[:cmd.index("/link")]) == (version == "19.0")
    if version == "19.0":
        assert cmd == bw.pg_background_cl_cmd(Path("worker"), dirs)


@_needs_bash
def test_pg19_refuses_missing_gin_checker(tmp_path: Path) -> None:
    root = _stage(tmp_path / "bundle")
    assert _verify(root).returncode == 0
    missing = _verify(root, "19.0")
    assert missing.returncode != 0 and "amcheck" in missing.stdout + missing.stderr
    lib = "amcheck.dylib" if sys.platform == "darwin" else "amcheck.so"
    (root / "lib/postgresql" / lib).write_bytes(b"checker")
    ext = root / "share/postgresql/extension"
    (ext / "amcheck.control").write_text("default_version = '1.5'\n")
    (ext / "amcheck--1.0.sql").write_text("base")
    for i in range(5):
        (ext / f"amcheck--1.{i}--1.{i+1}.sql").write_text("upgrade")
    assert _verify(root, "19.0").returncode == 0
    (ext / "amcheck--1.2--1.3.sql").unlink()
    assert _verify(root, "19.0").returncode != 0


@pytest.mark.parametrize("broken", ["", "error", "empty"])
def test_windows_pg19_checks_physical_gin(tmp_path: Path, broken: str) -> None:
    class Pg19(FakeSmokeRunner):
        def capture(self, argv, *, env):
            if "SELECT version()" in argv[-1]:
                return 0, "PostgreSQL 19.0, compiled by Visual C++"
            if "gin_index_check" in argv[-1] and broken != "error":
                return 0, "" if broken else "gin_index_check passed"
            return super().capture(argv, env=env)

    runner = Pg19(fail_query="gin_index_check" if broken == "error" else None)
    if broken:
        with pytest.raises(sm.SmokeError, match="gin_index_check"):
            _smoke(tmp_path, runner, windows=False)
    else:
        assert any("gin_index_check" in line for line in _smoke(tmp_path, runner, windows=False))


@pytest.mark.parametrize("actual", ["170012", "190001", "", "unknown", "190000"])
def test_windows_held_job_checks_running_version(tmp_path: Path, actual: str) -> None:
    class Server(FakeSmokeRunner):
        def capture(self, argv, *, env):
            if argv[-1] == "SHOW server_version_num":
                return 0, actual
            if "gin_index_check" in argv[-1]:
                return 0, "gin_index_check passed"
            return super().capture(argv, env=env)

    def run() -> list[str]:
        out = []
        sm.smoke(tmp_path, tmp_path / "work", port=5999, expect_vector="0.8.2", expect_pg="19.0",
                 platform=sm.Platform(windows=False), runner=Server(), base_env={}, emit=out.append)
        return out

    if actual == "190000":
        assert any("gin_index_check" in line for line in run())
    else:
        with pytest.raises(sm.SmokeError, match="server_version_num"):
            run()
