#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# The outage run: run.sh's research JAR build, then outage.py.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
repo=$(git -C "$here" rev-parse --show-toplevel)
cd "$repo"
baseline="$repo/service/target/nexus-service-1.0-SNAPSHOT.jar"
test -r "$baseline" || { echo "Run scripts/build-gate-jar.sh first" >&2; exit 1; }
: "${RDR268_MCP_PYTHON:?Set the preview MCP interpreter}"
: "${RDR268_INSTALLED_LAUNCHER:?Set the preview Codex launcher}"
: "${RDR268_CODEX:?Set the Codex executable}"
export RDR268_PACKAGED=1
spike=$(mktemp -d /tmp/rdr268.XXXXXX)
cp "$here/../run.py" "$here/../continuity.py" "$here/../outage.py" "$spike/"
# run.py's configure(combined=True) loads combined_mcp.py; this run's
# helper takes that name inside the private directory only.
cp "$here/../outage_mcp.py" "$spike/combined_mcp.py"
echo "$spike"
tree=src/main/java/dev/nexus/service
mkdir -p "$spike/$tree/db" "$spike/$tree/http"
cp "service/$tree/db/IdentityFenceReads.java" "$spike/$tree/db/"
cp "service/$tree/http/IdentityFence.java" "service/$tree/http/TupleHandler.java" "$spike/$tree/http/"
cp "$here/ResearchMain.java" "$spike/$tree/"
cp "$here/fence_probe.py" "$spike/"
cp "$here/pom.xml.in" "$spike/pom.xml"
(
    cd "$spike"
    git apply --no-index "$here/mailbox-read.patch"
)
scripts/mvnw-leased.sh -q -o -f "$spike/pom.xml" "-Dnexus.fixture.jar=$baseline" compile
cp "$baseline" "$spike/engine-spike.jar"
chmod u+w "$spike/engine-spike.jar"
jar --update --file "$spike/engine-spike.jar" --main-class dev.nexus.service.ResearchMain -C "$spike/target/classes" dev
export PYTHONPATH="$repo:$repo/src"
"${RDR268_TEST_PYTHON:-$repo/.venv/bin/python}" "$spike/outage.py"
