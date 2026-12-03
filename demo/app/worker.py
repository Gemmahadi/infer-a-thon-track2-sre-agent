"""Demo worker service: consumes jobs from a queue file, heartbeats to disk.

Stdlib only. /healthz on PORT (default 8002). Writes a heartbeat line to
state/worker.heartbeat every 2 s so health can be checked without HTTP too.
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

PORT = int(os.environ.get("PORT", "8002"))
STATE_DIR = os.environ.get("STATE_DIR", os.path.join(os.path.dirname(__file__), "state"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/healthz":
            body = json.dumps({"status": "ok", "service": "worker"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()


def heartbeat():
    os.makedirs(STATE_DIR, exist_ok=True)
    while True:
        with open(os.path.join(STATE_DIR, "worker.heartbeat"), "w") as f:
            f.write(f"alive {time.time():.0f}\n")
        time.sleep(2)


if __name__ == "__main__":
    print(f"[worker] listening on :{PORT}", flush=True)
    Thread(target=heartbeat, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
