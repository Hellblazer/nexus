#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.1; scripts/stage0_checks.py,scripts/push_check_gate.py
# class: A
"""The hand-over from stage 0 to the push gate (nexus-zzbtl.1, the residual of plan-audit round 1).

One push must not run the same light check twice. ``scripts/stage0_checks.py`` runs the light legs of ``scripts/push_check_gate.py``
(file-size, changelog, context-budget, ruff, wire-ledger) first and writes what each did here, one JSON file keyed by the tip commit,
its tree and the remote base it was judged against. The gate reads the file and skips a leg that is green for the same key. The tip
is in the key as well as its tree because the wire ledger reads commit history and the newest tag, not only the tree. A file for
another key, a missing file and an unreadable one hand over nothing: the gate then runs everything, as it did before stage 0 existed.

The file makes the gate skip checks, so it is trusted only from a private place: a directory this user owns that no one else can
write, holding a regular file this user owns that no one else can write. A symlink, another owner or a group- or world-writable
directory or file hands over nothing. The writer makes the directory 0700 and writes through an exclusive, no-follow, randomly named
temp file.

Stdlib only: the gate imports this module, and it must load wherever the gate does.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

VERSION = 2
#: The gate legs stage 0 owns. The gate's other legs (changelog-coverage, cloud-leg, plugin-ledger, pg-cluster and the proofs) stay the gate's.
HANDOVER_LEGS = ("file-size", "changelog", "context-budget", "ruff", "wire-ledger")
#: Files older than this are removed from the directory on a write: one file per pushed tree would otherwise pile up.
KEEP_SECONDS = 3 * 24 * 3600
#: The class-A owed file is kept longer: its entries expire at three days, and the next class-A job of that repository, which may come later,
#: tells each expired push that no report will be made (``scripts/class_a_bg.py``).
KEEP_OWED_SECONDS = 30 * 24 * 3600
#: A temp file older than this is a leftover of a writer that died; a younger one may still be in a live writer's hands.
KEEP_TMP_SECONDS = 3600
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_SHARED_WRITE = 0o022  # group- and world-write


def _mine(st: os.stat_result) -> bool:
    """Owned by the effective user and writable by no one else. Where there is no owner to compare (Windows), only the shape is checked."""
    euid = getattr(os, "geteuid", None)
    if euid is not None and st.st_uid != euid():
        return False
    return euid is None or not st.st_mode & _SHARED_WRITE


def _private_dir(path: Path) -> bool:
    """*path* is a real directory (not a link) this user owns and no one else can write."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and _mine(st)


def _read_private(path: Path | None) -> str | None:
    """The text of *path* when its directory and the file itself are private (see the module docstring), else None."""
    if path is None:
        return None
    path = Path(path)
    if not _private_dir(path.parent):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _mine(st):
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read()
    except (OSError, ValueError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def load(path: Path | None, tree: str, base: str, tip: str) -> dict:
    """The file's content when it is private and for this *tip*, its *tree* and the *base* (all full ids), else ``{}``."""
    text = _read_private(path)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if (not isinstance(data, dict) or data.get("version") != VERSION or data.get("tree") != tree or data.get("base") != base
            or data.get("tip") != tip):
        return {}
    return data if isinstance(data.get("legs"), dict) else {}


def green(path: Path | None, tree: str, base: str, tip: str, names: tuple[str, ...] | None = None) -> dict[str, dict]:
    """The legs that ran green for this key (``ok`` true), with their particulars; *names* narrows them."""
    legs = load(path, tree, base, tip).get("legs", {})
    return {n: v for n, v in legs.items() if isinstance(v, dict) and v.get("ok") is True and (names is None or n in names)}


def checkout_matched(path: Path | None, tree: str, base: str, tip: str) -> bool:
    """Whether, when the file was written, the checkout held nothing beyond the tip and the tip was HEAD. A leg that reads the working
    tree (not the tip's tree) is reusable only then, and only while the checkout is in that state again."""
    data = load(path, tree, base, tip)
    return data.get("clean") is True and data.get("head_is_tip") is True


def _make_private_dir(path: Path) -> bool:
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
    except OSError:
        return False
    return _private_dir(path)


#: The names stage 0 makes in its private directory, and nothing else is pruned (the directory is a temp directory that other tools may
#: also use, and ``--handover FILE`` can name any directory): the hand-over file ``<tree>.json`` (a full 40-hex tree id), the meta-tests job's
#: ``<tree>.<base12>.meta.{log,lock,verdict.json,start.json}``, and a writer's own ``.<name>.<16 hex>.tmp`` leftover.
_OWN_NAME = (r"(?:[0-9a-f]{40}(?:\.json|\.[0-9a-f]{12}\.(?:meta|class-a)\.(?:log|lock|verdict\.json|start\.json))"
             r"|[0-9a-f]{8}\.class-a\.(?:flight\.lock|owed\.lock|owed\.json|latest\.json|seen-i[0-9]+\.json))")
_OWN_FILE = re.compile(_OWN_NAME)
_OWN_TMP = re.compile(rf"\.{_OWN_NAME}\.[0-9a-f]{{16}}\.tmp")


def _prune(directory: Path, keep: Path) -> None:
    now = time.time()
    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode) or Path(entry.path) == keep:
                    continue
                keep_s = KEEP_OWED_SECONDS if entry.name.endswith(".class-a.owed.json") else KEEP_SECONDS
                stale_file = _OWN_FILE.fullmatch(entry.name) is not None and st.st_mtime < now - keep_s
                stale_tmp = _OWN_TMP.fullmatch(entry.name) is not None and st.st_mtime < now - KEEP_TMP_SECONDS
                if stale_file or stale_tmp:
                    os.unlink(entry.path)
            except OSError:
                continue


def read_json(path: Path | None) -> dict:
    """The JSON object in *path* when its directory and the file are private (see the module docstring), else ``{}``."""
    text = _read_private(path)
    try:
        data = json.loads(text) if text is not None else None
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def private_dir(path: Path) -> bool:
    """Make *path* a private directory (0700, this user's) when it is absent; whether it is one now."""
    return _make_private_dir(Path(path))


def write_private_json(path: Path, body: dict) -> bool:
    """Write *body* to *path* atomically into a private directory: an exclusive, no-follow, randomly named temp file, then a rename.
    Stale siblings are removed. Never raises; False when it could not write."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    created = False
    try:
        if not _make_private_dir(path.parent):
            return False
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        created = True
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(body, sort_keys=True))
        os.replace(tmp, path)
        _prune(path.parent, path)
        return True
    except OSError:
        if created:  # only a file this call made: a name another process planted is left where it is
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def write(path: Path, tree: str, base: str, tip: str, legs: dict[str, dict], *, clean: bool, head_is_tip: bool) -> None:
    """Write the file atomically into a private directory; remove stale siblings. Never raises: a hand-over that cannot be written
    costs the gate a rerun, no more."""
    write_private_json(path, {"version": VERSION, "tree": tree, "base": base, "tip": tip, "clean": clean, "head_is_tip": head_is_tip,
                              "written": time.time(), "legs": legs})
