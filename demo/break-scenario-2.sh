#!/usr/bin/env bash
# Scenario 2 — memory-limit kill (k8s OOMKilled equivalent): the api warms a
# 48 MB cache at startup while its address-space limit is only 40 MB, so the
# kernel-enforced limit kills it with MemoryError on every start.
# (Cgroup memory limits are unavailable in this VM — see README; the
#  RLIMIT_AS limit is enforced by the kernel, the crash is real, not simulated.)
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP="$DIR/demo/app"
python3 "$APP/supervisor.py" set api ALLOC_MB 48
python3 "$APP/supervisor.py" set-limit api 40
echo "injected: ALLOC_MB=48 with memory limit 40 MB (api dies with MemoryError)"
sleep 8
python3 "$APP/supervisor.py" status | python3 -c "import json,sys; s=json.load(sys.stdin)['services']['api']; print('api alive:', s['alive'], '| restarts:', s['restarts'], '| last_exit:', s['last_exit_code'], '| limit_mb:', s['memory_limit_mb'])"
grep -m2 -i "memoryerror" "$APP/state/api.log" || true
