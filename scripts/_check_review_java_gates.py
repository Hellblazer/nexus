# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Java gate tests the red-run report names by class, and the file that holds each (RDR-258 Phase 1, nexus-2jomg.2).

The extraction maps a check to a module only for pytest checks. A Java gate reports as its class name, so
``scripts/check_review.py`` reads each header (``// owner``, ``// guards``, ``// class``) from the file named here.
Kept apart from ``check_review.py`` to stay under the source size cap; ``STEP_CHECK_MODULES`` there includes it.
"""
from __future__ import annotations

_ROOT = "service/src/test/java/dev/nexus/service/"

#: Why a class A Java gate is not proposed for a report mode: the pytest class_a mark cannot demote a JUnit test.
JAVA_GATE_WHY = "Java gate: no report mode yet"

#: Class name to repo-relative path, under ``_ROOT``.
JAVA_GATE_MODULES: dict[str, str] = {
    name: f"{_ROOT}{rel}.java" for name, rel in (
        ("RawSqlGateTest", "db/RawSqlGateTest"),
        ("SqlStringLiteralGateTest", "db/SqlStringLiteralGateTest"),
        ("EgressGuardCensusTest", "EgressGuardCensusTest"),
        ("TenantKeyedStateGateTest", "db/TenantKeyedStateGateTest"),
        ("ChunksWriterLastWrittenAtScanTest", "db/ChunksWriterLastWrittenAtScanTest"),
        ("ExtensionBootstrapSiteConformanceTest", "ExtensionBootstrapSiteConformanceTest"),
        ("NoteUriRouteGateTest", "db/NoteUriRouteGateTest"),
        ("DbStartClassificationGateTest", "DbStartClassificationGateTest"),
        ("JooqRecordReflectionFeatureTest", "nativeimage/JooqRecordReflectionFeatureTest"),
        ("ManifestLessCensusSqlIdentityTest", "vectors/ManifestLessCensusSqlIdentityTest"),
        ("ReferenceOnlyWriterAbsentScanTest", "ReferenceOnlyWriterAbsentScanTest"),
        ("TestRoleUniquenessScanTest", "TestRoleUniquenessScanTest"),
    )
}
