"""Security utilities: rate limiting, HTTP security headers, and upload/input validation."""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from flask import Response

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class SlidingWindowRateLimiter:
    """Thread-safe in-memory rate limiter keyed by (bucket, client_ip)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def allow(self, bucket: str, key: str, max_requests: int, window_seconds: int) -> bool:
        now = time.monotonic()
        cutoff = now - window_seconds
        composite = (bucket, key)
        with self._lock:
            q = self._hits.get(composite)
            if q is None:
                q = deque()
                self._hits[composite] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_requests:
                return False
            q.append(now)
            if len(self._hits) > 5000:
                self._prune_empty(cutoff)
            return True

    def _prune_empty(self, cutoff: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or q[-1] <= cutoff]
        for k in stale:
            self._hits.pop(k, None)


def is_valid_image_bytes(header: bytes) -> bool:
    """Verify magic bytes match PNG, JPEG, GIF, or WEBP."""
    if len(header) < 12:
        return False
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if header.startswith(b"\xff\xd8\xff"):
        return True
    if header.startswith((b"GIF87a", b"GIF89a")):
        return True
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return True
    return False


def sanitize_hex_color(raw: str | None, fallback: str = "#5b8cff") -> str:
    val = (raw or "").strip()
    return val if _HEX_COLOR_RE.match(val) else fallback


def apply_security_headers(response: Response, https_only: bool = False) -> Response:
    """Attach defensive security headers to every HTTP response."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    if https_only:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response
