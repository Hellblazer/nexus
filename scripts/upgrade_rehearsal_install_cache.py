# SPDX-License-Identifier: AGPL-3.0-or-later
"""The baked install cache of the upgrade rehearsal's ``install-prev`` step (release step 6e, nexus-zzbtl).

``install-prev`` installs the previous published conexus as a uv tool in a throwaway HOME. On chas, 2026-12-16, the 7.76.0
start ran past its 900 s ceiling twice while downloading torch (260 of 847 MB), so a slow PyPI download failed the gate
as non-vacuity. This module keeps what that download costs, once, beside the seed store.

What is kept. The entry is uv's own wheel cache of a cold install of one version, taken at bake time from PyPI. A run seeds
the throwaway HOME's OWN uv cache (``$HOME/.cache/uv``) from the entry and runs the SAME command as before
(``uv tool install --python <py> conexus==<version>``) with ``UV_CACHE_DIR`` left unset, so every later step of that HOME
(``package-upgrade`` is judged, with a 120 s ceiling) finds the cache exactly where it did before this module existed. uv
still resolves against the live index, still installs the wheels it resolves, and fetches from PyPI whatever the entry
lacks; the old client that ``prepare`` seeds and ``start-old`` starts is the published one either way. The entry itself is
never written: ``archive-v0`` files (immutable, named by content) are hardlinked into HOME's cache, every other file is a
copy, so a uv that rewrites an index page or adds a wheel changes HOME's cache and nothing else. Where a link is refused
(another filesystem) the files are copied and the row says so. A tool venv or a wheel directory used with ``--find-links``
was not chosen: a venv hard-codes its own paths (and its interpreter's), and a wheel directory used with ``--no-index``
freezes resolution and drops the index's hashes.

Integrity. uv does not hash a populated cache: a file changed under ``archive-v0`` installs as it is (shown by hand,
2026-12-17). So the bake records a digest of the tree (file count, total bytes, sha256 over each file's path, size and
content hash) in the manifest, ``fetch`` checks it after the unpack, and every run checks it again before seeding. Wheels
that uv downloads for itself on a miss are checked by uv as always.

The key is (version, platform, Python): ``<version>-install-<16 hex>``, the hash over those three and the entry schema.
Not the seed's inputs (a seeder edit does not make a new wheel cache). An entry baked by a uv of another minor version is not
used (its layout may differ); the row says so.

Layout, on a run host under ``~/.cache/lab-remote/upgrade-rehearsal-installs`` (``$NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE``):

    <name>/manifest.json     schema, key, key inputs, saved_at, last_used_at, uv version, bytes, tree digest, store sha
    <name>/uv/               the uv cache
    .tombstones/<sha>        a store copy whose unpacked tree failed its own digest on this host: ``fetch`` does not relay it again

and in the shared store beside the seeds (``upgrade_rehearsal_seed_store.py``): ``<platform>/<name>.tar.zst`` and
``<name>.manifest.json``. Entries unused for 30 days are evicted, and the temp dirs of a dead fetch or bake after 3 hours.

A hit never blocks and never changes what is judged. No entry, an unreadable root, a uv of another minor version and
``--no-install-cache`` run today's plain install. A cached attempt that fails (or runs past its own, shorter ceiling) is
retried once on the same cache; if that fails too the HOME's tool dir and cache are cleared and the plain install follows,
and the entry stays. An entry is removed only when its files no longer match its digest: at the check before the attempt, or
after an attempt whose uv error names the cache AND a new check fails (uv text alone is not evidence: a TLS "corrupt message"
or a permission error on a path under ``.cache/uv`` says nothing about the entry). That is a mutation on this host, so the
store's copy is not blamed and the next fetch relays it again; a tombstone is written only by ``fetch``, for a store copy whose
unpacked tree fails the digest it was baked with. A timeout, a network failure or a full disk is not the cache's fault. The
step's row says which way it went and how many MB uv still fetched from PyPI (``label``).

Worst case, the step's wall time is the cached attempt's 600 s, the retry's 600 s and the plain install's own 900 s ceiling
(2100 s), plus the digest check and the seeding before the first attempt (9 and 1 s on chas for 7.76.0).

Standard library only, and runnable on a host's own python3 (3.9 or later): ``fetch`` ships this file there to check the tree.
"""

