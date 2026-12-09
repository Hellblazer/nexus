# SPDX-License-Identifier: AGPL-3.0-or-later
"""``web/install.sh`` and ``web/install.ps1`` install beads (``bd``) when it is missing (Sam 2026-12-08:
bd is a dependency of a Nexus install; 15 conexus skills and agents call it).

The scripts run the beads project's own installer (gastownhall/beads), fetched like uv's: to a file,
then run. The default URL is pinned to a commit and the script's SHA-256 is checked before it runs; a
mismatch, a failed download or a failed installer is a warning and never fails the Nexus install. Every
test here points ``NX_INSTALL_BD_URL`` at a stand-in installer (the Box does), so none reaches the
network. Each behaviour runs against both scripts: the ``flavor`` fixture builds the matching Box, and
the PowerShell leg is skipped on a machine with no PowerShell (the Windows hand run covers it).
"""

from __future__ import annotations

import hashlib
import re
import stat
import sys
from pathlib import Path

import pytest

from nexus import beads_cli

from tests import test_install_ps1 as ps1
from tests._module_seam import patch_in, setattr_in
from tests import test_install_sh as sh

REPO = Path(__file__).resolve().parent.parent

# The pinned beads installers (commit of gastownhall/beads that last changed each file, and the
# SHA-256 of the bytes served at that commit, both measured 2026-12-08). Bumping a pin is a decision:
# edit the script and this table together, after reading the diff of the upstream installer.
PINNED = {
    "install.sh": (
        "https://raw.githubusercontent.com/gastownhall/beads/f495639cfffd4e856ce82052c5baed91b6c31ea3/scripts/install.sh",
        "5515c683c1dfb2f470579003c961a1791d3a0e04d2531bf2df22405a0f36f2c9",
    ),
    "install.ps1": (
        "https://raw.githubusercontent.com/gastownhall/beads/3b39ce577a5c605f2dd78fd075ae4b8ddd3b3eb0/install.ps1",
        "575b9e188e8cb56a1e9e4663ae94b259c9a50a765834b1473884da3b190eb741",
    ),
}


@pytest.fixture(params=["sh", "ps1"])
def flavor(request: pytest.FixtureRequest) -> str:
    if request.param == "sh" and sys.platform == "win32":
        pytest.skip("install.sh is a POSIX shell script")
    if request.param == "ps1" and ps1.PWSH is None:
        pytest.skip("no PowerShell on this machine")
    return request.param


@pytest.fixture
def box(flavor: str, tmp_path: Path):
    machine = sh.Box(tmp_path) if flavor == "sh" else ps1.Box(tmp_path)
    machine.flavor = flavor  # type: ignore[attr-defined]
    return machine


def _bd_dir(machine) -> Path:
    """Where the stand-in installer leaves bd, the place the real one does."""
    if machine.flavor == "sh":
        return machine.home / ".local" / "bin"
    return machine.home / "AppData" / "Local" / "Programs" / "bd"


def _bd_file(machine) -> Path:
    return _bd_dir(machine) / ("bd" + (ps1.EXT if machine.flavor == "ps1" else ""))


def _installer_runs(machine) -> list[str]:
    return machine.env_log("bd-installer.log")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bd_on_path(machine) -> Path:
    """A bd that is already on the PATH, so the script finds it with ``command -v bd``."""
    target = machine.bin / ("bd" + (ps1.EXT if machine.flavor == "ps1" else ""))
    target.parent.mkdir(parents=True, exist_ok=True)
    source = machine.root / ("bd-standin" + (ps1.EXT if machine.flavor == "ps1" else ""))
    target.write_bytes(source.read_bytes())
    target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return target


# ---- the default: install it -------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["cli-only", "local", "cloud"])
def test_a_missing_bd_is_installed_in_every_mode(box, mode: str) -> None:
    """bd is a dependency of the install, like uv: no question, whatever the service choice. The
    service step still runs after it."""
    box.with_uv()
    box.extra_env.update({"NX_SERVICE_URL": "http://127.0.0.1:1", "NX_SERVICE_TOKEN": "x"})
    args = ["--local", "--no-autostart"] if mode == "local" else [f"--{mode}"]
    result = box.run(*args)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == ["bd-installer"]
    assert _bd_file(box).exists()
    assert "bd" in result.stdout and "beads" in result.stdout
    if mode == "local":
        assert any(call.startswith("nx init") for call in box.calls()), box.calls()


def test_bd_is_installed_after_the_cli_is_built(box) -> None:
    """A failed build stops the install before bd is touched."""
    box.with_uv().failing("bootstrap")
    result = box.run("--cli-only")
    assert result.returncode != 0
    assert _installer_runs(box) == []


