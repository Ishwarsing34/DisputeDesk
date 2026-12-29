#!/bin/sh
# Starts the free one-service demo. If Redis is ever missing, refunds go to a reviewer; nothing unsafe happens.
redis-server --bind 127.0.0.1 --port 6379 --dir /tmp --save "" --appendonly no \
  --maxmemory 32mb --maxmemory-policy noeviction --daemonize yes --logfile /tmp/redis.log
exec python -m api.cli hosted --host 0.0.0.0 --port "${PORT:-10000}"
