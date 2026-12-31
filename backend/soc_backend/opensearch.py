"""Minimal OpenSearch HTTP client (no SDK): JSON requests signed with AWS SigV4 for
Amazon OpenSearch Service, or unsigned for a local development node."""

from __future__ import annotations

import json
from urllib.parse import urlencode, urlsplit

import httpx


class OpenSearchError(Exception):
    def __init__(self, message: str, status: int | None = None, body=None) -> None:
        super().__init__(message)
        self.status, self.body = status, body

    @property
    def retryable(self) -> bool:
        return self.status is None or self.status in (408, 429) or self.status >= 500


class OpenSearchClient:
    def __init__(self, endpoint: str, *, auth: str = "sigv4", region: str | None = None, timeout: float = 15.0,
                 transport: httpx.BaseTransport | None = None, allow_insecure: bool = False, aws_session=None) -> None:
        u = urlsplit(endpoint)
        if u.scheme not in ("https", "http") or not u.netloc or u.path.strip("/"):
            raise ValueError("OpenSearch endpoint must look like https://host[:port]")
        if u.scheme != "https" and not allow_insecure:
            raise ValueError("OpenSearch endpoint must use https")
        if auth not in ("sigv4", "none"):
            raise ValueError("auth must be sigv4 or none")
        if auth == "sigv4" and not region:
            raise ValueError("region is required for sigv4")
        self.endpoint, self.auth, self.region = f"{u.scheme}://{u.netloc}", auth, region
        self._http = httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)
        self._session = aws_session

    def _sign(self, method: str, url: str, body: bytes, headers: dict) -> dict:
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        if self._session is None:
            from .awsauth import session
            self._session = session()
        creds = self._session.get_credentials()
        if creds is None:
            raise OpenSearchError("no AWS credentials available to sign the request")
        req = AWSRequest(method=method, url=url, data=body, headers=headers)
        SigV4Auth(creds.get_frozen_credentials(), "es", self.region).add_auth(req)
        return dict(req.headers)

    def request(self, method: str, path: str, *, body=None, params: dict | None = None, ndjson: bool = False,
                ok: tuple[int, ...] = (200, 201)) -> dict:
        url = self.endpoint + path + ("?" + urlencode(sorted(params.items())) if params else "")
        if body is None:
            data = b""
        elif isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body, separators=(",", ":")).encode()
        headers = {"Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/x-ndjson" if ndjson else "application/json"
        if self.auth == "sigv4":
            headers = self._sign(method, url, data, headers)
        try:
            resp = self._http.request(method, url, content=data, headers=headers)
        except httpx.HTTPError as e:
            raise OpenSearchError(f"{type(e).__name__}: {e}") from e
        try:
            parsed = resp.json() if resp.content else {}
        except ValueError:
            parsed = {"raw": resp.text[:500]}
        if resp.status_code not in ok:
            reason = parsed.get("error") if isinstance(parsed, dict) else None
            if isinstance(reason, dict):
                reason = f"{reason.get('type')}: {reason.get('reason')}"
            raise OpenSearchError(f"{method} {path} -> HTTP {resp.status_code}: {reason or parsed}"[:600],
                                  resp.status_code, parsed)
        return parsed
