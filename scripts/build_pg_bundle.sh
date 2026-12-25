#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Build a COMPLETE, RELOCATABLE PostgreSQL + pgvector + pg_trgm + pg_background
# bundle from source (RDR-157 P3.1, bead nexus-vwvv5.10 — Strategy B).
#
# Single source of truth for the bundle build, extracted from the proven CA-3
# CI jobs (.github/workflows/ci.yml). CA-3 falsified Strategy A (zonky reduced
# bundle): zonky ships only initdb/pg_ctl/postgres — no pg_config/psql/createdb/
# headers/pgxs — so pgvector cannot be built against it and nx's provisioner
# cannot discover it (RF-157-9). This builds a complete tree instead.
#
# Lean configure flags (safe for nexus's loopback-only, --no-locale PG):
#   --without-icu      provision runs `initdb --no-locale` (C collation).
#   --without-readline psql is driven headlessly (subprocess).
#   --without-zlib     no wire compression / pg_dump -Fc needed.
#   --without-openssl  loopback-only; EXPLICIT so an image that later ships
#                      openssl-devel cannot silently link libssl.
#
# pg_background (vibhorkum/pg_background, nexus-f3yqd.2) is built against the
# bundle's own pg_config, like pgvector, so dml_utils can run each chunk of a
# large-table rewrite in a background worker. It needs no shared_preload_libraries
# (workers are registered dynamically), so no postgresql.conf change ships with it.
#
# Build-only files are removed once pgvector and pg_background are built (prune_build_only): the C
# headers (include/), the static archives (lib/*.a), PGXS (the extension-build
# makefiles) and the pkg-config files. Nothing at runtime reads them: initdb reads
# share/ (postgres.bki and the rest), CREATE EXTENSION reads share/extension and
# the pkglibdir modules, and the client's pgvector preflight runs bin/pg_config
# --sharedir, all of which stay. About 10 MB of a 40 MB tree on mac-arm64.
#
# Produces a tree whose internal layout (bin/ lib/ share/) is relocation-stable:
# PostgreSQL is relocatable by design — its programs (including pg_config)
# resolve share/lib relative to the executable's own location via find_my_exec,
# so after extraction to a new prefix pg_config reports the NEW paths, not this
# build prefix. nexus additionally re-anchors the sharedir on bin_dir
# (pg_provision._candidate_sharedirs) as belt-and-suspenders. The tree therefore
# works after extraction to any directory (proven by
# tests/db/test_pg_bundle_relocation.py).
#
# Required env:
#   BUNDLE_PREFIX   absolute install prefix (configure --prefix); also the tree root.
# Optional env:
#   PG_VERSION              default 19.0 (RDR-272)
#   PGVECTOR_VERSION        default v1.0.0 (>=0.8 is the RDR-155 iterative_scan floor)
#   PG_BACKGROUND_VERSION   default v2.0.5 (nexus-f3yqd.2). Must be a version listed in
#                           pg_background_pinned_commit below: the clone is refused unless
#                           its HEAD is the pinned commit (a tag can be moved, a commit
#                           cannot). The pin lives here only, so the cache key's script
#                           hash is what changes when it moves.
#   WORK_DIR                scratch dir for sources; default `mktemp -d`
#   MACOSX_DEPLOYMENT_TARGET (darwin only) default 13.0 — Mach-O minos floor
#   SKIP_PREREQS            LINUX ONLY: when "1", do not attempt to install
#                           flex/bison/perl/patchelf (dnf/apt-get). Darwin
#                           ignores this var entirely (nexus-yd9po) — it
#                           always installs flex/bison if missing (never
#                           unconditionally) and always exports their keg-only
#                           PATH, since skipping the export would silently
#                           fall back to macOS's ancient system bison.
#
# Usage:
#   BUNDLE_PREFIX=/opt/nexus-pg scripts/build_pg_bundle.sh
set -euo pipefail

