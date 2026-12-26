"""Polite HTTP client: per-host rate limits, retries with backoff on 429/5xx/network errors, explicit timeouts."""
from __future__ import annotations

import gzip
import http.client
import random
import threading
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlparse

# requests per second allowed per host (published limits: SEC 10/s, FRED 120/min; stay under them)
RATE = {"data.sec.gov": 8.0, "www.sec.gov": 8.0, "query1.finance.yahoo.com": 1.0, "api.stlouisfed.org": 1.5}
RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass
class Response:
    url: str
    status: int
    body: bytes
    content_type: str
    attempts: int
    elapsed_ms: int


class HttpError(Exception):
    def __init__(self, msg: str, status: int | None = None, attempts: int = 0):
        super().__init__(msg)
        self.status, self.attempts = status, attempts


@dataclass
class Http:
    max_attempts: int = 5
    timeout: float = 60.0
    sleep: callable = time.sleep
    _last: dict = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _throttle(self, host: str):
        rate = RATE.get(host, 2.0)
        with self._lock:
            wait = self._last.get(host, 0) + 1.0 / rate - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            self._last[host] = time.monotonic()

    def get(self, url: str, headers: dict[str, str], secret_query: dict[str, str] | None = None) -> Response:
        """`secret_query` is added to the request only: the Response and every error carry the public `url`."""
        full = url + ("&" if "?" in url else "?") + urlencode(secret_query) if secret_query else url
        host = urlparse(url).hostname or ""
        hdrs = {"Accept-Encoding": "gzip", **headers}
        t0, last_err = time.monotonic(), None
        for attempt in range(1, self.max_attempts + 1):
            self._throttle(host)
            try:
                req = urllib.request.Request(full, headers=hdrs)
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    body = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                    return Response(url, r.status, body, r.headers.get("Content-Type", ""), attempt, int((time.monotonic() - t0) * 1000))
            except urllib.error.HTTPError as e:
                last_err = HttpError(f"HTTP {e.code} for {url}", e.code, attempt)
                if e.code not in RETRY_STATUS:
                    raise last_err
                retry_after = e.headers.get("Retry-After") if e.headers else None
                delay = float(retry_after) if retry_after and retry_after.isdigit() else None
            # HTTPException / EOFError / BadGzipFile / zlib.error: the body was cut off or damaged on the way
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, EOFError, gzip.BadGzipFile, zlib.error) as e:
                last_err, delay = HttpError(f"network error for {url}: {e!r}", None, attempt), None
            if attempt < self.max_attempts:
                self.sleep(delay if delay is not None else min(60.0, 2 ** attempt + random.random()))
        last_err.attempts = self.max_attempts
        raise last_err
