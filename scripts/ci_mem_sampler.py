#!/usr/bin/env python3
"""MEASUREMENT (Sam 2026-12-23, lighter pytest shards): sample this job's cgroup every
10 s and print, at SIGTERM, the peak of each process class's summed RssAnon and of the
cgroup's memory.stat anon / shmem / file. Draft PR #1724 only."""

import signal
import sys
import time
from pathlib import Path


def cgroup_dir() -> Path:
    rel = (
        Path("/proc/self/cgroup")
        .read_text()
        .strip()
        .splitlines()[-1]
        .split("::", 1)[-1]
    )
    return Path("/sys/fs/cgroup") / rel.lstrip("/")


def klass(comm: str, cmd: str) -> str:
    if comm.startswith("postgres") or "postgres" in cmd[:80]:
        return "postgres"
    if comm == "java":
        return "java"
    if "pytest" in cmd or "xdist" in cmd or comm.startswith("python"):
        return "python"
    return "other"


def sample(cg: Path, peak: dict[str, int]) -> None:
    sums: dict[str, int] = {}
    try:
        pids = (cg / "cgroup.procs").read_text().split()
    except OSError:
        pids = []
    for pid in pids:
        try:
            status = Path(f"/proc/{pid}/status").read_text()
            cmd = (
                Path(f"/proc/{pid}/cmdline")
                .read_bytes()
                .replace(b"\0", b" ")
                .decode(errors="replace")
            )
        except OSError:
            continue
        comm = next(
            (ln.split()[1] for ln in status.splitlines() if ln.startswith("Name:")), "?"
        )
        anon = next(
            (
                int(ln.split()[1])
                for ln in status.splitlines()
                if ln.startswith("RssAnon:")
            ),
            0,
        )
        k = klass(comm, cmd)
        sums[k] = sums.get(k, 0) + anon // 1024
        sums[f"n_{k}"] = sums.get(f"n_{k}", 0) + 1
    try:
        for ln in (cg / "memory.stat").read_text().splitlines():
            key, val = ln.split()
            if key in ("anon", "shmem", "file"):
                sums[f"cg_{key}"] = int(val) // (1 << 20)
    except OSError:
        pass
    total = sum(
        v for k, v in sums.items() if k in ("python", "java", "postgres", "other")
    )
    sums["rss_anon_total"] = total
    for k, v in sums.items():
        peak[k] = max(peak.get(k, 0), v)
    if total >= peak.get("rss_anon_total", 0):
        peak.update(
            {f"at_peak_{k}": v for k, v in sums.items() if not k.startswith("at_peak_")}
        )


def main() -> None:
    cg = cgroup_dir()
    peak: dict[str, int] = {}

    def done(*_: object) -> None:
        lines = [f"ci-mem-sampler cgroup={cg} (MiB; n_* are process counts)"]
        lines += [f"ci-mem-sampler {k}={peak[k]}" for k in sorted(peak)]
        sys.stdout.write("\n".join(lines) + "\n")
        sys.exit(0)

    signal.signal(signal.SIGTERM, done)
    while True:
        sample(cg, peak)
        time.sleep(10)


if __name__ == "__main__":
    main()
