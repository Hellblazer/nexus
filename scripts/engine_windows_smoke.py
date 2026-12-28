#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smoke for the windows-x64 engine archive (RDR-224 P1.2, bead nexus-f9bgu.9).

The Windows counterpart of service/native-smoke.sh's core. That script starts a
pgvector container with ``docker run``; a Windows runner runs no Linux container,
so this boots the engine against the Windows PostgreSQL bundle instead, inside
the same job. Pass means all of:

  * the engine archive has the P0.4 layout, and the engine started from the
    EXTRACTED archive, beside only its five VC++ DLLs, with a PATH that holds
    nothing of the build host's toolchain (windows_engine_release.verify_archive);
  * ``/health`` answers;
  * the migration journal (``public.databasechangelog``, read through the
    bundle's psql) holds every changeSet id the changelog declares (master +
    includes, XML comments removed, READ, never hardcoded), except the ids
    ``FRESH_BOOT_PENDING`` names as deferred by design on a first boot; an
    unknown missing id, an unknown applied id and a stale allowlist entry each
    fail. ``/version``'s ``schema_changeset_count`` equals the journal's count;
  * a real bge embedding comes back 768-dimensional, finite and non-zero. That
    drives the whole native path the exe exists for: the DJL tokenizers JNI, the
    ONNX Runtime JNI and onnxruntime.dll (which is the library that imports
    msvcp140.dll and msvcp140_1.dll);
  * RDR-229's boot-time completion work STARTED (nexus-clfse.4): ``GET /v1/status`` carries
    ``rdr229_completion`` within ``COMPLETION_WAIT_S``, and the log has none of the start-failure lines
    (a resource missing from the binary made FkTwins throw "is not on the classpath" in engine-service
    v0.1.200 to v0.1.202; native-smoke.sh asserts the same on the Linux legs);
  * the engine process then has vcruntime140.dll and msvcp140.dll loaded, every
    VC++ runtime module from the engine directory (not System32): proof that the
    shipped copies are what the process actually used;
  * a stop, ASSERTED on Windows (nexus-f9bgu.30, critique S1): CTRL_BREAK, the P1.1
    stop channel, ends the serving engine with exit code 149 (128 + 21) within
    ``STOP_BOUND_S`` seconds, its log carries ``shutdown_signal`` and
    ``service_stopped``, a second boot of the same database reaches health with
    ``new_changesets=0`` and the right changeset count, and that boot stops the same
    way. A session that cannot deliver CTRL_BREAK (no console: a service session)
    FAILS the smoke rather than warns: run it in a session that has one. The
    driver for the other three phases (a stop before the changelog lock, in the
    middle of a changeset, during ONNX Runtime initialisation) is
    scripts/engine_windows_stop_probe.py. Off Windows the stop is reported, not
    asserted (SIGTERM, exit code 143, the cloud and Linux legs' own behaviour).

Not covered, stated rather than implied: the fused-rerank stage and the real
Python client probes of native-smoke.sh (they need the cross-encoder model and a
nexus install on the runner).

The bge model is provisioned here, verified by sha256 against the pins the
prime-bge-onnx action carries (tests pin the two together), because that action
is a bash action and this runner has no bash. A persistent runner keeps it
between runs; absent or corrupt files are fetched again.

Hazards, each from the nexus-f9bgu.8/.12 measurements: the work directory is made
with ``os.mkdir`` (``tempfile.mkdtemp`` gives an owner-only ACL on Windows that an
elevated initdb then cannot read); pg_ctl's output goes to a file; the children get
a scrubbed environment.

Usage::

    python scripts/engine_windows_smoke.py --engine-archive dist/nexus-service-windows-x64.txz \\
        --pg-archive pgdist/nexus-pg-windows-x64.txz
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from http.client import BadStatusLine
from pathlib import Path
from typing import Protocol

import pg_bundle_windows_smoke as sm
import windows_engine_release as wer

SmokeError = sm.SmokeError

#: sha256 pins and release tag of the bge-base-en-v1.5 export; equal to .github/actions/prime-bge-onnx.
MODEL_PINS: dict[str, str] = {
    "model.onnx": "9bc579acdba21c253c62a9bf866891355a63ffa3442b52c8a37d75b2ccb91848",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
}
MODEL_ASSET_TAG = "ci-assets-bge-768-v1"
MODEL_SUBDIR = Path("bge-base-en-v1.5") / "onnx"
EMBED_MODEL = "bge-base-en-v15-768"
EMBED_TEXT = "windows engine smoke"
EMBED_DIMS = 768
TOKEN = "smoketoken"
DB_NAME = "nexus"
DEFAULT_REPO = "Hellblazer/nexus"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHANGELOG = REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog"
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_INCLUDE_RE = re.compile(r'<include\s+file="(?:db/changelog/)?([^"]+)"')
_CHANGESET_RE = re.compile(r"<changeSet\b")


# --------------------------------------------------------------------------- #
# Expected changeset count
# --------------------------------------------------------------------------- #


def changeset_count(changelog_dir: Path) -> int:
    """changeSet elements in the master changelog and everything it includes, comments removed."""
    master = changelog_dir / "db.changelog-master.xml"
    if not master.is_file():
        raise SmokeError(f"changelog master not found: {master}")
    seen: set[Path] = set()
    total = 0
    pending = [master]
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        text = _COMMENT_RE.sub("", path.read_text(encoding="utf-8"))
        total += len(_CHANGESET_RE.findall(text))
        for name in _INCLUDE_RE.findall(text):
            target = changelog_dir / name
            if not target.is_file():
                raise SmokeError(f"{path.name} includes {name}, which does not exist under {changelog_dir}")
            pending.append(target)
    if total == 0:
        raise SmokeError(f"no changeSet found under {changelog_dir}: refusing a vacuous expected count")
    return total


_CHANGESET_ID_RE = re.compile(r'<changeSet\b[^>]*?\bid="([^"]+)"')

#: Changesets that a single fresh boot legitimately leaves unapplied: each is guarded by a precondition with
#: onFail="CONTINUE" (a skip records nothing, so the changeset is retried at every boot) and waits for state a fresh
#: install reaches only after its first boot. ``check_applied`` passes a missing id only when it is listed here, and
#: fails on an entry the changelog no longer has, so the list cannot go stale (RDR-229 Phase 3 reland, linda's ruling).
#: RDR-229 P3.5b's CONTINUE-gated changesets (vectors-078 and vectors-084), one id a line, kept equal to the changelog by
#: tests/test_rdr229_p35b_continue_list.py. Absent on a tree without P3.5b, where it adds nothing.
P35B_CONTINUE_LIST: Path = Path(__file__).resolve().parents[1] / "service" / "src" / "main" / "resources" / "db" / "rdr229" / "p35b-continue-changesets.txt"
#: RDR-229 P4.1 A1's VALIDATE changesets (vectors-088-13 to -19 and -21), same format, kept equal to the changelog by
#: tests/test_rdr229_p41_continue_list.py and read by the Java fresh-walk census too (nexus-p2m1x.35). Absent on a tree without A1.
P41_CONTINUE_LIST: Path = P35B_CONTINUE_LIST.with_name("p41-continue-changesets.txt")


def continue_list_ids(path: Path) -> list[str]:
    """The changeset ids of a CONTINUE list file: its non-blank lines that are not ``#`` comments; none when the file
    does not exist."""
    if not path.is_file():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def fresh_boot_pending(p35b_list: Path, p41_list: Path) -> dict[str, str]:
    """The allowlist: the two hand entries plus every id of the two CONTINUE list files, each with its reason."""
    return {
        "collections-001-2": "the live-tuple unique index waits for the rdr229-reown-repo-stems-from-curator move "
                             "(RDR-229 P3.8), which runs after the first boot; applied on a later boot",
        "aspects-006-2": "the document_aspects unique doc_id index waits for the rdr229-stamp-document_aspects move "
                         "(nexus-8ps97), which runs after the first boot; applied on a later boot",
        **{cid: "P3.5b: CONTINUE-gated on the gate 3 state a fresh install reaches after its first boot; retried at every boot"
           for cid in continue_list_ids(p35b_list)},
        **{cid: "P4.1 A1: its VALIDATE waits, behind a CONTINUE precondition, for its table's rdr229-stamp-* move, which completes "
                "after the first boot; retried at every boot"
           for cid in continue_list_ids(p41_list)},
    }


FRESH_BOOT_PENDING: dict[str, str] = fresh_boot_pending(P35B_CONTINUE_LIST, P41_CONTINUE_LIST)


def changeset_ids(changelog_dir: Path) -> set[str]:
    """The ids of the changeSets ``changeset_count`` counts. Refuses a changeSet with no id and a repeated id, either
    of which would make the set disagree with the count."""
    master = changelog_dir / "db.changelog-master.xml"
    if not master.is_file():
        raise SmokeError(f"changelog master not found: {master}")
    seen: set[Path] = set()
    ids: list[str] = []
    pending = [master]
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        text = _COMMENT_RE.sub("", path.read_text(encoding="utf-8"))
        ids.extend(_CHANGESET_ID_RE.findall(text))
        pending.extend(changelog_dir / name for name in _INCLUDE_RE.findall(text))
    unique = set(ids)
    if len(unique) != len(ids):
        raise SmokeError(f"{len(ids) - len(unique)} changeSet id(s) repeat in {changelog_dir}: the applied-set check needs unique ids")
    if len(ids) != changeset_count(changelog_dir):
        raise SmokeError(f"{changeset_count(changelog_dir) - len(ids)} changeSet(s) under {changelog_dir} carry no id")
    return unique


def check_applied(applied: set[str], declared: set[str], allow: Mapping[str, str] = FRESH_BOOT_PENDING) -> str:
    """Compare the changesets the migration recorded with the changelog's. Passes only when every unapplied
    changeset is in *allow* (a fresh boot's known deferrals) and nothing unknown was applied; an *allow* entry the
    changelog does not have is itself a failure. Returns the line naming which allowed ids were pending."""
    stale = sorted(set(allow) - declared)
    if stale:
        raise SmokeError(f"FRESH_BOOT_PENDING names changeset(s) the changelog does not have: {stale}; remove them")
    unknown_applied = sorted(applied - declared)
    if unknown_applied:
        raise SmokeError(f"the database records changeset(s) the changelog does not declare: {unknown_applied[:10]}")
    missing = declared - applied
    unexpected = sorted(missing - set(allow))
    if unexpected:
        raise SmokeError(f"the migration did not apply {len(unexpected)} changeset(s): {unexpected[:20]}")
    pending = sorted(missing)
    note = f"; pending as designed: {', '.join(pending)}" if pending else ""
    return f"applied {len(applied)}/{len(declared)}{note}"


# --------------------------------------------------------------------------- #
# The bge model
# --------------------------------------------------------------------------- #


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch_url(url: str, dest: Path) -> None:
    """Download a public release asset. Unauthenticated on purpose: the repository is public, and
    urllib forwards every header to the CDN host the release URL redirects to, where a second
    credential is at best rejected and at worst leaked (code review m1)."""
    with urllib.request.urlopen(url, timeout=120) as resp, dest.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(resp, out, 1 << 20)


#: Waits between tries of a rename Windows refused (WinError 5), most likely because a real-time scanner still
#: holds the new file. About 10 s in all: how long a scan of the model takes has not been measured.
REPLACE_BACKOFFS_S = (0.2, 0.4, 0.8, 1.6, 3.2, 4.0)


def _replace(src: Path, dest: Path, *, emit: Callable[[str], None], sleep: Callable[[float], None]) -> None:
    """``os.replace``, tried again on ``PermissionError``; the last one is re-raised."""
    attempts = len(REPLACE_BACKOFFS_S) + 1
    for attempt, backoff in enumerate(REPLACE_BACKOFFS_S, start=1):
        try:
            os.replace(src, dest)
            return
        except PermissionError as exc:
            emit(f"SMOKE model: rename of {dest.name} refused (attempt {attempt}/{attempts}, "
                 f"winerror {getattr(exc, 'winerror', None)}); retrying in {backoff}s")
            sleep(backoff)
    os.replace(src, dest)


def ensure_model(
    model_root: Path,
    *,
    fetch: Callable[[str, Path], None],
    repo: str,
    pins: Mapping[str, str] = MODEL_PINS,
    emit: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    attempts: int = 4,
) -> Path:
    """Make sure the bge model and tokenizer are under *model_root*, verified; return model.onnx."""
    target_dir = model_root / MODEL_SUBDIR
    target_dir.mkdir(parents=True, exist_ok=True)
    for name, want in pins.items():
        dest = target_dir / name
        if dest.is_file() and _sha256(dest) == want:
            continue
        url = f"https://github.com/{repo}/releases/download/{MODEL_ASSET_TAG}/{name}"
        part = dest.with_suffix(dest.suffix + ".part")
        for attempt in range(1, attempts + 1):
            part.unlink(missing_ok=True)
            try:
                emit(f"SMOKE model: fetching {name} (attempt {attempt})")
                fetch(url, part)
                break
            except (OSError, urllib.error.URLError) as exc:
                if attempt == attempts:
                    part.unlink(missing_ok=True)
                    raise SmokeError(f"could not download {name} from {url}: {exc}") from exc
                sleep(min(2**attempt, 30))
        got = _sha256(part)
        if got != want:
            part.unlink(missing_ok=True)
            raise SmokeError(f"{name} downloaded from {url} has sha256 {got}, expected {want}")
        _replace(part, dest, emit=emit, sleep=sleep)
    return target_dir / "model.onnx"


# --------------------------------------------------------------------------- #
# Response checks
# --------------------------------------------------------------------------- #


def check_version(text: str, expected: int) -> str:
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise SmokeError(f"/version is not JSON: {text[:200]!r}") from exc
    got = body.get("schema_changeset_count") if isinstance(body, dict) else None
    if isinstance(got, bool) or not isinstance(got, int):
        raise SmokeError(f"/version carries no integer schema_changeset_count (got {got!r}): the migration did not report")
    if got != expected:
        raise SmokeError(f"schema_changeset_count is {got}, the database records {expected} applied changesets: /version disagrees with the migration journal")
    release = body.get("release_version") if isinstance(body, dict) else None
    return f"changesets {got}/{expected}, release_version={release}"


COMPLETION_WAIT_S = 60
# The lines the engine logs when RDR-229's completion work cannot start; the same four native-smoke.sh greps.
_COMPLETION_FAILED = (
    "ExceptionInInitializerError",
    "is not on the classpath",
    "event=rdr229_completion_not_started",
    "event=leaf_index_pass_not_started",
)


def check_completion_status(text: str) -> bool:
    """True once ``/v1/status`` carries the completion block (its first sample is taken at start())."""
    try:
        body = json.loads(text)
    except ValueError:
        return False
    block = body.get("rdr229_completion") if isinstance(body, dict) else None
    return isinstance(block, dict) and "gate1" in block


def check_completion_log(text: str) -> None:
    bad = [line for line in text.splitlines() if any(marker in line for marker in _COMPLETION_FAILED)]
    if bad:
        raise SmokeError(
            f"the engine log has {len(bad)} RDR-229 completion start failure line(s), the shape of a resource "
            f"missing from the binary:\n" + "\n".join(bad[:6])
        )


def wait_completion(
    http: Http, base: str, auth: dict[str, str], log: Path, *, timeout_s: int, sleep: Callable[[float], None]
) -> None:
    """nexus-clfse.4: bounded poll, no skip. The log is read after the poll, so a failure line the engine wrote
    while the poll ran is the reason reported rather than a bare timeout."""
    seen = False
    waited = 0
    while True:
        status, text = http.get(f"{base}/v1/status", auth)
        if status == 200 and check_completion_status(text):
            seen = True
            break
        if waited >= timeout_s:
            break
        sleep(1)
        waited += 1
    check_completion_log(read_log(log))
    if not seen:
        raise SmokeError(
            f"/v1/status has no rdr229_completion after {timeout_s}s: the completion work did not start; "
            f"log tail:\n{_tail(log, 1500)}"
        )


#: RDR-229 P4.0's boot floor: the same bound as the local-service gate's NX_GATE_FLOOR_WAIT_S (b0f116051e).
BOOT_FLOOR_WAIT_S = 240


def boot_floor_block(text: str) -> dict | None:
    """The ``boot_floor`` block of a ``/v1/status`` body (``{"held":bool,"missing":[names]}``), or None when absent."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    block = body.get("boot_floor") if isinstance(body, dict) else None
    return block if isinstance(block, dict) else None


def wait_boot_floor(
    http: Http, base: str, auth: dict[str, str], log: Path, *, timeout_s: int, sleep: Callable[[float], None]
) -> int:
    """nexus-p2m1x.35: a fresh engine answers /health and serves migration-only until gate 3 latches and the name-key drop
    move completes, refusing every collection-scoped route (the embed is one) with a 503 ``boot_floor``. Poll ``/v1/status``
    once a second until ``boot_floor.held`` is true, bounded; a floor that never lifts fails here naming what it waits for.
    Returns the polls it took."""
    waited = 0
    while True:
        status, text = http.get(f"{base}/v1/status", auth)
        block = boot_floor_block(text) if status == 200 else None
        if block is not None and block.get("held") is True:
            return waited
        if waited >= timeout_s:
            seen = block if block is not None else f"HTTP {status}: {text[:200]!r}"
            raise SmokeError(
                f"the engine's boot floor did not lift within {timeout_s}s on a fresh store (boot_floor: {seen}); "
                f"log tail:\n{_tail(log, 1500)}"
            )
        sleep(1)
        waited += 1


def check_embedding(text: str) -> int:
    try:
        body = json.loads(text)
    except ValueError as exc:
        raise SmokeError(f"embed response is not JSON: {text[:200]!r}") from exc
    vectors = body.get("embeddings") if isinstance(body, dict) else None
    if not isinstance(vectors, list) or len(vectors) != 1 or not isinstance(vectors[0], list):
        raise SmokeError(f"embed response does not hold exactly one vector: {text[:200]!r}")
    vec = vectors[0]
    if len(vec) != EMBED_DIMS:
        raise SmokeError(f"embedding has {len(vec)} dimensions, expected {EMBED_DIMS}")
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in vec):
        raise SmokeError("embedding holds a non-numeric or non-finite component")
    if not any(vec):
        raise SmokeError("embedding is all zeros: the model did not run")
    return len(vec)


def check_engine_modules(
    modules: Sequence[str], engine_dir: Path, *, long_path: Callable[[str], str] = sm.resolve_long_path
) -> str:
    """Every VC++ runtime module the engine loaded came from its own directory, and the two
    that matter most were loaded at all (vcruntime140 by the exe, msvcp140 by onnxruntime.dll)."""
    seen = sm.check_loaded_modules(modules, engine_dir, long_path=long_path)
    names = {Path(m.replace("\\", "/")).name.lower() for m in seen}
    absent = [n for n in ("vcruntime140.dll", "msvcp140.dll") if n not in names]
    if absent:
        raise SmokeError(
            f"the engine's module list has no {', '.join(absent)}: the check did not see the library "
            "the shipped copy exists for (did the embed run?)"
        )
    return ", ".join(sorted(names))


# --------------------------------------------------------------------------- #
# Process and HTTP plumbing (injected in tests)
# --------------------------------------------------------------------------- #


class Proc(Protocol):
    pid: int

    def poll(self) -> int | None: ...
    def interrupt(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float) -> int | None: ...


class Launcher(Protocol):
    def start(self, argv: Sequence[str], env: Mapping[str, str], log: Path) -> Proc: ...


class Http(Protocol):
    def get(self, url: str, headers: dict[str, str]) -> tuple[int, str]: ...
    def post_json(self, url: str, headers: dict[str, str], payload: dict) -> tuple[int, str]: ...


class ProcessLauncher:
    """The real launcher. On Windows the engine gets its own process group so CTRL_BREAK reaches only it."""

    WINDOWS_FLAGS_ATTR = "CREATE_NEW_PROCESS_GROUP"

    def start(self, argv: Sequence[str], env: Mapping[str, str], log: Path) -> Proc:
        flags = getattr(subprocess, self.WINDOWS_FLAGS_ATTR, 0) if sys.platform == "win32" else 0
        fh = log.open("ab")
        popen = subprocess.Popen(  # noqa: S603
            list(argv), env=dict(env), stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        return _PopenProc(popen)


class _PopenProc:
    def __init__(self, popen: subprocess.Popen) -> None:
        self._p = popen
        self.pid = popen.pid

    def poll(self) -> int | None:
        return self._p.poll()

    def interrupt(self) -> None:
        sig = getattr(signal, "CTRL_BREAK_EVENT", None) if sys.platform == "win32" else signal.SIGTERM
        os.kill(self.pid, sig)  # type: ignore[arg-type]

    def kill(self) -> None:
        self._p.kill()

    def wait(self, timeout: float) -> int | None:
        try:
            return self._p.wait(timeout)
        except subprocess.TimeoutExpired:
            return None


class UrllibHttp:
    def _do(self, req: urllib.request.Request) -> tuple[int, str]:
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError):
            return 0, ""

    def get(self, url: str, headers: dict[str, str]) -> tuple[int, str]:
        return self._do(urllib.request.Request(url, headers=headers))

    def post_json(self, url: str, headers: dict[str, str], payload: dict) -> tuple[int, str]:
        data = json.dumps(payload).encode()
        return self._do(urllib.request.Request(url, data=data, headers={**headers, "Content-Type": "application/json"}, method="POST"))


def engine_env(
    *, engine_dir: Path, platform: sm.Platform, base: Mapping[str, str], db_url: str, db_user: str,
    port: int, model_root: Path, ort_native_root: Path | None = None,
) -> dict[str, str]:
    """Scrubbed OS basics, PATH = engine directory + OS directories, plus the engine's own settings."""
    env = sm.scrubbed_env(engine_dir, platform, base)
    env.update(
        NX_DB_URL=db_url, NX_DB_USER=db_user, NX_DB_PASS="smoke", NX_SERVICE_PORT=str(port),
        NX_SERVICE_TOKEN=TOKEN, NX_EMBED_MODE="onnx", NX_ONNX_MODEL_DIR=str(model_root),
        # as service/native-smoke.sh: both refusal paths exercised (a local launch runs the chunk-key check log-only)
        NX_OWNERLESS_WRITE_MODE="enforce", NX_CHUNK_KEY_CHECK_MODE="enforce",
    )
    if ort_native_root is not None:
        # nexus-8ool4: a per-run native-library cache, so the leg proves THIS binary extracts and loads it
        env["NX_ORT_NATIVE_DIR"] = str(ort_native_root)
    return env


def extract_engine(archive: Path, dest: Path) -> Path:
    """Extract the flat engine archive into *dest* (a directory that inherits its parent's ACL).

    Streams regular members by name; nothing but a verified flat layout reaches the file system."""
    problems = wer.verify_archive(archive)
    if problems:
        raise SmokeError(f"engine archive {archive.name} fails the layout check: " + "; ".join(problems))
    os.mkdir(dest)
    with tarfile.open(archive, "r:xz") as tf:
        for member in tf:
            # verify_archive already refused these; a second, local refusal keeps this function safe
            # on its own, because `dest / "C:x"` leaves dest on Windows (code review m3).
            bad = wer.bare_name_problem(member.name)
            if bad is not None:
                raise SmokeError(f"engine archive {archive.name}: {bad}")
            src = tf.extractfile(member) if member.isreg() else None
            if src is None:
                # verify_archive refused every non-regular member; reaching here means the archive
                # changed between the check and the extraction, or the check was bypassed.
                raise SmokeError(f"engine archive {archive.name}: member {member.name!r} is not a regular file")
            with src, (dest / member.name).open("wb") as out:
                shutil.copyfileobj(src, out)
    return dest / wer.ENGINE_EXE


def wait_healthy(
    http: Http, base: str, proc: Proc, log: Path, *, timeout_s: int, sleep: Callable[[float], None],
    emit: Callable[[str], None] = print,
) -> None:
    waited = 0
    last = ""
    while waited < timeout_s:
        rc = proc.poll()
        if rc is not None:
            raise SmokeError(f"the engine exited with code {rc} during startup; log tail:\n{_tail(log)}")
        try:
            status, _ = http.get(f"{base}/health", {})
            last = ""
        except BadStatusLine as exc:
            # Our own request read back: the engine is not listening yet, and since its port is in the dynamic
            # range the connect took it as its own source port and reached itself (run 51884436118).
            if not exc.line.startswith("GET /health "):
                raise
            emit(f"SMOKE health: read our own request back ({exc.line.strip()!r}); not listening yet, retrying")
            status, last = 0, f" (last answer: {exc!r})"
        if status == 200:
            return
        sleep(1)
        waited += 1
    raise SmokeError(f"the engine never became healthy in {timeout_s}s{last}; log tail:\n{_tail(log)}")


def _tail(log: Path, chars: int = 3000) -> str:
    return log.read_text(encoding="utf-8", errors="replace")[-chars:] if log.exists() else "(no log)"


def stop_engine(proc: Proc, platform: sm.Platform, emit: Callable[[str], None], *, grace_s: float = 30) -> None:
    """Graceful first (CTRL_BREAK on Windows, SIGTERM elsewhere), hard kill if it does not exit."""
    signame = "CTRL_BREAK" if platform.windows else "SIGTERM"
    if proc.poll() is not None:
        emit(f"SMOKE stop: engine had already exited with code {proc.poll()}")
        return
    try:
        proc.interrupt()
        rc = proc.wait(grace_s)
    except OSError as exc:
        emit(f"SMOKE stop WARNING: {signame} could not be delivered ({exc})")
        rc = None
    if rc is None:
        proc.kill()
        proc.wait(10)
        emit(f"SMOKE stop WARNING: the engine did not exit on {signame}; stopped hard (this session may have no console)")
    else:
        emit(f"SMOKE stop: stopped by {signame}, exit code {rc}")


#: CTRL_BREAK is signal 21 on Windows; the engine exits 128 + signal (OrtInitGate, Main).
WINDOWS_STOP_EXIT_CODE = 128 + 21
#: A serving engine stops in well under a second (76 ms measured, nexus-f9bgu.8); ten seconds is slack, not a target.
STOP_BOUND_S = 10.0
_SHUTDOWN_EVENTS = ("shutdown_signal", "service_stopped")
_NEW_CHANGESETS_RE = re.compile(r"\bnew_changesets=(\d+)")


def read_log(log: Path) -> str:
    return log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""


def check_shutdown_log(text: str) -> None:
    """The engine's own account of a clean stop: it saw the signal and ran its stop path to the end."""
    missing = [ev for ev in _SHUTDOWN_EVENTS if not re.search(rf"\bevent={ev}\b", text)]
    if missing:
        raise SmokeError(
            f"the engine log lacks event={', event='.join(missing)}: the stop did not run the engine's own "
            f"shutdown path; log tail:\n{text[-1500:]}"
        )


_ORT_NATIVE_RE = re.compile(r'\bevent=ort_native_dir source=(?:extracted|reused) dir="[^"]+"')
_ORT_NATIVE_FAILED = ("event=ort_native_dir_unavailable", "event=ort_native_dir_failed", "event=ort_native_dir_untrusted")


def check_ort_native_log(text: str) -> None:
    """nexus-8ool4: the engine loaded ONNX Runtime from the shared per-version directory.

    ``OrtNativeDir`` logs ``event=ort_native_dir source=extracted|reused dir="..."`` once the property is
    set; its unavailable/failed/untrusted events mean ORT fell back to unpacking into the temp directory,
    which is the leak this guards against. Runs at the engine tag cut, on the native binary and Windows."""
    bad = [ev for ev in _ORT_NATIVE_FAILED if ev in text]
    if bad:
        raise SmokeError(f"the engine log carries {', '.join(bad)}: ONNX Runtime fell back to the temp directory; log tail:\n{text[-1500:]}")
    if _ORT_NATIVE_RE.search(text) is None:
        raise SmokeError(
            "the engine log lacks event=ort_native_dir source=extracted|reused dir=\"...\": the engine did not "
            f"load ONNX Runtime from its shared directory; log tail:\n{text[-1500:]}"
        )


def check_reboot_log(text: str, expected_new: int = 0) -> None:
    """A second boot of an already-migrated database applies nothing new, except *expected_new* changesets: the
    ones the first boot left pending as designed (``FRESH_BOOT_PENDING``) and the journal shows applied since."""
    match = _NEW_CHANGESETS_RE.search(text)
    if match is None:
        raise SmokeError(
            "the second boot's log carries no new_changesets=<n> (schema_migration_complete): the check "
            f"cannot tell whether the migration was clean; log tail:\n{text[-1500:]}"
        )
    if int(match.group(1)) != expected_new:
        raise SmokeError(f"the second boot applied {match.group(1)} new changesets, {expected_new} expected (the first "
                         "boot's designed deferrals the journal now holds): the first stop left the migration unfinished")


def assert_serving_stop(
    proc: Proc, log: Path, emit: Callable[[str], None], *,
    bound_s: float = STOP_BOUND_S, clock: Callable[[], float] = time.monotonic,
) -> float:
    """CTRL_BREAK a serving engine and assert the stop (Windows). Returns the seconds it took.

    Exit code 149, inside *bound_s*, with the shutdown events in the log. A session that cannot
    deliver the signal is a failure, not a warning (nexus-f9bgu.30): a leg that passes through a
    hard kill proves nothing about the stop."""
    t0 = clock()
    try:
        proc.interrupt()
    except OSError as exc:
        proc.kill()
        proc.wait(10)
        raise SmokeError(
            f"CTRL_BREAK could not be delivered ({exc}): this session has no console. The Windows stop is "
            "asserted, not skipped; run the smoke in a session that has one (an interactive or ssh session, "
            "not a Windows service)."
        ) from exc
    rc = proc.wait(bound_s)
    if rc is None:
        proc.kill()
        proc.wait(10)
        raise SmokeError(f"the engine did not exit within {bound_s:.0f}s of CTRL_BREAK; stopped hard. log tail:\n{_tail(log, 1500)}")
    elapsed = clock() - t0
    if rc != WINDOWS_STOP_EXIT_CODE:
        raise SmokeError(f"the engine exited with code {rc} on CTRL_BREAK, expected {WINDOWS_STOP_EXIT_CODE}; log tail:\n{_tail(log, 1500)}")
    if elapsed > bound_s:
        raise SmokeError(f"the engine took {elapsed:.1f}s to stop, the bound is {bound_s:.0f}s")
    check_shutdown_log(read_log(log))
    emit(f"SMOKE stop: CTRL_BREAK, exit code {rc} in {elapsed:.2f}s, shutdown_signal and service_stopped logged")
    return elapsed


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def run(
    *,
    engine_archive: Path,
    pg_archive: Path,
    model_root: Path,
    changelog_dir: Path,
    workdir: Path | None,
    platform: sm.Platform,
    runner: sm.Runner,
    launcher: Launcher,
    http: Http,
    base_env: Mapping[str, str],
    emit: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
    ports: tuple[int, int] | None = None,
    keep: bool = False,
    health_timeout_s: int = 120,
    completion_timeout_s: int = COMPLETION_WAIT_S,
    boot_floor_timeout_s: int = BOOT_FLOOR_WAIT_S,
    fresh_boot_pending: Mapping[str, str] = FRESH_BOOT_PENDING,
) -> None:
    declared = changeset_ids(changelog_dir)
    for name in MODEL_PINS:
        if not (model_root / MODEL_SUBDIR / name).is_file():
            raise SmokeError(f"{model_root / MODEL_SUBDIR / name} is missing: provision it first (--ensure-model)")
    if workdir is not None:
        workdir.mkdir(parents=True, exist_ok=True)
    work = sm.make_workdir(workdir, platform)
    proc: Proc | None = None
    pg_started = False
    pg_bin: Path | None = None
    pg_env: dict[str, str] = {}
    data = work / "pgdata"
    ctl_out = work / "pg_ctl.out"
    exe = platform.exe
    try:
        engine_exe = extract_engine(engine_archive, work / "engine")
        emit(f"SMOKE engine: extracted {engine_archive.name}: {', '.join(sorted(p.name for p in engine_exe.parent.iterdir()))}")
        pg_root = sm.materialise(pg_archive, archive=True, dest=work / "pg")
        pg_bin = pg_root / "bin"
        pg_env = sm.scrubbed_env(pg_bin, platform, base_env)
        # The engine's port is chosen once PostgreSQL holds its own: two free_port() calls in a row can
        # return the same number, and on 2026-10-15 the engine died at startup with "Address already in
        # use" (run 38682323262) with nothing to tell that case from another process taking the port.
        pg_port = ports[0] if ports else sm.free_port()
        user = getpass.getuser()

        def tool(name: str) -> str:
            return str(pg_bin / f"{name}{exe}")  # type: ignore[operator]

        rc, out = runner.capture(
            [tool("initdb"), "--no-locale", "-E", "UTF8", "-A", "trust", "-U", user, "-D", str(data)], env=pg_env
        )
        if rc != 0:
            raise SmokeError(f"initdb failed ({rc}): {out.strip()}")
        rc = runner.to_file(
            [tool("pg_ctl"), "-D", str(data), "-l", str(work / "postgres.log"), "-w", "-t", "60",
             "-o", f"-p {pg_port} -c listen_addresses=127.0.0.1", "start"],
            env=pg_env, out=ctl_out,
        )
        if rc != 0:
            # The work directory is removed on the way out and the runner empties RUNNER_TEMP, so a
            # path is no evidence: print what PostgreSQL and pg_ctl said (run 46231411150 had only the path).
            raise SmokeError(
                f"pg_ctl start failed ({rc}) on port {pg_port}; postgres.log tail:\n{_tail(work / 'postgres.log', 2000)}"
                f"\npg_ctl output:\n{_tail(ctl_out, 1000)}"
            )
        pg_started = True
        rc, out = runner.capture(
            [tool("createdb"), "-h", "127.0.0.1", "-p", str(pg_port), "-U", user, DB_NAME], env=pg_env
        )
        if rc != 0:
            raise SmokeError(f"createdb failed ({rc}): {out.strip()}")
        emit(f"SMOKE postgres: up on 127.0.0.1:{pg_port}, database {DB_NAME}")
        svc_port = ports[1] if ports else sm.free_port()
        emit(f"SMOKE engine port: 127.0.0.1:{svc_port}")

        env = engine_env(
            engine_dir=engine_exe.parent, platform=platform, base=base_env,
            db_url=f"jdbc:postgresql://127.0.0.1:{pg_port}/{DB_NAME}", db_user=user, port=svc_port, model_root=model_root,
            ort_native_root=work / "ort_native",
        )
        log = work / "engine.log"
        proc = launcher.start([str(engine_exe), "-Duser.timezone=UTC"], env, log)
        base = f"http://127.0.0.1:{svc_port}"
        auth = {"Authorization": f"Bearer {TOKEN}"}
        t0 = time.monotonic()
        wait_healthy(http, base, proc, log, timeout_s=health_timeout_s, sleep=sleep, emit=emit)
        emit(f"SMOKE health: ok (migration included) after {time.monotonic() - t0:.1f}s")

        def read_applied() -> set[str]:
            rc, out = runner.capture(
                [tool("psql"), "-h", "127.0.0.1", "-p", str(pg_port), "-U", user, "-d", DB_NAME, "-At", "-c",
                 "SELECT DISTINCT id FROM public.databasechangelog"], env=pg_env,
            )
            if rc != 0:
                raise SmokeError(f"reading public.databasechangelog failed ({rc}): {out.strip()}")
            return {line.strip() for line in out.splitlines() if line.strip()}

        applied = read_applied()
        emit(f"SMOKE migration: {check_applied(applied, declared, fresh_boot_pending)}")

        status, text = http.get(f"{base}/version", auth)
        if status != 200:
            raise SmokeError(f"/version returned {status}: {text[:200]!r}")
        emit(f"SMOKE version: {check_version(text, len(applied))}")

        t_floor = time.monotonic()
        polls = wait_boot_floor(http, base, auth, log, timeout_s=boot_floor_timeout_s, sleep=sleep)
        emit(f"SMOKE boot floor: held after {time.monotonic() - t_floor:.1f}s ({polls} poll(s) at 1s; "
             f"{time.monotonic() - t0:.1f}s after the engine started)")

        status, text = http.post_json(f"{base}/v1/vectors/embed", auth, {"model": EMBED_MODEL, "texts": [EMBED_TEXT]})
        if status != 200:
            raise SmokeError(f"/v1/vectors/embed returned {status}: {text[:300]!r}; log tail:\n{_tail(log, 1500)}")
        emit(f"SMOKE embed: {check_embedding(text)}-dimensional bge vector (DJL tokenizers JNI + ONNX Runtime JNI ran)")
        check_ort_native_log(read_log(log))
        emit("SMOKE ort native: ONNX Runtime loaded from the shared per-version directory (event=ort_native_dir)")
        wait_completion(http, base, auth, log, timeout_s=completion_timeout_s, sleep=sleep)
        emit("SMOKE completion: /v1/status reports rdr229_completion and the log has no start failure (nexus-clfse.4)")

        if platform.windows:
            rc, listing = runner.capture(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 f"(Get-Process -Id {proc.pid}).Modules | ForEach-Object {{ $_.FileName }}"],
                env=pg_env,
            )
            if rc != 0:
                raise SmokeError(f"module listing failed ({rc}): {listing.strip()}")
            emit(f"SMOKE runtime modules: {check_engine_modules(listing.splitlines(), engine_exe.parent)}, all from the engine directory")

            # The stop is part of the leg (nexus-f9bgu.30): stop the serving engine, then boot the
            # same database again and stop that too.
            assert_serving_stop(proc, log, emit)
            log2 = work / "engine-reboot.log"
            proc = launcher.start([str(engine_exe), "-Duser.timezone=UTC"], env, log2)
            t0 = time.monotonic()
            wait_healthy(http, base, proc, log2, timeout_s=health_timeout_s, sleep=sleep, emit=emit)
            status, text = http.get(f"{base}/version", auth)
            if status != 200:
                raise SmokeError(f"/version returned {status} after the reboot: {text[:200]!r}")
            applied_after = read_applied()
            newly = applied_after - applied
            if not newly <= set(fresh_boot_pending) or not applied <= applied_after:
                raise SmokeError(f"the second boot changed the journal beyond the designed deferrals: "
                                 f"new {sorted(newly)}, lost {sorted(applied - applied_after)}")
            emit(f"SMOKE reboot: healthy after {time.monotonic() - t0:.1f}s, "
                 f"{check_applied(applied_after, declared, fresh_boot_pending)}, {check_version(text, len(applied_after))}")
            assert_serving_stop(proc, log2, emit)
            check_reboot_log(read_log(log2), len(newly))
            emit(f"SMOKE reboot: second boot applied {len(newly)} new changesets"
                 + (f" ({', '.join(sorted(newly))}, deferred by design)" if newly else ""))
    finally:
        if proc is not None:
            stop_engine(proc, platform, emit)
        if pg_started and pg_bin is not None:
            rc = runner.to_file(
                [str(pg_bin / f"pg_ctl{exe}"), "-D", str(data), "-m", "fast", "-w", "-t", "60", "stop"],
                env=pg_env, out=ctl_out,
            )
            if rc != 0:
                emit(f"SMOKE WARNING: pg_ctl stop exited {rc}")
        if not keep:
            shutil.rmtree(work, ignore_errors=True)
    emit("SMOKE postgres: stopped")
    emit("SMOKE PASSED")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--engine-archive", type=Path, required=True)
    p.add_argument("--pg-archive", type=Path, required=True)
    p.add_argument("--model-root", type=Path, help="default: ~/.cache/nexus/onnx_models, the provisioner's own")
    p.add_argument("--changelog-dir", type=Path, default=DEFAULT_CHANGELOG)
    p.add_argument("--workdir", type=Path)
    p.add_argument("--keep", action="store_true")
    p.add_argument("--health-timeout", type=int, default=120)
    p.add_argument("--completion-timeout", type=int, default=COMPLETION_WAIT_S)
    p.add_argument("--boot-floor-timeout", type=int, default=BOOT_FLOOR_WAIT_S)
    p.add_argument("--no-model-download", action="store_true", help="fail instead of fetching a missing model")
    args = p.parse_args(argv)
    model_root = args.model_root or (Path.home() / ".cache" / "nexus" / "onnx_models")
    try:
        if not args.no_model_download:
            ensure_model(
                model_root, fetch=fetch_url,
                repo=os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO),
            )
        run(
            engine_archive=args.engine_archive, pg_archive=args.pg_archive, model_root=model_root,
            changelog_dir=args.changelog_dir, workdir=args.workdir, platform=sm.Platform.current(),
            runner=sm.Runner(), launcher=ProcessLauncher(), http=UrllibHttp(), base_env=os.environ,
            keep=args.keep, health_timeout_s=args.health_timeout,
            completion_timeout_s=args.completion_timeout, boot_floor_timeout_s=args.boot_floor_timeout,
        )
    except SmokeError as exc:
        print(f"SMOKE FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
