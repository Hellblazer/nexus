#!/bin/sh
# RDR-270 Step 3b: run on a lab host under lab-remote (from the worktree root):
#   lab-remote -c lab-m --fetch pci-results -- sh scripts/bench/rdr270_pci_build/run_on_host.sh [pci_build.py args]
# The store lives under $PCI_ROOT (default ~/rdr270-pci-build), outside the worktree copy, which lab-remote would sweep aside.
ROOT=${PCI_ROOT:-$HOME/rdr270-pci-build}
cd "$(dirname "$0")/../../.." || exit 1
OUT=pci-results
mkdir -p "$OUT" "$ROOT"
{
  echo "host=$(hostname) date=$(date -u +%FT%TZ)"; uname -a; echo "nproc=$(nproc)"; echo "LAB_CPUS=${LAB_CPUS:-} LAB_CLASS=${LAB_CLASS:-}"
  env | grep -i '^LAB' ; grep -m1 'model name' /proc/cpuinfo; grep -E 'MemTotal|MemAvailable' /proc/meminfo
  cat /sys/fs/cgroup/memory.max 2>/dev/null; df -h "$ROOT" | tail -1; stat -f -c 'fstype=%T' "$ROOT"
} > "$OUT/host.txt" 2>&1
scripts/build-gate-jar.sh > "$OUT/build-gate-jar.log" 2>&1 || { tail -20 "$OUT/build-gate-jar.log"; exit 1; }
uv run python scripts/bench/rdr270_pci_build/pci_build.py --root "$ROOT" "$@"
rc=$?
cp "$ROOT/results.jsonl" "$ROOT/env.json" "$ROOT/state.json" "$OUT/" 2>/dev/null
for f in "$ROOT"/engine-*.log; do grep -E 'event=pci_|event=pci_settings' "$f" > "$OUT/$(basename "$f" .log).pci.txt"; done
uv run python scripts/bench/rdr270_pci_build/pci_build.py --root "$ROOT" --phase report > "$OUT/report.txt" 2>&1
exit $rc
