#!/usr/bin/env bash
# ensure_sie.sh — make sure the self-hosted SIE server answers /readyz,
# starting it (systemd transient unit) if it does not. Idempotent.
# The server is SIGKILLed from time to time under memory pressure from other
# jobs on this shared VM; every harness stage calls this first.
set -euo pipefail
SIE_DIR="${SIE_DIR:-$HOME/workspace/prize-runs/infer-a-thon}"
if env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY -u no_proxy -u NO_PROXY \
     curl -sf -m 5 http://localhost:8080/readyz >/dev/null 2>&1; then
  echo "SIE already up"
  exit 0
fi
echo "SIE down — (re)starting..."
systemctl reset-failed sie-server-test 2>/dev/null || true
cd "$SIE_DIR"
systemd-run --unit=sie-server-test --property=EnvironmentFile="$PWD/sie-proxy.env" \
  --working-directory="$PWD" \
  env SIE_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 HF_HOME="$PWD/hf-cache" \
  ./sie-venv/bin/sie-server serve > server.log 2>&1 || true
for i in $(seq 1 40); do
  sleep 15
  if env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u all_proxy -u ALL_PROXY -u no_proxy -u NO_PROXY \
       curl -sf -m 5 http://localhost:8080/readyz >/dev/null 2>&1; then
    echo "SIE ready after $((i * 15))s"
    exit 0
  fi
  echo "waiting for SIE... $((i * 15))s"
done
echo "SIE FAILED to start" >&2
exit 1