# ---- already there: leave it alone --------------------------------------------------------------


def test_a_bd_on_the_path_is_left_alone(box) -> None:
    box.with_uv()
    _bd_on_path(box)
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == []
    assert "already installed" in result.stdout


def test_a_bd_in_the_install_directory_counts_even_off_the_path(box) -> None:
    """uv's and nx's directory (``~/.local/bin``) is often off the PATH of the window that runs
    the script; a bd left there by an earlier run is found, not reinstalled."""
    box.with_uv()
    if box.flavor == "sh":
        sh._executable(box.home / ".local" / "bin" / "bd", (box.root / "bd-standin").read_text())
    else:
        ps1._executable(
            box.home / ".local" / "bin" / f"bd{ps1.EXT}", (box.root / f"bd-standin{ps1.EXT}").read_text(),
        )
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == []
    assert "already installed" in result.stdout


def test_a_bd_where_the_beads_installer_puts_it_counts_on_the_second_run(box) -> None:
    """The beads installer leaves bd off this script's PATH (``%LOCALAPPDATA%\\Programs\\bd``, or
    ``~/.local/bin``): the second run must not run it again."""
    box.with_uv()
    assert box.run("--cli-only").returncode == 0
    assert box.run("--cli-only").returncode == 0
    assert _installer_runs(box) == ["bd-installer"]


# ---- the opt-out ---------------------------------------------------------------------------------


@pytest.mark.parametrize("mode_args", [["--cli-only"], ["--local", "--no-autostart"]])
def test_no_beads_installs_nothing_of_it(box, mode_args: list[str]) -> None:
    box.with_uv()
    result = box.run("--no-beads", *mode_args)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == []
    assert not _bd_file(box).exists()
    assert "--no-beads" in result.stdout
    if "--local" in mode_args:
        assert any(call.startswith("nx init") for call in box.calls())


def test_no_beads_is_not_an_unknown_option_and_help_names_it(box) -> None:
    help_text = box.run("--help").stdout
    assert "--no-beads" in help_text
    assert "beads" in help_text and "bd" in help_text
    assert _installer_runs(box) == []


# ---- a failure is a warning, never the end of the install -------------------------------------


def test_a_failing_beads_installer_is_a_warning_and_the_install_carries_on(box) -> None:
    box.with_uv().failing("bd-installer")
    result = box.run("--local", "--no-autostart")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == ["bd-installer"]
    warning = result.stderr
    assert "bd" in warning and "brew install beads" in warning
    assert "https://github.com/gastownhall/beads" in warning
    assert "BeadsProject" not in result.stdout + result.stderr
    assert any(call.startswith("nx init") for call in box.calls()), "the service step still ran"


def test_an_installer_that_leaves_no_bd_is_a_warning_too(box) -> None:
    box.with_uv()
    (box.root / "skip-bd").write_text("")
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "brew install beads" in result.stderr


def test_an_installer_that_cannot_be_downloaded_is_a_warning(box) -> None:
    box.with_uv()
    box.extra_env["NX_INSTALL_BD_URL"] = (box.root / "no-such-installer").as_uri()
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == []
    assert "brew install beads" in result.stderr


def test_a_url_that_is_neither_https_nor_file_is_refused_and_never_printed(box) -> None:
    box.with_uv()
    box.extra_env["NX_INSTALL_BD_URL"] = "http://example.invalid/secret-path-7391/install"
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == []
    assert "NX_INSTALL_BD_URL" in result.stdout + result.stderr
    assert "secret-path-7391" not in result.stdout + result.stderr


def test_the_override_is_named_and_its_value_never_printed(box) -> None:
    box.with_uv()
    result = box.run("--cli-only")
    assert "NX_INSTALL_BD_URL" in result.stdout
    assert "bd-installer" not in result.stdout, "the override's value was printed"


# ---- the checksum ---------------------------------------------------------------------------------


def test_a_checksum_that_does_not_match_stops_the_installer_before_it_runs(box) -> None:
    box.with_uv()
    box.extra_env["NX_INSTALL_BD_SHA256"] = "0" * 64
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == [], "a script that failed its checksum was run"
    assert not _bd_file(box).exists()
    assert "checksum" in result.stderr.lower()
    assert "brew install beads" in result.stderr


