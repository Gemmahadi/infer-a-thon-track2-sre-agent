"""Demo API service (stdlib only, no dependencies).

Behaviour is driven by env vars so faults can be injected by config only:
- APP_MODE=crash  -> exit(1) at startup with a realistic traceback
                    (CrashLoopBackOff equivalent: supervisor restarts it).
- ALLOC_MB=N      -> allocate + touch N MB at startup (cache warm-up);
                    under a small RLIMIT_AS this dies with MemoryError
                    (memory-limit kill; k8s equivalent: OOMKilled).
- PROBE_MODE=bad  -> /readyz returns 503 (bad readiness probe);
                    /healthz still 200 (process is alive, just never ready).

Endpoints: / (info), /healthz (liveness), /readyz (readiness).
Port from env PORT (default 8001).
"""

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8001"))
APP_MODE = os.environ.get("APP_MODE", "ok")
ALLOC_MB = int(os.environ.get("ALLOC_MB", "0"))
PROBE_MODE = os.environ.get("PROBE_MODE", "ok")

_holder = []  # keeps allocated memory alive


def warm_up():
    if ALLOC_MB > 0:
        buf = bytearray(ALLOC_MB * 1024 * 1024)
        for i in range(0, len(buf), 4096):
            buf[i] = 1
        _holder.append(buf)
        print(f"[api] warmed up {ALLOC_MB} MB cache", flush=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep stdout clean-ish
        sys.stderr.write("[api] %s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, {"status": "ok", "service": "api"})
        elif self.path == "/readyz":
            if PROBE_MODE == "bad":
                self._send(503, {"status": "not-ready",
                                 "reason": "probe misconfigured: /readyz failing"})
            else:
                self._send(200, {"status": "ready", "service": "api"})
        elif self.path == "/":
            self._send(200, {"service": "api", "version": "1.0.0",
                             "mode": APP_MODE, "alloc_mb": ALLOC_MB,
                             "probe": PROBE_MODE})
        else:
            self._send(404, {"error": "not found"})


if __name__ == "__main__":
    if APP_MODE == "crash":
        print("[api] FATAL: missing required config STRIPE_API_KEY", flush=True)
        traceback.print_exc = lambda *a, **k: None
        try:
            raise KeyError("STRIPE_API_KEY")
        except KeyError:
            traceback.print_exc()
        print("[api] container exited with code 1", flush=True)
        sys.exit(1)
    warm_up()
    print(f"[api] listening on :{PORT} mode={APP_MODE} alloc={ALLOC_MB}MB "
          f"probe={PROBE_MODE}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
