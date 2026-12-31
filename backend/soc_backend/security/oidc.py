"""OpenID Connect relying party: Authorization Code flow with PKCE.

Endpoints come from the provider's discovery document
(<issuer>/.well-known/openid-configuration); nothing provider-specific is
hard-coded. ID tokens are verified against the provider's published keys.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from ..config import OidcSettings


class OidcError(Exception):
    """Login could not be completed. `code` is safe to show; `detail` is for logs only."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


@dataclass(frozen=True)
class Identity:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None
    groups: tuple[str, ...]


def new_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


class OidcClient:
    METADATA_TTL = 3600
    JWKS_MIN_REFRESH = 30      # at most one forced key refresh per this many seconds

    def __init__(self, settings: OidcSettings, *, transport: httpx.BaseTransport | None = None,
                 allow_insecure: bool = False, clock=time.time):
        self.s = settings
        self._http = httpx.Client(timeout=settings.http_timeout, transport=transport, follow_redirects=False)
        self._allow_insecure = allow_insecure
        self._clock = clock
        self._lock = threading.Lock()
        self._meta: dict | None = None
        self._meta_at = 0.0
        self._jwks: dict[str, dict] = {}
        self._jwks_at = 0.0

    # --- provider metadata and keys -------------------------------------------------
    def _check_url(self, name: str, url) -> str:
        if not isinstance(url, str) or (urlsplit(url).scheme != "https" and not self._allow_insecure):
            raise OidcError("provider_metadata_invalid", f"{name} is missing or not https")
        return url

    def metadata(self) -> dict:
        with self._lock:
            if self._meta and self._clock() - self._meta_at < self.METADATA_TTL:
                return self._meta
            try:
                r = self._http.get(f"{self.s.issuer}/.well-known/openid-configuration")
                r.raise_for_status()
                meta = r.json()
            except (httpx.HTTPError, ValueError) as e:
                raise OidcError("provider_unavailable", f"discovery failed: {e}") from e
            if meta.get("issuer", "").rstrip("/") != self.s.issuer:
                raise OidcError("provider_metadata_invalid", "issuer in discovery document does not match configuration")
            for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                self._check_url(k, meta.get(k))
            self._meta, self._meta_at = meta, self._clock()
            return meta

    def _load_jwks(self) -> None:
        try:
            r = self._http.get(self.metadata()["jwks_uri"])
            r.raise_for_status()
            keys = r.json()["keys"]
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise OidcError("provider_unavailable", f"key retrieval failed: {e}") from e
        with self._lock:
            self._jwks = {k["kid"]: k for k in keys if "kid" in k and k.get("use", "sig") == "sig"}
            self._jwks_at = self._clock()

    def _key(self, kid: str):
        if kid not in self._jwks and self._clock() - self._jwks_at >= self.JWKS_MIN_REFRESH:
            self._load_jwks()       # unknown key ID: the provider may have rotated keys
        jwk = self._jwks.get(kid)
        if jwk is None:
            raise OidcError("token_invalid", "signing key not found")
        return jwt.PyJWK(jwk).key

    # --- flow -------------------------------------------------------------------------
    def authorization_url(self, *, state: str, nonce: str, code_challenge: str) -> str:
        q = {"response_type": "code", "client_id": self.s.client_id, "redirect_uri": self.s.redirect_uri,
             "scope": self.s.scopes, "state": state, "nonce": nonce,
             "code_challenge": code_challenge, "code_challenge_method": "S256"}
        ep = self.metadata()["authorization_endpoint"]
        return f"{ep}{'&' if '?' in ep else '?'}{urlencode(q)}"

    def exchange_code(self, code: str, code_verifier: str) -> str:
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.s.redirect_uri,
                "code_verifier": code_verifier}
        auth = None
        if self.s.client_secret:
            auth = (self.s.client_id, self.s.client_secret)
        else:
            data["client_id"] = self.s.client_id
        try:
            r = self._http.post(self.metadata()["token_endpoint"], data=data, auth=auth,
                                headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise OidcError("provider_unavailable", f"token request failed: {e}") from e
        if r.status_code != 200:
            raise OidcError("code_exchange_failed", f"token endpoint answered {r.status_code}")
        try:
            return r.json()["id_token"]
        except (ValueError, KeyError) as e:
            raise OidcError("code_exchange_failed", "no id_token in token response") from e

    def verify_id_token(self, id_token: str, *, nonce: str) -> Identity:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as e:
            raise OidcError("token_invalid", f"unreadable token: {e}") from e
        alg = header.get("alg")
        if alg not in self.s.allowed_algs:
            raise OidcError("token_invalid", f"algorithm {alg!r} is not allowed")
        key = self._key(header.get("kid", ""))
        try:
            claims = jwt.decode(id_token, key, algorithms=[alg], audience=self.s.client_id, issuer=self.s.issuer,
                                leeway=60, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
        except jwt.PyJWTError as e:
            raise OidcError("token_invalid", str(e)) from e
        aud = claims["aud"]
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.s.client_id:
            raise OidcError("token_invalid", "multiple audiences without matching azp")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError("token_invalid", "nonce mismatch")
        groups = claims.get(self.s.groups_claim, [])
        if isinstance(groups, str):
            groups = [groups]
        if not isinstance(groups, list):
            groups = []
        return Identity(issuer=self.s.issuer, subject=str(claims["sub"]), email=claims.get("email"),
                        email_verified=claims.get("email_verified") is True,
                        name=claims.get("name") or claims.get("preferred_username"),
                        groups=tuple(str(g) for g in groups))

    def end_session_endpoint(self) -> str | None:
        """RP-initiated logout URL, only if the provider advertises one."""
        try:
            ep = self.metadata().get("end_session_endpoint")
        except OidcError:
            return None
        return ep if isinstance(ep, str) and (urlsplit(ep).scheme == "https" or self._allow_insecure) else None
