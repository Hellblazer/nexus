# A local cluster older than PostgreSQL 17

The engine refuses PostgreSQL below 17. With an older server already running,
the service log says `event=pg_version_below_floor` and the service exits 1;
started cold, `nx` refuses before `pg_ctl` runs, naming the version the data
directory was created by and this section. A local
cluster keeps the PostgreSQL that created it, so a data directory from before
the bundled PostgreSQL (for example one made by a Homebrew PostgreSQL 16) stays
at that version until it is upgraded. `nx doctor` names it in the "Local
PostgreSQL version" row.

Upgrade it in place with the bundle's own `pg_upgrade`. These steps are for
Linux and macOS. You need the `bin/` directory of the PostgreSQL that created
the cluster (the cluster's `PG_VERSION` file names its major version); if that
PostgreSQL is gone, install the same major version first (for example Homebrew
`postgresql@16`). If you do not need the data, skip all of this: move the data
directory aside and run `nx init`, which creates a new cluster with the extracted
PostgreSQL bundle. With no bundle extracted it downloads the release's default
one, which is PostgreSQL 19 from engine 1.0.0.

The bundle's PostgreSQL 17 has to be under `pg-bundle/` in the config directory.
If it is not there, get it with `nx daemon service install-binary <tag>`, which
downloads and extracts it beside the old data directory. `nx init` downloads
nothing over an existing data directory, and `pg-upgrade` names the tag when it
refuses for a missing bundle.

`nx daemon service pg-upgrade --old-bin <bin dir>` does all of this for you: with no
other flag it prints the plan and changes nothing, `--check-only` runs
`pg_upgrade --check` against the real cluster with a temporary new one, and `--apply`
upgrades with a rollback on any failure (see `docs/cli-reference.md`). The command was
run once against a real pre-17 cluster on Linux, not yet with the service start; copy the data directory first. `--apply` and
`--check-only` hold the storage service's spawn lock for the whole run, so a concurrent
`nx daemon service start` waits instead of starting on the half-built cluster. `--apply`
refuses while the storage service or the old PostgreSQL server is running and stops neither:
run `nx daemon service stop` (and the old server's `pg_ctl stop`, and stop its brew services
or systemd unit) first. How an autostart unit behaves while the lock is held is not tested;
stop it before `--apply`. The manual steps below are the same procedure, and the way to
recover by hand; they take no lock, so close other `nx` sessions and disable an autostart
unit before running them.

Save the block as a script and run it with `bash <file>`; do not paste it into
a shell. Steps 2 to 4 end the script with `exit 1` when they fail (step 2
when a `$DATA.old` is already there), so nothing after the failure runs. Pasted,
the `exit` can leave the rest of the block running in the shell you pasted into.
The script's variables (`CFG`, `OLD_BIN`, `NEW_BIN`, `DATA`) live only while it
runs: before you run any recovery command below in your own shell, set them
there exactly as the script's first four lines do.

```bash
CFG="${NEXUS_CONFIG_DIR:-$HOME/.config/nexus}"
OLD_BIN=/opt/homebrew/opt/postgresql@16/bin   # the PostgreSQL that created the cluster
NEW_BIN="$CFG/pg-bundle/bundle/bin"           # the bundle's PostgreSQL 17
DATA="$CFG/postgres"
cat "$DATA/PG_VERSION"

# 1. Stop everything. `nx daemon service stop` leaves PostgreSQL running, so
#    stop the old server with its own pg_ctl and check that it is down. If a
#    service manager runs it (`brew services`, systemd), stop it there instead,
#    or it starts the server again.
nx daemon service stop
"$OLD_BIN/pg_ctl" -D "$DATA" -m fast stop
"$OLD_BIN/pg_ctl" -D "$DATA" status           # "no server running"

# 2. Move the old directory aside. If a previous attempt left one, STOP: this
#    ends the script (exit 1), so nothing below it runs. `$DATA.old` is your
#    ORIGINAL cluster: do not remove it. If the service has never run on the new
#    cluster (the earlier attempt failed), follow "To back out before the
#    service starts" below (remove the new `$DATA`, then
#    `mv "$DATA.old" "$DATA"`), and run the script again. If the service has
#    run on the new cluster, the upgrade already succeeded: keep both, and do
#    not run this script again.
if [ -e "$DATA.old" ]; then echo "STOP: $DATA.old exists and is the pre-upgrade cluster: keep it. If the service never ran on the new cluster, follow \"To back out before the service starts\" in the runbook; if it did, the upgrade is done" >&2; exit 1; fi
mv "$DATA" "$DATA.old" || exit 1

# 3. A new cluster with the options nx creates its own with, trust auth for the
#    upgrade (the next service start converts it to scram-sha-256). Run from a
#    fresh short directory: pg_upgrade puts its sockets there, and macOS caps a
#    socket path at 103 bytes.
WORK="$(mktemp -d /tmp/pgup.XXXXXX)" && cd "$WORK"
"$NEW_BIN/initdb" -D "$DATA" --no-locale -E UTF8 --auth=trust --username "$USER" || exit 1

# 4. The old cluster asks for a password once nx has converted it to
#    scram-sha-256 (any nx release from nexus-ja4pq on does that on service
#    start). pg_upgrade reads it from PGPASSWORD; set it without printing it,
#    and unset it before the service starts, so the service does not inherit it.
export PGPASSWORD="$(sed -n 's/^PG_SUPERUSER_PASS=//p' "$CFG/pg_credentials")"
"$NEW_BIN/pg_upgrade" -b "$OLD_BIN" -B "$NEW_BIN" -d "$DATA.old" -D "$DATA" -U "$USER" --check || exit 1
"$NEW_BIN/pg_upgrade" -b "$OLD_BIN" -B "$NEW_BIN" -d "$DATA.old" -D "$DATA" -U "$USER" || exit 1
unset PGPASSWORD

# 5. Start, then the follow-up pg_upgrade prints. The managed configuration
#    turns the Unix socket off, so connect over TCP on the cluster's port, with
#    the password given to each command alone.
nx daemon service start
PORT="$(sed -n 's/^PG_PORT=//p' "$CFG/pg_credentials")"
PASS="$(sed -n 's/^PG_SUPERUSER_PASS=//p' "$CFG/pg_credentials")"
[ -f update_extensions.sql ] && PGPASSWORD="$PASS" "$NEW_BIN/psql" -h 127.0.0.1 -p "$PORT" -U "$USER" -d postgres -f update_extensions.sql
PGPASSWORD="$PASS" "$NEW_BIN/vacuumdb" -h 127.0.0.1 -p "$PORT" -U "$USER" --all --analyze-in-stages
unset PASS
nx doctor   # "Local PostgreSQL version" passes; "Local PostgreSQL authentication" shows scram-sha-256
```

The script stops at a failed `initdb` or `--check` (`|| exit 1`) before the real
`pg_upgrade` runs. `--check` changes nothing and reports anything that would stop
the upgrade. If it reports an encoding or locale mismatch, the old cluster was
made with other options; remove the new `$DATA`, run `initdb` again with the old
cluster's encoding and locale, and check again. `--username` is the superuser
the old cluster was created with, normally the OS user that ran `nx init`.

To back out before the service starts, the old directory is untouched
(`pg_upgrade` copies by default): stop anything the upgrade started, remove the
new `$DATA`, and `mv "$DATA.old" "$DATA"`. nx cannot start that cluster (its
bundle is PostgreSQL 17); start it with `"$OLD_BIN/pg_ctl" -D "$DATA" start` if
you need it running. Keep `$DATA.old` until the service is up and your data
reads back, then remove it by hand.