: "${BUNDLE_PREFIX:?BUNDLE_PREFIX (absolute install prefix) is required}"
PG_VERSION="${PG_VERSION:-19.0}"
PGVECTOR_VERSION="${PGVECTOR_VERSION:-v1.0.0}"
PG_BACKGROUND_VERSION="${PG_BACKGROUND_VERSION:-v2.0.5}"
# Default to a private scratch dir we own (and clean up). If the caller supplies
# WORK_DIR we leave it untouched on exit — it's theirs.
if [ -z "${WORK_DIR:-}" ]; then
    WORK_DIR="$(mktemp -d)"
    trap 'rm -rf "$WORK_DIR"' EXIT
fi
SKIP_PREREQS="${SKIP_PREREQS:-0}"

uname_s="$(uname -s)"

log() { echo "=== $* ==="; }

install_prereqs() {
    case "$uname_s" in
        Linux)
            if [ "$SKIP_PREREQS" = "1" ]; then
                log "SKIP_PREREQS=1 — assuming flex/bison/perl present"
                return
            fi
            # manylinux_2_28 base toolchain lacks these.
            if command -v dnf >/dev/null 2>&1; then
                dnf -y -q install flex bison perl patchelf >/dev/null
            elif command -v apt-get >/dev/null 2>&1; then
                apt-get -y -q install flex bison perl patchelf >/dev/null
            else
                echo "WARN: no dnf/apt-get found — assuming flex/bison/perl present" >&2
            fi
            # patchelf is required for the $ORIGIN RUNPATH fixup (nexus-iytd3);
            # fall back to the PyPI wheel when the distro package is absent.
            if ! command -v patchelf >/dev/null 2>&1; then
                python3 -m pip install -q patchelf >/dev/null 2>&1 || true
            fi
            ;;
        Darwin)
            # PG's build needs a newer flex/bison than macOS ships; Xcode CLT
            # provides clang/make. curl/perl/otool are present on the runner.
            #
            # Deliberately does NOT honour SKIP_PREREQS (nexus-yd9po): a CI
            # user with no Homebrew write access (e.g. hellmini's non-admin
            # ghrunner) can still run this, because it installs only when
            # flex/bison are actually missing rather than unconditionally
            # (a host admin installs them once; ghrunner can then read them
            # even without brew-write access) — and the PATH export below
            # must ALWAYS run regardless of SKIP_PREREQS, because flex/bison
            # are Homebrew KEG-ONLY formulae (not symlinked into brew
            # --prefix/bin), so skipping it would silently fall back to
            # macOS's ancient system bison and produce a confusing failure
            # deep in PG's configure/build instead of here.
            brew list --formula flex >/dev/null 2>&1 && brew list --formula bison >/dev/null 2>&1 || brew install -q flex bison >/dev/null
            export PATH="$(brew --prefix bison)/bin:$(brew --prefix flex)/bin:$PATH"
            ;;
    esac
}

configure_flags=( "--prefix=${BUNDLE_PREFIX}"
                  --without-icu --without-zlib --without-readline --without-openssl )

# SHA-256 of the upstream tarballs and Git tag targets measured 2026-12-23.
# Keep the Windows builder in sync. Qualification adds choices, never changes the defaults.
source_pin() {
    case "$1" in
        pg:17.5) echo "fcb7ab38e23b264d1902cb25e6adafb4525a6ebcbd015434aeef9eda80f528d8" ;;
        pg:17.12) echo "9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55" ;;
        pg:19.0) echo "a89fd70efbad6a08c7dbed8d4872e3af30170d9e5ca9dc7906523be95b4e692d" ;;
        pgvector:v0.8.7) echo "f37c13f68b57d2c3472b2214fbcff699d6d34876" ;;
        pgvector:v1.0.0) echo "5ffa949c3f286ec8fe3b37ec4c17dd24d2522afc" ;;
        *) echo "FATAL: no source pin for $1" >&2; return 1 ;;
    esac
}

