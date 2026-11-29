# SPDX-License-Identifier: AGPL-3.0-or-later
"""The console health panel's Storage card (nexus-6np86): the disk-headroom rows ``nx doctor`` shows, on their own card.

The doctor sweep and the console panel read one engine route (``GET /v1/admin/storage``) once: the collector pulls the
``Storage`` rows out of the sweep it already ran, so the card cannot disagree with the doctor. The sweep and the aspect
queue are replaced here, so the test needs no engine: it pins the card's contract, not the sweep.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nexus.console.app import create_app
from nexus.health import HealthResult
from nexus.storage_health import LABEL, LABEL_DATABASES, LABEL_FREE, LABEL_WAL


@pytest.fixture()
def panel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr("nexus.console.routes.health._collect_aspect_queue_data", lambda: {"present": False})

    def render(rows: list[HealthResult]) -> str:
        monkeypatch.setattr("nexus.health.run_health_checks", lambda *a, **kw: (rows, True))
        resp = TestClient(create_app()).get("/health/refresh")
        assert resp.status_code == 200
        return resp.text

    return render


def _card(html: str) -> str:
    """The Storage card's markup: from its header to the end of its article."""
    start = html.index("<header>Storage</header>")
    return html[start:html.index("</article>", start)]


def test_the_three_doctor_rows_are_on_the_card_with_their_figures(panel) -> None:
    html = panel([
        HealthResult(label="Other row", ok=True, detail="not on the card"),
        HealthResult(label=LABEL_DATABASES, ok=True, detail="2 databases, 12.0 GiB in all"),
        HealthResult(label=LABEL_WAL, ok=True, detail="48.0 MiB in 3 segments"),
        HealthResult(label=LABEL_FREE, ok=True, detail="40.0 GiB usable of 100.0 GiB (40.0% free) on /d"),
    ])
    card = _card(html)
    assert "2 databases, 12.0 GiB in all" in card
    assert "48.0 MiB in 3 segments" in card
    assert "40.0 GiB usable of 100.0 GiB (40.0% free) on /d" in card
    assert "not on the card" not in card
    assert 'class="health-card ok"' in html[html.rindex("<article", 0, html.index("<header>Storage</header>")):]


def test_a_low_headroom_warning_marks_the_card_warn(panel) -> None:
    html = panel([
        HealthResult(label=LABEL_DATABASES, ok=True, detail="1 database, 12.0 GiB in all"),
        HealthResult(label=LABEL_FREE, ok=False, warn=True, detail="3.0 GiB usable of 100.0 GiB (3.0% free)"),
    ])
    card = _card(html)
    assert "3.0 GiB usable of 100.0 GiB" in card and "&#x26A0;" in card
    opening = html[html.rindex("<article", 0, html.index("<header>Storage</header>")):html.index("<header>Storage</header>")]
    assert "warn" in opening and "ok" not in opening.replace("health-card", "")


def test_the_single_row_for_a_view_the_engine_cannot_give_is_shown_without_a_warning_or_a_green_check(panel) -> None:
    html = panel([HealthResult(label=LABEL, ok=True, detail="not available on this engine (it predates the storage view)")])
    card = _card(html)
    assert "not available on this engine" in card
    assert "&#x26A0;" not in card
    assert "&#x2713;" not in card, "no figure was read, so no green check"
    assert "&ndash;" in card
    opening = html[html.rindex("<article", 0, html.index("<header>Storage</header>")):html.index("<header>Storage</header>")]
    assert "ok" not in opening.replace("health-card", "") and "warn" not in opening


def test_an_unavailable_figure_among_real_ones_is_neutral_and_the_figures_keep_their_checks(panel) -> None:
    card = _card(panel([
        HealthResult(label=LABEL_DATABASES, ok=True, detail="1 database, 12.0 GiB in all"),
        HealthResult(label=LABEL_WAL, ok=True, detail="not available: WAL size (pg_ls_waldir) needs the pg_monitor role"),
        HealthResult(label=LABEL_FREE, ok=True, detail="not available: NX_PG_DATA_DIR is unset"),
    ]))
    assert card.count("&#x2713;") == 1, "only the row that carries a figure is a check"
    assert card.count("&ndash;") == 2


def test_the_existing_storage_service_health_row_stays_out_of_the_card(panel) -> None:
    """``Storage service health`` (the supervisor probe) starts with "Storage" but is not a disk-headroom row."""
    html = panel([
        HealthResult(label="Storage service health", ok=False, detail="supervisor exited with code 2"),
        HealthResult(label=LABEL_DATABASES, ok=True, detail="1 database, 12.0 GiB in all"),
    ])
    card = _card(html)
    assert "supervisor exited with code 2" not in card
    assert "1 database, 12.0 GiB in all" in card
    assert 'class="health-card ok"' in html[html.rindex("<article", 0, html.index("<header>Storage</header>")):], \
        "the failing probe row must not turn the disk card amber"


def test_a_card_with_no_rows_in_cloud_mode_says_where_the_figures_are(panel, monkeypatch) -> None:
    monkeypatch.setattr("nexus.health.run_health_checks", lambda *a, **kw: ([], False))
    resp = TestClient(create_app()).get("/health/refresh")
    assert "nx doctor --verbose" in _card(resp.text)


def test_no_storage_rows_at_all_shows_a_dash_not_a_clean_card(panel) -> None:
    card = _card(panel([HealthResult(label="Other row", ok=True, detail="x")]))
    assert "not read" in card and "&#x2713;" not in card