from __future__ import annotations

import calendar
import concurrent.futures
import contextlib
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA = 2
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
#: With the retry and the plain install's own ceiling the step's worst case is 600 + 600 + 900 s.
CACHED_INSTALL_CEILING_S = 600.0
#: The temp dirs of a fetch or a bake (a dead one leaves them) are swept after this; a live one is far younger.
TMP_MAX_AGE_S = 3 * 3600.0
TMP_PREFIXES = (".tmp-fetch-", ".tmp-bake-", ".old-")
TOMBSTONES = ".tombstones"
LOCK_FILE = ".lock"
#: Files under this top-level dir are immutable and named by content: they are linked into HOME's cache, the rest copied.
LINKED_DIR = "archive-v0"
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




def uv_minor(text: str | None) -> tuple[int, int] | None:
    """(major, minor) of a ``uv --version`` line, or None for text that is not one."""
    m = re.match(r"\s*uv\s+(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# --- the tree digest --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tree:
    files: int
    bytes: int
    sha256: str


def _tree_files(base: Path) -> list[tuple[str, str]]:
    """(relative path, absolute path) of every file and symlink under ``base`` in a fixed order, minus uv's root lock file.
    Raises OSError for a directory that cannot be read: a digest over part of a tree is no digest."""
    def fail(exc: OSError) -> None:
        raise exc

    out: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(base, onerror=fail):
        dirnames.sort()
        names = list(filenames) + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
        for n in sorted(names):
            full = os.path.join(dirpath, n)
            rel = os.path.relpath(full, base)
            if rel != LOCK_FILE:
                out.append((rel, full))
    return out


def tree_stats(base: Path) -> tuple[int, int]:
    """(file count, total bytes) of the tree: the cheap half of ``tree_digest``."""
    files = _tree_files(Path(base))
    return len(files), sum(os.lstat(full).st_size for _rel, full in files)


def _file_digest(full: str) -> str:
    if os.path.islink(full):
        return "l:" + os.readlink(full)
    h = hashlib.sha256()
    with open(full, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return "f:" + h.hexdigest()


def tree_digest(base: Path) -> Tree:
    """File count, total bytes and a sha256 over each file's relative path, size and content hash (a symlink by its target).
    The same tree digests the same wherever it is. Raises OSError."""
    files = _tree_files(Path(base))
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, (os.cpu_count() or 2))) as pool:
        hexes = list(pool.map(_file_digest, [full for _rel, full in files]))
    h = hashlib.sha256()
    total = 0
    for (rel, full), digest in zip(files, hexes):
        size = os.lstat(full).st_size
        total += size
        h.update(f"{rel}\0{size}\0{digest}\n".encode())
    return Tree(len(files), total, h.hexdigest())


# --- an entry on this host ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    name: str
    path: Path
    manifest: dict = field(default_factory=dict, compare=False)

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
        tree = man.get("tree")
        if not (isinstance(tree, dict) and all(k in tree for k in ("files", "bytes", "sha256"))):
            return None, f"{name} records no tree digest"
        if not (d / UV_SUBDIR).is_dir():
            return None, f"{name} has no uv cache directory"
    except (OSError, ValueError, AttributeError) as exc:
        return None, f"{name} cannot be read: {type(exc).__name__}: {exc}"
    return Entry(name, d, man), ""


