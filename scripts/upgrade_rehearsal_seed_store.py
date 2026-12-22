# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared seed store of the upgrade rehearsal (release step 6e, nexus-zzbtl).

The seed cache (``upgrade_rehearsal_seed_cache.py``) keeps a prepared store per host, so every host seeded for itself
(13 to 20 minutes a start) and a seeder edit, or a fresh host, paid it again. This module keeps one baked entry per
(platform, start) on one host and puts it in a run host's cache before the run:

    <shared root>/<platform>/<key>.tar.zst         the cache entry (its manifest.json and payload/), tar then zstd
    <shared root>/<platform>/<key>.manifest.json   what the entry is, its compression, and the sha256 and size of the tar

The compressor is zstd where the publishing host has it and gzip where it does not (hellmini has no zstd, and its bsdtar
none built in): the file is then ``<key>.tar.gz`` and the manifest says ``"compression": "gzip"``. An entry is consumed on
the platform that made it, so a host reads what its own platform's publisher wrote.

``<shared root>`` is ``~/.cache/lab-remote/upgrade-rehearsal-seeds-shared`` (``$NEXUS_UPGRADE_REHEARSAL_SEED_SHARED``),
on chas (user nxtest). ``<key>`` is the cache's entry name, ``<from_version>-<kind>-<16 hex>``; the platform stays in the
key (a PG bundle and its data are not portable between linux-x86_64 and darwin-arm64) and in the directory. An entry is
written to a temp name and renamed in (the manifest last), never edited in place; a new bake of a start replaces the
older keys of that start. There is no GitHub release asset.

A fetch picks the entry by its key inputs, not by age: the record carries the entry's SEED_FORMAT, Python, prepare command,
collection count and cache schema, and a store that holds only entries that differ from this tree's in one of them is
``NEEDS BAKE`` (nothing is relayed, since the restore would miss and the start would seed in full). The engine pin is the one
input the launcher cannot know (the restore reads it from the install), so it is the restore's to compare. A fetch counts as a
use of the entry (``last_used_at`` is set to the fetch's time), or the cache's 30-day eviction would remove an entry baked
earlier than that the first time a sibling start restored. A fetch also stamps the store's ``tar_sha256`` into the entry.
A rebake under the same name replaces the copy a host already holds: a seed when the store's was saved later than the host's
(otherwise the host's is kept, and the fetch's line says so), an install cache when it is not the store's copy. A seed is
replaced with the cache's lock held exclusive, so no restore is reading it.

The store changes no criterion. A fetched entry is an ordinary cache entry: the restore checks it as it checks any (the
inventory with every file's sha256, the row floor, the manifest's row count, a clean shutdown), seeds in full on any
doubt and deletes a defective entry. A fetch that cannot finish says why and leaves the run to seed in full; it never
blocks and never raises.

Who moves what. Only the launching laptop reaches every host (hellmini cannot ssh to chas), so the launcher relays:

    fetch    shared store -> a run host's cache:   ssh chas cat | ssh <host> 'zstd -d | tar x'   (one ssh when it is chas)
    publish  a host's cache -> the shared store:   ssh <host> 'tar | zstd' | ssh chas 'cat >'    (local when it is chas)
    bake     on a lab host: seed one start in full, save it to the host's cache, read it back (a restore into a scratch
             run dir), publish to the shared store when this host has one; otherwise say how to relay it

The tar.zst stream is hashed in flight and checked against the manifest, so a truncated or altered stream is refused before
the entry is put in the cache. Commands, for linux-x86_64 on chas and darwin-arm64 on hellmini (docs in
``tests/e2e/upgrade-rehearsal.sh``):

    scripts/upgrade_rehearsal_seed_store.py bake --from-version 7.76.0 --platform linux-x86_64
    scripts/upgrade_rehearsal_seed_store.py publish --from-version 7.76.0 --from hhildebrand@hellmini --to nxtest@chas
    scripts/upgrade_rehearsal_seed_store.py fetch --from-version 7.76.0,7.99.0,8.9.0 --to hhildebrand@hellmini

The install cache (``upgrade_rehearsal_install_cache.py``) rides the same store. Its entry, ``<version>-install-<16 hex>``
(the uv wheel cache of a cold install of that version, one per platform and Python), is published, fetched, hashed and
relayed exactly like a seed entry, from its own root on a host (``~/.cache/lab-remote/upgrade-rehearsal-installs``,
``$NEXUS_UPGRADE_REHEARSAL_INSTALL_CACHE``) into ``<shared root>/<platform>/`` beside the seeds, as group ``<version>-install``.
``fetch`` puts the seed and the install of each start in the host's two roots (``--no-install`` skips the install,
``--kind install`` fetches only it); ``bake`` makes both from one install (``--no-install-cache`` skips the install entry,
``--install-only`` makes only it). A start with no install entry is a line, ``INSTALL FETCH: none ...``, and a store entry this
host will not take is ``needs-bake`` (baked by another uv minor version) or ``blamed`` (that very copy's unpacked tree failed its digest on this
host, which left a tombstone): the run installs from PyPI as it always did. A fetch checks the unpacked tree against the
digest the bake recorded.

Standard library only, plus the cache and format modules beside it (loaded by path, as the driver does).
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

SHARED_ENV = "NEXUS_UPGRADE_REHEARSAL_SEED_SHARED"
CACHE_ENV = "NEXUS_UPGRADE_REHEARSAL_SEED_CACHE"
STORE_SCHEMA = 1
#: A relay of one entry (about 1 GB compressed, seconds on a LAN) that runs longer than this is killed and reported.
RELAY_CEILING_S = 600.0
#: An install cache is bigger: conexus 7.76.0's is 8.5 GB unpacked and 3.8 GB compressed (chas, 2026-12-16), against 2 GB a seed.
#: The 1800 s is a GUESS (three times the seed's), not a measurement: a same-host fetch took 22 s and a publish 66 s on chas, and
#: no relay of an install cache over a real LAN has been timed. It is only the point where a stuck relay is killed.
INSTALL_RELAY_CEILING_S = 1800.0
#: The cold install of a bake (also a guess: the 7.76.0 install took 245 s on chas on a good day; the step's own 900 s ceiling
#: was passed twice on a slow one). A bake has no gate to fail, so it gets room.
INSTALL_BAKE_CEILING_S = 3600.0
#: ServerAlive: a relay whose far end dies without a FIN is found in about two minutes, not at the 600 s ceiling.
SSH_OPTIONS: tuple[str, ...] = (
    "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=4",
)
#: The host that holds the shared store; a full seed on it creates the store, on any other it says to relay.
STORE_HOST_ENV = "NEXUS_UPGRADE_REHEARSAL_SEED_STORE_HOST"
DEFAULT_STORE_HOST = "chas"
#: codec -> (file extension, compress command, decompress command); both read stdin and write stdout.
CODECS: dict[str, tuple[str, str, str]] = {
    "zstd": ("tar.zst", "zstd -T0 -3 -q -c", "zstd -d -q -c"),
    "gzip": ("tar.gz", "gzip -1 -c", "gzip -dc"),
}
_SAFE = re.compile(r"^[0-9A-Za-z._+-]+$")
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

Log = Callable[[str], None]


