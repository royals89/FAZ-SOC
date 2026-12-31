import time
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import BASE, Env, make_settings
from fake_idp import CLIENT_ID, ISSUER, FakeIdp
from soc_backend.config import ConfigError, OidcSettings
from soc_backend.security.oidc import OidcClient, OidcError


def audit(env, **where):
    cond = " AND ".join(f"{k} = :{k}" for k in where) or "true"
    return env.sql(f"SELECT action, outcome, actor_label, details FROM audit_events WHERE {cond} ORDER BY id", **where)


def test_login_creates_user_session_and_hardened_cookie(env):
    u = env.login("alice", email="alice@example.test", name="Alice A", return_to="/incidents?status=new")
    assert u.callback.status_code == 302
    assert u.callback.headers["location"] == BASE + "/incidents?status=new"
    cookie = u.callback.headers["set-cookie"]
    assert cookie.startswith("__Host-soc_session=")
    for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert attr in cookie
    assert "Domain=" not in cookie
    me = u.me
    assert me["email"] == "alice@example.test" and me["display_name"] == "Alice A" and me["roles"] == []
    assert len(me["csrf_token"]) >= 32
    # only a hash of the session token is stored
    token = u.c.cookies.get("__Host-soc_session")
    stored = env.sql("SELECT token_hash FROM user_sessions")[0][0]
    assert stored != token and len(stored) == 64
    assert [(a, o) for a, o, *_ in audit(env, action="auth.login")] == [("auth.login", "success")]