def test_a_matching_checksum_lets_it_run(box) -> None:
    box.with_uv()
    box.extra_env["NX_INSTALL_BD_SHA256"] = _sha256(box.root / ("bd-installer.sh" if box.flavor == "sh" else "bd-installer.ps1")).upper()
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == ["bd-installer"]


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh and the curl stand-in are POSIX")
def test_without_the_override_install_sh_fetches_the_pinned_commit_and_checks_it(tmp_path: Path) -> None:
    """The default URL names the commit, and what comes back is checked against the pinned hash
    before anything runs (a stand-in curl serves bytes that are not the pinned script)."""
    machine = sh.Box(tmp_path).with_uv()
    machine.extra_env["NX_INSTALL_BD_URL"] = ""  # empty is unset: the default URL
    sh._executable(
        machine.bin / "curl",
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{tmp_path}/curl-args.log"\n'
        f'for a in "$@"; do case $a in http*) printf "%s\\n" "$a" >> "{tmp_path}/curl-urls.log";; esac; done\n'
        'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
        'printf "not the pinned script\\n" > "$out"\n',
    )
    result = machine.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "curl-urls.log").read_text().split() == [PINNED["install.sh"][0]]
    assert _installer_runs(machine) == [], "bytes that failed the pinned checksum were run"
    args = (tmp_path / "curl-args.log").read_text()
    assert "--connect-timeout" in args and "--max-time" in args, args
    assert "checksum" in result.stderr.lower()
    assert "NX_INSTALL_BD_URL" not in result.stdout, "the override is not in use and must not be announced"


@pytest.mark.parametrize("name", sorted(PINNED))
def test_each_script_pins_the_beads_installer_to_a_commit_and_a_hash(name: str) -> None:
    """The pin lives in the script and in PINNED above. The script's own assignment is parsed, so a
    stale copy of either fails this one test, and the shape is held too: a full 40-hex commit in the
    URL (never a branch) and a 64-hex digest."""
    text = (REPO / "web" / name).read_text(encoding="utf-8")
    if name == "install.sh":
        url = re.search(r'^\s*BD_INSTALLER_PINNED_URL="([^"]+)"', text, re.M)
        digest = re.search(r'^\s*BD_INSTALLER_PINNED_SHA256="([^"]+)"', text, re.M)
    else:
        url = re.search(r"^\s*\$bdInstallerUrl = '([^']+)'", text, re.M)
        digest = re.search(r"^\s*\$bdInstallerSha256 = '([^']+)'", text, re.M)
    assert url and digest, f"{name} has no pin assignment"
    assert (url.group(1), digest.group(1)) == PINNED[name], f"{name} and this test disagree about the pin"
    assert re.fullmatch(r"https://raw\.githubusercontent\.com/gastownhall/beads/[0-9a-f]{40}/\S+", url.group(1))
    assert re.fullmatch(r"[0-9a-f]{64}", digest.group(1))
    assert not re.search(r"raw\.githubusercontent\.com/gastownhall/beads/(main|master)/", text), "a moving ref"
    assert "BeadsProject" not in text, "BeadsProject/beads is an empty, unrelated repository"


def test_the_help_discloses_the_upstream_fallback(box) -> None:
    flat = " ".join(box.run("--help").stdout.split())
    assert "go install" in flat and "source build" in flat and "checksums.txt" in flat


def test_the_fetch_of_the_pinned_installer_is_bounded() -> None:
    """curl and wget get a connect and a total time limit; Invoke-WebRequest gets -TimeoutSec."""
    sh_text = (REPO / "web" / "install.sh").read_text(encoding="utf-8")
    assert "--connect-timeout 20 --max-time 120" in sh_text and "wget -q -T " in sh_text
    ps1_text = (REPO / "web" / "install.ps1").read_text(encoding="utf-8")
    assert "-TimeoutSec $TimeoutSec" in ps1_text


def test_no_temporary_file_is_left_behind(box) -> None:
    box.with_uv()
    assert box.run("--cli-only").returncode == 0
    assert list((box.root / "tmp").iterdir()) == []
    box.failing("bd-installer")
    (_bd_dir(box) / ("bd" + (ps1.EXT if box.flavor == "ps1" else ""))).unlink(missing_ok=True)
    assert box.run("--cli-only").returncode == 0
    assert list((box.root / "tmp").iterdir()) == []


# ---- what counts as bd, and what a failed or noisy child does ------------------------------------


def test_a_program_named_bd_that_is_not_beads_does_not_count(box) -> None:
    """The directory-jump tool of the same name answers --version with something else: it must
    neither suppress the install nor be reported as beads."""
    box.with_uv()
    if box.flavor == "sh":
        sh._executable(box.bin / "bd", sh._FOREIGN_NX)
    else:
        ps1._executable(box.bin / f"bd{ps1.EXT}", ps1._CMD_FOREIGN_NX if ps1.WINDOWS else ps1._FOREIGN_NX)
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(box) == ["bd-installer"]
    assert "already installed" not in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="a mode bit is a POSIX notion")
