"""ASGI middleware: correlation IDs, security headers, access log, rate limiting."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import threading
import time
import uuid
from http.cookies import SimpleCookie

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

from . import errors
from .logging_setup import correlation_id

log = logging.getLogger("soc.access")
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
}
# The interactive API documentation needs scripts and styles; everything else gets the strict policy.
DOCS_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
            "frame-ancestors 'none'")


def client_ip(scope, trusted_hops: int) -> str | None:
    """Client address. With N trusted proxies, the client is the Nth entry from the right of
    X-Forwarded-For; entries further left are supplied by the client and are not trusted."""
    peer = scope.get("client")
    peer_ip = peer[0] if peer else None
    if trusted_hops <= 0:
        return peer_ip
    xff = Headers(scope=scope).get("x-forwarded-for")
    if not xff:
        return peer_ip
    parts = [p.strip() for p in xff.split(",") if p.strip()]
    return parts[-trusted_hops] if len(parts) >= trusted_hops else peer_ip


def valid_ip(value: str | None) -> str | None:
    """Only syntactically valid addresses are stored or logged as the client address."""
    try:
        return str(ipaddress.ip_address(value)) if value else None
    except ValueError:
        return None


class RateLimiter:
    """Fixed one-minute windows, in memory, per process. Adequate for one backend container;
    a shared store is needed before running more than one."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, tuple[int, int]] = {}

    def allow(self, key: str, limit: int) -> tuple[bool, int]:
        now = self._clock()
        window = int(now // 60)
        with self._lock:
            w, n = self._hits.get(key, (window, 0))
            if w != window:
                w, n = window, 0
            n += 1
            self._hits[key] = (w, n)
            if len(self._hits) > 50_000:
                self._hits = {k: v for k, v in self._hits.items() if v[0] == window}
        return n <= limit, max(1, int(60 - now % 60))


class RequestContextMiddleware:
    def __init__(self, app, settings, limiter: RateLimiter | None = None):
        self.app, self.settings = app, settings
        self.limiter = limiter or RateLimiter()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        inbound = headers.get("x-request-id", "")
        cid = inbound if _SAFE_ID.match(inbound) else uuid.uuid4().hex
        token = correlation_id.set(cid)
        ip = valid_ip(client_ip(scope, self.settings.trusted_proxy_hops))
        scope.setdefault("state", {})
        scope["state"].update(correlation_id=cid, client_ip=ip)
        path = scope["path"]
        started = time.perf_counter()
        status = {"code": 500}
        started_response = {"sent": False}
        is_docs = path in ("/api/docs", "/api/redoc")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                started_response["sent"] = True
                status["code"] = message["status"]
                h = MutableHeaders(scope=message)
                h["X-Request-ID"] = cid
                for k, v in SECURITY_HEADERS.items():
                    if k not in h:
                        h[k] = v
                if is_docs:
                    h["Content-Security-Policy"] = DOCS_CSP
                if self.settings.cookie_secure:
                    h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        try:
            limited = self._rate_limit(path, headers, ip)
            if limited is not None:
                await limited(scope, receive, send_wrapper)
            else:
                await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            # Handled here, not by the framework's outermost error handler, so that the 500 response
            # still carries the request id and the security headers, and nothing about the failure.
            log.error("unhandled error on %s %s", scope["method"], path, exc_info=exc)
            if started_response["sent"]:
                raise
            await JSONResponse({"error": {"code": "internal_error", "message": "Internal server error",
                                          "correlation_id": cid}}, status_code=500)(scope, receive, send_wrapper)
        finally:
            if path != "/api/v1/health":
                log.info("request", extra={"fields": {
                    "method": scope["method"], "path": path, "status": status["code"],
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1), "client_ip": ip}})
            correlation_id.reset(token)

    def _rate_limit(self, path: str, headers: Headers, ip: str | None):
        s = self.settings
        if path == "/api/v1/health":
            return None
        if path.startswith("/api/v1/auth/login") or path.startswith("/api/v1/auth/callback"):
            key, limit = f"auth:{ip}", s.auth_rate_limit_per_minute
        else:
            cookie = SimpleCookie(headers.get("cookie", "")).get(s.session_cookie_name)
            key = "s:" + hashlib.sha256(cookie.value.encode()).hexdigest() if cookie else f"ip:{ip}"
            limit = s.rate_limit_per_minute
        ok, retry = self.limiter.allow(key, limit)
        if ok and key.startswith("s:"):
            # The cookie is not validated here, so a client could send a new value on every request to get a
            # fresh allowance. A ceiling per client address closes that; it is high because users may share one address.
            ok, retry = self.limiter.allow(f"ipcap:{ip}", limit * s.rate_limit_address_multiplier)
        if ok:
            return None
        return JSONResponse(errors.body("rate_limited", "Too many requests"), status_code=429,
                            headers={"Retry-After": str(retry)})