def _sibling(name: str):
    """A module beside this script, loaded by path; the driver's copy when it is already loaded."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


seed_cache = _sibling("upgrade_rehearsal_seed_cache")
seed_format = _sibling("upgrade_rehearsal_seed_format")
install_cache = _sibling("upgrade_rehearsal_install_cache")


class StoreError(Exception):
    """A store operation failed; the caller reports it and seeds in full."""


def _safe(text: str, what: str) -> str:
    if not _SAFE.match(text):
        raise StoreError(f"{what} {text!r} is not a plain name")
    return text


def _now() -> str:
    return time.strftime(TS_FORMAT, time.gmtime())


# --- what this tree would key on ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TreeKey:
    """The parts of the cache key the launcher can know without installing the previous release (the engine pin it
    reads from that install, so it is not here). A store entry that differs in any of them cannot be a hit."""

    kind: str
    seed_format: int
    python: str
    prepare_template: str
    collections: int
    cache_schema: int


def tree_key(from_version: str, kind: str = "real", driver=None) -> TreeKey:
    """This tree's values, read from the driver exactly as its ``seed_plan`` reads them (default options)."""
    ur = driver or _load_driver()
    standin = kind == "standin"
    template = ur.prepare_template_for(
        from_version.split("+")[0], ur.STANDIN_PREPARE_CMD if standin else ur.REAL_PREPARE_CMD, standin=standin
    )
    python = next(f.default for f in dataclasses.fields(ur.Config) if f.name == "python")
    return TreeKey(kind, ur.seed_format.SEED_FORMAT, python, template, ur.PCI_COLLECTIONS_DEFAULT, ur.seed_cache.SCHEMA)


@dataclass(frozen=True)
class InstallTree:
    """What a store entry of the install cache must match: the Python of the throwaway HOME's tool venv. (The version and the
    platform are in the entry's name; the seeder's inputs are not part of it.)"""

    python: str


def install_tree(driver=None) -> InstallTree:
    ur = driver or _load_driver()
    return InstallTree(next(f.default for f in dataclasses.fields(ur.Config) if f.name == "python"))


def key_differences(man: dict, tree: TreeKey | InstallTree) -> list[str]:
    """Why the store entry described by ``man`` cannot serve this tree; empty when it can. The cache schema is compared when
    the record names it (the first bakes did not; the restore checks the entry's own schema either way)."""
    ki = man.get("key_inputs") or {}
    out: list[str] = []
    if isinstance(tree, InstallTree):
        if ki.get("python") != tree.python:
            out.append(f"store holds Python {ki.get('python')}, tree has {tree.python}")
        if "cache_schema" in man and man["cache_schema"] != install_cache.SCHEMA:
            out.append(f"store holds install cache schema {man['cache_schema']}, tree has {install_cache.SCHEMA}")
        return out
    if ki.get("seed_format") != tree.seed_format:
        out.append(f"store holds SEED_FORMAT {ki.get('seed_format')}, tree has {tree.seed_format}")
    if ki.get("python") != tree.python:
        out.append(f"store holds Python {ki.get('python')}, tree has {tree.python}")
    if ki.get("prepare_template") != tree.prepare_template:
        out.append("the prepare command differs")
    if ki.get("collections") != tree.collections:
        out.append(f"store holds {ki.get('collections')} collections, tree has {tree.collections}")
    if "cache_schema" in man and man["cache_schema"] != tree.cache_schema:
        out.append(f"store holds cache schema {man['cache_schema']}, tree has {tree.cache_schema}")
    return out


# --- where: this host or an ssh destination ------------------------------------------------------------------------