def test_a_bd_that_is_not_executable_does_not_count(tmp_path: Path) -> None:
    machine = sh.Box(tmp_path).with_uv()
    target = machine.bin / "bd"
    target.write_text((machine.root / "bd-standin").read_text())
    target.chmod(0o644)
    result = machine.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _installer_runs(machine) == ["bd-installer"]


def test_the_child_installers_output_is_shown_and_a_failure_still_warns_with_the_manual_routes(box) -> None:
    """Both streams of the child reach the console, and the failure branch prints the manual routes
    whatever the child wrote (on PowerShell a child's stdout used to become the function's return
    value and hide them)."""
    box.with_uv()
    ok = box.run("--cli-only")
    assert "stand-in bd installer: working" in ok.stdout, ok.stdout
    (_bd_file(box)).unlink()
    box.failing("bd-installer")
    failed = box.run("--cli-only")
    assert failed.returncode == 0, (failed.stdout, failed.stderr)
    assert "stand-in bd installer: failed" in failed.stdout
    assert "brew install beads" in failed.stderr and "gastownhall/beads/releases" in failed.stderr


# ---- nx init primes beads unless the user said --no-beads ------------------------------------------


def test_nx_init_is_left_to_prime_beads_unless_no_beads_was_given(box) -> None:
    """bd is a dependency of the install, so nx doctor must not warn about a missing PRIME.md on a
    fresh install: the scripts no longer pass --no-beads-prime, except for a user who said --no-beads."""
    box.with_uv()
    assert box.run("--local", "--no-autostart").returncode == 0
    assert box.run("--local", "--autostart", "--no-beads").returncode == 0
    inits = [c for c in box.calls() if c.startswith("nx init")]
    assert inits == ["nx init --no-autostart", "nx init --yes --no-beads-prime"], inits


# ---- a bd that is installed but off the PATH: the exact command ----------------------------------------


def test_a_bd_off_the_path_is_named_with_the_command_that_fixes_it(box) -> None:
    """The scripts do not edit the PATH (install.ps1 never touches the user PATH or the registry), and
    beads' own installers do not either: a new terminal does not find bd. Say the one command."""
    box.with_uv()
    if box.flavor == "sh":
        box.with_nx_on_path().extra_env["NX_BIN_DIR"] = str(box.root / "elsewhere")
    result = box.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    directory = _bd_dir(box)
    note = next(line for line in result.stdout.splitlines() if "bd will not be found" in line)
    assert str(directory) in note
    if box.flavor == "sh":
        assert f'export PATH="{directory}:$PATH"' in note
    else:
        command = next(line for line in result.stdout.splitlines() if "SetEnvironmentVariable" in line)
        assert command.strip() == beads_cli.path_command(directory, windows=True)
        assert "not change your PATH" in note


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is a POSIX shell script")
def test_the_bd_note_still_prints_when_nx_bin_dir_is_on_the_path_and_bd_is_not(tmp_path: Path) -> None:
    """The note's case once skipped any bd whose directory differed from NX_BIN_DIR when NX_BIN_DIR was
    on the PATH; bd lands in ~/.local/bin, which is not."""
    machine = sh.Box(tmp_path).with_uv().with_nx_on_path()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    machine.extra_env.update({"NX_BIN_DIR": str(elsewhere), "PATH": f"{machine.bin}:{elsewhere}:/usr/bin:/bin"})
    result = machine.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    local_bin = machine.home / ".local" / "bin"
    assert f'export PATH="{local_bin}:$PATH"' in result.stdout, result.stdout


def test_the_windows_path_command_is_one_text_in_the_script_and_the_doctor() -> None:
    marker = "@@dir@@"
    head, tail = beads_cli.path_command(Path(marker), windows=True).split(marker)
    script = (REPO / "web" / "install.ps1").read_text(encoding="utf-8")
    assert head in script and tail in script, "install.ps1 prints a different command than nx doctor"


# ---- nx doctor ---------------------------------------------------------------------------------------


