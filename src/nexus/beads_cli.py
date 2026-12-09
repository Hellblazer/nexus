# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where beads (``bd``) lands when it is installed, and what to tell a user whose ``bd`` is not found.

beads is a dependency of a Nexus install (2026-12-08): ``web/install.sh`` and ``web/install.ps1``
install it. beads' own installers put it in ``/usr/local/bin`` when that is writable (normally on the
PATH), else ``~/.local/bin`` (macOS, Linux), or ``%LOCALAPPDATA%\\Programs\\bd`` (Windows), and none of
them edits the user PATH. So a ``bd`` that is installed and not found is a normal state, and
``nx doctor`` says so (``installed at <path> but not on PATH``) with the command that fixes it, not
"rerun the installer". The upstream project is gastownhall/beads (steveyegge/beads redirects there);
BeadsProject/beads is an empty, unrelated repository.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from nexus.bounded_subprocess import run_bounded

# The installers' own one-liners and the releases page. Rerunning the Nexus installer is not offered:
# it asks the service question again and can rewrite the setup record.
MISSING_FIXES: tuple[str, ...] = (
    "brew install beads                                                                        (macOS, Linux)",
    "curl -fsSL https://raw.githubusercontent.com/gastownhall/beads/main/scripts/install.sh | bash   (macOS, Linux, FreeBSD)",
    "irm https://raw.githubusercontent.com/gastownhall/beads/main/install.ps1 | iex            (Windows)",
    "https://github.com/gastownhall/beads/releases   (download for your OS)",
)


def install_dirs() -> list[Path]:
    """The directories a beads install leaves ``bd`` in without putting it on the PATH."""
    dirs = [Path.home() / ".local" / "bin"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        dirs.append(Path(local) / "Programs" / "bd")
    return dirs


def is_beads(path: Path) -> bool:
    """True when *path* answers ``--version`` the way beads does (``bd version ...``), as the scripts'
    ``find_bd`` asks. Another program named ``bd`` (a directory-jump tool) does not count. The one probe
    is bounded to 3 seconds and reads stdout only; any failure is False."""
    try:
        proc = run_bounded([str(path), "--version"], timeout=3.0, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and str(proc.stdout).lstrip().startswith("bd version ")


def find_off_path() -> Path | None:
    """A beads ``bd`` in one of :func:`install_dirs`, or ``None``: an executable file that :func:`is_beads`."""
    for directory in install_dirs():
        # Absolute candidates (directory / name), never a bare name: CreateProcess would search the cwd.
        for candidate in (directory / "bd", directory / "bd.exe", directory / "bd.cmd"):
            try:
                if not candidate.is_file() or not (sys.platform == "win32" or os.access(candidate, os.X_OK)):
                    continue
            except OSError:
                continue
            if is_beads(candidate):
                return candidate
    return None


def path_command(directory: Path, *, windows: bool) -> str:
    """The one command that puts *directory* on the user's PATH (no admin rights). ``install.ps1`` prints
    the same Windows command; ``tests/test_install_beads_dependency.py`` holds the two together."""
    if windows:
        return (
            "[Environment]::SetEnvironmentVariable('Path', "
            f"[Environment]::GetEnvironmentVariable('Path', 'User') + ';{directory}', 'User')"
        )
    return f'export PATH="{directory}:$PATH"   # add this line to your shell profile'