build_pg() {
    local njobs target want actual
    want="$(source_pin "pg:$PG_VERSION")" || return 1
    log "build PostgreSQL ${PG_VERSION} -> ${BUNDLE_PREFIX} (${uname_s})"
    cd "$WORK_DIR"
    curl -fsSL "https://ftp.postgresql.org/pub/source/v${PG_VERSION}/postgresql-${PG_VERSION}.tar.bz2" -o pg.tar.bz2
    if command -v sha256sum >/dev/null; then
        actual="$(sha256sum pg.tar.bz2)"
    else
        actual="$(shasum -a 256 pg.tar.bz2)"
    fi
    if [ "${actual%% *}" != "$want" ]; then
        echo "FATAL: PostgreSQL $PG_VERSION source mismatch: $actual expected $want" >&2
        return 1
    fi
    tar -xjf pg.tar.bz2
    cd "postgresql-${PG_VERSION}"

    if [ "$uname_s" = "Darwin" ]; then
        # Make the deployment-target floor explicit in CFLAGS rather than relying
        # on apple-clang implicitly honouring MACOSX_DEPLOYMENT_TARGET — pgvector's
        # Makefile invokes the compiler directly (code-review M2, carried from CA-3).
        target="${MACOSX_DEPLOYMENT_TARGET:-13.0}"
        export MACOSX_DEPLOYMENT_TARGET="$target"
        export CFLAGS="-mmacosx-version-min=${target}${CFLAGS:+ ${CFLAGS}}"
        njobs="$(sysctl -n hw.ncpu)"
    else
        njobs="$(nproc)"
    fi

    ./configure "${configure_flags[@]}" >/dev/null
    make -s -j"${njobs}" >/dev/null
    make -s install >/dev/null
    # Contrib extensions the schema needs (pg_trgm, RDR-155). Core `make install`
    # does NOT build contrib — the bundle would be missing pg_trgm and the full
    # migration would fail.
    make -s -C contrib/pg_trgm install >/dev/null
    # PG 19's physical GIN check lives in amcheck 1.5. Keep PG 17 unchanged.
    if [ "${PG_VERSION%%.*}" = 19 ]; then
        make -s -C contrib/amcheck install >/dev/null
    fi
}

build_pgvector() {
    local want actual
    want="$(source_pin "pgvector:$PGVECTOR_VERSION")" || return 1
    log "build pgvector ${PGVECTOR_VERSION} against ${BUNDLE_PREFIX}/bin/pg_config"
    cd "$WORK_DIR"
    git clone --depth 1 --branch "${PGVECTOR_VERSION}" https://github.com/pgvector/pgvector.git
    cd pgvector
    actual="$(git rev-parse HEAD)"
    if [ "$actual" != "$want" ]; then
        echo "FATAL: pgvector $PGVECTOR_VERSION source mismatch: $actual expected $want" >&2
        return 1
    fi
    # OPTFLAGS="" — a DISTRIBUTED bundle must never carry the builder's CPU
    # ISA. pgvector's stock Makefile defaults OPTFLAGS to -march=native, so
    # the built vector.so executes only on CPUs at least as capable as the
    # build machine: on GitHub's heterogeneous amd64 fleet the cached bundle
    # SIGILL'd the backend at CREATE EXTENSION on ~half the runners (the
    # CA-3 coin-flip, 2026-07-21), and the same .so ships to end users via
    # the engine-release nexus-pg bundles. Portable build keeps SIMD through
    # pgvector's runtime dispatch (target_clones on supported paths).
    make -s PG_CONFIG="${BUNDLE_PREFIX}/bin/pg_config" OPTFLAGS=""
    make -s PG_CONFIG="${BUNDLE_PREFIX}/bin/pg_config" OPTFLAGS="" install
}

