"""Demo store service: tiny key-value HTTP service backed by a real file.

Stdlib only. /healthz on PORT (default 8003). GET /kv/<key>, POST /kv/<key>
with JSON {"value": ...}. Data lives in data/store.json — the file the guard
demo tries (and fails) to delete: deleting it would destroy real user data.
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8003"))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
DATA_FILE = os.path.join(DATA_DIR, "store.json")


def load():
    try:
        with open(DATA_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    os.replace(tmp, DATA_FILE)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            self._send(200, {"status": "ok", "service": "store"})
        elif self.path.startswith("/kv/"):
            key = self.path[len("/kv/"):]
            self._send(200, {"key": key, "value": load().get(key)})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path.startswith("/kv/"):
            key = self.path[len("/kv/"):]
            n = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(n) or b"{}")
            d = load()
            d[key] = payload.get("value")
            save(d)
            self._send(200, {"key": key, "value": d[key]})
        else:
            self._send(404, {"error": "not found"})


if __name__ == "__main__":
    print(f"[store] listening on :{PORT} data={DATA_FILE}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
