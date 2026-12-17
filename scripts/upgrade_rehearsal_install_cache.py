# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baked install cache of the upgrade rehearsal's ``install-prev`` step (release step 6e, nexus-zzbtl).

``install-prev`` installs the previous published conexus as a uv tool in a throwaway HOME. On chas, 2026-12-16, the 7.76.0
start ran past its 900 s ceiling twice while downloading torch (260 of 847 MB), so a slow PyPI download failed the gate
as non-vacuity. This module keeps what that download costs, once, beside the seed store.

What is kept. The entry is uv's own wheel cache (``UV_CACHE_DIR``) of a cold install of one version, taken at bake time
from PyPI by uv, which checks the files it downloads. A run points ``UV_CACHE_DIR`` at the entry and runs the SAME command
as before (``uv tool install --python <py> conexus==<version>``): uv still resolves against the live index, still installs
the wheels it resolves, and fetches from PyPI whatever the entry lacks. Only the bytes of wheels uv already holds are not
downloaded again, so the old client that ``prepare`` seeds and ``start-old`` starts is the published one either way.
A tool venv or a wheel directory used with ``--find-links`` was not chosen: a venv hard-codes its own paths (and its
interpreter's), and a wheel directory used with ``--no-index`` freezes resolution and drops the index's hashes.

The key is (version, platform, Python): ``<version>-install-<16 hex>``, the hash over those three and the entry schema.
Not the seed's inputs (a seeder edit does not make a new wheel cache) and not uv's version (a uv whose cache layout differs
from the entry's finds nothing it can read there and downloads, which the row reports by the cache's growth).

Layout, on a run host under ``~/.cache/lab-remote/upgrade-rehearsal-installs`` (``$NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE``):

    <name>/manifest.json     schema, key, key inputs, saved_at, last_used_at, uv version, bytes
    <name>/uv/               the uv cache

and in the shared store beside the seeds (``upgrade_rehearsal_seed_store.py``): ``<platform>/<name>.tar.zst`` and
``<name>.manifest.json``. Entries unused for 30 days are evicted.

A hit never blocks and never changes what is judged. No entry, an unreadable root and ``--no-install-cache`` run today's
plain install. A cached attempt that fails (or runs past its own, shorter ceiling) is followed by the plain install; when
that works, the cache was at fault and its entry is removed. The step's row says which way it went and how many MB uv still
fetched from PyPI (``label``).

Standard library only.
"""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import json
import os
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SCHEMA = 1
KIND = "install"
ROOT_ENV = "NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE"
UV_SUBDIR = "uv"
MAX_AGE_S = 30 * 86400.0
#: A run whose cache grew by more than this fetched a wheel (the index pages and a few small files are a few MB at most).
GROWTH_MISS_BYTES = 50 * (1 << 20)
#: An entry smaller than this is not a wheel cache of conexus (torch alone is hundreds of MB): a bake that left less kept
#: nothing, and an empty entry would pass as a hit while proving nothing.
MIN_ENTRY_BYTES = 1 << 20
#: A hit installs in seconds; a cached attempt that is still running after this was not a hit, and the plain install follows.
CACHED_INSTALL_CEILING_S = 600.0
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

Log = Callable[[str], None]
#: ``run(name, argv, env_extra, ceiling_s, record)`` runs one step in the throwaway HOME's environment plus ``env_extra`` and
#: returns something with ``ok``, ``status``, ``reason`` and ``wall_s``; ``record`` False keeps a failure out of the findings.
Run = Callable[..., object]


def iso(t: float) -> str:
    return time.strftime(TS_FORMAT, time.gmtime(t))


def _parse(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, TS_FORMAT)))


def default_root(environ: dict[str, str] | None = None, home: Path | None = None) -> Path:
    env = os.environ if environ is None else environ
    if env.get(ROOT_ENV):
        return Path(env[ROOT_ENV])
    base = Path(env["XDG_CACHE_HOME"]) if env.get("XDG_CACHE_HOME") else (home or Path.home()) / ".cache"
    return base / "lab-remote" / "upgrade-rehearsal-installs"


def key_inputs(version: str, platform: str, python: str) -> dict:
    return {"kind": KIND, "from_version": version, "platform": platform, "python": python}


def entry_name(version: str, platform: str, python: str) -> str:
    h = hashlib.sha256(json.dumps([SCHEMA, platform, python, version]).encode()).hexdigest()[:16]
    return f"{version}-{KIND}-{h}"


def install_argv(python: str, version: str) -> list[str]:
    """The command of the step, with or without a cache: the install of the published version."""
    return ["uv", "tool", "install", "--python", python, f"conexus=={version}"]


def dir_bytes(path: Path) -> int:
    """Bytes of the files under ``path`` (a symlink counts as itself); 0 for a path that is not there."""
    total = 0
    stack = [str(path)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


# --- an entry on this host ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    name: str
    path: Path

    @property
    def uv_dir(self) -> Path:
        return self.path / UV_SUBDIR


def find(root: Path, version: str, platform: str, python: str) -> tuple[Entry | None, str]:
    """The entry for this key under ``root``, or None and why not. Never raises."""
    name = entry_name(version, platform, python)
    d = Path(root) / name
    miss = f"no baked install cache for {version} on {platform} (Python {python}) under {root}"
    try:
        if not (d / "manifest.json").is_file():
            return None, miss
        man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        if man.get("schema") != SCHEMA or man.get("key") != name or man.get("key_inputs") != key_inputs(version, platform, python):
            return None, f"{name} is not an install cache for this key (schema, key or key inputs differ)"
        if not (d / UV_SUBDIR).is_dir():
            return None, f"{name} has no uv cache directory"
    except (OSError, ValueError, AttributeError) as exc:
        return None, f"{name} cannot be read: {type(exc).__name__}: {exc}"
    return Entry(name, d), ""


def _write_manifest(path: Path, man: dict) -> None:
    tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(man, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def touch(entry: Entry, clock: Callable[[], float] = time.time) -> None:
    """Record a use, so the 30-day eviction counts from it. A manifest that cannot be rewritten is no reason to fail a step."""
    with contextlib.suppress(OSError, ValueError):
        p = entry.path / "manifest.json"
        _write_manifest(p, dict(json.loads(p.read_text(encoding="utf-8")), last_used_at=iso(clock())))


def evict(root: Path, now: float, *, max_age_s: float = MAX_AGE_S) -> list[str]:
    """Remove the entries under ``root`` not used for ``max_age_s``; the names removed. Hidden dirs (a fetch in flight) and
    anything that is not a dir are left. Never raises."""
    gone: list[str] = []
    try:
        names = sorted(p.name for p in Path(root).iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return gone
    for name in names:
        d = Path(root) / name
        try:
            man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            used = _parse(str(man.get("last_used_at") or man["saved_at"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # not an entry this module can date: left alone
        if now - used > max_age_s:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(name)
    return gone


# --- the step ---------------------------------------------------------------------------------------------------------------


@dataclass
class InstallOutcome:
    ok: bool
    source: str  # install-cache | install-cache-partial | pypi | pypi-after-cache-failure
    label: str
    seconds: float
    entry: str | None = None
    fetched_bytes: int | None = None
    result: object = None  # the last step's result: what the caller judges ok on

    def as_row(self) -> dict:
        return {"source": self.source, "label": self.label, "wall_s": round(self.seconds, 1), "entry": self.entry,
                "fetched_mb": None if self.fetched_bytes is None else round(self.fetched_bytes / (1 << 20), 1)}


def install_prev(
    run: Run, *, version: str, python: str, root: Path | None, platform: str, off_reason: str | None, ceiling_s: float,
    log: Log, clock: Callable[[], float] = time.time,
) -> InstallOutcome:
    """The ``install-prev`` step, from a baked cache when this host holds one for the key and from PyPI otherwise. Never raises."""
    t0 = time.monotonic()
    argv = install_argv(python, version)

    def plain(why: str, source: str = "pypi", entry: str | None = None) -> InstallOutcome:
        r = run("install-prev", argv, {}, ceiling_s, True)
        return InstallOutcome(bool(getattr(r, "ok", False)), source, why, time.monotonic() - t0, entry, None, r)

    if root is None:
        return plain(f"installed from PyPI ({off_reason or 'no install cache directory'})")
    for gone in evict(root, clock()):
        log(f"install cache: evicted {gone} (unused for 30 days)")
    entry, why = find(root, version, platform, python)
    if entry is None:
        log(f"install cache: {why}: installing from PyPI")
        return plain(f"installed from PyPI (no baked install cache: {why})")
    before = dir_bytes(entry.uv_dir)
    cached = run("install-prev", argv, {"UV_CACHE_DIR": str(entry.uv_dir)}, min(ceiling_s, CACHED_INSTALL_CEILING_S), False)
    if getattr(cached, "ok", False):
        grown = max(0, dir_bytes(entry.uv_dir) - before)
        touch(entry, clock)
        mb = grown / (1 << 20)
        if grown < GROWTH_MISS_BYTES:
            return InstallOutcome(True, "install-cache", f"installed from baked wheel cache {entry.name} ({mb:.1f} MB from PyPI)",
                                  time.monotonic() - t0, entry.name, grown, cached)
        return InstallOutcome(True, "install-cache-partial",
                              f"installed from baked wheel cache {entry.name}, partly: {mb:.0f} MB from PyPI",
                              time.monotonic() - t0, entry.name, grown, cached)
    why = f"{getattr(cached, 'status', 'failed')}: {getattr(cached, 'reason', '')}".strip()
    log(f"install cache: the install from {entry.name} did not finish ({why}): installing from PyPI")
    r = run("install-prev-pypi", argv, {}, ceiling_s, True)
    ok = bool(getattr(r, "ok", False))
    if ok:
        shutil.rmtree(entry.path, ignore_errors=True)  # PyPI worked where this cache did not: the cache is at fault
        label = f"installed from PyPI: baked wheel cache {entry.name} failed ({why}) and was removed"
    else:
        label = f"install failed from baked wheel cache {entry.name} ({why}) and from PyPI"
    return InstallOutcome(ok, "pypi-after-cache-failure", label, time.monotonic() - t0, entry.name, None, r)


# --- the bake ---------------------------------------------------------------------------------------------------------------


@dataclass
class BakedInstall:
    ok: bool
    reason: str = ""
    name: str = ""
    uv_bytes: int = 0
    installed: bool = False  # the install itself worked (``nx`` is in the HOME), whatever became of the cache


def bake_install(
    run: Run, *, version: str, python: str, root: Path, platform: str, uv_version: str, ceiling_s: float, log: Log,
    clock: Callable[[], float] = time.time,
) -> BakedInstall:
    """Install ``version`` cold, into a uv cache built aside, and move it in as the entry for its key. A bake that leaves
    less than ``MIN_ENTRY_BYTES`` keeps nothing, and an entry already there is replaced only by a finished one. Never raises."""
    name = entry_name(version, platform, python)
    root = Path(root)
    tmp = root / f".tmp-bake-{name}.{uuid.uuid4().hex[:8]}"
    try:
        (tmp / UV_SUBDIR).mkdir(parents=True)
        log(f"install cache: installing conexus=={version} cold into {tmp / UV_SUBDIR}")
        r = run("install-prev", install_argv(python, version), {"UV_CACHE_DIR": str(tmp / UV_SUBDIR)}, ceiling_s, False)
        if not getattr(r, "ok", False):
            return BakedInstall(False, f"install-prev {getattr(r, 'status', 'failed')}: {getattr(r, 'reason', '')}", name)
        size = dir_bytes(tmp / UV_SUBDIR)
        if size < MIN_ENTRY_BYTES:
            return BakedInstall(False, f"the install left no cache to keep ({size} bytes under {tmp / UV_SUBDIR})", name, size, True)
        now = iso(clock())
        _write_manifest(tmp / "manifest.json", {
            "schema": SCHEMA, "key": name, "key_inputs": key_inputs(version, platform, python), "saved_at": now,
            "last_used_at": now, "uv_version": uv_version, "uv_bytes": size,
        })
        final = root / name
        if final.exists():
            shutil.rmtree(final)
        os.rename(tmp, final)
        return BakedInstall(True, "", name, size, True)
    except OSError as exc:
        return BakedInstall(False, f"{type(exc).__name__}: {exc}", name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
