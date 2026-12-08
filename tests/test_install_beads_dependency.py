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

from tests import test_install_ps1 as ps1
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
        f'for a in "$@"; do case $a in http*) printf "%s\\n" "$a" >> "{tmp_path}/curl-urls.log";; esac; done\n'
        'out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
        'printf "not the pinned script\\n" > "$out"\n',
    )
    result = machine.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (tmp_path / "curl-urls.log").read_text().split() == [PINNED["install.sh"][0]]
    assert _installer_runs(machine) == [], "bytes that failed the pinned checksum were run"
    assert "checksum" in result.stderr.lower()
    assert "NX_INSTALL_BD_URL" not in result.stdout, "the override is not in use and must not be announced"


@pytest.mark.parametrize("name", sorted(PINNED))
def test_each_script_pins_the_beads_installer_to_a_commit_and_a_hash(name: str) -> None:
    text = (REPO / "web" / name).read_text(encoding="utf-8")
    url, digest = PINNED[name]
    assert url in text, f"{name} does not name the pinned beads installer"
    assert digest in text, f"{name} does not carry the pinned SHA-256"
    assert not re.search(r"raw\.githubusercontent\.com/gastownhall/beads/(main|master)/", text), "a moving ref"
    assert "BeadsProject" not in text, "BeadsProject/beads is an empty, unrelated repository"


def test_no_temporary_file_is_left_behind(box) -> None:
    box.with_uv()
    assert box.run("--cli-only").returncode == 0
    assert list((box.root / "tmp").iterdir()) == []
    box.failing("bd-installer")
    assert box.run("--cli-only", "--no-beads").returncode == 0
    (box.home / ".local" / "bin" / "bd").unlink(missing_ok=True)
    assert box.run("--cli-only").returncode == 0
    assert list((box.root / "tmp").iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is a POSIX shell script")
def test_the_closing_note_about_the_path_covers_bd_too(tmp_path: Path) -> None:
    machine = sh.Box(tmp_path).with_uv()
    result = machine.run("--cli-only")
    assert result.returncode == 0, (result.stdout, result.stderr)
    note = next(line for line in result.stdout.splitlines() if "is not on the PATH of this shell" in line)
    assert "bd" in note
