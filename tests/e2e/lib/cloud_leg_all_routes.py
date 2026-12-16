# SPDX-License-Identifier: AGPL-3.0-or-later
"""The refusals of ``cloud_leg.py --all-routes`` (nexus-clfse.1), the local deploy-gate sweep of every ROUTE_MAP route.
Each function answers the refusal text, or ``None``; ``cloud_leg`` raises its own ``Refusal`` with it."""
from __future__ import annotations

from typing import Any

#: The hosts a sweep may drive or be compared against: the loopback engine the gate jar started.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def beside_options(**on: Any) -> str | None:
    """The refusal for an all-routes plan asked for beside a cloud, core-only, ledger or excusing option. *on* maps the
    option's flag to its value; a falsy value means the option was not given."""
    bad = [flag for flag, value in on.items() if value]
    if bad:
        return ("--all-routes is the local candidate sweep (every mapped route, no ledger, no cloud, none excused): "
                f"not with {', '.join(bad)}")
    return None


def not_local(plan: dict[str, Any], *, host: str, what: str) -> str | None:
    """The refusal for an all-routes plan run or compared against a host that is not loopback."""
    if plan.get("all_routes") and host not in LOOPBACK_HOSTS:
        return f"--all-routes is the local candidate sweep: {what} {host!r} is not loopback ({', '.join(sorted(LOOPBACK_HOSTS))})"
    return None


def excused(plan: dict[str, Any], expect_red: Any) -> str | None:
    """The refusal for ``--expect-red`` on an all-routes plan: the sweep has no way to excuse a route."""
    if plan.get("all_routes") and expect_red:
        return "--all-routes drives every mapped route and excuses none: not with --expect-red"
    return None
