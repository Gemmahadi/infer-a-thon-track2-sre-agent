"""SIE client wrapper (self-hosted Superlinked Inference Engine).

Talks to the local SIE server (default http://localhost:8080) via the
official ``sie_sdk`` — the same calls proven in ../test_sie.py.

Gotchas handled here (see ../SIE-SELFHOST.md):
- ALL proxy env vars are unset on import: the sandbox proxy breaks
  localhost httpx calls (InvalidURL from the IPv6 bracket in no_proxy).
- Plain model ids only (``:default`` profiles are rejected by a local server).
- Small model variants only (models >~1.5 GB fail the server's 600 s load timeout).

Models (cached in ../hf-cache, ~780 MB total):
- encode:  sentence-transformers/all-MiniLM-L6-v2  (384-dim)
- rerank:  cross-encoder/ms-marco-MiniLM-L-6-v2
- extract: urchade/gliner_small-v2.1

No API key is needed (self-host) and none is read from anywhere.
"""

import os

# MUST happen before sie_sdk / httpx read the environment.
for _v in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
           "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
    os.environ.pop(_v, None)

import time

import numpy as np

ENCODE_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
EXTRACT_MODEL = "urchade/gliner_small-v2.1"

SIE_BASE_URL = os.environ.get("SIE_BASE_URL", "http://localhost:8080")


class SIEUnavailable(RuntimeError):
    """Raised when the SIE server cannot be reached after retries."""


class SIEClient:
    def __init__(self, base_url=SIE_BASE_URL, timeout=300.0, retries=3):
        self.base_url = base_url
        self.timeout = timeout
        self.retries = retries
        self._client = None
        self._encode_cache = {}

    def _get_client(self):
        if self._client is None:
            from sie_sdk import SIEClient as _SDKClient
            self._client = _SDKClient(self.base_url)
        return self._client

    def healthy(self, timeout=5.0):
        """True if the server answers /readyz with 'ok' (proxy-free urllib)."""
        import urllib.request
        try:
            with urllib.request.urlopen(
                    self.base_url.rstrip("/") + "/readyz", timeout=timeout) as r:
                return r.read().decode().strip().lower().startswith("ok")
        except Exception:
            return False

    def _call(self, label, fn):
        last = None
        for attempt in range(1, self.retries + 1):
            try:
                t0 = time.time()
                out = fn(self._get_client())
                return out, time.time() - t0
            except Exception as exc:  # noqa: BLE001 - retry then surface
                last = exc
                # Model still loading (503 MODEL_LOADING) is retryable; wait longer.
                time.sleep(10 * attempt)
        raise SIEUnavailable(
            f"SIE {label} failed after {self.retries} attempts: {last}")

    def encode(self, text):
        """Return the 384-dim dense embedding for one text (cached)."""
        if text in self._encode_cache:
            return self._encode_cache[text]
        from sie_sdk.types import Item
        out, _dt = self._call(
            "encode",
            lambda c: c.encode(ENCODE_MODEL, Item(text=text)))
        vec = np.array(out["dense"], dtype=np.float64)
        self._encode_cache[text] = vec
        return vec

    def encode_many(self, texts):
        return [self.encode(t) for t in texts]

    def rerank(self, query, docs):
        """Score docs against query. Returns list of {'item_id','score','rank'}."""
        from sie_sdk.types import Item
        out, _dt = self._call(
            "score",
            lambda c: c.score(RERANK_MODEL, Item(text=query),
                              [Item(text=d) for d in docs]))
        return out["scores"]

    def extract(self, text, labels):
        """GLiNER structured extraction. Returns list of entity dicts."""
        from sie_sdk.types import Item
        out, _dt = self._call(
            "extract",
            lambda c: c.extract(EXTRACT_MODEL, Item(text=text), labels=labels))
        return out.get("entities", [])


def cosine(a, b):
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(a @ b / (na * nb))
