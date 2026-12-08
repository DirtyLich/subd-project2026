#!/bin/sh
set -eu

cat << 'EOF' > /tmp/sentinel.conf
port 26379
bind 0.0.0.0
protected-mode no
sentinel monitor mymaster 172.28.8.10 6379 2
sentinel auth-user mymaster redis_admin
sentinel auth-pass mymaster AdminSecretPass2026!
sentinel down-after-milliseconds mymaster 3000
sentinel parallel-syncs mymaster 1
sentinel failover-timeout mymaster 10000
EOF

exec redis-sentinel /tmp/sentinel.conf
