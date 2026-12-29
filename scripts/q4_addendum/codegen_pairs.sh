#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# nexus-qouqu.1.14: jOOQ codegen (the generated view of the migrated schema) for the three qualification pairs, from
# this tree's changelogs, with the pinned images of PgContainerRecipe. Output: <out>/<pair>/{main,test} and logs.
# usage: scripts/q4_addendum/codegen_pairs.sh <out dir>
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$1"
out="$(cd "$1" && pwd)"
cd "$root/service"
./mvnw -q -B dependency:build-classpath -Dmdep.includeScope=test -Dmdep.outputFile="$out/classpath.txt"
cp_value="$(cat "$out/classpath.txt")"
{ java -version 2>&1; docker version --format 'docker {{.Server.Version}} {{.Server.Arch}}'; uname -m; git -C "$root" rev-parse HEAD 2>/dev/null || true; } >"$out/host.txt"
runs=0
for pair in 0.8.7-pg17 1.0.0-pg17 1.0.0-pg19; do
    for kind in main test; do
        if [[ $kind == main ]]; then
            args=(src/build/jooq/jooq-main.xml - db/changelog/db.changelog-master.xml "$PWD/src/main/resources")
        else
            args=(src/build/jooq/jooq-test.xml - db/changelog-test/db.changelog-test-master.xml
                  "$PWD/src/main/resources,$PWD/src/test/resources")
        fi
        java -classpath "$cp_value" src/build/java/JooqCodegen.java "${args[@]}" "$pair" >"$out/$pair-$kind.log" 2>&1 ||
            { tail -40 "$out/$pair-$kind.log"; echo "codegen FAILED $pair $kind"; exit 1; }
        target="$(sed -n 's/^JooqCodegen: .* -> \(.*\) (container .*$/\1/p' "$out/$pair-$kind.log")"
        [[ -d $target ]] || { echo "no output directory for $pair $kind: '$target'"; exit 1; }
        mkdir -p "$out/$pair"
        rm -rf "${out:?}/$pair/$kind"
        cp -a "$target" "$out/$pair/$kind"
        files="$(find "$out/$pair/$kind" -type f | wc -l | tr -d ' ')"
        [[ $files -gt 0 ]] || { echo "no files generated for $pair $kind"; exit 1; }
        echo "codegen $pair $kind files=$files"
        runs=$((runs + 1))
    done
done
[[ $runs == 6 ]]
echo "CODEGEN PASS runs=$runs"
