# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL bundle between admission and finalize (nexus-3rc7t.9).

``--finalize`` is what ends the upgrade: until then the extracted 19 tree and the 19 recovery pair stay as the job
admitted them, while PostgreSQL goes on starting from them. Real archives and real trees here; which entries ask the
fence at all is the table in ``test_pg_major_fence.py``.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from nexus.daemon import binary_install, pg_bundle_refresh
from nexus.daemon.pg_bundle_source import bundle_source
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from tests.db._pg_major_fakes import job_lock

_TAG = "engine-service-v9.9.9"


class _Quiesce:
    """Counts the stops; *on_enter* is what happens elsewhere while this run stops the stack."""

    def __init__(self, on_enter: Callable[[], object] = lambda: None) -> None:
        self.entered = 0
        self._on_enter = on_enter

    def __enter__(self) -> None:
        self.entered += 1
        self._on_enter()

    def __exit__(self, *_exc: object) -> None:
        return None


class Install:
    """A config directory holding the tree made from ``old`` and, as its recovery pair, ``old`` itself."""

    def __init__(self, tmp_path: Path, make: Callable[..., Path]) -> None:
        self.cfg = tmp_path / "cfg"
        self.tree = self.cfg / "pg-bundle"
        (tmp_path / "old").mkdir()
        (tmp_path / "new").mkdir()
        self.old = make(tmp_path / "old", variant="admitted")
        self.new = make(tmp_path / "new", variant="newer")
        self.digest = hashlib.sha256(self.old.read_bytes()).hexdigest()
        pg_bundle.extract_bundle(self.old, self.tree)
        self.dest = binary_install.pg_bundle_dest(self.cfg)
        self.dest.parent.mkdir(exist_ok=True)
        shutil.copy(self.old, self.dest)
        self.receipt = self.dest.parent / "nexus-pg.meta.json"
        self.receipt.write_text(json.dumps({"asset": self.dest.name, "sha256": self.digest}), encoding="utf-8")
        data = self.cfg / "postgres"
        data.mkdir()
        (data / "PG_VERSION").write_text("19\n", encoding="ascii")
        (self.cfg / "pg_credentials").write_text(f"PG_DATA={data}\n", encoding="utf-8")

    def record(self, phase: Phase, *, at: Path | None = None) -> None:
        """Leave the upgrade record at *phase*, driven through the real API beside this install and copied in."""
        side = (at or self.cfg.parent) / "side"
        data, tree = side / "postgres", side / "pg-bundle"
        for path, major in ((data, 17), (tree, 17)):
            path.mkdir(parents=True)
            (path / "PG_VERSION").write_text(f"{major}\n", encoding="ascii")
        st.begin(
            side, system_identifier="1", source_major=17, target_major=19, source_tree_digest="a" * 64,
            data_path=data, tree_path=tree, data_checksums=False, source_vector_version="0.8.7",
        )
        with job_lock(side):
            for step in st.PHASE_ORDER[1:st.PHASE_ORDER.index(phase) + 1]:
                if step is Phase.STAGED:
                    for path in (side / "postgres.next", side / "pg-bundle.next"):
                        path.mkdir()
                        (path / "PG_VERSION").write_text("19\n", encoding="ascii")
                if step is Phase.SWAPPING:
                    st.record_smoke(side, omitted_groups=(), target_system_identifier="2")
                if step is Phase.SWAPPED:
                    for rename in st.forward_renames(st.read_state(side)):
                        os.rename(rename.source, rename.target)
                st.advance(side, step, target_archive_digest=self.digest)
        st.state_path(self.cfg).parent.mkdir(exist_ok=True)
        shutil.copy(st.state_path(side), st.state_path(self.cfg))

    def snapshot(self) -> dict[str, bytes]:
        files = [*self.tree.rglob("*"), self.dest, self.receipt]
        return {str(p.relative_to(self.cfg)): p.read_bytes() for p in files if p.is_file()}

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.cfg.glob("pg-bundle.*"))


@pytest.fixture
def install(tmp_path: Path, make_pg_bundle_txz, monkeypatch: pytest.MonkeyPatch) -> Install:
    monkeypatch.delenv("NEXUS_PG_BIN", raising=False)
    monkeypatch.delenv(pg_bundle.BUNDLE_ENV, raising=False)
    # The stub pg_ctl prints no version; both trees are PostgreSQL 19, so only the fence stands in a swap's way.
    monkeypatch.setattr(pg_bundle, "bundle_major", lambda *_a, **_kw: 19)
    return Install(tmp_path, make_pg_bundle_txz)


