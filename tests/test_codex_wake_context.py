# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-8j27o; src/nexus/codex_wake_context.py
# class: U
"""The SessionStart receipt says which copy of the mail procedure a thread was given, and why a receipt no longer fits."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from nexus import codex_wake_context as context
from tests._module_seam import setattr_in

ROOT = Path(__file__).resolve().parents[1]
THREAD = "01923c55-3412-7000-ae77-bf20a1100003"


def _root(base: Path, version: str, extra: bytes = b"") -> Path:
    root = base / version
    (root / "hooks").mkdir(parents=True)
    (root / "hooks/mail-wake.md").write_bytes((ROOT / "scripts/codex/mail-wake.md").read_bytes() + extra)
    return root


@pytest.fixture(autouse=True)
def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))


def test_the_shipped_asset_fits_the_read_cap() -> None:
    """An asset over the cap reads as empty and the watcher would blame the wrong thing."""
    assert (ROOT / "codex/conexus/hooks/mail-wake.md").stat().st_size <= 4096
    text, fingerprint = context.read_policy(ROOT / "codex/conexus")
    assert text.startswith("## Nexus mail wake") and fingerprint


def test_a_copy_of_the_same_bytes_in_another_version_directory_has_another_fingerprint(tmp_path: Path) -> None:
    """The receipt is for one cached copy: a plugin update that lands identical bytes in a new version directory must
    make the thread run SessionStart again."""
    old, new = _root(tmp_path, "8.10.3"), _root(tmp_path, "8.10.4")
    old_text, old_print = context.read_policy(old)
    new_text, new_print = context.read_policy(new)
    assert old_text == new_text and old_print and new_print and old_print != new_print
    context.record(THREAD, old_print)
    assert context.compare(THREAD, old_print) is None
    assert context.compare(THREAD, new_print) == "copy"


def test_touching_the_file_does_not_invalidate_a_receipt(tmp_path: Path) -> None:
    """The content digest already covers a changed file; an mtime term only turned a no-op re-extraction into a stopped watcher."""
    root = _root(tmp_path, "8.10.3")
    _, before = context.read_policy(root)
    os.utime(root / "hooks/mail-wake.md", ns=(1, 1))
    assert context.read_policy(root)[1] == before


def test_a_mismatch_names_what_differed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path, "8.10.3")
    text, fingerprint = context.read_policy(root)
    assert context.compare(THREAD, fingerprint) == "missing"
    context.record(THREAD, fingerprint)
    assert context.compare(THREAD, fingerprint) is None and context.matches(THREAD, fingerprint)
    with monkeypatch.context() as other:
        setattr_in(other, "nexus.codex_wake_context", "sys.prefix", str(tmp_path / "older-nx"))
        assert context.compare(THREAD, context.read_policy(root)[1]) == "install"
    shutil.copytree(root, tmp_path / "again")
    assert context.compare(THREAD, context.read_policy(tmp_path / "again")[1]) == "copy"
    (root / "hooks/mail-wake.md").write_bytes((root / "hooks/mail-wake.md").read_bytes() + b"\nMore.\n")
    assert context.compare(THREAD, context.read_policy(root)[1]) == "content"
    assert context.compare("not-a-uuid", fingerprint) == "missing" and not context.matches("not-a-uuid", fingerprint)


def test_the_light_config_dir_agrees_with_the_one_in_nexus_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook cannot import nexus.config (it imports structlog), so it restates the lookup; the two must not drift."""
    from nexus.config import nexus_config_dir  # noqa: PLC0415

    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "nx"))
    assert context.nexus_config_dir() == nexus_config_dir() == tmp_path / "nx"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", "  ")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    assert context.nexus_config_dir() == nexus_config_dir()


def test_the_receipt_module_imports_without_structlog_or_the_wake_package() -> None:
    """Every Codex start imports it through the SessionStart hook (tests/hooks/test_hook_runtime_thin.py checks the verbs)."""
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    probe = ("import sys, nexus.hooks.codex_session_start\n"
             "print(','.join(m for m in ('structlog', 'nexus.config', 'nexus.codex_wake', 'nexus.codex_doctor') if m in sys.modules))")
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "", done.stdout
