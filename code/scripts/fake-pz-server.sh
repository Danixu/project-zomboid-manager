#!/bin/sh
# Fake Project Zomboid server for development.
#
# Simulates a Project Zomboid server process that is up and running WITHOUT
# needing a real PZ install inside the container. It prints a small banner
# (captured by the manager into run/pz-server.log) and then never stops,
# until it is killed.
#
# Point PZ_SERVER_BINARY at this file, e.g.:
#   PZ_SERVER_BINARY=/app/scripts/fake-pz-server.sh
#
# Simulate a version (any string; PZ itself prints e.g. "version=41.78.16"):
#   PZ_FAKE_VERSION=41.78.16            -> emits "version=41.78.16 demo=false"
#   ./fake-pz-server.sh --version       -> prints the version and exits 0
# The manager reads the version back from run/pz-server.log (or PZ_VERSION,
# or a version.txt); see server/pz_server.py get_pz_version().
#
# Simulate startup FAILURES to exercise the manager's retry logic
# (start_server(): retry up to PZ_START_RETRIES=5, PZ_RETRY_DELAY=2s):
#   PZ_FAKE_ALWAYS_FAIL=1                       -> always exit non-zero, never start
#   PZ_FAKE_FAIL_RATE=0.5                       -> ~50% chance to exit non-zero each start
#   PZ_FAKE_FAIL_EXIT_CODE=1                    -> exit code used when failing
#
# Compatible with any POSIX shell (busybox ash in Alpine included).

FAKE_VERSION="${PZ_FAKE_VERSION:-41.78.16}"

# Version probe (for the test bash / manual checks; note: the manager does
# NOT call --version on a real PZ, it parses output instead).
if [ "${1:-}" = "--version" ] || [ "${1:-}" = "-version" ]; then
    echo "$FAKE_VERSION"
    exit 0
fi

# --- simulated startup failure (to test retries) ----------------------
FAIL_EXIT="${PZ_FAKE_FAIL_EXIT_CODE:-1}"

if [ "${PZ_FAKE_ALWAYS_FAIL:-0}" = "1" ] || [ "${PZ_FAKE_ALWAYS_FAIL:-0}" = "true" ]; then
    echo "[fake-pz] simulated failure (PZ_FAKE_ALWAYS_FAIL)" >&2
    exit "$FAIL_EXIT"
fi

FAIL_RATE="${PZ_FAKE_FAIL_RATE:-0}"
if [ "$FAIL_RATE" != "0" ]; then
    # Portable random 0..1 via awk; trigger if rand() < rate.
    if awk -v rate="$FAIL_RATE" 'BEGIN{ srand(); exit (rand() < rate ? 0 : 1) }'; then
        echo "[fake-pz] simulated random failure (PZ_FAKE_FAIL_RATE=$FAIL_RATE)" >&2
        exit "$FAIL_EXIT"
    fi
fi
# ----------------------------------------------------------------------

echo "[fake-pz] Fake Project Zomboid server started (pid $$)"
echo "[fake-pz] arguments: $*"
echo "[fake-pz] Simulating a running server; this process never exits on its own."
# Emit a PZ-style version line -> captured into run/pz-server.log:
echo "version=$FAKE_VERSION demo=false"

# Never stop: block forever on an empty stream. Single process (exec).
exec tail -f /dev/null
