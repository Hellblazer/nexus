# SPDX-License-Identifier: AGPL-3.0-or-later
"""Atomic temp-then-replace writes in pg_provision survive a transient Windows lock.

Windows flake run 46740296752: ``os.replace`` of the credentials temp file failed
with ``PermissionError [WinError 5]`` for a moment (a scanner holding the file
just written). Every such write retries a bounded number of times on Windows,
then raises the original error; POSIX is one bare call. The platform is injected
through ``replace_guard._is_windows``, so the Windows arm runs on any host.

The retrying primitive lives in ``pg_managed_conf`` (nexus-3rc7t.3), so ``os``
and ``time`` are faked there; every write site is still driven through
``pg_provision``.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from nexus.daemon import replace_guard
from nexus.db import pg_managed_conf as pgm
from nexus.db import pg_provision as pgp
from tests._module_seam import setattr_in

_WIN = "win32"


def _winerror_5() -> PermissionError:
    return PermissionError(13, "Access is denied", None, 5)


class _Flaky:
    """An ``os.replace`` that fails *failures* times (None: always) and then works."""

    def __init__(self, failures: int | None) -> None:
        self.failures = failures
        self.calls = 0
        self.errors: list[PermissionError] = []

    def __call__(self, src, dst) -> None:
        import os  # noqa: PLC0415 - the real one, not the module proxy under test

        self.calls += 1
        if self.failures is None or self.calls <= self.failures:
            err = _winerror_5()
            self.errors.append(err)
            raise err
        os.replace(src, dst)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    log: list[float] = []
    setattr_in(monkeypatch, pgm, "time.sleep", log.append)
    return log


def _as_windows(monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    monkeypatch.setattr(replace_guard, "_is_windows", lambda platform: windows)


def _creds(tmp_path: Path) -> Path:
    path = tmp_path / "pg_credentials"
    path.write_text("PG_DATA=/x/postgres\nPG_PORT=15999\nNX_DB_PASS=svcpw\n")
    path.chmod(0o600)
    return path


def _debris(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("."))


def test_windows_two_winerror_5_then_success_writes_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float],
) -> None:
    _as_windows(monkeypatch, True)
    flaky = _Flaky(2)
    setattr_in(monkeypatch, pgm, "os.replace", flaky)
    creds_path = _creds(tmp_path)

    pgp._persist_service_token(creds_path, "tok-cafe")

    assert flaky.calls == 3  # non-vacuity: it really retried
    assert sleeps == list(replace_guard.RETRY_DELAYS_S[:2])
    creds = pgp._read_credentials(creds_path)
    assert creds["NX_SERVICE_TOKEN"] == "tok-cafe"
    assert creds["NX_DB_PASS"] == "svcpw"
    assert _debris(tmp_path) == []


def test_windows_gives_up_after_five_tries_with_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float],
) -> None:
    _as_windows(monkeypatch, True)
    flaky = _Flaky(None)
    setattr_in(monkeypatch, pgm, "os.replace", flaky)
    creds_path = _creds(tmp_path)
    before = creds_path.read_text()

    with pytest.raises(PermissionError) as err:
        pgp._persist_service_token(creds_path, "tok-cafe")

    assert err.value is flaky.errors[-1]  # the original error, not a wrapper
    assert not isinstance(err.value, replace_guard.ReplaceBlockedError)
    assert flaky.calls == len(replace_guard.RETRY_DELAYS_S) + 1
    assert sleeps == list(replace_guard.RETRY_DELAYS_S)
    assert creds_path.read_text() == before  # the old file is untouched
    assert _debris(tmp_path) == []  # the temp file is cleaned up


def test_posix_is_one_bare_call_and_never_sleeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float],
) -> None:
    _as_windows(monkeypatch, False)
    flaky = _Flaky(None)
    setattr_in(monkeypatch, pgm, "os.replace", flaky)
    creds_path = _creds(tmp_path)

    with pytest.raises(PermissionError) as err:
        pgp._persist_service_token(creds_path, "tok-cafe")

    assert err.value is flaky.errors[0]
    assert flaky.calls == 1 and sleeps == []


def test_a_windows_error_that_is_not_a_lock_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float],
) -> None:
    _as_windows(monkeypatch, True)
    calls: list[int] = []

    def gone(src, dst):
        calls.append(1)
        raise FileNotFoundError("gone")

    setattr_in(monkeypatch, pgm, "os.replace", gone)
    with pytest.raises(FileNotFoundError):
        pgp._persist_service_token(_creds(tmp_path), "tok-cafe")
    assert calls == [1] and sleeps == []


@pytest.mark.parametrize("site", ["write_credentials", "diag", "secret_file", "hba", "conf"])
def test_every_atomic_write_in_the_module_retries(
    site: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float],
) -> None:
    _as_windows(monkeypatch, True)
    flaky = _Flaky(2)
    setattr_in(monkeypatch, pgm, "os.replace", flaky)
    if site == "write_credentials":
        target = tmp_path / "pg_credentials"
        pgp._write_credentials(target, tmp_path / "postgres", 15999, "a", "s", "t", "d")
        assert pgp._read_credentials(target)["NX_SERVICE_TOKEN"] == "t"
    elif site == "diag":
        target = _creds(tmp_path)
        pgp._persist_diag_credentials(target, "diagpw")
        assert pgp._read_credentials(target)["NX_DB_DIAG_PASS"] == "diagpw"
    elif site == "secret_file":
        target = tmp_path / "secret"
        pgp._write_secret_file(target, "hush\n")
        assert target.read_text() == "hush\n"
    elif site == "conf":
        target = tmp_path / "postgresql.conf"
        target.write_text("old\n")
        pgp._replace_conf(target, "new\n")
        assert target.read_text() == "new\n"
    else:
        target = tmp_path / "pg_hba.conf"
        target.write_bytes(b"old\n")
        pgp._replace_hba(target, b"new\n")
        assert target.read_bytes() == b"new\n"
    assert flaky.calls == 3 and len(sleeps) == 2
    assert _debris(tmp_path) == []


def test_replace_with_retry_default_delays_follow_the_module_global(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []
    monkeypatch.setattr(replace_guard, "RETRY_DELAYS_S", (0.5,))

    def replace(src, dst):
        raise _winerror_5()

    with pytest.raises(replace_guard.ReplaceBlockedError):
        replace_guard.replace_with_retry(
            "a", "b", platform=_WIN, sleep=slept.append, replace=replace,
        )
    assert slept == [0.5]


def test_replace_with_retry_honours_delays_and_raise_original() -> None:
    slept: list[float] = []
    calls: list[int] = []

    def replace(src, dst):
        calls.append(1)
        raise _winerror_5()

    with pytest.raises(PermissionError) as err:
        replace_guard.replace_with_retry(
            "a", "b", platform=_WIN, sleep=slept.append, replace=replace,
            delays=(0.01, 0.02), raise_original=True,
        )
    assert not isinstance(err.value, replace_guard.ReplaceBlockedError)
    assert len(calls) == 3 and slept == [0.01, 0.02]
