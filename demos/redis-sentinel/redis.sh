#!/bin/sh
# One Redis of the three. n1 begins as the master; after that the configuration file is Redis's and Sentinel's own.
set -eu
dir=${NR_DATA:-/data}/$NR_NODE
mkdir -p "$dir"
if [ ! -f "$dir/redis.conf" ]; then
    {
        echo "bind 0.0.0.0"
        echo "protected-mode no"
        echo "dir $dir"
        echo "appendonly yes"
        echo "appendfsync everysec"
        echo "repl-diskless-sync yes"
        echo "repl-diskless-sync-delay 0"
        echo "repl-ping-replica-period 1"
        echo "repl-timeout ${REPL_TIMEOUT:-5}"
        echo "hz ${HZ:-10}"
        echo "min-replicas-to-write ${MIN_REPLICAS:-0}"
        echo "min-replicas-max-lag ${MAX_LAG:-10}"
        [ "$NR_NODE" = n1 ] || echo "replicaof 10.200.0.1 6379"
    } > "$dir/redis.conf"
fi
exec redis-server "$dir/redis.conf"
