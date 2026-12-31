"""FAKE OpenID Connect provider for tests. Not a real identity provider.

Implements only what the backend uses: discovery document, JWKS, token endpoint
with PKCE (S256) verification, RS256-signed ID tokens. Keys are generated per
test run and never leave the test process.
"""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://idp.test"
CLIENT_ID = "soc-test-client"


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


class FakeIdp:
    def __init__(self, issuer=ISSUER):
        self.issuer = issuer
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "test-key-1"
        self.codes: dict[str, dict] = {}
        self.metadata_overrides: dict = {}
        self.token_calls = 0
        self.jwks_calls = 0
        self.down = False
        self.transport = httpx.MockTransport(self._handle)

    # --- what the browser would do at the provider -----------------------------------
    def authorize(self, auth_url: str, *, sub: str, email=None, name=None, groups=None, **token_kw):
        q = {k: v[0] for k, v in parse_qs(urlsplit(auth_url).query).items()}
        assert auth_url.startswith(f"{self.issuer}/authorize?")
        assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID
        assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) >= 43
        assert "openid" in q["scope"].split()
        code = secrets.token_urlsafe(16)
        self.codes[code] = dict(q=q, sub=sub, email=email, name=name, groups=groups or [], kw=token_kw)
        return code, q["state"]

    def id_token(self, *, sub, nonce, email=None, name=None, groups=None, aud=CLIENT_ID, iss=None, exp_in=300,
                 key=None, alg="RS256", kid=None, email_verified=True, extra=None) -> str:
        now = int(time.time())
        claims = {"iss": iss or self.issuer, "sub": sub, "aud": aud, "iat": now, "exp": now + exp_in, "nonce": nonce,
                  "email": email, "email_verified": email_verified, "name": name, "groups": groups or [], **(extra or {})}
        if alg == "none":
            h = base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": self.kid}).encode()).rstrip(b"=").decode()
            b = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
            return f"{h}.{b}."
        return jwt.encode(claims, key or self.key, algorithm=alg, headers={"kid": kid or self.kid})

    # --- HTTP endpoints the backend calls -----------------------------------------------
    def _handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("fake idp is down")
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": self.issuer, "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token", "jwks_uri": f"{self.issuer}/jwks",
                "end_session_endpoint": f"{self.issuer}/logout", **self.metadata_overrides})
        if path == "/jwks":
            self.jwks_calls += 1
            pub = self.key.public_key().public_numbers()
            return httpx.Response(200, json={"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": self.kid,
                                                       "n": _b64(pub.n), "e": _b64(pub.e)}]})
        if path == "/token" and request.method == "POST":
            self.token_calls += 1
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            entry = self.codes.pop(form.get("code", ""), None)        # codes are single use
            if entry is None or form.get("grant_type") != "authorization_code":
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            if challenge != entry["q"]["code_challenge"] or form.get("redirect_uri") != entry["q"]["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE failed"})
            kw = dict(entry["kw"])
            nonce = kw.pop("nonce", entry["q"]["nonce"])
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": "unused", "id_token": self.id_token(
                sub=entry["sub"], nonce=nonce, email=entry["email"], name=entry["name"], groups=entry["groups"], **kw)})
        return httpx.Response(404)