def verify(entry: Entry, man: dict | None = None) -> str:
    """"" when the entry's uv cache is the tree its manifest recorded, else what differs. Checks the count and the bytes first
    (a directory listing), then reads every file for the digest."""
    tree = (man if man is not None else entry.manifest).get("tree") or {}
    try:
        files, size = tree_stats(entry.uv_dir)
        if files != tree.get("files"):
            return f"file count differs ({files} found, {tree.get('files')} recorded)"
        if size != tree.get("bytes"):
            return f"total bytes differ ({size} found, {tree.get('bytes')} recorded)"
        if tree_digest(entry.uv_dir).sha256 != tree.get("sha256"):
            return "tree digest differs from the one recorded at bake time"
    except OSError as exc:
        return f"cannot be read ({type(exc).__name__}: {exc})"
    return ""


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
    """Remove the entries under ``root`` not used for ``max_age_s``, and the temp dirs of a fetch or bake that died (older than
    ``TMP_MAX_AGE_S``); the names removed. Other hidden dirs and anything that is not a dir are left. Never raises."""
    gone: list[str] = []
    try:
        dirs = sorted(p for p in Path(root).iterdir() if p.is_dir())
    except OSError:
        return gone
    for d in dirs:
        if d.name.startswith(TMP_PREFIXES):
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            if age > TMP_MAX_AGE_S:
                shutil.rmtree(d, ignore_errors=True)
                gone.append(d.name)
            continue
        if d.name.startswith("."):
            continue
        try:
            man = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            used = _parse(str(man.get("last_used_at") or man["saved_at"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # not an entry this module can date: left alone
        if now - used > max_age_s:
            shutil.rmtree(d, ignore_errors=True)
            gone.append(d.name)
    return gone


# --- tombstones: a store copy this host found defective ---------------------------------------------------------------------


def is_tombstoned(root: Path, sha: str) -> bool:
    """True when this host found the store copy with this ``tar_sha256`` defective: ``fetch`` does not relay it again."""
    return bool(sha) and (Path(root) / TOMBSTONES / sha).is_file()


def add_tombstone(root: Path, sha: str, note: str) -> None:
    with contextlib.suppress(OSError):
        d = Path(root) / TOMBSTONES
        d.mkdir(parents=True, exist_ok=True)
        (d / sha).write_text(note + "\n", encoding="utf-8")


#: A uv error that says a cache entry is unreadable. Only a hint: a run acts on it after ``verify`` fails too, because the
#: words also turn up in text about something else (a TLS flake says "corrupt message"; every uv path contains ``.cache/uv``).
_DEFECT = re.compile(
    r"failed to deserialize[^\n]{0,60}cache|cache (entry|file)[^\n]{0,60}(corrupt|invalid|deserializ|truncated)"
    r"|invalid archive|unexpected end of archive|failed to (unzip|extract)[^\n]{0,40}(cache|archive-v0)",
    re.IGNORECASE,
)


def cache_defect(text: str) -> bool:
    return bool(_DEFECT.search(text or ""))


# --- seeding HOME's own uv cache from the entry -----------------------------------------------------------------------------


@dataclass
class SeedStats:
    linked: int = 0
    copied_bytes: int = 0  # archive files copied because a link was refused
    total_bytes: int = 0
    link_error: str = ""


def seed_home_cache(src: Path, dest: Path) -> SeedStats:
    """Make ``dest`` (a uv cache dir that is absent or empty) from the entry's ``src``: ``archive-v0`` files hardlinked, every
    other file copied, uv's lock file left behind. ``src`` is not written. Raises OSError (FileExistsError for a ``dest`` that
    holds files); the caller removes a half-made ``dest``."""
    src, dest = Path(src), Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} already holds files")
    dest.mkdir(parents=True, exist_ok=True)
    st = SeedStats()
    for dirpath, dirnames, filenames in os.walk(src, onerror=_raise):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, src)
        for d in dirnames:
            os.makedirs(dest / rel_dir / d, exist_ok=True)
        for n in [*filenames, *(d for d in dirnames if os.path.islink(os.path.join(dirpath, d)))]:
            rel = os.path.normpath(os.path.join(rel_dir, n))
            if rel == LOCK_FILE:
                continue
            s, t = os.path.join(src, rel), os.path.join(dest, rel)
            if os.path.islink(s):
                if os.path.isdir(t) and not os.path.islink(t):
                    os.rmdir(t)
                os.symlink(os.readlink(s), t)
                continue
            size = os.lstat(s).st_size
            st.total_bytes += size
            if rel.split(os.sep, 1)[0] == LINKED_DIR:
                try:
                    os.link(s, t)
                    st.linked += 1
                    continue
                except OSError as exc:
                    st.link_error = st.link_error or f"{type(exc).__name__}: {exc.strerror or exc}"
                    st.copied_bytes += size
            shutil.copy2(s, t)
    return st


def _raise(exc: OSError) -> None:
    raise exc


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


def _failure(r: object) -> str:
    return f"{getattr(r, 'status', 'failed')}: {getattr(r, 'reason', '')}".strip()


def _says_defect(r: object) -> bool:
    return cache_defect(f"{getattr(r, 'tail', '')}\n{getattr(r, 'reason', '')}")


def install_prev(
    run: Run, *, version: str, python: str, root: Path | None, platform: str, off_reason: str | None, ceiling_s: float,
    log: Log, home_cache: Callable[[], Path | None], host_uv: Callable[[], str | None], clean: Callable[[], None],
    clock: Callable[[], float] = time.time,
) -> InstallOutcome:
    """The ``install-prev`` step, from a baked cache when this host holds a good one for the key and from PyPI otherwise.

    ``home_cache()`` is the throwaway HOME's own uv cache dir (None when uv cannot say), ``host_uv()`` the host's
    ``uv --version`` line, ``clean()`` removes what a failed install left in the HOME's uv tool dir. Never raises."""
    t0 = time.monotonic()
    argv = install_argv(python, version)

    def plain(why: str, source: str = "pypi", entry: str | None = None, name: str = "install-prev") -> InstallOutcome:
        r = run(name, argv, {}, ceiling_s, True)
        return InstallOutcome(bool(getattr(r, "ok", False)), source, why, time.monotonic() - t0, entry, None, r)

    if root is None:
        return plain(f"installed from PyPI ({off_reason or 'no install cache directory'})")
    for gone in evict(root, clock()):
        log(f"install cache: evicted {gone}")
    entry, why = find(root, version, platform, python)
    if entry is None:
        log(f"install cache: {why}: installing from PyPI")
        return plain(f"installed from PyPI (no baked install cache: {why})")
    have, want = host_uv(), str(entry.manifest.get("uv_version", ""))
    if (hm := uv_minor(have)) is not None and (em := uv_minor(want)) is not None and hm != em:
        note = f"{entry.name} was baked by uv {em[0]}.{em[1]} and this host has uv {hm[0]}.{hm[1]}: its layout may differ, not used"
        log(f"install cache: {note}: installing from PyPI")
        return plain(f"installed from PyPI ({note})", entry=entry.name)
    cache = home_cache()
    if cache is None:
        return plain(f"installed from PyPI (the uv cache directory of this HOME cannot be determined; {entry.name} not used)",
                     entry=entry.name)
    if cache.exists() and any(cache.iterdir()):
        return plain(f"installed from PyPI (this HOME's uv cache already holds files; {entry.name} not used)", entry=entry.name)

    def drop(why: str) -> None:
        """This host's copy no longer matches its digest: remove it (no tombstone: the store's copy is not what is bad, and
        the next fetch relays it again)."""
        shutil.rmtree(entry.path, ignore_errors=True)
        log(f"install cache: {entry.name} no longer matches its digest ({why}): removed")

    def mutated(r: object) -> str:
        """Why the entry is bad, when uv's failure text names the cache and the entry now fails its digest; else ''."""
        if not _says_defect(r):
            return ""
        now = verify(entry)
        return "" if now.startswith("cannot be read") else now

    def fallback(label: str, *, cleaning: bool) -> InstallOutcome:
        if cleaning:
            clean()
        shutil.rmtree(cache, ignore_errors=True)
        out = plain(label, "pypi-after-cache-failure", entry.name, "install-prev-pypi")
        if not out.ok:
            out.label = f"install failed from baked wheel cache {entry.name} and from PyPI ({label})"
        return out

    bad = verify(entry)
    if bad.startswith("cannot be read"):
        return plain(f"installed from PyPI ({entry.name} could not be checked: {bad}; kept)", entry=entry.name)
    if bad:
        drop(bad)
        return fallback(f"installed from PyPI: baked wheel cache {entry.name} failed its check ({bad}) and was removed",
                        cleaning=False)
    try:
        seeded = seed_home_cache(entry.uv_dir, cache)
    except OSError as exc:
        shutil.rmtree(cache, ignore_errors=True)
        return plain(f"installed from PyPI (could not seed this HOME's uv cache from {entry.name}: {type(exc).__name__}: {exc})",
                     entry=entry.name)
    before = dir_bytes(cache)
    ceiling = min(ceiling_s, CACHED_INSTALL_CEILING_S)
    attempt = run("install-prev", argv, {}, ceiling, False)
    retried = ""
    if not getattr(attempt, "ok", False):
        first = _failure(attempt)
        log(f"install cache: the install from {entry.name} did not finish ({first})")
        if bad := mutated(attempt):
            drop(bad)
            return fallback(f"installed from PyPI: baked wheel cache {entry.name} failed ({first}) and was removed ({bad})",
                            cleaning=True)
        clean()
        attempt = run("install-prev-retry", argv, {}, ceiling, False)
        retried = f"retried once after {first}; "
        if not getattr(attempt, "ok", False):
            second = _failure(attempt)
            if bad := mutated(attempt):
                drop(bad)
                return fallback(f"installed from PyPI: baked wheel cache {entry.name} failed ({second}) and was removed ({bad})",
                                cleaning=True)
            return fallback(f"installed from PyPI: baked wheel cache {entry.name} failed twice ({first}; {second}) and was kept",
                            cleaning=True)
    grown = max(0, dir_bytes(cache) - before)
    touch(entry, clock)
    mb = grown / (1 << 20)
    link = f"{seeded.linked} files linked"
    if seeded.copied_bytes:
        link += f"; copied {seeded.copied_bytes / (1 << 20):.0f} MB, not linked ({seeded.link_error})"
    if grown < GROWTH_MISS_BYTES:
        label = f"installed from baked wheel cache {entry.name} ({retried}{mb:.1f} MB from PyPI; {link})"
        return InstallOutcome(True, "install-cache", label, time.monotonic() - t0, entry.name, grown, attempt)
    label = f"installed from baked wheel cache {entry.name}, partly ({retried}{mb:.0f} MB from PyPI; {link})"
    return InstallOutcome(True, "install-cache-partial", label, time.monotonic() - t0, entry.name, grown, attempt)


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
    less than ``MIN_ENTRY_BYTES`` keeps nothing. An entry already there is replaced only by a finished one, by renames: the old
    one is moved aside and the new one moved in, so a reader finds a whole entry or none. Never raises."""
    name = entry_name(version, platform, python)
    root = Path(root)
    token = uuid.uuid4().hex[:8]
    tmp = root / f".tmp-bake-{name}.{token}"
    aside = root / f".old-{name}.{token}"
    try:
        (tmp / UV_SUBDIR).mkdir(parents=True)
        log(f"install cache: installing conexus=={version} cold into {tmp / UV_SUBDIR}")
        r = run("install-prev", install_argv(python, version), {"UV_CACHE_DIR": str(tmp / UV_SUBDIR)}, ceiling_s, False)
        if not getattr(r, "ok", False):
            return BakedInstall(False, f"install-prev {getattr(r, 'status', 'failed')}: {getattr(r, 'reason', '')}", name)
        size = dir_bytes(tmp / UV_SUBDIR)
        if size < MIN_ENTRY_BYTES:
            return BakedInstall(False, f"the install left no cache to keep ({size} bytes under {tmp / UV_SUBDIR})", name, size, True)
        tree = tree_digest(tmp / UV_SUBDIR)
        now = iso(clock())
        _write_manifest(tmp / "manifest.json", {
            "schema": SCHEMA, "key": name, "key_inputs": key_inputs(version, platform, python), "saved_at": now,
            "last_used_at": now, "uv_version": uv_version, "uv_bytes": tree.bytes,
            "tree": {"files": tree.files, "bytes": tree.bytes, "sha256": tree.sha256},
        })
        final = root / name
        moved = False
        if final.exists():
            os.rename(final, aside)
            moved = True
        try:
            os.rename(tmp, final)
        except OSError:
            if moved:
                os.rename(aside, final)
            raise
        return BakedInstall(True, "", name, tree.bytes, True)
    except OSError as exc:
        return BakedInstall(False, f"{type(exc).__name__}: {exc}", name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(aside, ignore_errors=True)
