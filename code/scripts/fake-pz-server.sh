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
# Compatible with any POSIX shell (busybox ash in Alpine included).

FAKE_VERSION="${PZ_FAKE_VERSION:-41.78.16}"

# Version probe (for the test bash / manual checks; note: the manager does
# NOT call --version on a real PZ, it parses output instead).
if [ "${1:-}" = "--version" ] || [ "${1:-}" = "-version" ]; then
    echo "$FAKE_VERSION"
    exit 0
fi

echo "[fake-pz] Fake Project Zomboid server started (pid $$)"
echo "[fake-pz] arguments: $*"
echo "[fake-pz] Simulating a running server; this process never exits on its own."
# Emit a PZ-style version line -> captured into run/pz-server.log:
echo "version=$FAKE_VERSION demo=false"

# Never stop: block forever on an empty stream. Single process (exec).
exec tail -f /dev/null
