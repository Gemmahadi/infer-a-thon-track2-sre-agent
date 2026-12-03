#!/usr/bin/env bash
# setup.sh — rebuild the whole demo from zero (also after a VM restart):
#   1. start the SIE server if it is not answering /readyz
#   2. (re)start the supervisor daemon + demo services from the known-good config
#   3. wait until all services are healthy (HTTP 200)
#
# Usage: bash scripts/setup.sh
# Env: SIE_DIR (default: parent of track2, i.e. the infer-a-thon dir)
set -euo pipefail
TRACK2="$(cd "$(dirname "$0")/.." && pwd)"
SIE_DIR="${SIE_DIR:-$(dirname "$TRACK2")}"
APP="$TRACK2/demo/app"
PY="${SIE_VENV_PYTHON:-$SIE_DIR/sie-venv/bin/python}"
export PATH="$TRACK2/tools/docker:$PATH"

echo "== 1. SIE server =="
bash "$TRACK2/scripts/ensure_sie.sh"

echo "== 2. demo services =="
# Known-good config from scratch, ALWAYS (a previous run may have left a
# fault injected; setup must start from healthy, whatever happened before).
mkdir -p "$APP/state" "$APP/data"
cat > "$APP/services.json" <<'EOF'
{"services":{"api":{"cmd":["api.py"],"env":{"ALLOC_MB":"0","APP_MODE":"ok","PORT":"8001","PROBE_MODE":"ok"},"health":"/healthz","memory_limit_mb":0,"port":8001,"ready":"/readyz"},"store":{"cmd":["store.py"],"env":{"PORT":"8003"},"health":"/healthz","memory_limit_mb":0,"port":8003,"ready":"/healthz"},"worker":{"cmd":["worker.py"],"env":{"PORT":"8002"},"health":"/healthz","memory_limit_mb":0,"port":8002,"ready":"/healthz"}},"version":1}
EOF
# Bump the version past whatever the running supervisor last saw, so the
# config change is picked up even if the file content matches the old one.
python3 - "$APP/services.json" <<'PYEOF'
import json, sys
p = sys.argv[1]
cfg = json.load(open(p))
cfg["version"] = int(cfg.get("version", 0)) + 1
json.dump(cfg, open(p, "w"), indent=2)
print("services.json version:", cfg["version"])
PYEOF
# Seed the store with one real record so the guard demo has data to protect.
if [ ! -f "$APP/data/store.json" ]; then
  echo '{"demo-key": "demo-value"}' > "$APP/data/store.json"
fi

# Stop any old supervisor (bracket trick so pgrep does not match this shell).
SUP_PID="$(pgrep -f "supervisor.py daemo[n]" || true)"
if [ -n "$SUP_PID" ]; then echo "stopping old supervisor pid $SUP_PID"; kill $SUP_PID || true; sleep 3; fi
# Stop leftover service processes via their pid files (never pkill -f: the
# pattern would match this script's own command line and kill it).
for pf in "$APP/state/"*.pid; do
  [ -f "$pf" ] || continue
  pid="$(cat "$pf" 2>/dev/null || true)"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null || true; fi
done
sleep 2
nohup python3 "$APP/supervisor.py" daemon > "$APP/state/supervisor.log" 2>&1 &
echo "supervisor pid $!"

echo "== 3. wait healthy =="
for i in $(seq 1 30); do
  sleep 2
  if python3 "$APP/supervisor.py" status 2>/dev/null | python3 -c "
import json,sys
s=json.load(sys.stdin)['services']
ok=all(v.get('health_ok') and v.get('ready_ok') for v in s.values())
sys.exit(0 if ok else 1)" 2>/dev/null; then
    echo "all services healthy:"
    python3 "$APP/supervisor.py" status
    exit 0
  fi
done
echo "services did NOT become healthy:"; python3 "$APP/supervisor.py" status || true
exit 1