def test_requests_without_a_session_are_rejected(env):
    r = env.client().get("/api/v1/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "not_authenticated"
    c = env.client()
    c.cookies.set("__Host-soc_session", "forged-value")
    assert c.get("/api/v1/auth/me").json()["error"]["code"] == "session_expired"


def test_authorization_request_uses_pkce_state_and_nonce(env):
    q = {k: v[0] for k, v in parse_qs(urlsplit(env.start_login(env.client())).query).items()}
    assert q["code_challenge_method"] == "S256" and q["redirect_uri"] == BASE + "/api/v1/auth/callback"
    assert len(q["state"]) >= 32 and len(q["nonce"]) >= 32 and q["state"] != q["nonce"]
    row = env.sql("SELECT state_hash, nonce FROM oidc_login_states")[0]
    assert row[0] != q["state"]                     # state stored hashed


def test_state_is_single_use_and_unknown_state_fails(env):
    c = env.client()
    code, state = env.idp.authorize(env.start_login(c), sub="bob")
    assert c.get("/api/v1/auth/callback", params={"code": code, "state": state}).status_code == 302
    replay = env.client().get("/api/v1/auth/callback", params={"code": code, "state": state})
    assert replay.status_code == 401 and replay.json()["error"]["code"] == "login_failed"
    r = env.client().get("/api/v1/auth/callback", params={"code": "x", "state": "never-issued"})
    assert r.status_code == 401
    assert [o for _, o, *_ in audit(env, action="auth.login")] == ["success", "failure", "failure"]


def test_expired_login_state_fails(env):
    c = env.client()
    code, state = env.idp.authorize(env.start_login(c), sub="bob")
    env.sql("UPDATE oidc_login_states SET expires_at = now() - interval '1 second'")
    assert c.get("/api/v1/auth/callback", params={"code": code, "state": state}).status_code == 401


def test_provider_error_response_fails_cleanly(env):
    r = env.client().get("/api/v1/auth/callback", params={"error": "access_denied", "state": "s"})
    assert r.status_code == 401 and "access_denied" not in r.text


@pytest.mark.parametrize("token_kw, reason", [
    (dict(nonce="attacker-nonce"), "nonce"),
    (dict(aud="some-other-client"), "audience"),
    (dict(iss="https://evil.test"), "issuer"),
    (dict(exp_in=-3600), "expired"),
    (dict(alg="none"), "alg none"),
    (dict(alg="HS256", key="this-is-a-shared-secret-that-is-long-enough!"), "symmetric alg"),
    (dict(key=rsa.generate_private_key(public_exponent=65537, key_size=2048)), "wrong signing key"),
    (dict(kid="unknown-kid"), "unknown key id"),
    (dict(aud=[CLIENT_ID, "other"]), "multiple audiences without azp"),
])
def test_invalid_id_tokens_are_rejected(env, token_kw, reason):
    u = env.login("mallory", **token_kw)
    assert u.callback.status_code == 401, reason
    assert u.callback.json()["error"] == {"code": "login_failed", "message": "Login could not be completed",
                                          "correlation_id": u.callback.headers["x-request-id"]}
    assert "set-cookie" not in u.callback.headers
    assert env.sql("SELECT count(*) FROM user_sessions")[0][0] == 0
    assert env.sql("SELECT count(*) FROM users")[0][0] == 0
    assert audit(env, action="auth.login")[0][1] == "failure"


def test_multiple_audiences_with_matching_azp_is_accepted(env):
    assert env.login("carol", aud=[CLIENT_ID, "other"], extra={"azp": CLIENT_ID}).ok


def test_pkce_verifier_is_sent_and_checked_by_the_provider(env):
    """The fake provider recomputes S256(code_verifier); a wrong verifier makes the exchange fail."""
    c = env.client()
    code, state = env.idp.authorize(env.start_login(c), sub="dave")
    env.sql("UPDATE oidc_login_states SET code_verifier = 'tampered-verifier'")
    assert c.get("/api/v1/auth/callback", params={"code": code, "state": state}).status_code == 401
    assert env.idp.token_calls == 1


@pytest.mark.parametrize("bad", ["https://evil.test/", "//evil.test/x", "/\\evil.test", "javascript:alert(1)",
                                 "http://soc.test/", "/ok\r\nSet-Cookie: x=1"])
def test_return_to_cannot_redirect_off_site(env, bad):
    u = env.login("erin", return_to=bad)
    assert u.callback.headers["location"] == BASE + "/"


def test_logout_revokes_the_session_server_side(env):
    u = env.login("frank")
    token = u.c.cookies.get("__Host-soc_session")
    assert u.post("/auth/logout", csrf=False).status_code == 403          # logout needs the CSRF token too
    r = u.post("/auth/logout")
    assert r.status_code == 200 and r.json()["identity_provider_logout_url"] == ISSUER + "/logout"
    assert 'soc_session=""' in r.headers["set-cookie"] or "Max-Age=0" in r.headers["set-cookie"]
    stolen = env.client()
    stolen.cookies.set("__Host-soc_session", token)
    assert stolen.get("/api/v1/auth/me").status_code == 401             # a copied cookie is dead after logout
    assert [a for a, *_ in audit(env)] == ["auth.login", "auth.logout"]


def test_idle_and_absolute_timeouts(env):
    u = env.login("gina")
    assert u.get("/auth/me").status_code == 200
    env.sql("UPDATE user_sessions SET idle_expires_at = now() - interval '1 second'")
    assert u.get("/auth/me").json()["error"]["code"] == "session_expired"
    u2 = env.login("gina")
    env.sql("UPDATE user_sessions SET absolute_expires_at = now() - interval '1 second' WHERE idle_expires_at > now()")
    assert u2.get("/auth/me").status_code == 401


def test_activity_extends_idle_timeout_but_never_past_absolute(env):
    u = env.login("hana")
    env.sql("UPDATE user_sessions SET last_seen_at = now() - interval '5 minutes', "
            "idle_expires_at = now() + interval '1 minute', absolute_expires_at = now() + interval '10 minutes'")
    assert u.get("/auth/me").status_code == 200
    idle, absolute = env.sql("SELECT idle_expires_at, absolute_expires_at FROM user_sessions")[0]
    assert idle == absolute                                               # extended, capped at the absolute limit


def test_disabled_account_cannot_log_in_and_live_sessions_stop_working(env):
    u = env.login("ivan")
    env.sql("UPDATE users SET is_active = false")
    assert u.get("/auth/me").json()["error"]["code"] == "account_disabled"
    again = env.login("ivan")
    assert again.callback.status_code == 401
    assert audit(env, outcome="failure")[0][3] == {"reason": "account_disabled"}


def test_bootstrap_admin_and_group_mapped_roles(env):
    assert env.login("admin-sub").me["roles"] == ["soc_admin"]
    assert env.login("lena", groups=["grp-analysts", "unmapped-group"]).me["roles"] == ["soc_analyst"]
    assert env.sql("SELECT source FROM user_role_assignments ORDER BY source") == [("bootstrap",), ("idp_group",)]


def test_group_roles_follow_the_token_but_manual_roles_stay(env, users):
    lena = env.login("lena", groups=["grp-analysts"])
    assert users.admin.post(f"/admin/users/{lena.id}/roles", {"role": "auditor"}).status_code == 200
    promoted = env.login("lena", groups=["grp-leads"])                    # moved to another group at the IdP
    assert promoted.me["roles"] == ["auditor", "soc_lead"]
    removed = env.login("lena", groups=[])                                # removed from all groups
    assert removed.me["roles"] == ["auditor"]                             # manual role is untouched


def test_role_removal_takes_effect_on_the_next_request(env, users):
    assert users.auditor.get("/audit/events").status_code == 200
    env.sql("DELETE FROM user_role_assignments WHERE user_id = :u", u=users.auditor.id)
    assert users.auditor.get("/audit/events").status_code == 403


def test_unverified_email_does_not_overwrite_a_stored_address(env):
    env.login("omar", email="omar@example.test")
    env.login("omar", email="ceo@example.test", email_verified=False)
    assert env.sql("SELECT email FROM users")[0][0] == "omar@example.test"


def test_login_disabled_when_no_identity_provider_is_configured(engine, idp):
    e = Env(engine, idp, oidc=None)
    r = e.client().get("/api/v1/auth/login")
    assert r.status_code == 503 and r.json()["error"]["code"] == "login_not_configured"


def test_identity_provider_outage_is_reported_not_crashed(env):
    env.idp.down = True
    r = env.client().get("/api/v1/auth/login")
    assert r.status_code == 503 and r.json()["error"]["code"] == "identity_provider_unavailable"


def test_discovery_document_is_validated():
    idp = FakeIdp()
    s = OidcSettings(issuer=ISSUER, client_id=CLIENT_ID, redirect_uri=BASE + "/cb")
    idp.metadata_overrides = {"issuer": "https://someone-else.test"}
    with pytest.raises(OidcError, match="issuer"):
        OidcClient(s, transport=idp.transport).metadata()
    idp.metadata_overrides = {"token_endpoint": "http://idp.test/token"}
    with pytest.raises(OidcError, match="not https"):
        OidcClient(s, transport=idp.transport).metadata()


def test_key_rotation_is_picked_up_with_bounded_refresh():
    idp = FakeIdp()
    clock = {"t": 1000.0}
    c = OidcClient(OidcSettings(issuer=ISSUER, client_id=CLIENT_ID, redirect_uri=BASE + "/cb"),
                   transport=idp.transport, clock=lambda: clock["t"])
    assert c.verify_id_token(idp.id_token(sub="a", nonce="n"), nonce="n").subject == "a"
    idp.key, idp.kid = rsa.generate_private_key(public_exponent=65537, key_size=2048), "test-key-2"
    with pytest.raises(OidcError):                                         # refresh is rate limited
        c.verify_id_token(idp.id_token(sub="a", nonce="n"), nonce="n")
    for _ in range(5):                                                     # unknown kids cannot hammer the provider
        with pytest.raises(OidcError):
            c.verify_id_token(idp.id_token(sub="a", nonce="n", kid="bogus"), nonce="n")
    assert idp.jwks_calls == 1
    clock["t"] += 31
    assert c.verify_id_token(idp.id_token(sub="a", nonce="n"), nonce="n").subject == "a"
    assert idp.jwks_calls == 2


def test_configuration_rejects_unsafe_values(monkeypatch):
    base = {"SOC_OIDC_ISSUER": "https://idp.test", "SOC_OIDC_CLIENT_ID": "x", "SOC_OIDC_REDIRECT_URI": "https://a/cb"}
    for k, v in base.items():
        monkeypatch.setenv(k, v)
    assert OidcSettings.from_env().allowed_algs == ("RS256", "ES256")
    for name, value in (("SOC_OIDC_ISSUER", "http://idp.test"), ("SOC_OIDC_ALLOWED_ALGS", "RS256,HS256"),
                        ("SOC_OIDC_ALLOWED_ALGS", "none"), ("SOC_OIDC_GROUP_ROLE_MAP", "{not json")):
        monkeypatch.setenv(name, value)
        with pytest.raises(ConfigError):
            OidcSettings.from_env()
        monkeypatch.setenv(name, base.get(name, ""))
    from soc_backend.config import Settings
    monkeypatch.setenv("SOC_DATABASE_URL", "postgresql+psycopg://x@localhost/x")
    monkeypatch.setenv("SOC_PUBLIC_BASE_URL", "http://soc.test")
    with pytest.raises(ConfigError, match="https"):
        Settings.from_env()


def test_client_secret_is_read_from_a_file_and_sent_as_basic_auth(tmp_path, monkeypatch):
    import httpx
    secret = tmp_path / "secret"
    secret.write_text("s3cr3t-from-file\n")
    for k, v in {"SOC_OIDC_ISSUER": ISSUER, "SOC_OIDC_CLIENT_ID": CLIENT_ID, "SOC_OIDC_REDIRECT_URI": BASE + "/cb",
                 "SOC_OIDC_CLIENT_SECRET_FILE": str(secret)}.items():
        monkeypatch.setenv(k, v)
    s = OidcSettings.from_env()
    assert s.client_secret == "s3cr3t-from-file"
    seen = {}
    idp = FakeIdp()

    def handler(request):
        if request.url.path == "/token":
            seen["auth"] = request.headers.get("authorization")
            seen["body"] = request.content.decode()
        return idp._handle(request)
    with pytest.raises(OidcError):
        OidcClient(s, transport=httpx.MockTransport(handler)).exchange_code("nope", "verifier")
    assert seen["auth"].startswith("Basic ") and "s3cr3t" not in seen["body"] and "client_id" not in seen["body"]
