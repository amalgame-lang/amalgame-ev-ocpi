#!/bin/bash
# amalgame-ev-ocpi — load test: builds tests/load/cpo_load, starts it with
# generated objects, runs loadgen.py against it.
#
#   tests/load/run_load.sh [amc] <locations> <emsps> <seconds> <status_rate> [loadgen options]
#
# Same dependency lookup as tests/run_tests.sh (sibling checkouts or
# ~/.amalgame/packages). Ports: OCPI_LOAD_PORT (default 18390) and the
# next one. Sessions and CDRs: as many as locations. Page size (X-Limit) 100.
set -u
if [ $# -ge 5 ] && [ -x "$1" ]; then AMC="$1"; shift
elif [ -n "${AMC:-}" ]; then :
elif command -v amc >/dev/null 2>&1; then AMC="$(command -v amc)"
else echo "ERROR: amc not found." >&2; exit 2
fi
[ $# -ge 4 ] || { echo "usage: $0 [amc] <locations> <emsps> <seconds> <status_rate> [loadgen options]" >&2; exit 2; }
NLOC=$1; NEMSP=$2; SECS=$3; RATE=$4; shift 4
AMC="$(cd "$(dirname "$AMC")" && pwd)/$(basename "$AMC")"
LOAD_DIR="$(cd "$(dirname "$0")" && pwd)"
PKG_ROOT="$(cd "$LOAD_DIR/../.." && pwd)"
BUILD_DIR="$(mktemp -d -t ocpi-load-XXXXXX)"
CPID=""
cleanup() { [ -n "$CPID" ] && kill "$CPID" 2>/dev/null; rm -rf "$BUILD_DIR"; }
trap cleanup EXIT
# amc writes package objects to $TMPDIR/amc-pkg-<version>-<name>.o: a
# private TMPDIR keeps concurrent builds of other checkouts out
export TMPDIR="$BUILD_DIR"

find_pkg() {
    local name="$1"
    if [ -f "$PKG_ROOT/../$name/amalgame.toml" ]; then (cd "$PKG_ROOT/../$name" && pwd); return; fi
    local d
    d="$(ls -d "$HOME/.amalgame/packages/github.com/amalgame-lang/$name"/v*/ 2>/dev/null | sort -V | tail -1)"
    [ -n "$d" ] && (cd "$d" && pwd)
}
pkg_version() { sed -n 's/^version *= *"\(.*\)"/\1/p' "$1/amalgame.toml" | head -1; }
PROJ="$BUILD_DIR/proj"; CACHE="$BUILD_DIR/cache/github.com/amalgame-lang"
mkdir -p "$PROJ" "$CACHE"
{ echo '[package]'; echo 'name = "ocpi-load"'; echo 'version = "0.0.1"'; echo; echo '[dependencies]'; } > "$PROJ/amalgame.toml"
: > "$PROJ/amalgame.lock"
add_pkg() {
    local name="$1" dir="$2" tag
    tag="v$(pkg_version "$dir")"
    mkdir -p "$CACHE/$name"
    ln -sfn "$dir" "$CACHE/$name/${tag}_deadbeef"
    printf '[[package]]\nname = "%s"\ngit  = "github.com/amalgame-lang/%s"\ntag  = "%s"\nrev  = "deadbeefcafebabe0000000000000000000000ab"\n\n' \
        "$name" "$name" "$tag" >> "$PROJ/amalgame.lock"
    printf '%s = { git = "github.com/amalgame-lang/%s", tag = "%s" }\n' "$name" "$name" "$tag" >> "$PROJ/amalgame.toml"
}
add_pkg amalgame-ev-ocpi "$PKG_ROOT"
for dep in amalgame-web amalgame-net-http amalgame-threading amalgame-async amalgame-tls amalgame-crypto \
           amalgame-datetime amalgame-random amalgame-logging amalgame-database-nosql-redis amalgame-compress; do
    d="$(find_pkg "$dep")"
    if [ -z "$d" ]; then echo "ERROR: $dep not found" >&2; exit 2; fi
    add_pkg "$dep" "$d"
done
export AMALGAME_PACKAGES_DIR="$BUILD_DIR/cache"
cp "$LOAD_DIR/cpo_load.am" "$LOAD_DIR/loadgen.py" "$PROJ/"
(cd "$PROJ" && "$AMC" build cpo_load.am -o cpo_load > build.log 2>&1) || { grep -v warning "$PROJ/build.log" | grep -A5 error | head -30; exit 1; }

P0="${OCPI_LOAD_PORT:-18390}"
ulimit -n 65536 2>/dev/null
"$PROJ/cpo_load" "$P0" "$NLOC" "$NLOC" "$NLOC" "$NEMSP" 100 > "$BUILD_DIR/cpo.log" 2>&1 & CPID=$!
for _ in $(seq 1 600); do grep -q listening "$BUILD_DIR/cpo.log" && break; sleep 0.5; done
head -1 "$BUILD_DIR/cpo.log"
echo "load average before: $(cut -d' ' -f1-3 /proc/loadavg), $(nproc) CPUs"
python3 "$PROJ/loadgen.py" "$P0" $((P0 + 1)) "$NEMSP" "$SECS" --pid "$CPID" --status-rate "$RATE" "$@"
rc=$?
if grep -qiE "segmentation|abort|unhandled" "$BUILD_DIR/cpo.log"; then echo "the CPO crashed:"; tail -5 "$BUILD_DIR/cpo.log"; rc=1; fi
exit $rc