def _bd_row(which, dirs, monkeypatch, *, platform: str | None = None):
    from nexus.health import _check_tools  # noqa: PLC0415 -- the health module is heavy; only the doctor tests need it

    monkeypatch.setattr(beads_cli, "install_dirs", lambda: dirs)
    if platform:
        # Only the two modules under test see the fake platform, never the process (tests/_module_seam.py).
        setattr_in(monkeypatch, ["nexus.health", "nexus.beads_cli"], "sys.platform", platform)
    with patch_in("nexus.health", "shutil.which", side_effect=which):
        return next(r for r in _check_tools() if r.label.startswith("bd (beads"))


def _no_bd(name: str):
    return None if name == "bd" else f"/usr/bin/{name}"


def test_doctor_bd_is_a_dependency_not_optional(monkeypatch, tmp_path: Path) -> None:
    """A missing bd is a NOTE, not a warning (Sam 2026-12-09, 8.7.1): ``ok=True`` with Suggest lines, the shape
    of the row before bd became a dependency. Nothing reliable tells doctor whether the install script ran
    (it writes no marker, and the setup record exists only for a CLI-only run and for the plugin's setup),
    and a fresh pip or uv tool install, which never installs bd, must not show a warn row. The Suggest lines
    name beads' own installers and the releases page, and not a rerun of the Nexus installer (which asks the
    service question again and can rewrite the setup record)."""
    from nexus.health import _SOFT_WARN, format_health_for_cli  # noqa: PLC0415 -- the health module is heavy

    missing = _bd_row(_no_bd, [tmp_path], monkeypatch)
    assert "optional" not in missing.label
    assert missing.ok is True and missing.warn is False and missing.skipped is False
    text, failed = format_health_for_cli([missing], local_mode=True)
    assert _SOFT_WARN not in text and not failed
    assert "Suggest: brew install beads" in text
    hints = "\n".join(missing.fix_suggestions)
    assert "brew install beads" in hints
    assert "gastownhall/beads/main/scripts/install.sh" in hints
    assert "gastownhall/beads/main/install.ps1" in hints
    assert "github.com/gastownhall/beads/releases" in hints
    assert "hellblazer.github.io" not in hints, "the Nexus installer is not the remedy for a missing bd"
    assert "BeadsProject" not in hints

    present = _bd_row(lambda name: f"/usr/bin/{name}", [tmp_path], monkeypatch)
    assert present.ok is True and present.warn is False
    assert present.detail == "/usr/bin/bd"


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a shell script; native Windows is covered by the scripts' tests")
@pytest.mark.parametrize(("platform", "name"), [("linux", "bd"), ("win32", "bd.exe")])
def test_doctor_finds_an_installed_bd_that_is_off_the_path(monkeypatch, tmp_path: Path, platform: str, name: str) -> None:
    """The installers do not edit the PATH, so 'installed but not found' is a normal state: the row says
    where bd is and gives the command that puts it on the PATH, and does not say 'not found'."""
    installed = tmp_path / "Programs" / "bd"
    installed.mkdir(parents=True)
    (installed / name).write_text('#!/bin/sh\necho "bd version 9.9.9"\n')
    (installed / name).chmod(0o755)
    row = _bd_row(_no_bd, [tmp_path / "empty", installed], monkeypatch, platform=platform)
    assert row.ok is False and row.warn is True
    assert row.detail == f"installed at {installed / name} but not on PATH"
    assert "not found" not in row.detail
    assert row.fix_suggestions == [beads_cli.path_command(installed, windows=platform == "win32")]
    if platform == "win32":
        assert row.fix_suggestions[0].startswith("[Environment]::SetEnvironmentVariable('Path'")
        assert f";{installed}'" in row.fix_suggestions[0]
    else:
        assert row.fix_suggestions[0].startswith(f'export PATH="{installed}:$PATH"')


@pytest.mark.skipif(sys.platform == "win32", reason="a mode bit is a POSIX notion")
def test_doctor_ignores_a_bd_file_that_is_not_executable(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "bd").write_text("x")
    (tmp_path / "bd").chmod(0o644)
    row = _bd_row(_no_bd, [tmp_path], monkeypatch, platform="linux")
    assert row.detail.startswith("not found on PATH")


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in is a shell script")
def test_doctor_does_not_count_a_program_named_bd_that_is_not_beads(monkeypatch, tmp_path: Path) -> None:
    """The scripts' find_bd asks ``--version``; so does the doctor (the same identity check), because a
    foreign ``bd`` in ~/.local/bin must not turn 'not found' into 'installed but not on PATH'."""
    sh._executable(tmp_path / "bd", sh._FOREIGN_NX)
    row = _bd_row(_no_bd, [tmp_path], monkeypatch, platform="linux")
    assert row.detail.startswith("not found on PATH"), row.detail
    assert "brew install beads" in "\n".join(row.fix_suggestions)
