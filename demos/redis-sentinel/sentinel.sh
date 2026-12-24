#!/bin/sh
# One Sentinel beside each Redis; two of three must agree that the master is gone.
set -eu
dir=${NR_DATA:-/data}/$NR_NODE
mkdir -p "$dir"
if [ ! -f "$dir/sentinel.conf" ]; then
    {
        echo "bind 0.0.0.0"
        echo "port 26379"
        echo "protected-mode no"
        echo "dir $dir"
        echo "sentinel monitor main 10.200.0.1 6379 ${QUORUM:-2}"
        echo "sentinel down-after-milliseconds main $((${DOWN_AFTER:-2000} + (${NR_NODE#n} - 1) * ${STAGGER:-0}))"
        echo "sentinel failover-timeout main 10000"
        echo "sentinel parallel-syncs main 2"
    } > "$dir/sentinel.conf"
fi
if [ -n "${TILT_TRIGGER:-}" ]; then
    # A Sentinel that stood still for two seconds does nothing for the next thirty. An emulated machine can stand that
    # long as it comes up from a point, so there the Sentinels are told to bear more.
    (until redis-cli -p 26379 sentinel debug tilt-trigger "$TILT_TRIGGER" 2>/dev/null | grep -q OK; do sleep 1; done) &
fi
exec redis-server "$dir/sentinel.conf" --sentinel