FROZEN = (Phase.ADMITTED, Phase.RETAINED)


@pytest.mark.parametrize("phase", FROZEN, ids=str)
def test_a_different_archive_is_not_swapped_in(install: Install, phase: Phase) -> None:
    install.record(phase)
    before, quiesce = install.snapshot(), _Quiesce()

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.extract_bundle(install.new, install.tree, quiesce=quiesce)

    assert (install.snapshot(), quiesce.entered, install.leftovers()) == (before, 0, [])


@pytest.mark.parametrize("phase", FROZEN, ids=str)
def test_the_admitted_archive_is_still_taken_as_in_place(install: Install, phase: Phase) -> None:
    """``nx init`` on a retained install goes this way: the same bytes change nothing."""
    install.record(phase)
    before, quiesce = install.snapshot(), _Quiesce()

    bins = pg_bundle.extract_bundle(install.old, install.tree, quiesce=quiesce)

    assert (bins, install.snapshot(), quiesce.entered) == (pg_bundle.bundle_bin_dir(install.tree), before, 0)


def test_a_lost_tree_is_restored_from_the_admitted_archive_only(install: Install) -> None:
    install.record(Phase.RETAINED)
    shutil.rmtree(install.tree)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.extract_bundle(install.new, install.tree)
    assert not install.tree.exists()

    pg_bundle.extract_bundle(install.old, install.tree)
    assert (install.tree / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8") == "admitted\n"


def test_an_upgrade_that_finishes_while_a_swap_waits_still_refuses_it(install: Install) -> None:
    """The early check passes before the job ran; the check under the fence is the one that counts."""
    before = install.snapshot()
    quiesce = _Quiesce(on_enter=lambda: install.record(Phase.RETAINED))

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.extract_bundle(install.new, install.tree, quiesce=quiesce)

    assert (quiesce.entered, install.snapshot(), install.leftovers()) == (1, before, [])


def test_an_upgrade_that_finishes_while_a_lost_tree_is_restored_still_refuses_it(
    install: Install, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same, for the tree that is gone: it is staged before the spawn lock is taken, and no service is stopped."""
    shutil.rmtree(install.tree)
    stage = pg_bundle._stage  # noqa: SLF001 - the step between the early check and the lock
    staged: list[Path] = []

    def then_finish(*args: object) -> Path:
        staged.append(stage(*args))
        install.record(Phase.RETAINED)
        return staged[-1]

    monkeypatch.setattr(pg_bundle, "_stage", then_finish)

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.extract_bundle(install.new, install.tree)

    assert len(staged) == 1 and not install.tree.exists()


def _unproven(install: Install) -> Path:
    """A swapped-in tree nothing has started on yet, with the one it displaced beside it."""
    flag = install.tree / pg_bundle._UNPROVEN_FLAG  # noqa: SLF001
    shutil.copytree(install.tree, install.cfg / "pg-bundle.replaced")
    flag.write_text("", encoding="utf-8")
    return flag


def test_an_unproven_swap_of_a_frozen_bundle_is_refused_before_anything_is_stopped(install: Install) -> None:
    flag = _unproven(install)
    install.record(Phase.RETAINED)
    quiesce = _Quiesce()

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.settle_unproven_swap(install.tree, quiesce=quiesce)

    assert (quiesce.entered, flag.is_file(), install.leftovers()) == (0, True, ["pg-bundle.replaced"])


def test_an_upgrade_that_finishes_while_a_settle_stops_the_stack_still_refuses_it(install: Install) -> None:
    """Settling keeps the tree and drops the displaced one; under an admitted upgrade it may do neither."""
    flag = _unproven(install)
    quiesce = _Quiesce(on_enter=lambda: install.record(Phase.RETAINED))

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle.settle_unproven_swap(install.tree, quiesce=quiesce)

    assert (quiesce.entered, flag.is_file(), install.leftovers()) == (1, True, ["pg-bundle.replaced"])


@pytest.mark.parametrize("phase", FROZEN, ids=str)
def test_the_recovery_pair_takes_no_other_archive(install: Install, phase: Phase) -> None:
    install.record(phase)
    before = install.snapshot()
    new_digest = hashlib.sha256(install.new.read_bytes()).hexdigest()

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle_refresh.place_verified_archive(
            install.cfg, install.new, install.dest, {"asset": install.dest.name, "sha256": new_digest},
        )
    assert install.snapshot() == before
    assert not (install.dest.parent / "pg-pending").exists()

    provenance = {"asset": install.dest.name, "sha256": install.digest}
    assert pg_bundle_refresh.place_verified_archive(install.cfg, install.old, install.dest, provenance) == install.dest
    assert install.dest.read_bytes() == install.old.read_bytes()


def test_a_claimed_digest_does_not_open_the_recovery_pair(install: Install) -> None:
    """The archive's own bytes decide, not what its provenance says of them."""
    install.record(Phase.RETAINED)
    before = install.snapshot()

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle_refresh.place_verified_archive(
            install.cfg, install.new, install.dest, {"asset": install.dest.name, "sha256": install.digest},
        )
    assert install.snapshot() == before


def _refreshable(install: Install, monkeypatch: pytest.MonkeyPatch, *, receipt_tag: str) -> None:
    """A local install whose recovery receipt says the tree came from *receipt_tag*, with any download a failure."""
    asset = bundle_source(install.cfg, _TAG).asset
    install.receipt.write_text(json.dumps({
        "asset": install.dest.name, "sha256": install.digest, "tag": receipt_tag,
        "source_url": f"https://example.invalid/{receipt_tag}/{asset}",
    }), encoding="utf-8")
    monkeypatch.setattr(pg_bundle_refresh, "refresh_applicable", lambda _cfg: True)
    monkeypatch.setattr(pg_bundle_refresh, "fetch_pg_bundle", lambda *_a, **_kw: pytest.fail("downloaded"))


@pytest.mark.parametrize("receipt_tag", [_TAG, "engine-service-v9.9.8"], ids=["tag-takes-this-tree", "tag-takes-another"])
def test_a_refresh_downloads_nothing_and_speaks_only_when_there_is_something_to_take(
    install: Install, monkeypatch: pytest.MonkeyPatch, receipt_tag: str,
) -> None:
    install.record(Phase.RETAINED)
    _refreshable(install, monkeypatch, receipt_tag=receipt_tag)
    before = install.snapshot()

    prep = pg_bundle_refresh.prepare_refresh(_TAG, install.cfg)

    assert prep.done is not None
    assert ("upgrade is not finalized" in (prep.done.problem or "")) is (receipt_tag != _TAG)
    assert install.snapshot() == before


def test_an_engine_change_installs_the_engine_and_leaves_the_bundle(
    install: Install, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retention lasts until the user finalizes: an engine upgrade must not wait for that."""
    install.record(Phase.RETAINED)
    _refreshable(install, monkeypatch, receipt_tag="engine-service-v9.9.8")
    monkeypatch.setattr(pg_bundle_refresh, "_hold_reason", lambda *_a: None)
    before, installed = install.snapshot(), []

    done = pg_bundle_refresh.refresh_bundle_alongside_engine(
        _TAG, install.cfg, lambda _guard: installed.append("engine"),
    )

    assert installed == ["engine"]
    assert "upgrade is not finalized" in done.problem
    assert install.snapshot() == before


def test_install_binary_is_refused_a_new_bundle_as_a_swap_refusal(
    install: Install, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``install-binary`` prints a ``PgBundleSwapRefused`` as it stands and exits 2."""
    install.record(Phase.RETAINED)
    before = install.snapshot()
    digest = hashlib.sha256(install.new.read_bytes()).hexdigest()
    monkeypatch.setattr(
        binary_install, "_fetch_verified",
        lambda *_a, **_kw: (install.new, digest, "https://example.invalid/asset"),
    )

    with pytest.raises(pg_bundle.PgBundleSwapRefused, match="upgrade is not finalized"):
        pg_bundle_refresh.install_and_extract_pg_bundle(_TAG, install.cfg, installed_by="test", quiesce=_Quiesce())

    assert install.snapshot() == before


def test_after_finalize_a_swap_runs_again(install: Install, tmp_path: Path) -> None:
    install.record(Phase.RETAINED)
    record = st.read_state(install.cfg)
    st.begin_finalize(install.cfg)
    for path in (record.data_retained_path, record.tree_retained_path):
        shutil.rmtree(path)
    st.advance(install.cfg, Phase.FINALIZED)
    quiesce = _Quiesce()

    pg_bundle.extract_bundle(install.new, install.tree, quiesce=quiesce)

    assert quiesce.entered == 1
    assert (install.tree / "bundle" / "share" / "VARIANT").read_text(encoding="utf-8") == "newer\n"
