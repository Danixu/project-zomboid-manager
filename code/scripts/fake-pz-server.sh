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
# Compatible with any POSIX shell (busybox ash in Alpine included).

echo "[fake-pz] Fake Project Zomboid server started (pid $$)"
echo "[fake-pz] arguments: $*"
echo "[fake-pz] Simulating a running server; this process never exits on its own."

# Never stop: block forever on an empty stream. Single process (exec).
exec tail -f /dev/null
