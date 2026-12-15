# SPDX-License-Identifier: AGPL-3.0-or-later
"""The finish pass's progress lines on stderr (nexus-mjmjl), split out of :mod:`nexus.upgrade_finish`.

The pass runs in the root ``nx`` group before the command and can take a minute; these say so first and keep a
heartbeat while it runs. Advisory output only: nothing here raises into CLI startup.
"""
from __future__ import annotations

import time


def announce_finish_pass(seen: str, version: str) -> None:
    """nexus-mjmjl: the finish pass below can stop and start services and
    install an engine before the command itself runs, and it used to do that
    without a word (the user-seat upgrade rehearsal measured 6+ s of silence
    after a 2.5 s engine boot). Say what is happening first, on stderr so a
    command's stdout stays its own. Never raises."""
    try:
        import click  # noqa: PLC0415 — deferred, keeps the module import light

        click.echo(
            f"conexus changed from {seen} to {version}: finishing the switch first (processes still "
            "running the old version are restarted and a local engine is brought to this release's pin; "
            "this can take a minute or two) ...",
            err=True,
        )
    except Exception:  # noqa: BLE001 — advisory output must never break CLI startup
        pass


class FinishHeartbeat:
    """``... still finishing the switch: N s`` on stderr every few seconds,
    from a daemon thread, between :meth:`start` and :meth:`stop`. Never raises."""

    EVERY_S: float = 4.0

    def __init__(self) -> None:
        import threading  # noqa: PLC0415 — stdlib

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started: float | None = None

    def start(self, seen: str, version: str) -> None:
        import threading  # noqa: PLC0415 — stdlib

        announce_finish_pass(seen, version)
        self._started = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="finish-pass-heartbeat", daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(self.EVERY_S):
            echo_err(f"  ... still finishing the switch: {int(time.monotonic() - (self._started or 0))} s")

    def stop(self, *, ok: bool = True) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            took = int(time.monotonic() - (self._started or 0))
            echo_err(f"  finished the switch in {took} s" if ok else f"  the switch stopped after {took} s")


def echo_err(text: str) -> None:
    try:
        import click  # noqa: PLC0415 — deferred

        click.echo(text, err=True)
    except Exception:  # noqa: BLE001 — advisory output must never break CLI startup
        pass