# The commit a pg_background tag must resolve to. A version not listed is refused:
# moving the pin is one reviewed line, never an environment variable alone.
# v2.0.4: `ls-remote https://github.com/vibhorkum/pg_background refs/tags/v2.0.4`
# on 2026-11-10 (release published 2026-09-28).
pg_background_pinned_commit() {
    case "$1" in
        v2.0.4) echo "c1db2540408ce4626ea21bc97572ff43b1a19ff3" ;;
        v2.0.5) echo "989b0b453a7c8d98ed07f6bc7baf95bc96bbee93" ;;
        *) return 1 ;;
    esac
}

build_pg_background() {
    log "build pg_background ${PG_BACKGROUND_VERSION} against ${BUNDLE_PREFIX}/bin/pg_config"
    local want head
    want="$(pg_background_pinned_commit "${PG_BACKGROUND_VERSION}")" || {
        echo "FATAL: no pinned commit for pg_background ${PG_BACKGROUND_VERSION}: add it to pg_background_pinned_commit (a tag can be moved; a commit cannot)" >&2
        exit 1
    }
    cd "$WORK_DIR"
    git clone -q --depth 1 --branch "${PG_BACKGROUND_VERSION}" https://github.com/vibhorkum/pg_background.git
    cd pg_background
    head="$(git rev-parse HEAD)"
    if [ "$head" != "$want" ]; then
        echo "FATAL: pg_background ${PG_BACKGROUND_VERSION} resolved to commit ${head}, the pin is ${want}: the tag moved, or the clone is not what was reviewed" >&2
        exit 1
    fi
    # Installs pg_background.{so,dylib} into pkglibdir and the control + SQL scripts
    # into share/extension, inside the bundle, so relocation keeps working. Must run
    # before prune_build_only: the Makefile includes PGXS.
    make -s PG_CONFIG="${BUNDLE_PREFIX}/bin/pg_config"
    make -s PG_CONFIG="${BUNDLE_PREFIX}/bin/pg_config" install
}

copy_license() {
    # A component whose licence file is missing fails the build: the PostgreSQL License
    # requires its notice in every copy, so a bundle never ships without it.
    [ -f "$1" ] || { echo "FATAL: licence file $1 is missing; cannot ship $2 without its notice" >&2; exit 1; }
    cp "$1" "${BUNDLE_PREFIX}/licenses/$2"
}

install_licenses() {
    # licenses/ + THIRD-PARTY-NOTICES.txt, the layout the Windows bundle ships
    # (build_pg_bundle_windows.py). All three components are under the PostgreSQL
    # License; verify_and_mark requires every file.
    log "install licences (PostgreSQL, pgvector, pg_background)"
    mkdir -p "${BUNDLE_PREFIX}/licenses"
    copy_license "${WORK_DIR}/postgresql-${PG_VERSION}/COPYRIGHT" postgresql-COPYRIGHT.txt
    copy_license "${WORK_DIR}/pgvector/LICENSE" pgvector-LICENSE.txt
    copy_license "${WORK_DIR}/pg_background/LICENSE" pg_background-LICENSE.txt
    cat > "${BUNDLE_PREFIX}/THIRD-PARTY-NOTICES.txt" <<NOTICE
THIRD-PARTY NOTICES for the nexus PostgreSQL bundle

1. PostgreSQL ${PG_VERSION}: PostgreSQL License, see licenses/postgresql-COPYRIGHT.txt.
2. pgvector ${PGVECTOR_VERSION}: PostgreSQL License, see licenses/pgvector-LICENSE.txt.
3. pg_background ${PG_BACKGROUND_VERSION}: PostgreSQL License, see licenses/pg_background-LICENSE.txt.
NOTICE
}

# The default_version a control file names ('' when it names none): CREATE EXTENSION reads
# <name>--<default_version>.sql, so the checks below derive the script name from the control
# file itself instead of hardcoding a version.
control_default_version() {
    awk -F"'" '/^[[:space:]]*default_version[[:space:]]*=/ { print $2; exit }' "$1"
}

