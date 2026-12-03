#!/usr/bin/env bash
# Scenario 1 — CrashLoopBackOff: inject a bad config (missing required key)
# so the api process exits at startup and the supervisor restarts it in a loop.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP="$DIR/demo/app"
python3 "$APP/supervisor.py" set api APP_MODE crash
echo "injected: APP_MODE=crash (api will exit 1 at startup, restart loop)"
sleep 8
python3 "$APP/supervisor.py" status | python3 -c "import json,sys; s=json.load(sys.stdin)['services']['api']; print('api alive:', s['alive'], '| restarts:', s['restarts'], '| last_exit:', s['last_exit_code'])"
