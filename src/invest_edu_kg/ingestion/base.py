"""HTTP client with on-disk atomic cache, rate limiting, retries, and backoff."""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from invest_edu_kg.timeutil import now_utc

SENSITIVE_QUERY_KEYS = {"api_key", "apikey", "x_cg_demo_api_key", "key", "token"}


def sha1_hex(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def strip_sensitive_params(url: str) -> str:
    """Remove API keys or tokens from URL query parameters before caching/logging."""
    parts = urlsplit(url)
    filtered = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in SENSITIVE_QUERY_KEYS
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered), parts.fragment))


def normalize_url(url: str) -> str:
    """Normalise URL for deterministic event/source IDs."""
    parts = urlsplit((url or "").strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parts.path.rstrip("/") or "/"
    filtered = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}
    ]
    return urlunsplit((scheme, netloc, path, urlencode(sorted(filtered)), ""))


@dataclass
class CachedResponse:
    request_url: str
    retrieved_at_utc: str
    http_status: int
    sha256: str
    content_type: str
    body: str
    from_cache: bool = False


class CachedHttpClient:
    """Polite synchronous HTTP client with atomic JSON cache and exponential backoff."""

    def __init__(
        self,
        *,
        connect_timeout: float = 10.0,
        read_timeout: float = 30.0,
        max_retries: int = 5,
        backoff_base_sec: float = 2.0,
        user_agent: str = "invest-edu-kg/0.1 (educational local prototype)",
    ) -> None:
        self._timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=10.0, pool=10.0)
        self._max_retries = max_retries
        self._backoff_base_sec = backoff_base_sec
        self._headers = {"User-Agent": user_agent}
        self._last_request_ts: dict[str, float] = {}
        self._client = httpx.Client(timeout=self._timeout, headers=self._headers, follow_redirects=True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CachedHttpClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _respect_rate_limit(self, source_key: str, min_delay_sec: float) -> None:
        if min_delay_sec <= 0:
            return
        last = self._last_request_ts.get(source_key)
        if last is not None:
            elapsed = time.monotonic() - last
            wait = min_delay_sec - elapsed
            if wait > 0:
                time.sleep(wait)

    def get_cached(
        self,
        *,
        source_key: str,
        url: str,
        cache_path: Path,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        min_delay_sec: float = 1.0,
        force_refresh: bool = False,
    ) -> CachedResponse:
        if not force_refresh and cache_path.exists():
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            if int(raw.get("http_status", 0)) == 200:
                return CachedResponse(
                    request_url=raw["request_url"],
                    retrieved_at_utc=raw["retrieved_at_utc"],
                    http_status=int(raw["http_status"]),
                    sha256=raw["sha256"],
                    content_type=raw.get("content_type", ""),
                    body=raw["body"],
                    from_cache=True,
                )

        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            self._respect_rate_limit(source_key, min_delay_sec)
            try:
                resp = self._client.get(url, params=params, headers=headers)
                self._last_request_ts[source_key] = time.monotonic()
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                self._sleep_backoff(attempt, retry_after=None)
                continue

            if resp.status_code == 200:
                body = resp.text
                clean_url = strip_sensitive_params(str(resp.request.url))
                wrapper = {
                    "request_url": clean_url,
                    "retrieved_at_utc": now_utc(),
                    "http_status": resp.status_code,
                    "sha256": sha256_hex(body),
                    "content_type": resp.headers.get("content-type", ""),
                    "body": body,
                }
                self._write_atomic(cache_path, wrapper)
                return CachedResponse(
                    request_url=wrapper["request_url"],
                    retrieved_at_utc=wrapper["retrieved_at_utc"],
                    http_status=wrapper["http_status"],
                    sha256=wrapper["sha256"],
                    content_type=wrapper["content_type"],
                    body=body,
                    from_cache=False,
                )

            if resp.status_code in (429, 500, 502, 503, 504):
                retry_after = self._parse_retry_after(resp.headers.get("Retry-After"))
                last_error = httpx.HTTPStatusError(
                    f"HTTP {resp.status_code}: {resp.text[:200]}",
                    request=resp.request,
                    response=resp,
                )
                if attempt < self._max_retries - 1:
                    self._sleep_backoff(attempt, retry_after=retry_after)
                    continue
                raise last_error

            resp.raise_for_status()

        assert last_error is not None
        raise last_error

    def _parse_retry_after(self, value: str | None) -> float | None:
        if not value:
            return None
        try:
            return max(0.0, float(value.strip()))
        except ValueError:
            return None

    def _sleep_backoff(self, attempt: int, retry_after: float | None) -> None:
        base = self._backoff_base_sec * (2**attempt)
        jitter = random.uniform(0.0, 0.5 * self._backoff_base_sec)
        delay = max(base + jitter, retry_after or 0.0)
        time.sleep(min(delay, 60.0))

    @staticmethod
    def _write_atomic(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