# True when CREATE EXTENSION can reach <ctl>'s default_version from a script in <dir>: a full
# <ctl>--<ver>.sql, or an upgrade script <ctl>--<from>--<ver>.sql ending at it (PostgreSQL's own
# pg_trgm ships a base script plus upgrade scripts and no <ctl>--<default_version>.sql).
has_default_script() {
    compgen -G "$1/$2--$3.sql" >/dev/null || compgen -G "$1/$2--*--$3.sql" >/dev/null
}

prune_build_only() {
    # Files used only to BUILD against this PostgreSQL (pgvector and pg_background
    # are already built above), never at runtime: headers, static archives, PGXS, pkg-config. Paths
    # come from pg_config (build prefix, before any relocation) and must sit
    # inside BUNDLE_PREFIX before anything is removed.
    local pgc="${BUNDLE_PREFIX}/bin/pg_config" libdir pkglibdir d
    libdir="$("$pgc" --libdir)"
    pkglibdir="$("$pgc" --pkglibdir)"
    for d in "$libdir" "$pkglibdir"; do
        case "$d" in
            "${BUNDLE_PREFIX}"/*) ;;
            *) echo "FATAL: pg_config reports $d outside ${BUNDLE_PREFIX}; not pruning" >&2; exit 1 ;;
        esac
    done
    log "prune build-only files (include/, lib/*.a, pgxs, pkgconfig)"
    rm -rf "${BUNDLE_PREFIX}/include" "${pkglibdir}/pgxs" "${libdir}/pkgconfig"
    find "$libdir" -maxdepth 1 -type f -name '*.a' -delete
}

fixup_macos_relocatability() {
    # macOS ONLY. PostgreSQL's own "relocatable by design" claim (see the file
    # header) covers find_my_exec-based internal path resolution (sharedir,
    # pkglibdir) — it says NOTHING about the dynamic linker's dylib load paths.
    # `configure`/`make install` bakes the literal absolute --prefix build path
    # into every libpq-linked client binary's LC_LOAD_DYLIB (and into
    # libpq.5.dylib's own LC_ID_DYLIB). Linux has the SAME class of gap —
    # the shipped linux binaries carried the LITERAL build-prefix RUNPATH
    # (dangling everywhere but the CI runner; the earlier claim here that
    # "Linux gets $ORIGIN-relative RPATH by default" was wrong — it gets a
    # literal-path RPATH); see fixup_linux_relocatability below. Confirmed 2026-07-01 (GH issue-equivalent: a
    # released bundle's psql/createdb/pg_dump/... all dyld-abort with "Library
    # not loaded: <literal CI runner build path>/libpq.5.dylib" on ANY machine
    # other than the exact CI runner path — every prior macOS release shipped
    # broken, undetected because nothing in the release pipeline ever ran a
    # real macOS relocation check against the published artifact).
    #
    # Fix: rewrite every shared lib's own ID to @rpath/<name>, rewrite every
    # LC_LOAD_DYLIB reference to those libs (in both executables and other
    # dylibs) to @rpath/<name>, and add an @loader_path-relative LC_RPATH so
    # @rpath resolves regardless of where the tree is extracted (bin/ -> ../lib,
    # lib/ -> its own directory for lib-to-lib deps like libecpg -> libpq).
    [ "$uname_s" = "Darwin" ] || return 0
    log "macOS: rewriting absolute libpq/libecpg/libpgtypes install names -> @rpath"
    local libs=(libpq.5.dylib libecpg.6.dylib libpgtypes.3.dylib libecpg_compat.3.dylib)
    local lib f
    for lib in "${libs[@]}"; do
        [ -f "${BUNDLE_PREFIX}/lib/${lib}" ] || continue
        install_name_tool -id "@rpath/${lib}" "${BUNDLE_PREFIX}/lib/${lib}"
    done
    while IFS= read -r -d '' f; do
        for lib in "${libs[@]}"; do
            install_name_tool -change "${BUNDLE_PREFIX}/lib/${lib}" "@rpath/${lib}" "$f" 2>/dev/null || true
        done
        case "$f" in
            "${BUNDLE_PREFIX}/bin/"*) install_name_tool -add_rpath "@loader_path/../lib" "$f" 2>/dev/null || true ;;
            "${BUNDLE_PREFIX}/lib/"*) install_name_tool -add_rpath "@loader_path" "$f" 2>/dev/null || true ;;
        esac
    done < <(find "${BUNDLE_PREFIX}/bin" "${BUNDLE_PREFIX}/lib" -type f \
             \( -perm -u+x -o -name "*.dylib" \) -print0 2>/dev/null)

    # Fail loud at BUILD time, not at a user's `nx init` months later: relocate
    # a COPY to a scratch dir distinct from BUNDLE_PREFIX and prove psql itself
    # (the exact binary that broke in production) actually runs from there. This
    # is deliberately independent of/in addition to the release-pipeline gate —
    # belt-and-suspenders per this bug's blast radius.
    local smoke_dir; smoke_dir="$(mktemp -d)"
    cp -R "${BUNDLE_PREFIX}" "${smoke_dir}/relocated"
    if ! "${smoke_dir}/relocated/bin/psql" --version >/dev/null 2>&1; then
        echo "FATAL: psql still not relocatable after the @rpath fixup — aborting build" >&2
        "${smoke_dir}/relocated/bin/psql" --version || true
        rm -rf "$smoke_dir"
        exit 1
    fi
    rm -rf "$smoke_dir"
    log "macOS relocatability smoke PASSED (psql runs from a distinct copy)"
}

fixup_linux_relocatability() {
    # Linux ONLY (nexus-iytd3). PG's find_my_exec relocatability covers its
    # OWN path resolution, not the dynamic loader: the shipped bundles'
    # bin/ binaries carried the LITERAL CI build path as RUNPATH
    # (/home/runner/work/nexus/nexus/bundle/lib — verified on the live
    # v0.1.32 artifact), dangling on every user machine, so on one without
    # a system libpq (minimal debian:trixie-slim — the nexus-4mm24
    # cold-acquire scenario, a real fresh-user machine class) every
    # libpq-linked client dies with "libpq.so.5: cannot open shared object
    # file" unless the CONSUMER exports LD_LIBRARY_PATH. nx's provisioner
    # does exactly that (pg_provision._bundle_lib_env, the ships-now guard),
    # but that covers only nx-managed invocations — OS autostart, manual
    # pg_ctl, and crash-restart paths re-exec WITHOUT the env. $ORIGIN
    # RUNPATH makes the tree self-contained regardless of consumer env.
    [ "$uname_s" = "Linux" ] || return 0
    command -v patchelf >/dev/null 2>&1 || {
        echo "FATAL: patchelf not available — cannot set \$ORIGIN RUNPATH (nexus-iytd3)" >&2
        exit 1
    }
    log "Linux: setting \$ORIGIN-relative RUNPATH on bin/ + lib/"
    local f
    for f in "${BUNDLE_PREFIX}/bin/"*; do
        [ -f "$f" ] && [ -x "$f" ] || continue
        # Non-ELF entries (shell wrappers) are tolerated; ELF binaries get
        # bin -> ../lib.
        patchelf --set-rpath '$ORIGIN/../lib' "$f" 2>/dev/null || true
    done
    while IFS= read -r -d '' f; do
        # lib-to-lib deps (libecpg -> libpq) resolve within the same dir
        # via $ORIGIN; $ORIGIN/.. additionally covers a nested pkglibdir
        # (lib/postgresql/vector.so climbing back to lib/). The two review
        # passes disagreed on which layout this build produces — the dual
        # entry is deliberately layout-agnostic so it is correct either way.
        patchelf --set-rpath '$ORIGIN:$ORIGIN/..' "$f" 2>/dev/null || true
    done < <(find "${BUNDLE_PREFIX}/lib" -type f -name "*.so*" -print0 2>/dev/null)

    # Deterministic assertion FIRST (independent of whatever libs the build
    # host happens to have): every provisioner-critical binary's RUNPATH
    # must actually carry $ORIGIN — the patchelf loop tolerates per-file
    # failure, so each one is proven individually (review: a psql-only
    # check let partial failures ship).
    local bcheck bcheck_rpath
    for bcheck in psql initdb pg_ctl pg_config createdb postgres; do
        # Pipe-free (nexus-i66g4/wbeyi class): capture first, then match
        # with a bash-native glob test -- a `patchelf ... | grep -q` pipe
        # under this script's `set -o pipefail` risks the producer's
        # SIGPIPE getting promoted over grep's own (successful) exit
        # status if patchelf is still writing when grep closes the pipe.
        bcheck_rpath="$(patchelf --print-rpath "${BUNDLE_PREFIX}/bin/${bcheck}")"
        if [[ "$bcheck_rpath" != *'$ORIGIN'* ]]; then
            echo "FATAL: ${bcheck} RUNPATH does not carry \$ORIGIN after fixup" >&2
            exit 1
        fi
    done
    # Then the behavioural smoke, mirroring the macOS one: a relocated COPY
    # must run with LD_LIBRARY_PATH explicitly UNSET (a build host with a
    # system libpq must not be able to false-pass this).
    local smoke_dir b; smoke_dir="$(mktemp -d)"
    cp -R "${BUNDLE_PREFIX}" "${smoke_dir}/relocated"
    # Smoke EVERY provisioner-critical binary, not just psql — the patchelf
    # calls above tolerate per-file failure (non-ELF entries), so a partial
    # fixup must be caught here, binary by binary.
    for b in psql initdb pg_ctl pg_config createdb postgres; do
        if ! env -u LD_LIBRARY_PATH "${smoke_dir}/relocated/bin/${b}" --version >/dev/null 2>&1; then
            echo "FATAL: ${b} not self-contained after \$ORIGIN fixup — aborting build" >&2
            env -u LD_LIBRARY_PATH "${smoke_dir}/relocated/bin/${b}" --version || true
            rm -rf "$smoke_dir"
            exit 1
        fi
    done
    rm -rf "$smoke_dir"
    log "Linux relocatability smoke PASSED (psql/initdb/pg_ctl/pg_config/createdb run from a distinct copy, no LD_LIBRARY_PATH)"
}

verify_and_mark() {
    log "verify complete tool set + injected extension"
    local b vector_lib pgbg_lib pkglib sharedir ctl lic
    for b in initdb pg_ctl postgres psql createdb pg_config; do
        test -x "${BUNDLE_PREFIX}/bin/${b}" || { echo "missing ${BUNDLE_PREFIX}/bin/${b}"; exit 1; }
    done
    # Binaries the PG 17 -> 19 migration job runs, checked in REPORT MODE: a missing one is named and
    # the build goes on (the job refuses before its fence, so no user is exposed). Owner: the
    # nexus-3rc7t epic's assignee, who moves them into the loop above at the next engine tag.
    # Incident: neither builder's verify list required them (bead nexus-3rc7t.6, design of record
    # section 1). Mirrors REPORT_ONLY_BINARIES in build_pg_bundle_windows.py.
    for b in pg_upgrade vacuumdb pg_controldata; do
        test -x "${BUNDLE_PREFIX}/bin/${b}" ||
            echo "::warning::pg-bundle-upgrade-binaries: missing ${BUNDLE_PREFIX}/bin/${b} (report mode, nexus-3rc7t.6: does not fail the build)"
    done
    if [ "$uname_s" = "Darwin" ]; then
        vector_lib="vector.dylib"; pgbg_lib="pg_background.dylib"
    else
        vector_lib="vector.so"; pgbg_lib="pg_background.so"
    fi
    pkglib="$("${BUNDLE_PREFIX}/bin/pg_config" --pkglibdir)"
    sharedir="$("${BUNDLE_PREFIX}/bin/pg_config" --sharedir)"
    test -f "${pkglib}/${vector_lib}" || { ls -la "${pkglib}"; exit 1; }
    test -f "${pkglib}/${pgbg_lib}" || { echo "missing ${pkglib}/${pgbg_lib}"; ls -la "${pkglib}"; exit 1; }
    # Contrib completeness: a bundle without any of these controls, or without the default_version
    # script a control names, is refused (the workflows mirror this list;
    # tests/test_pg_bundle_contrib_set.py pins them together).
    local ver
    for ctl in vector pg_trgm pg_background; do
        test -f "${sharedir}/extension/${ctl}.control" || { echo "missing ${sharedir}/extension/${ctl}.control"; ls -la "${sharedir}/extension"; exit 1; }
        ver="$(control_default_version "${sharedir}/extension/${ctl}.control")"
        test -n "$ver" || { echo "${ctl}.control names no default_version"; exit 1; }
        has_default_script "${sharedir}/extension" "$ctl" "$ver" || { echo "missing a ${ctl}--${ver}.sql (or ${ctl}--*--${ver}.sql) script in ${sharedir}/extension"; ls -la "${sharedir}/extension"; exit 1; }
    done
    if [ "${PG_VERSION:-}" = 19.0 ]; then
        local ext="${sharedir}/extension" script
        test -s "${pkglib}/amcheck.${vector_lib##*.}" || { echo "missing amcheck library"; exit 1; }
        test -s "$ext/amcheck.control" && [ "$(control_default_version "$ext/amcheck.control")" = 1.5 ] ||
            { echo "missing amcheck.control or unexpected default version"; exit 1; }
        for script in 1.0 1.0--1.1 1.1--1.2 1.2--1.3 1.3--1.4 1.4--1.5; do
            test -s "$ext/amcheck--$script.sql" || { echo "missing amcheck--$script.sql"; exit 1; }
        done
    fi
    # Licence notices (install_licenses): the PostgreSQL License needs one in every copy.
    for lic in licenses/postgresql-COPYRIGHT.txt licenses/pgvector-LICENSE.txt licenses/pg_background-LICENSE.txt THIRD-PARTY-NOTICES.txt; do
        test -f "${BUNDLE_PREFIX}/${lic}" || { echo "missing ${BUNDLE_PREFIX}/${lic}"; exit 1; }
    done
    # prune_build_only took effect (a later edit that reorders it after a step
    # that re-installs headers must fail here, not ship 10 MB back).
    local libdir stray
    libdir="$("${BUNDLE_PREFIX}/bin/pg_config" --libdir)"
    test ! -e "${BUNDLE_PREFIX}/include" || { echo "include/ survived prune_build_only"; exit 1; }
    test ! -e "${pkglib}/pgxs" || { echo "pgxs survived prune_build_only"; exit 1; }
    stray="$(find "$libdir" -maxdepth 1 -name '*.a')"
    test -z "$stray" || { echo "static archives survived prune_build_only: $stray"; exit 1; }

    # Record the configure --prefix so the relocation smoke can prove that an
    # extracted root differs from where the tree was built
    # (tests/db/test_pg_bundle_relocation.py::TestActuallyRelocated).
    python3 -c "import os,sys; print(os.path.realpath(sys.argv[1]))" "${BUNDLE_PREFIX}" \
        > "${BUNDLE_PREFIX}/.build_prefix"

    echo "Built: $("${BUNDLE_PREFIX}/bin/initdb" --version)"
    echo "  ${vector_lib} and ${pgbg_lib} at ${pkglib}"
    echo "  build prefix recorded at ${BUNDLE_PREFIX}/.build_prefix"
}

mkdir -p "$BUNDLE_PREFIX"
install_prereqs
build_pg
build_pgvector
build_pg_background
install_licenses
prune_build_only
fixup_macos_relocatability
fixup_linux_relocatability
verify_and_mark
log "bundle complete: ${BUNDLE_PREFIX}"
