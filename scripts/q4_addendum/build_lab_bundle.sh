#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-qouqu.1.14: a NON-RELEASE lab PostgreSQL bundle with injection points, built from this tree's
# scripts/build_pg_bundle.sh (same source pins) with exactly these changes:
#   configure --enable-injection-points; the injection_points test module installed;
#   build-only files (PGXS, headers) kept so pg_background's own installcheck can run.
# Then runs pg_background's upstream startup-race tests against the built bundle.
# NEVER upload the output anywhere and never use it outside a throwaway cluster.
# Runs as root in a manylinux_2_28 container with network. usage: build_lab_bundle.sh <pair> <out dir>
#   <pair> = 17.12/0.8.7 | 17.12/1.0.0 | 19.0/1.0.0
set -euo pipefail
pair="$1"
out="$(mkdir -p "$2" && cd "$2" && pwd)"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
src="${BUILD_PG_BUNDLE:-$here/../build_pg_bundle.sh}"
work="$(mktemp -d)"
lab="$work/build_pg_bundle.lab.sh"
python3 -I - "$src" "$lab" <<'PATCH'
import sys
text = open(sys.argv[1]).read()
for old, new in (
        ("--without-openssl )", "--without-openssl --enable-injection-points )"),
        ("    make -s -C contrib/pg_trgm install >/dev/null\n",
         "    make -s -C contrib/pg_trgm install >/dev/null\n"
         "    make -s -C src/test/modules/injection_points install >/dev/null\n"),
        ("\nprune_build_only\n", "\n: # lab: build-only files kept\n"),
):
    assert text.count(old) == 1, old
    text = text.replace(old, new)
text = "".join(l for l in text.splitlines(True) if "survived prune_build_only" not in l)
open(sys.argv[2], "w").write(text)
PATCH
diff -u "$src" "$lab" >"$out/lab-patch.diff" || true
grep -q -- '--enable-injection-points' "$lab"
grep -q 'src/test/modules/injection_points install' "$lab"
grep -q '^: # lab: build-only files kept' "$lab"
export PG_VERSION="${pair%/*}" PGVECTOR_VERSION="v${pair#*/}" BUNDLE_PREFIX="$work/bundle" WORK_DIR="$work/src"
mkdir -p "$WORK_DIR"
bash "$lab"
echo "NON-RELEASE LAB BUILD with PostgreSQL injection points (nexus-qouqu.1.14). Never ship or upload." \
    >"$BUNDLE_PREFIX/NON-RELEASE-LAB-INJECTION-POINTS.txt"
"$BUNDLE_PREFIX/bin/pg_config" --configure | tee "$out/configure.txt"
grep -q -- '--enable-injection-points' "$out/configure.txt"
tar -C "$work" -cJf "$out/LAB-NONRELEASE-pg$PG_VERSION-vector${pair#*/}-injection.txz" bundle

# pg_background's own tests, the two startup races included, on a throwaway cluster of this bundle.
id builder >/dev/null 2>&1 || useradd -m builder
chmod 755 "$work"
chown -R builder "$work/src/pg_background"
mkdir -p "$work/pg" && chown builder "$work/pg"
runuser -u builder -- env B="$BUNDLE_PREFIX" S="$work/src/pg_background" D="$work/pg" bash -euc '
export PATH="$B/bin:$PATH" PGHOST="$D" PGPORT=55432 LC_ALL=C
initdb -A trust -D "$D/db" >/dev/null
pg_ctl -D "$D/db" -o "-k $D -h \"\"" -l "$D/log" -w start >/dev/null
trap "pg_ctl -D $D/db -m fast -w stop >/dev/null" EXIT
cd "$S"
make -s PG_CONFIG="$B/bin/pg_config" installcheck PGBG_GLOBAL_INJECTION_TESTS=1 || { head -60 regression.diffs; cat "$D/log" | tail -40; exit 1; }
for t in stopped early_exit; do
    grep -F "NOTICE:  notice triggered for injection point pg-background-launch-worker-stopped" "results/pg_background_launch_$t.out"
done
grep -F "ERROR:  could not start background process" results/pg_background_launch_early_exit.out
' 2>&1 | tee "$out/installcheck.log"
cp "$work"/src/pg_background/results/pg_background_launch_*.out "$out/"
(cd "$out" && sha256sum LAB-NONRELEASE-*.txz >bundle.sha256)
echo "LAB BUILD AND UPSTREAM RACES PASS $pair"
