# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a T2 request does with an HTTP error that its one retry after a data-credential re-mint did not cure
(``RefreshableHttpStoreMixin._request``). Kept out of ``_refreshable_client.py``, which is at its size cap."""
from __future__ import annotations

from typing import Any

from nexus.identity.token_header import note_refusal_survived


def after_failed_retry(exc: Any, manager: Any, reminted: bool, base_url: str, tenant: str) -> None:
    """The retry raised *exc* (an ``httpx.HTTPStatusError``). A 401 after a re-mint makes the manager treat the re-mint as
    futile for this (base url, tenant); any 401 that carried an identity token is put to the lease owner, which marks its
    lease (:func:`~nexus.identity.token_header.note_refusal_survived`, nexus-c6t9v.3.10). A first 401 that the re-mint cures
    never gets here."""
    if manager is not None and reminted and exc.response.status_code == 401:
        manager.mark_remint_futile(base_url, tenant)
    note_refusal_survived(exc.response)
