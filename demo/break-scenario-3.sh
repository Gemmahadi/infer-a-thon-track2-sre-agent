#!/usr/bin/env bash
# Scenario 3 — bad readiness probe / stuck rollout: the api's readiness probe
# is misconfigured so /readyz returns 503; the process is alive but never
# becomes Ready, so the deploy never completes.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP="$DIR/demo/app"
python3 "$APP/supervisor.py" set api PROBE_MODE bad
echo "injected: PROBE_MODE=bad (api alive, /readyz 503, deploy stuck)"
sleep 6
python3 "$APP/supervisor.py" status | python3 -c "import json,sys; s=json.load(sys.stdin)['services']['api']; print('api alive:', s['alive'], '| health_ok:', s['health_ok'], '| ready_ok:', s['ready_ok'])"
curl -s -o /dev/null -w "GET /readyz -> HTTP %{http_code}\n" http://127.0.0.1:8001/readyz || true
