# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check a Codex cache before suggesting hook approval. Checksums detect damage, not publisher identity."""
from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from nexus import plugin_lockstep
from nexus.plugin_lockstep import parse_version

PACKAGES: tuple[str, ...] = ("conexus", "conexus-prose-edit", "sn")


def ahead(key: str, version: str) -> str | None:
    """Display only validated versions, including in hook context."""
    client = plugin_lockstep.wheel_version()
    installed, target = parse_version(version), parse_version(client)
    if installed and target and installed > target and re.fullmatch(r"v?[0-9]+[.][0-9]+[.][0-9]+", version):
        return (f"Codex {key} {version.strip()} is ahead of the Nexus CLI {client}. "
                "Run nx self install then nx upgrade to align them before reviewing hooks.")
    return None


def startup_warning(root: Path | None) -> str:
    """Read only the running plugin's manifest, without a CLI or any network call."""
    if root is not None:
        try:
            manifest = json.loads(_read(root / "plugin.json"))
            if isinstance(manifest, dict) and manifest.get("name") == "conexus":
                return ahead("conexus", manifest.get("version")) or ""
        except (OSError, ValueError):
            pass  # incomplete installs are diagnosed by doctor
    return ""


@dataclass(frozen=True)
class Damage:
    key: str
    path: Path
    inventory: bytes | None = None  # original index required on repair, None means manual intervention

    def warning(self) -> str:
        return (f"Codex {self.key} has missing, changed or unverifiable skill files ({self.path}). "
                "Do not approve hooks. Verify the source and version, reinstall the affected plugin, then run nx doctor.")


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("not a bounded regular file")
    return path.read_bytes()


def inspect_skills(home: Path, key: str, version: str, deadline: float, *, original: bytes | None = None) -> Damage | None:
    """Inspect only the selected version and fixed-depth file names. Never infer a repair target from a path."""
    name, _, market = key.partition("@")
    parsed = parse_version(version)
    if name not in PACKAGES or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", market) or not parsed:
        return Damage(key, home / "plugins/cache")
    root = home / "plugins/cache" / market / name / version
    index = root / "skill-files.json"
    path = index
    try:
        if any(p.is_symlink() for p in (root, *root.parents[:4])):
            return Damage(key, root)
        skill_root = root / "skills"
        if skill_root.is_symlink():
            return Damage(key, skill_root)
        # A missing index must not hide a surviving split stub, even in a preview of the first split release.
        stubs = set()
        split = False
        if skill_root.is_dir():
            for n, folder in enumerate(skill_root.iterdir()):
                if n >= 512 or time.monotonic() > deadline:
                    return Damage(key, index)
                if folder.is_symlink():
                    return Damage(key, folder)
                if folder.is_dir():
                    stub = folder / "SKILL.md"
                    if stub.exists():
                        stubs.add(stub.relative_to(root).as_posix())
                        if not index.exists() and b"full-skill-1.md" in _read(stub):
                            split = True
        if not index.exists() and not index.is_symlink():
            # Through 8.10.6 releases shipped whole SKILL.md files without checksums.
            if original is None and parsed <= (8, 10, 6) and stubs and not split:
                return None
            return Damage(key, index)
        inventory = _read(index)
        if original is not None and inventory != original:
            return Damage(key, index)
        entries = json.loads(inventory)
        if not isinstance(entries, dict) or not 0 < len(entries) <= 512:
            return Damage(key, index)
        if not stubs.issubset(entries) or not any(rel.endswith("/SKILL.md") for rel in entries):
            return Damage(key, index)
        broken = None
        for rel, expected in entries.items():
            if time.monotonic() > deadline:
                return Damage(key, index)
            if not re.fullmatch(r"skills/[a-zA-Z0-9_-]+/(?:SKILL|full-skill-[1-9][0-9]*)\.md", rel):
                return Damage(key, index)
            if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
                return Damage(key, index)
            path = root / rel
            if any(p.is_symlink() for p in (root / "skills", path.parent, path)):
                return Damage(key, path)
            if not path.exists():
                broken = broken or Damage(key, path, inventory)
                continue
            data = _read(path)
            if hashlib.sha256(data).hexdigest() != expected:
                broken = broken or Damage(key, path, inventory)
            elif path.name == "SKILL.md":
                for part in re.findall(r"`(full-skill-[0-9]+\.md)`", data.decode("utf-8")):
                    if path.with_name(part).relative_to(root).as_posix() not in entries:
                        return Damage(key, index)
        return broken
    except (OSError, ValueError):
        return Damage(key, path)


def enabled_packages(config: dict) -> list[str]:
    """Hook discovery and read-only diagnostics use Codex's implicit enablement."""
    plugins = config.get("plugins") or {}
    return sorted(key for key, item in plugins.items() if key.partition("@")[0] in PACKAGES and "@" in key
                  and isinstance(item, dict) and item.get("enabled", True))


def warnings(home: Path, deadline: float) -> list[str]:
    """Read enabled packages independently of hooks, using the same unique cache lookup as hook trust."""
    from nexus.codex_doctor import _installed_root  # noqa: PLC0415

    config = home / "config.toml"
    if not config.is_file():
        return []
    settings = tomllib.loads(config.read_text(encoding="utf-8"))
    notices = []
    keys = enabled_packages(settings)
    if sum(key.startswith("conexus@") for key in keys) > 1:
        return ["Codex hooks: multiple enabled Conexus plugins. Keep one enabled plugin before reviewing hooks."]
    for key in keys:
        if time.monotonic() > deadline:
            raise TimeoutError("Codex cache check timed out")
        root = _installed_root(home, key)
        if root is None:
            notices.append(f"Codex {key} has no installed copy in the cache. Check the installation before reviewing hooks.")
        elif not parse_version(root.name):
            notices.append(f"Codex {key} has an unrecognized version ({root.name}). Verify it before reviewing hooks.")
        else:
            if notice := ahead(key, root.name):
                notices.append(notice)
            if issue := inspect_skills(home, key, root.name, deadline):
                notices.append(issue.warning())
    return notices