@dataclass(frozen=True)
class Endpoint:
    """A host as the store sees it: this one (``dest`` None) or ``user@host`` over ssh. ``cache_root`` and ``shared_root``
    are absolute paths on that host; unset, the host's own defaults (the environment variable, then ``~/.cache``)."""

    dest: str | None = None
    cache_root: str | None = None
    shared_root: str | None = None
    install_root: str | None = None

    @property
    def label(self) -> str:
        return self.dest or "this host"

    def cache(self) -> str:
        if self.cache_root:
            return shlex.quote(self.cache_root)
        return f'"${{{CACHE_ENV}:-${{XDG_CACHE_HOME:-$HOME/.cache}}/lab-remote/upgrade-rehearsal-seeds}}"'

    def installs(self) -> str:
        if self.install_root:
            return shlex.quote(self.install_root)
        return f'"${{{install_cache.ROOT_ENV}:-${{XDG_CACHE_HOME:-$HOME/.cache}}/lab-remote/upgrade-rehearsal-installs}}"'

    def area(self, area: str) -> str:
        """The root of the seed cache or of the install cache on this host, as a shell word."""
        return self.installs() if area == "install" else self.cache()

    def shared(self) -> str:
        if self.shared_root:
            return shlex.quote(self.shared_root)
        return f'"${{{SHARED_ENV}:-${{XDG_CACHE_HOME:-$HOME/.cache}}/lab-remote/upgrade-rehearsal-seeds-shared}}"'

    def argv(self, script: str) -> list[str]:
        if self.dest is None:
            return ["sh", "-c", script]
        return ["ssh", *SSH_OPTIONS, self.dest, "sh -c " + shlex.quote(script)]

    def same_host(self, other: Endpoint) -> bool:
        return self.dest == other.dest

    def run(self, script: str, *, input: bytes | None = None, timeout: float = 300.0) -> bytes:
        """The script's stdout; a failure is a StoreError carrying its stderr."""
        try:
            r = subprocess.run(
                self.argv(script), input=input, capture_output=True, timeout=timeout,
                stdin=None if input is not None else subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise StoreError(f"{self.label}: {type(exc).__name__}: {exc}") from exc
        if r.returncode != 0:
            raise StoreError(f"{self.label}: exit {r.returncode}: {r.stderr.decode(errors='replace').strip()[-300:]}")
        return r.stdout

    def test(self, script: str) -> bool:
        """True when the script exits 0, False on exit 1, a StoreError on anything else (ssh itself failing is 255)."""
        try:
            r = subprocess.run(self.argv(script), capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise StoreError(f"{self.label}: {type(exc).__name__}: {exc}") from exc
        if r.returncode not in (0, 1):
            raise StoreError(f"{self.label}: exit {r.returncode}: {r.stderr.decode(errors='replace').strip()[-300:]}")
        return r.returncode == 0


def parse_endpoint(spec: str | None) -> Endpoint:
    """``None``, ``""`` or ``local`` is this host; anything else is an ssh destination."""
    return Endpoint(None) if spec in (None, "", "local") else Endpoint(spec)


def detect_platform(ep: Endpoint) -> str:
    """``<sys.platform>-<machine>`` of the host, as the cache's key writes it (``linux-x86_64``, ``darwin-arm64``)."""
    out = ep.run("uname -s; uname -m").decode().split()
    if len(out) != 2:
        raise StoreError(f"{ep.label}: uname said {out!r}")
    return f"{out[0].lower()}-{out[1]}"


# --- the stream: producer -> hash -> consumer ----------------------------------------------------------------------


@dataclass
class Relay:
    sha256: str
    size: int


# The hold assumes relays run on the main thread of a single-threaded process: sys.exit in a worker thread ends only that thread.
class _TermHold:
    """The SIGTERM handler of ``__main__`` defers while a relay starts its ssh children and its timer: a TERM that landed
    before the try that kills on SystemExit would leave those ssh running past the launcher (nexus-zzbtl)."""

    depth = 0
    pending = False


def _on_term(_sig: int, _frame: object) -> None:
    if _TermHold.depth:
        _TermHold.pending = True
        return
    sys.exit(143)


def _term_hold() -> None:
    _TermHold.depth += 1


def _term_release() -> None:
    """End a hold; the last one raises a TERM that arrived during it, as SystemExit(143) where the caller can kill."""
    _TermHold.depth -= 1
    if not _TermHold.depth and _TermHold.pending:
        _TermHold.pending = False
        sys.exit(143)


def _relay(producer: Endpoint, make: str, consumer: Endpoint, take: str, ceiling_s: float) -> Relay:
    """Run ``make`` on the producer and ``take`` on the consumer, and pass the producer's stdout to the consumer's stdin
    through this process, hashing it. Either side failing, or the ceiling, is a StoreError."""
    with tempfile.TemporaryFile() as perr, tempfile.TemporaryFile() as cerr:
        p: subprocess.Popen[bytes] | None = None
        c: subprocess.Popen[bytes] | None = None
        timed_out = threading.Event()

        def kill() -> None:
            timed_out.set()
            for proc in (p, c):
                if proc is not None:
                    with contextlib.suppress(OSError):
                        proc.kill()

        # Held from before the first Popen until inside the try below, whose except kills both children.
        _term_hold()
        try:
            p = subprocess.Popen(producer.argv(make), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=perr)
            c = subprocess.Popen(consumer.argv(take), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=cerr)
            timer = threading.Timer(ceiling_s, kill)
            timer.daemon = True
            timer.start()
        except BaseException:
            kill()
            for proc in (p, c):
                if proc is not None:
                    for f in (proc.stdout, proc.stdin):
                        if f is not None:
                            with contextlib.suppress(OSError):
                                f.close()
                    proc.wait()
            _term_release()  # a TERM held meanwhile is raised in place of the setup's own error
            raise
        assert p is not None and c is not None
        h, n = hashlib.sha256(), 0
        try:
            _term_release()  # a TERM held while the children started lands here, where the handler below kills them
            assert p.stdout is not None and c.stdin is not None
            while block := p.stdout.read(1 << 20):
                h.update(block)
                n += len(block)
                c.stdin.write(block)
            c.stdin.close()
        except (BrokenPipeError, OSError):
            pass  # the consumer died: its exit code says why, below
        except BaseException:
            kill()  # a SIGTERM turned into SystemExit, or ^C: the ssh children must not outlive the launcher
            raise
        finally:
            timer.cancel()
            try:
                for proc in (p, c):
                    with contextlib.suppress(OSError):
                        if proc.stdout:
                            proc.stdout.close()
                        if proc.stdin and not proc.stdin.closed:
                            proc.stdin.close()
                prc, crc = p.wait(), c.wait()
            except BaseException:
                kill()  # the same signal landing while the children are waited for: they must not outlive the launcher either
                raise

        def tail(f) -> str:
            f.seek(0)
            return f.read().decode(errors="replace").strip()[-300:]

        if timed_out.is_set():
            raise StoreError(f"the relay ran past its ceiling of {ceiling_s:g} s")
        cmsg = tail(cerr)
        # A consumer that dies (a full disk, a failed unpack) closes its stdin, and the producer then dies of SIGPIPE (or ssh's 255)
        # writing to it: the producer's exit is the symptom, so the consumer's failure and what it said come first.
        gave_way = prc in (-signal.SIGPIPE, 128 + signal.SIGPIPE, 255)
        if crc != 0 and (gave_way or cmsg):
            raise StoreError(f"{consumer.label}: the write side exited {crc}: {cmsg}")
        if prc != 0:
            raise StoreError(f"{producer.label}: the read side exited {prc}: {tail(perr)}")
        if crc != 0:
            raise StoreError(f"{consumer.label}: the write side exited {crc}: {cmsg}")
        return Relay(h.hexdigest(), n)


# --- publish: a cache entry -> the shared store ---------------------------------------------------------------------


@dataclass
class Published:
    status: str  # published | exists | failed
    name: str = ""
    reason: str = ""
    bytes: int = 0
    seconds: float = 0.0
    area: str = "seed"  # seed | install

    def line(self) -> str:
        extra = f" ({self.bytes / 1e6:.0f} MB compressed, {self.seconds:.0f} s)" if self.bytes else ""
        return f"{self.area.upper()} PUBLISH: {self.status} {self.name}{extra}{': ' + self.reason if self.reason else ''}"


def have_command(tool: str) -> str:
    """A probe script that exits 0 when ``tool`` is on PATH and 1 when it is not. dash (``sh`` on chas and qwent) exits 127
    from ``command -v`` for a missing tool, which ``Endpoint.test`` reads as a broken host, so the status is mapped here."""
    return f"if command -v {shlex.quote(tool)} >/dev/null 2>&1; then exit 0; else exit 1; fi"


def choose_codec(ep: Endpoint, forced: str | None = None) -> str:
    """zstd where the host has it, else gzip; ``forced`` (not None or ``auto``) is taken as given."""
    if forced and forced != "auto":
        if forced not in CODECS:
            raise StoreError(f"codec {forced!r} is not one of {sorted(CODECS)}")
        return forced
    return "zstd" if ep.test(have_command("zstd")) else "gzip"


def _tar_compressed(cache: str, name: str, codec: str) -> str:
    """tar of the entry dir, compressed, with tar's own exit status kept (a plain pipe would hide it)."""
    return (
        f'R={cache}; st=$(mktemp) || exit 1; '
        f'{{ COPYFILE_DISABLE=1 tar -C "$R"/{shlex.quote(name)} -cf - . || echo fail > "$st"; }} | {CODECS[codec][1]} || '
        '{ rm -f "$st"; exit 1; }; if [ -s "$st" ]; then rm -f "$st"; exit 1; fi; rm -f "$st"'
    )


#: tar stops reading at its end-of-archive marker; the decompressor still has padding to write and would die of a broken pipe,
#: which the check reads as a failed decompress. Drain what tar leaves.
_TAR_DRAINED = "{ tar %s; r=$?; cat > /dev/null; exit $r; }"


def _tar_listing(dec: str, path: str) -> str:
    """A script fragment: decompress ``path`` and list the tar, failing when either does (a plain pipe would hide the first)."""
    return f'st=$(mktemp) || exit 1; {{ {dec} < {path} || echo fail > "$st"; }} | {_TAR_DRAINED % "-tf - >/dev/null"}; rc=$?; ' \
           'if [ "$rc" != 0 ] || [ -s "$st" ]; then rm -f "$st"; exit 1; fi; rm -f "$st"'


def _read_back(shared: Endpoint, d: str, tmp_tar: str, codec: str, size: int) -> None:
    """The relay hashed what the source sent. This reads what the store host wrote: its size, and ``tar -t`` through the
    decompressor. A tar that fails either is removed by the caller's cleanup and never takes its name."""
    f = f'"$d"/{shlex.quote(tmp_tar)}'
    try:
        shared.run(f'{d}; [ "$(wc -c < {f} | tr -d " ")" = {size} ] || exit 1; ' + _tar_listing(CODECS[codec][2], f) + "; exit 0")
    except StoreError as exc:
        raise StoreError(f"the stored tar does not read back ({exc})") from exc


def _group_glob(group: str) -> str:
    return f'"{group}"-' + "?" * 16


def publish(
    src: Endpoint, name: str, shared: Endpoint, *, replace: bool = False, codec: str | None = None,
    log: Log = lambda _m: None, ceiling_s: float | None = None, area: str = "seed",
) -> Published:
    """Put ``src``'s cache entry ``name`` in ``shared``'s store, compressed with ``codec`` (default: what ``src`` has).
    ``area`` ``install`` reads the entry from ``src``'s install root instead of its seed cache. Never raises."""
    t0 = time.monotonic()
    ceiling_s = ceiling_s or (INSTALL_RELAY_CEILING_S if area == "install" else RELAY_CEILING_S)
    root = src.area(area)
    token = uuid.uuid4().hex[:8]
    plat = ""
    tmp_tar = f".tmp-{name}.{token}.tar"
    try:
        _safe(name, "entry name")
        codec = choose_codec(src, codec)
        ext = CODECS[codec][0]
        man = json.loads(src.run(f'R={root}; cat "$R"/{shlex.quote(name)}/manifest.json'))
        ki = man["key_inputs"]
        plat, version, kind = _safe(ki["platform"], "platform"), ki["from_version"], ki["kind"]
        group = f"{version}-{kind}"
        if man.get("key") != name or not re.fullmatch(rf"{re.escape(group)}-[0-9a-f]{{16}}", name):
            raise StoreError(f"the entry's manifest names key {man.get('key')!r}, not {name!r}")
        if area == "install":
            _checked, bad = _verify_remote_tree(src, root, name)
            if bad:
                raise StoreError(f"the entry is not the tree its manifest recorded ({bad}): not published; bake it again")
        d = f'S={shared.shared()}; d="$S"/{shlex.quote(plat)}'
        if not replace and shared.test(f'{d}; [ -f "$d"/{shlex.quote(name)}.manifest.json ]'):
            return Published("exists", name, "the shared store already holds it", seconds=time.monotonic() - t0, area=area)
        log(f"seed store: publishing {name} from {src.label} to {shared.label}")
        rel = _relay(src, _tar_compressed(root, name, codec), shared,
                     f'{d}; mkdir -p "$d" && cat > "$d"/{shlex.quote(tmp_tar)}', ceiling_s)
        record = {
            "schema": STORE_SCHEMA, "name": name, "platform": plat, "from_version": version, "kind": kind,
            "key_inputs": ki, "rows": man.get("rows"), "collections": man.get("collections"),
            "seeder": man.get("seeder"), "saved_at": man.get("saved_at"), "baked_at": _now(),
            "cache_schema": man.get("schema"), "compression": codec, "tar_sha256": rel.sha256, "tar_bytes": rel.size,
        }
        if area == "install":
            record["tree"], record["uv_version"] = man.get("tree"), man.get("uv_version")
        _read_back(shared, d, tmp_tar, codec, rel.size)
        tmp_json = f".tmp-{name}.{token}.json"
        shared.run(
            f'{d}; mv "$d"/{shlex.quote(tmp_tar)} "$d"/{shlex.quote(name)}.{ext} || exit 1; '
            f'cat > "$d"/{shlex.quote(tmp_json)} && mv "$d"/{shlex.quote(tmp_json)} "$d"/{shlex.quote(name)}.manifest.json || exit 1; '
            f'for f in "$d"/{_group_glob(group)}.manifest.json; do [ -f "$f" ] || continue; b=${{f##*/}}; b=${{b%.manifest.json}}; '
            f'[ "$b" = {shlex.quote(name)} ] && continue; rm -f "$d/$b.manifest.json" "$d/$b.tar.zst" "$d/$b.tar.gz"; done; '
            f'for e in tar.zst tar.gz; do [ "$e" = {ext} ] || rm -f "$d"/{shlex.quote(name)}.$e; done; '
            'find "$d" -name ".tmp-*" -mtime +1 -exec rm -f {} + 2>/dev/null; exit 0',
            input=(json.dumps(record, indent=1) + "\n").encode(),
        )
        return Published("published", name, bytes=rel.size, seconds=time.monotonic() - t0, area=area)
    except (StoreError, KeyError, ValueError, TypeError, OSError) as exc:
        if plat:
            with contextlib.suppress(StoreError):
                shared.run(f'S={shared.shared()}; rm -f "$S"/{shlex.quote(plat)}/{shlex.quote(tmp_tar)}')
        return Published("failed", name, f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - t0, area=area)


def cache_entry_of(src: Endpoint, from_version: str, kind: str) -> str:
    """The one entry of this start under ``src``'s cache (the newest, should an old build have left two)."""
    group = f"{_safe(from_version, 'version')}-{_safe(kind, 'kind')}"
    root = src.area("install" if kind == install_cache.KIND else "seed")
    out = src.run(f'R={root}; ls -1 "$R" 2>/dev/null; exit 0').decode().split()
    names = sorted(n for n in out if re.fullmatch(rf"{re.escape(group)}-[0-9a-f]{{16}}", n))
    if not names:
        raise StoreError(f"{src.label} holds no {group} entry in its {'install' if kind == install_cache.KIND else 'seed'} cache")
    if len(names) == 1:
        return names[0]
    saved = {}
    for n in names:
        with contextlib.suppress(StoreError, ValueError, KeyError):
            saved[n] = json.loads(src.run(f'R={root}; cat "$R"/{n}/manifest.json'))["saved_at"]
    return max(names, key=lambda n: (saved.get(n, ""), n))


# --- fetch: the shared store -> a run host's cache --------------------------------------------------------------------


@dataclass
class Fetched:
    status: str  # fetched | present | none | needs-bake | blamed | failed
    from_version: str = ""
    name: str = ""
    reason: str = ""
    bytes: int = 0
    seconds: float = 0.0
    platform: str = ""
    cache_root: str = ""  # the cache the entry is in (or would have gone to), as the host resolves it
    area: str = "seed"  # seed | install

    def line(self) -> str:
        # an install is never a gate input (a run without one installs from PyPI), so it has no NEEDS BAKE line
        if self.status == "needs-bake" and self.area == "seed":
            return f"NEEDS BAKE: {self.from_version} {self.platform} ({self.reason})"
        extra = f" ({self.bytes / 1e6:.0f} MB compressed, {self.seconds:.0f} s)" if self.bytes else ""
        where = f" -> {self.cache_root}" if self.cache_root else ""
        what = self.name or self.from_version
        return f"{self.area.upper()} FETCH: {self.status} {what}{extra}{where}{': ' + self.reason if self.reason else ''}"


def _drop_tmp(target: Endpoint, area: str, tmp: str) -> None:
    """Remove a fetch's temp dir on the target. Never raises: it runs while an error or a signal is on its way out."""
    if not tmp:
        return
    with contextlib.suppress(Exception):
        target.run(f'R={target.area(area)}; rm -rf "$R"/{shlex.quote(tmp)}', timeout=120)


def _install_refusal(target: Endpoint, c: str, man: dict) -> tuple[str, str] | None:
    """(status, why) when the store's install entry is not to be relayed to ``target``: this host found that very copy
    defective and left a tombstone (relaying it again would only fail the same way), or it was baked by a uv whose cache layout
    this host's uv may not read. None otherwise."""
    sha = str(man.get("tar_sha256", ""))
    if re.fullmatch(r"[0-9a-f]{64}", sha) and target.test(f'R={c}; [ -f "$R"/{install_cache.TOMBSTONES}/{sha} ]'):
        return "blamed", (f"the store's copy ({sha[:12]}) failed its tree digest after the unpack on this host; rebake and publish "
                          "(bake --install-only) to replace it")
    store_uv = install_cache.uv_minor(str(man.get("uv_version") or ""))
    if store_uv is not None:
        with contextlib.suppress(StoreError):
            here = install_cache.uv_minor(target.run("command -v uv >/dev/null 2>&1 && uv --version; exit 0").decode())
            if here is not None and here != store_uv:
                return "needs-bake", (f"baked by uv {store_uv[0]}.{store_uv[1]}, and {target.label} has uv {here[0]}.{here[1]}: "
                                      "bake on a host with this uv")
    return None


def _check_held(target: Endpoint, c: str, name: str, man: dict, area: str) -> tuple[bool, str]:
    """(replace it, what to say when it is kept) for the entry ``name`` the host already holds. A fetch stamps the store's
    ``tar_sha256`` into the entry's manifest; an entry with no stamp was made on this host, or is a seed fetched before seeds were
    stamped.

    An install cache is replaced when it is not the store's copy: another stamp, or with none, another tree digest. A seed is
    replaced only when the store's was saved later than the host's: a host that seeded itself again (it may have rejected the
    store's copy) keeps what it made.

    A manifest that cannot be read as one is replaced. A host that cannot be reached is a ``StoreError`` out of here (the script
    exits 0 whatever ``cat`` did), so an ssh drop fails the fetch and keeps the host's copy."""
    text = target.run(f'R={c}; cat "$R"/{shlex.quote(name)}/manifest.json 2>/dev/null; exit 0')
    try:
        have = json.loads(text)
    except ValueError:
        return True, ""
    if not isinstance(have, dict):
        return True, ""
    stamp = have.get("store_tar_sha256")
    if area == "install":
        if stamp:
            return stamp != man.get("tar_sha256"), ""
        return (have.get("tree") or {}).get("sha256") != (man.get("tree") or {}).get("sha256"), ""
    theirs, ours = str(man.get("saved_at") or ""), str(have.get("saved_at") or "")
    if theirs > ours:  # TS_FORMAT sorts as time
        return True, ""
    differs = stamp != man.get("tar_sha256") if stamp else theirs != ours
    return False, f"kept the host's copy (saved {ours}): the store's differs and is not newer (saved {theirs})" if differs else ""


#: Run on the host that holds the unpacked entry, after the install cache module's own source (``python3 -``): the tree digest
#: check of ``install_cache.verify``, which needs nothing the host may lack but a python3 (3.9 is enough).
_VERIFY_TAIL = """

if __name__ == "__main__":
    import sys as _sys

    _d = Path(_sys.argv[1])
    _man = json.loads((_d / "manifest.json").read_text(encoding="utf-8"))
    print(verify(Entry(str(_man.get("key", "")), _d, _man), _man) or "ok")
"""


def _verify_remote_tree(target: Endpoint, c: str, entry: str) -> tuple[bool, str]:
    """(checked, why not): the unpacked ``entry`` against the tree digest its manifest recorded at bake time, computed where it
    lies. ``checked`` False when the host has no python3 (every run checks again before it uses the entry)."""
    if not target.test(have_command("python3")):
        return False, ""
    program = Path(install_cache.__file__).read_text(encoding="utf-8") + _VERIFY_TAIL
    out = target.run(f'R={c}; python3 - "$R"/{shlex.quote(entry)}', input=program.encode(), timeout=1800.0).decode().strip()
    return True, "" if out == "ok" else out


def list_group(shared: Endpoint, platform: str, group: str) -> list[dict]:
    """The manifests of ``group`` (``<from_version>-<kind>``) for ``platform`` in the store, newest bake first."""
    out = shared.run(
        f'S={shared.shared()}; d="$S"/{shlex.quote(_safe(platform, "platform"))}; [ -d "$d" ] || exit 0; '
        f'for f in "$d"/{_group_glob(group)}.manifest.json; do [ -f "$f" ] || continue; echo "@@@ ${{f##*/}}"; cat "$f"; echo; done'
    ).decode()
    found: list[dict] = []
    for chunk in out.split("@@@ ")[1:]:
        fname, _, body = chunk.partition("\n")
        try:
            man = json.loads(body)
        except ValueError:
            continue
        if isinstance(man, dict) and fname.strip() == f"{man.get('name')}.manifest.json" and man.get("tar_sha256"):
            found.append(man)
    return sorted(found, key=lambda m: (str(m.get("baked_at", "")), str(m["name"])), reverse=True)


def _finalize_script(cache: str, tmp: str, name: str, *, replace: bool = False) -> str:
    """Put the unpacked ``tmp`` dir in the cache as ``name`` without clobbering. ``mv`` of a directory onto an existing one
    moves it INSIDE, so a fetch that lost the race to a concurrent fetch of the same name would nest its dir in the winner's:
    the check and the mv are not one step, and the leftover is removed after. ``replace`` is for an entry that is there but
    stale (the store was rebaked): the old one is renamed aside, the new one renamed in, and the old one removed, so a
    reader finds a whole entry or none."""
    n, t = shlex.quote(name), shlex.quote(tmp)
    if replace:
        return (
            f'R={cache}; T="$R"/{t}; N="$R"/{n}; A="$R"/.old-{n}.$$; '
            'if [ -e "$N" ]; then mv "$N" "$A" || exit 1; mv "$T" "$N" || { mv "$A" "$N"; rm -rf "$T"; exit 1; }; '
            'else mv "$T" "$N" || exit 1; fi; '
            'rm -rf "$A" "$T"; [ -f "$N"/manifest.json ] || exit 1'
        )
    return (
        f'R={cache}; T="$R"/{t}; N="$R"/{n}; '
        'if [ -e "$N" ]; then rm -rf "$T"; else mv "$T" "$N" 2>/dev/null || true; fi; '
        f'rm -rf "$N"/{t} "$T"; [ -f "$N"/manifest.json ] || exit 1'
    )


#: Run on the host (``python3 -``; macOS has no flock binary): put the unpacked temp dir in place of a seed entry with the seed
#: cache's lock held exclusive, so a restore, which holds it shared while it reads its entry, is waited for. Python 3.9 is enough.
_REPLACE_UNDER_LOCK = """
import fcntl, os, shutil, sys, time

root, tmp, name, lock, wait = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], float(sys.argv[5])
new, entry = os.path.join(root, tmp), os.path.join(root, name)
aside = os.path.join(root, ".old-%s.%d" % (name, os.getpid()))
fd = os.open(os.path.join(root, lock), os.O_CREAT | os.O_RDWR, 0o600)
deadline = time.monotonic() + wait
while True:
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except BlockingIOError:
        if time.monotonic() >= deadline:
            sys.exit("the cache lock was not free in %g s (a restore holds it): the host keeps its copy" % wait)
        time.sleep(0.05)
if os.path.isdir(entry):
    os.rename(entry, aside)
    os.utime(aside)  # a rename keeps the old mtime, and the cache sweeps leftovers by age
try:
    os.rename(new, entry)
except OSError:
    if os.path.isdir(aside):
        os.rename(aside, entry)
    raise
os.close(fd)
shutil.rmtree(aside, ignore_errors=True)
if not os.path.isfile(os.path.join(entry, "manifest.json")):
    sys.exit("the entry has no manifest.json after the rename")
"""


def _replace_seed(target: Endpoint, c: str, tmp: str, name: str) -> None:
    """Rename ``tmp`` over the seed entry ``name`` under the cache's exclusive lock. A ``StoreError`` when it could not be done."""
    if not target.test(have_command("python3")):
        raise StoreError(f"{target.label} has no python3 to take the cache lock with: the host keeps its copy")
    wait = seed_cache.LOCK_TIMEOUT_S
    args = " ".join(shlex.quote(a) for a in (tmp, name, seed_cache.LOCK_NAME, str(wait)))
    target.run(f'R={c}; python3 - "$R" {args}', input=_REPLACE_UNDER_LOCK.encode(), timeout=wait + 300.0)


def _stamp_use(target: Endpoint, c: str, entry: str, extra: dict | None = None) -> None:
    """Make the fetch a use: set ``last_used_at`` to now in the manifest of ``entry`` (a dir of the cache: the one just
    unpacked, or one already there). The cache ages an entry from it (30 days), and a value already older than that gets the
    entry swept by the first restore beside it. Written through a temp file and a rename, as the cache's own ``_touch`` does,
    so a restore reading the manifest meanwhile sees the old one or the new one."""
    t = shlex.quote(entry)
    man = json.loads(target.run(f'R={c}; cat "$R"/{t}/manifest.json'))
    man["last_used_at"] = _now()
    man.update(extra or {})
    target.run(f'R={c}; T="$R"/{t}; cat > "$T"/.manifest.json.tmp && mv "$T"/.manifest.json.tmp "$T"/manifest.json',
               input=(json.dumps(man, indent=1) + "\n").encode())


def fetch(
    shared: Endpoint, target: Endpoint, from_version: str, *, kind: str = "real", platform: str | None = None,
    tree: TreeKey | InstallTree | None = None, log: Log = lambda _m: None, ceiling_s: float | None = None,
) -> Fetched:
    """Put the store's entry for this start in ``target``'s cache, unless it is there. Never raises.

    With ``tree`` the entry is chosen by its key inputs (the newest that matches this tree), and a store that holds only
    entries of another SEED_FORMAT, Python, prepare command, collection count or cache schema is ``needs-bake``: nothing is
    relayed, since the restore would miss on it and the start would seed in full. Without ``tree`` the newest is taken.
    ``kind`` ``install`` fetches the install cache entry into the install root, checked against an ``InstallTree``."""
    t0 = time.monotonic()
    area = "install" if kind == install_cache.KIND else "seed"
    ceiling_s = ceiling_s or (INSTALL_RELAY_CEILING_S if area == "install" else RELAY_CEILING_S)
    version = from_version.split("+")[0]
    name = ""
    tmp = ""
    plat = platform or ""
    try:
        plat = platform or detect_platform(target)
        group = f"{_safe(version, 'version')}-{_safe(kind, 'kind')}"
        found = list_group(shared, plat, group)
        if not found:
            return Fetched("none", version, reason=f"the shared store holds no {group} entry for {plat}",
                           seconds=time.monotonic() - t0, platform=plat, area=area)
        if tree is not None:
            matching = [m for m in found if not key_differences(m, tree)]
            if not matching:
                return Fetched("needs-bake", version, str(found[0].get("name", "")), "; ".join(key_differences(found[0], tree)),
                               seconds=time.monotonic() - t0, platform=plat, area=area)
            found = matching
        man = found[0]
        name = _safe(str(man["name"]), "entry name")
        c = target.area(area)
        root = target.run(f"echo {c}").decode().strip()
        replacing = False
        if area == "install":
            blamed = _install_refusal(target, c, man)
            if blamed:
                return Fetched(blamed[0], version, name, blamed[1], seconds=time.monotonic() - t0, platform=plat, cache_root=root, area=area)
        if target.test(f'R={c}; [ -f "$R"/{shlex.quote(name)}/manifest.json ]'):
            replacing, kept = _check_held(target, c, name, man, area)  # replacing: the store was rebaked under this name
            if not replacing:
                why = "; ".join(x for x in ("already in the host's cache", kept) if x)
                try:
                    _stamp_use(target, c, name)  # finding it is a use too: a present entry can be as old as a fetched one
                except (StoreError, ValueError, KeyError) as exc:
                    why += f"; its last use could not be recorded ({exc})"
                return Fetched("present", version, name, why, seconds=time.monotonic() - t0, platform=plat, cache_root=root, area=area)
        codec = str(man.get("compression") or "zstd")  # an entry from before the field was zstd
        if codec not in CODECS:
            raise StoreError(f"the entry is compressed with {codec!r}, which this fetch does not know")
        dec = CODECS[codec][2].split()[0]
        if not target.test(have_command(dec)):
            raise StoreError(f"{target.label} has no {dec} to unpack the entry; republish it with --codec gzip")
        token = uuid.uuid4().hex[:8]
        tmp = f".tmp-fetch-{name}.{token}"
        tar = f'"$S"/{shlex.quote(plat)}/{shlex.quote(name)}.{CODECS[codec][0]}'
        unpack = (
            f'R={c}; T="$R"/{shlex.quote(tmp)}; rm -rf "$T"; mkdir -p "$T" || exit 1; st=$(mktemp) || exit 1; '
            '{ ' + CODECS[codec][2] + '%s || echo fail > "$st"; } | ' + _TAR_DRAINED % '-xpf - -C "$T"' + '; rc=$?; '
            'if [ "$rc" != 0 ] || [ -s "$st" ]; then rm -f "$st"; rm -rf "$T"; exit 1; fi; rm -f "$st"; '
        )
        log(f"seed store: fetching {name} from {shared.label} to {target.label}")
        want = (str(man["tar_sha256"]), int(man["tar_bytes"]))
        if shared.same_host(target):
            # no relay to hash, so hash the file where it lies: a tar that no longer matches its manifest is refused here too
            seen = shared.run(
                f'S={shared.shared()}; f={tar}; n=$(wc -c < "$f" | tr -d " "); '
                'h=$( (sha256sum "$f" 2>/dev/null || shasum -a 256 "$f") | cut -d" " -f1 ); echo "$n $h"'
            ).decode().split()
            if len(seen) != 2 or (seen[1], int(seen[0])) != want:
                raise StoreError(f"the stored tar is {seen[0] if seen else '?'} bytes with sha256 {seen[1][:12] if len(seen) > 1 else '?'}, "
                                 f"the store's manifest says {want[1]} bytes and {want[0][:12]}")
            target.run(f"S={shared.shared()}; " + unpack % f" < {tar}" + "exit 0", timeout=ceiling_s)
            size = want[1]
        else:
            rel = _relay(shared, f"S={shared.shared()}; cat {tar}", target, unpack % "" + "exit 0", ceiling_s)
            if (rel.sha256, rel.size) != want:
                raise StoreError(f"the stream is {rel.size} bytes with sha256 {rel.sha256[:12]}, the store's manifest says "
                                 f"{want[1]} bytes and {want[0][:12]}")
            size = rel.size
        note = ""
        if area == "install":
            checked, bad = _verify_remote_tree(target, c, tmp)
            if bad:
                # the stream matched the store's hash, so the store's copy itself fails its digest: do not relay it again
                with contextlib.suppress(StoreError):
                    if not re.fullmatch(r"[0-9a-f]{64}", want[0]):
                        raise StoreError("no sha to key a tombstone by")
                    target.run(f'R={c}; mkdir -p "$R"/{install_cache.TOMBSTONES} && echo defective > "$R"/{install_cache.TOMBSTONES}/{want[0]}')
                raise StoreError(f"the unpacked cache is not the tree that was baked: {bad}")
            if not checked:
                note = "not digest-checked here (no python3 on the host); every run checks it before use"
        _stamp_use(target, c, tmp, {"store_tar_sha256": want[0]})
        if replacing and area == "seed":
            _replace_seed(target, c, tmp, name)
        else:
            target.run(_finalize_script(c, tmp, name, replace=replacing))
        if replacing:
            note = "; ".join(x for x in ("replaced the older bake of this entry", note) if x)
        return Fetched("fetched", version, name, note, bytes=size, seconds=time.monotonic() - t0, platform=plat, cache_root=root, area=area)
    except (StoreError, KeyError, ValueError, TypeError, OSError) as exc:
        _drop_tmp(target, area, tmp)
        return Fetched("failed", version, name, f"{type(exc).__name__}: {exc}", seconds=time.monotonic() - t0, platform=plat, area=area)
    except BaseException:
        _drop_tmp(target, area, tmp)  # a signal or an interrupt in the middle of a relay leaves no 8 GB temp dir behind
        raise


# --- after a full seed: publish from the run host, when it holds the store -----------------------------------------------


def is_store_host(environ: dict[str, str] | None = None, hostname: str | None = None) -> bool:
    """True on the host that holds the shared store: its short host name is ``$NEXUS_UPGRADE_REHEARSAL_SEED_STORE_HOST``
    (default chas)."""
    env = os.environ if environ is None else environ
    want = env.get(STORE_HOST_ENV) or DEFAULT_STORE_HOST
    return (hostname or socket.gethostname()).split(".")[0].lower() == want.lower()


def local_shared_root(environ: dict[str, str] | None = None, home: Path | None = None) -> Path | None:
    """The shared store on this host: the environment variable's path, else the default path where it exists or where this
    is the store host (the first bake creates it). None on any other host, where a baked entry is relayed by ``publish``."""
    env = os.environ if environ is None else environ
    if env.get(SHARED_ENV):
        return Path(env[SHARED_ENV])
    base = Path(env["XDG_CACHE_HOME"]) if env.get("XDG_CACHE_HOME") else (home or Path.home()) / ".cache"
    root = base / "lab-remote" / "upgrade-rehearsal-seeds-shared"
    return root if root.is_dir() or is_store_host(env) else None


def _relay_hint(name: str) -> str:
    start = name.rsplit("-", 2)[0]
    return (f"relay it from the launching laptop: scripts/upgrade_rehearsal_seed_store.py publish --from-version {start} "
            "--from <this host's user@host> --to nxtest@chas")


def publish_after_save(cache_root: Path, name: str, log: Log, *, shared_root: Path | None = None) -> Published | None:
    """A full seed's save also publishes it when this host holds the store, and says why it did not when it does not (the row
    of the start prints it): ``skipped`` with the reason. None only when ``cache_root`` is not this host's own cache (a test's
    or an experiment's entry never reaches the shared store). Never raises."""
    if Path(cache_root) != seed_cache.default_cache_root():
        return None
    root = shared_root or local_shared_root()
    if root is None:
        return Published("skipped", name, f"no shared store on this host; {_relay_hint(name)}")
    here = Endpoint(None, cache_root=str(cache_root), shared_root=str(root))
    try:
        ki = json.loads((Path(cache_root) / name / "manifest.json").read_text(encoding="utf-8"))["key_inputs"]
        held = [m["name"] for m in list_group(here, ki["platform"], f"{ki['from_version']}-{ki['kind']}")]
    except (StoreError, KeyError, ValueError, TypeError, OSError) as exc:
        return Published("failed", name, f"{type(exc).__name__}: {exc}")
    # One entry per start, and a bake is what puts it there: a run's own full seed may fill an empty slot or refresh the same
    # key, and never evicts a different key's entry (a host on an old tree, or one that skipped the fetch, would undo a rebake).
    if held and name not in held:
        return Published("skipped", name, f"the store holds {held[0]} for this start and a run's full seed does not replace a "
                                          "different key; bake to replace it (scripts/upgrade_rehearsal_seed_store.py bake)")
    return publish(here, name, here, replace=False, log=log)


# --- bake ----------------------------------------------------------------------------------------------------------------


@dataclass
class InstallBaked:
    """The install cache a bake made: ``ok`` only when the entry is in the host's install root; ``published`` says where it went."""

    ok: bool
    reason: str = ""
    name: str = ""
    uv_bytes: int = 0
    published: Published | None = None


@dataclass
class Baked:
    ok: bool
    reason: str = ""
    name: str = ""
    rows: int | None = None
    published: Published | None = None
    steps: list[str] = field(default_factory=list)
    install: InstallBaked | None = None


def _load_driver():
    return _sibling("upgrade_rehearsal")


def bake(
    from_version: str, *, kind: str = "real", platform: str | None = None, work: Path | None = None,
    keep_work: bool = False, cache_root: Path | None = None, shared: Endpoint | None = None,
    driver=None, prepare_cmd: str | None = None, codec: str | None = None, log: Log = lambda _m: None,
    install_cache_on: bool = True, install_only: bool = False, install_root: Path | None = None,
) -> Baked:
    """Seed one start in full, save it to this host's cache, read it back, publish it. Never raises (a signal apart).

    The previous client is installed cold into a uv cache of its own (the install cache), and that cache is kept and published
    beside the seed: one bake, both entries. ``install_cache_on=False`` installs as before and keeps no cache; ``install_only``
    stops after the cache (no seed, no PG), which is minutes and rebakes a missing install without touching the seed."""
    ur = driver or _load_driver()
    sc, fmt = ur.seed_cache, ur.seed_format
    out = Baked(False)
    version, variant = ur.split_start(from_version)
    if variant or kind not in ("real", "standin") or not _SAFE.match(version):
        out.reason = f"{from_version!r} ({kind}) is not a start the cache keeps: a plain X.Y.Z and real or standin"
        return out
    here = sc.platform_tag()
    if platform and platform != here:
        out.reason = f"this host is {here}, not {platform}: bake where the entry is to run"
        return out
    standin = kind == "standin"
    scripts_dir = Path(ur.__file__).resolve().parent
    root = Path(cache_root) if cache_root else sc.default_cache_root()
    own_work = work is None
    base = Path(tempfile.mkdtemp(prefix="seed-bake-")) if own_work else Path(work)
    base.mkdir(parents=True, exist_ok=True)
    try:
        cfg = ur.Config(
            work=base, repo=scripts_dir.parent, target_spec="", target_label="seed bake", candidate="",
            prepare_cmd=prepare_cmd or (ur.STANDIN_PREPARE_CMD if standin else ur.REAL_PREPARE_CMD),
            rows_floor=ur.STANDIN_ROWS_FLOOR if standin else ur.DEFAULT_ROWS_FLOOR, sentinel_query="", sentinel_expect="",
            silence_limit_s=0.0, ceilings={}, standin=standin, seed_cache_dir=root,
            seed_inputs=fmt.seeder_files(scripts_dir, standin=standin),
        )
        run_dir = base / f"from-{version}"
        home, config, logs, cwd = (run_dir / d for d in ("home", "config", "logs", "cwd"))
        for d in (home, config, logs, cwd):
            d.mkdir(parents=True, exist_ok=True)
        env = ur.build_env(home, config)
        if install_cache_on or install_only:
            iroot = Path(install_root) if install_root else install_cache.default_root()
            target = shared if shared is not None else _shared_here()

            def runner(name, argv, env_extra, ceiling_s, _record):
                return ur.run_step(name, argv, env={**env, **env_extra}, cwd=cwd, silence_limit_s=None, ceiling_s=ceiling_s, log_dir=logs)

            ib = install_cache.bake_install(runner, version=version, python=cfg.python, root=iroot, platform=here,
                                            uv_version=_uv_version(env), ceiling_s=INSTALL_BAKE_CEILING_S, log=log)
            out.install = InstallBaked(ib.ok, ib.reason, ib.name, ib.uv_bytes)
            if ib.ok:
                if target is None:
                    out.install.reason = "no shared store on this host"
                else:
                    out.install.published = publish(Endpoint(None, install_root=str(iroot)), ib.name, target, replace=True,
                                                    codec=codec, log=log, area="install")
            if install_only:
                out.ok = ib.ok
                out.name = ib.name
                out.reason = ib.reason
                return out
            if not ib.installed:
                out.reason = ib.reason
                return out
        else:
            r = ur.run_step("install-prev", install_cache.install_argv(cfg.python, version), env=env, cwd=cwd,
                            silence_limit_s=None, ceiling_s=ur.INSTALL_PREV_CEILING_S, log_dir=logs)
            if not r.ok:
                out.reason = f"install-prev {r.status}: {r.reason}"
                return out
        if not (home / ".local" / "bin" / "nx").exists():
            out.reason = "install-prev left no nx"
            return out
        plan = ur.seed_plan(cfg, version, home, log)
        if isinstance(plan, str):
            out.reason = f"the entry cannot be keyed: {plan}"
            return out
        cache, key = plan
        out.name = key.name
        if cache.discard(key):
            log(f"seed bake: replacing the local entry {key.name}")
        nx = str(home / ".local" / "bin" / "nx")
        json_path = run_dir / "prepare.json"
        argv = [
            t.format(uv="uv", python=sys.executable, work=str(run_dir), prev=version, json=str(json_path), nx=nx,
                     collections=cfg.pci_collections)
            for t in shlex.split(ur.prepare_template_for(from_version, cfg.prepare_cmd, standin=standin))
        ]
        log(f"seed bake: seeding {version} ({kind}) on {here}")
        r = ur.run_step("prepare", argv, env=env, cwd=cfg.repo, silence_limit_s=None, ceiling_s=ur.PREPARE_CEILING_S, log_dir=logs)
        if not r.ok:
            out.reason = f"prepare {r.status}: {r.reason}"
            return out
        saved = cache.save(key, run_dir, floor=cfg.rows_floor)
        if not saved.saved:
            out.reason = f"the seeded store was not saved: {saved.reason}"
            return out
        out.rows = saved.rows
        # the integrity read: the entry must restore, into a run dir like a rehearsal's, with the same checks a run makes
        verify = base / "verify" / f"from-{version}"
        for d in ("home", "config", "logs", "cwd"):
            (verify / d).mkdir(parents=True, exist_ok=True)
        res = cache.restore(key, verify, floor=cfg.rows_floor)
        shutil.rmtree(base / "verify", ignore_errors=True)
        if not res.ok:
            out.reason = f"the saved entry does not restore: {res.reason}"
            return out
        if res.rows != saved.rows:
            out.reason = f"the restore counted {res.rows} rows, the save {saved.rows}"
            return out
        out.ok = True
        target = shared if shared is not None else _shared_here()
        if target is None:
            out.reason = "no shared store on this host"
            return out
        out.published = publish(Endpoint(None, cache_root=str(root)), key.name, target, replace=True, codec=codec, log=log)
        return out
    finally:
        if own_work and not keep_work:
            shutil.rmtree(base, ignore_errors=True)


def _uv_version(env: dict[str, str]) -> str:
    """``uv --version`` as the bake's own environment finds uv; ``unknown`` when it says nothing."""
    try:
        r = subprocess.run(["uv", "--version"], capture_output=True, text=True, timeout=30, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else "unknown"


def _shared_here() -> Endpoint | None:
    root = local_shared_root()
    return Endpoint(None, shared_root=str(root)) if root else None


# --- the command line ----------------------------------------------------------------------------------------------------


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _versions(csv: str) -> list[str]:
    out = []
    for v in csv.split(","):
        v = v.split("+")[0].strip()
        if v and v not in out:
            out.append(v)
    return out


def _endpoint_args(ap: argparse.ArgumentParser, kinds: tuple[str, ...] = ("real", "standin")) -> None:
    ap.add_argument("--kind", default="real", choices=kinds, help="the prepare family (default real); install: the install cache")
    ap.add_argument("--shared-root", help="the shared store's root on its host (default: the host's own default)")
    ap.add_argument("--cache-root", help="the seed cache's root on the target host (default: the host's own default)")
    ap.add_argument("--install-root", help="the install cache's root on the target host (default: the host's own default)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="put the store's entries for each start in a host's seed and install caches (never blocks, exit 0)")
    f.add_argument("--from-version", required=True, help="X.Y.Z[,X.Y.Z...]; a +variant is read as its X.Y.Z")
    f.add_argument("--to", default="local", help="the run host: user@host, or local (default)")
    f.add_argument("--from", dest="source", default="nxtest@chas", help="the host with the shared store (default nxtest@chas)")
    f.add_argument("--platform", help="the run host's platform (default: asked of the host with uname)")
    f.add_argument("--any-key", action="store_true",
                   help="take the store's newest entry without comparing its key inputs with this tree's")
    f.add_argument("--no-install", action="store_true", help="fetch the seed only, not the install cache")
    _endpoint_args(f, ("real", "standin", "install"))
    p = sub.add_parser("publish", help="put a host's seed-cache entry (or, with --kind install, its install-cache entry) in the shared store")
    p.add_argument("--from-version", required=True, help="X.Y.Z")
    p.add_argument("--from", dest="source", default="local", help="the host whose cache holds the entry: user@host or local")
    p.add_argument("--to", default="local", help="the host with the shared store: user@host or local (default)")
    p.add_argument("--replace", action="store_true", help="replace an entry of the same key")
    p.add_argument("--codec", default="auto", choices=("auto", *CODECS), help="auto: zstd where the host has it, else gzip")
    _endpoint_args(p, ("real", "standin", "install"))
    b = sub.add_parser("bake", help="seed one start in full on this host, read it back, publish it; its install cache too")
    b.add_argument("--from-version", required=True, help="X.Y.Z[,X.Y.Z...]: each is baked, one after another")
    b.add_argument("--platform", help="refuse to run on a host of another platform")
    b.add_argument("--work", type=Path, help="work dir (default a temp dir, removed after)")
    b.add_argument("--keep-work", action="store_true")
    b.add_argument("--to", help="publish to this ssh destination, or local, instead of this host's own store if it has one")
    b.add_argument("--codec", default="auto", choices=("auto", *CODECS), help="auto: zstd where the host has it, else gzip")
    b.add_argument("--no-install-cache", action="store_true", help="bake the seed only: no install cache entry")
    b.add_argument("--install-only", action="store_true",
                   help="bake only the install cache (minutes: no seed, no PG), to add a missing one beside a good seed")
    _endpoint_args(b)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "fetch":
        src = Endpoint(parse_endpoint(args.source).dest, shared_root=args.shared_root)
        dst = Endpoint(parse_endpoint(args.to).dest, cache_root=args.cache_root, install_root=args.install_root)
        platform = args.platform
        for v in _versions(args.from_version):
            if args.kind != "install":
                try:
                    tree = None if args.any_key else tree_key(v, args.kind)
                except Exception as exc:  # noqa: BLE001 - a launcher that cannot read the tree's key fetches nothing and says so
                    _say(f"SEED FETCH: failed {v}: this tree's key cannot be read: {type(exc).__name__}: {exc}")
                    continue
                res = fetch(src, dst, v, kind=args.kind, platform=platform, tree=tree, log=_say)
                platform = platform or res.platform or None
                _say(res.line())
            if args.kind == "install" or not args.no_install:
                try:
                    itree = None if args.any_key else install_tree()
                except Exception as exc:  # noqa: BLE001 - the same, for the install cache
                    _say(f"INSTALL FETCH: failed {v}: this tree's Python cannot be read: {type(exc).__name__}: {exc}")
                    continue
                res = fetch(src, dst, v, kind="install", platform=platform, tree=itree, log=_say)
                platform = platform or res.platform or None
                _say(res.line())
        return 0
    if args.cmd == "publish":
        s = Endpoint(parse_endpoint(args.source).dest, cache_root=args.cache_root, install_root=args.install_root)
        t = Endpoint(parse_endpoint(args.to).dest, shared_root=args.shared_root)
        area = "install" if args.kind == "install" else "seed"
        try:
            name = cache_entry_of(s, args.from_version, args.kind)
        except StoreError as exc:
            _say(f"{area.upper()} PUBLISH: failed {args.from_version}: {exc}")
            return 1
        res = publish(s, name, t, replace=args.replace, codec=args.codec, log=_say, area=area)
        _say(res.line())
        return 0 if res.status in ("published", "exists") else 1
    versions = _versions(args.from_version)
    codes = [
        _bake_one(args, v, Path(args.work) / v if args.work and len(versions) > 1 else args.work) for v in versions
    ]
    return 1 if 1 in codes else 3 if 3 in codes else 0


def _relay_install_hint(version: str) -> str:
    return (f"relay it from the launching laptop: scripts/upgrade_rehearsal_seed_store.py publish --from-version {version} "
            "--kind install --from <this host's user@host> --to nxtest@chas")


def _say_install(res: Baked, version: str) -> int:
    """The install cache's lines of a bake, and its exit code (0 published, 3 saved and not published, 1 failed); 0 when none was made."""
    ib = res.install
    if ib is None:
        return 0
    if ib.published is not None:
        _say(ib.published.line())
    if ib.ok and ib.published is not None and ib.published.status in ("published", "exists"):
        _say(f"INSTALL BAKE: PUBLISHED {ib.name} ({ib.uv_bytes / 1e6:.0f} MB of wheels)")
        return 0
    if ib.ok:
        why = ib.published.reason if ib.published else ib.reason
        _say(f"INSTALL BAKE: SAVED {ib.name}, NOT PUBLISHED: {why}. {_relay_install_hint(version)}")
        return 3
    _say(f"INSTALL BAKE: FAILED {version}: {ib.reason}")
    return 1


def _bake_one(args: argparse.Namespace, version: str, work: Path | None) -> int:
    res = bake(
        version, kind=args.kind, platform=args.platform, work=work, keep_work=args.keep_work,
        cache_root=Path(args.cache_root) if args.cache_root else None,
        shared=Endpoint(parse_endpoint(args.to).dest, shared_root=args.shared_root) if args.to else None,
        codec=args.codec, log=_say, install_cache_on=not args.no_install_cache, install_only=args.install_only,
        install_root=Path(args.install_root) if args.install_root else None,
    )
    icode = _say_install(res, version)
    if args.install_only:
        if res.install is None:  # refused before any install (a wrong platform, a start the cache does not keep)
            _say(f"INSTALL BAKE: FAILED {version}: {res.reason}")
            return 1
        return icode
    if res.published is not None:
        _say(res.published.line())
    if res.ok and res.published is not None and res.published.status in ("published", "exists"):
        _say(f"SEED BAKE: PUBLISHED {res.name} ({res.rows} rows)")
        return icode
    if res.ok:
        why = res.published.reason if res.published else res.reason
        _say(f"SEED BAKE: SAVED {res.name} ({res.rows} rows), NOT PUBLISHED: {why}. "
             f"Relay it from the launching laptop: scripts/upgrade_rehearsal_seed_store.py publish --from-version {version} "
             "--from <this host's user@host> --to nxtest@chas")
        return 1 if icode == 1 else 3
    _say(f"SEED BAKE: FAILED {version}: {res.reason}")
    return 1


if __name__ == "__main__":
    # The parallel script TERMs a fetch it started when it is interrupted; SystemExit unwinds _relay, which kills its ssh children.
    # A TERM that lands while a relay starts its children is held until they can be killed (_term_hold).
    signal.signal(signal.SIGTERM, _on_term)
    sys.exit(main())
