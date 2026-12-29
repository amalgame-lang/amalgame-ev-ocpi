#!/bin/bash
# amalgame-ev-ocpi — test runner. Exits non-zero on any failure.
#
#   tests/run_tests.sh [amc]
#
# Needs amc 0.9.5+, python3, Linux. Dependencies come from sibling
# checkouts (../amalgame-web, ../amalgame-net-http, ...) or from
# ~/.amalgame/packages. Ports: OCPI_TEST_PORT (default 18300) and the
# following ones, up to +20.
#
# Optional: the PostgreSQL store test runs when psql can reach a database
# (PGHOST / PGUSER / PGPASSWORD / PGDATABASE, or DATABASE_URL); set
# PGDATABASE to a database the test may use (the table ocpi_docs is
# dropped and recreated). The bridge test needs amalgame-ev-ocpp and
# amalgame-net-websocket.
set -u

if [ $# -ge 1 ]; then AMC="$1"
elif [ -n "${AMC:-}" ]; then :
elif command -v amc >/dev/null 2>&1; then AMC="$(command -v amc)"
else echo "ERROR: amc not found." >&2; exit 2
fi
AMC="$(cd "$(dirname "$AMC")" && pwd)/$(basename "$AMC")"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PKG_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BUILD_DIR="$(mktemp -d -t ocpi-tests-XXXXXX)"
PIDS=""
cleanup() { for p in $PIDS; do kill "$p" 2>/dev/null; done; rm -rf "$BUILD_DIR"; }
trap cleanup EXIT
# amc writes package objects to $TMPDIR/amc-pkg-<version>-<name>.o: a
# private TMPDIR keeps concurrent builds of other checkouts out
export TMPDIR="$BUILD_DIR"

GREEN='\033[0;32m'; RED='\033[0;31m'; NC='\033[0m'
PASS=0; FAIL=0

echo "amalgame-ev-ocpi tests — $("$AMC" --version 2>&1 | head -1)"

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
{ echo '[package]'; echo 'name = "ocpi-tests"'; echo 'version = "0.0.1"'; echo; echo '[dependencies]'; } > "$PROJ/amalgame.toml"
: > "$PROJ/amalgame.lock"
add_pkg() {
    local name="$1" dir="$2" tag
    tag="v$(pkg_version "$dir")"
    mkdir -p "$CACHE/$name"
    ln -sfn "$dir" "$CACHE/$name/${tag}_deadbeef"
    printf '[[package]]\nname = "%s"\ngit  = "github.com/amalgame-lang/%s"\ntag  = "%s"\nrev  = "deadbeefcafebabe0000000000000000000000ab"\n\n' \
        "$name" "$name" "$tag" >> "$PROJ/amalgame.lock"
    printf '%s = { git = "github.com/amalgame-lang/%s", tag = "%s" }\n' "$name" "$name" "$tag" >> "$PROJ/amalgame.toml"
    echo "  $name $tag  $dir"
}
add_pkg amalgame-ev-ocpi "$PKG_ROOT"
for dep in amalgame-web amalgame-net-http amalgame-threading amalgame-async amalgame-tls amalgame-crypto \
           amalgame-datetime amalgame-random amalgame-logging amalgame-database-nosql-redis amalgame-compress; do
    d="$(find_pkg "$dep")"
    if [ -z "$d" ]; then echo "ERROR: $dep not found (sibling checkout or ~/.amalgame/packages)" >&2; exit 2; fi
    add_pkg "$dep" "$d"
done
OPT=""
for dep in amalgame-database-postgresql amalgame-ev-ocpp amalgame-net-websocket; do
    d="$(find_pkg "$dep")"
    if [ -n "$d" ]; then add_pkg "$dep" "$d"; OPT="$OPT $dep"; fi
done
export AMALGAME_PACKAGES_DIR="$BUILD_DIR/cache"

build() {   # build <name> [source dir]
    cp "${2:-$SCRIPT_DIR}/$1.am" "$PROJ/"
    (cd "$PROJ" && "$AMC" build "$1.am" -o "$1" > "$1.log" 2>&1)
    if [ ! -x "$PROJ/$1" ]; then
        echo -e "${RED}FAIL${NC} build $1"; grep -v warning "$PROJ/$1.log" | grep -A5 error | head -30
        FAIL=$((FAIL + 1))
        return 1
    fi
}

tally() {   # tally <output>
    echo "$1" | grep -E '^\[(PASS|FAIL)\]' | sed -e "s/^\[PASS\]/  $(printf "$GREEN")PASS$(printf "$NC")/" -e "s/^\[FAIL\]/  $(printf "$RED")FAIL$(printf "$NC")/"
    PASS=$((PASS + $(echo "$1" | grep -c '^\[PASS\]')))
    FAIL=$((FAIL + $(echo "$1" | grep -c '^\[FAIL\]')))
}

wait_port() { for _ in $(seq 1 100); do (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null && return 0; sleep 0.1; done; return 1; }

# Servers listen with SO_REUSEPORT (amalgame-net-http): a second server on
# a port that is still taken (a concurrent run, a server of an earlier run
# that did not stop) binds without an error and the kernel shares the
# connections between the two. Fail loudly instead.
ports_free() {   # ports_free <name> <port>...
    local name="$1" p; shift
    for p in "$@"; do
        if (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null; then
            echo -e "${RED}FAIL${NC} $name: port $p is already in use (another run on the same ports?)"; FAIL=$((FAIL + 1))
            return 1
        fi
    done
}

# SIGTERM, then wait for the exit (a server that outlives its run keeps
# its ports and takes connections of the next run).
stop() {   # stop <name> <pid>
    kill "$2" 2>/dev/null
    for _ in $(seq 1 150); do kill -0 "$2" 2>/dev/null || { wait "$2" 2>/dev/null; return 0; }; sleep 0.1; done
    echo -e "${RED}FAIL${NC} $1 did not stop within 15 s of SIGTERM"; FAIL=$((FAIL + 1))
    kill -9 "$2" 2>/dev/null; wait "$2" 2>/dev/null
}

crashed() {   # crashed <log>
    if grep -qiE "segmentation|abort|unhandled|double free" "$1"; then
        echo -e "${RED}FAIL${NC} $(basename "$1") shows a crash:"; tail -5 "$1"; FAIL=$((FAIL + 1))
    fi
}

P0="${OCPI_TEST_PORT:-18300}"
cp "$SCRIPT_DIR/emsp_test.py" "$PROJ/"

echo; echo "── unit: helpers, validation, conversions, store ──"
if build unit_test; then
    OUT="$("$PROJ/unit_test" 2>&1)"
    tally "$OUT"
    echo "$OUT" | grep -q "unit tests done" || { echo -e "${RED}FAIL${NC} unit_test did not finish"; FAIL=$((FAIL + 1)); }
fi

echo; echo "── CPO against fake eMSPs, 2.1.1 / 2.2.1 / 2.3.0 ──"
if build cpo_server && ports_free cpo_server "$P0"; then
    "$PROJ/cpo_server" "$P0" > "$BUILD_DIR/cpo.log" 2>&1 & CPID=$!; PIDS="$PIDS $CPID"
    wait_port "$P0"
    OUT="$(cd "$PROJ" && timeout 300 python3 emsp_test.py "$P0" $((P0 + 11)) 2>&1)"
    tally "$OUT"
    echo "$OUT" | grep -E '^PASS: [0-9]+ FAIL: 0$' >/dev/null || { echo -e "${RED}FAIL${NC} emsp_test.py did not pass"; echo "$OUT" | tail -3; FAIL=$((FAIL + 1)); }
    stop cpo_server "$CPID"
    crashed "$BUILD_DIR/cpo.log"
fi

echo; echo "── PostgreSQL store (examples/pg-store) ──"
if [[ "$OPT" == *amalgame-database-postgresql* ]] && build pg_cpo "$PKG_ROOT/examples/pg-store"; then
    echo -e "  ${GREEN}PASS${NC} examples/pg-store builds"; PASS=$((PASS + 1))
    if command -v psql >/dev/null 2>&1 && psql -qAtc "select 1" >/dev/null 2>&1; then
        cp "$SCRIPT_DIR/pg_test.py" "$PROJ/"
        OUT="$(cd "$PROJ" && timeout 120 python3 pg_test.py $((P0 + 5)) $((P0 + 15)) "$PROJ/pg_cpo" 2>&1)"
        tally "$OUT"
        echo "$OUT" | grep -E '^PASS: [0-9]+ FAIL: 0$' >/dev/null || { echo -e "${RED}FAIL${NC} pg_test.py did not pass"; echo "$OUT" | tail -3; FAIL=$((FAIL + 1)); }
    else
        echo "  PostgreSQL not reachable: store test skipped"
    fi
else
    echo "  amalgame-database-postgresql not found: skipped"
fi

echo; echo "── OCPP <-> OCPI bridge (examples/bridge) ──"
if [[ "$OPT" == *amalgame-ev-ocpp* ]] && [[ "$OPT" == *amalgame-net-websocket* ]] && build bridge "$PKG_ROOT/examples/bridge" \
   && ports_free bridge $((P0 + 2)) $((P0 + 3)); then
    echo -e "  ${GREEN}PASS${NC} examples/bridge builds"; PASS=$((PASS + 1))
    cp "$SCRIPT_DIR/bridge_test.py" "$PROJ/"
    STATION=""
    if build bridge_station; then STATION="$PROJ/bridge_station"; fi
    OCPP_PORT=$((P0 + 2)) OCPI_PORT=$((P0 + 3)) OCPI_TOKEN_A=BRIDGE-A "$PROJ/bridge" > "$BUILD_DIR/bridge.log" 2>&1 & BPID=$!; PIDS="$PIDS $BPID"
    wait_port $((P0 + 3))
    OUT="$(cd "$PROJ" && timeout 180 python3 bridge_test.py $((P0 + 3)) $((P0 + 16)) $((P0 + 2)) $STATION 2>&1)"
    tally "$OUT"
    echo "$OUT" | grep -E '^PASS: [0-9]+ FAIL: 0$' >/dev/null || { echo -e "${RED}FAIL${NC} bridge_test.py did not pass"; echo "$OUT" | tail -3; echo "  bridge.log:"; tail -20 "$BUILD_DIR/bridge.log" | sed "s/^/    /"; FAIL=$((FAIL + 1)); }
    stop bridge "$BPID"
    crashed "$BUILD_DIR/bridge.log"
else
    [[ "$OPT" == *amalgame-ev-ocpp* ]] && [[ "$OPT" == *amalgame-net-websocket* ]] || echo "  amalgame-ev-ocpp / amalgame-net-websocket not found: skipped"
fi

echo
echo "PASS: $PASS  FAIL: $FAIL"
[ "$FAIL" -eq 0 ] && [ "$PASS" -gt 0 ]
