"""Hardening tests (Milestone 9): hostile input against every endpoint, stored-content handling,
mass assignment, oversized and malformed bodies. Synthetic data only.

Authentication, role checks, CSRF, cookies, rate limiting and error redaction are covered in
test_auth.py, test_authz.py and test_api.py; this file adds what those do not exercise.
"""
import json
import re
import uuid

import pytest

UUID0 = "00000000-0000-0000-0000-000000000000"
HOSTILE = [
    "' OR '1'='1", "'; DROP TABLE incidents; --", "1; SELECT pg_sleep(5)", "\" OR \"\"=\"", "%' UNION SELECT NULL--",
    "<script>alert(1)</script>", "\"><img src=x onerror=alert(1)>", "javascript:alert(1)", "{{7*7}}", "${7*7}",
    "../../../../etc/passwd", "..%2f..%2fetc%2fpasswd", "\x00", "\r\nSet-Cookie: x=1", "A" * 5000, "-1", "0", "99999999999999999999",
    "NaN", "null", "true", "[]", "{}", "💥" * 50, "\u202e", "2026-13-45T99:99:99Z", "*", "%", "_", "\\",
]


def table_count(env) -> int:
    return env.sql("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")[0][0]


def operations(app):
    spec = app.openapi()
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            yield method.upper(), path, op


def concrete(path: str, value: str = UUID0) -> str:
    return re.sub(r"\{[^}]+\}", value, path).removeprefix("/api/v1")


def assert_handled(r, what):
    assert r.status_code < 500, f"{what}: {r.status_code} {r.text[:300]}"
    assert "Traceback" not in r.text and "psycopg" not in r.text and "sqlalchemy" not in r.text.lower(), what
    ctype = r.headers.get("content-type", "")
    assert "text/html" not in ctype, f"{what}: an HTML response could reflect input ({ctype})"


def test_hostile_query_parameters_never_reach_a_500(env, users):
    """Every documented query parameter of every GET endpoint, with every hostile value."""
    before = table_count(env)
    sent = 0
    for method, path, op in operations(env.app):
        if method != "GET" or path.endswith(("/stream", "/auth/login", "/auth/callback", "/download")):
            continue
        names = [p["name"] for p in op.get("parameters", []) if p["in"] == "query"]
        for name in names:
            for value in HOSTILE:
                r = users.admin.get(concrete(path), params={name: value})
                assert_handled(r, f"GET {path}?{name}={value[:30]!r}")
                sent += 1
    assert sent > 500, sent
    assert table_count(env) == before
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_hostile_path_values_never_reach_a_500(env, users):
    sent = 0
    for method, path, _ in operations(env.app):
        if "{" not in path or method != "GET" or path.endswith("/stream"):
            continue
        for value in ["' OR 1=1--", "..%2F..%2Fetc%2Fpasswd", "<svg onload=alert(1)>", "A" * 2000, "0", "-1", "%00", str(uuid.uuid4()) + "'"]:
            r = users.admin.get(concrete(path, value))
            assert_handled(r, f"GET {path} with {value[:30]!r}")
            assert r.status_code in (400, 404, 405, 422), f"{path} {value[:20]!r}: {r.status_code}"
            sent += 1
    assert sent > 50, sent


def test_hostile_request_bodies_never_reach_a_500(env, users):
    """Wrong types, hostile strings in every field, deep nesting and non-objects, on every write endpoint."""
    before = table_count(env)
    spec = env.app.openapi()
    sent = 0

    def fields(op):
        try:
            ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"].rsplit("/", 1)[-1]
            return list(spec["components"]["schemas"][ref].get("properties", {}))
        except KeyError:
            return []

    deep = {}
    cur = deep
    for _ in range(200):
        cur["a"] = {}
        cur = cur["a"]
    for method, path, op in operations(env.app):
        if method not in ("POST", "PATCH", "PUT") or "/auth/" in path:
            continue
        names = fields(op)
        bodies = [[], "text", 7, None, deep, {n: None for n in names}, {n: [] for n in names}, {n: {"$ne": None} for n in names}]
        bodies += [{n: v for n in names} for v in HOSTILE[:14]]
        for body in bodies:
            r = users.admin._unsafe(method, concrete(path), body)
            assert_handled(r, f"{method} {path} body {json.dumps(body)[:60]}")
            sent += 1
    assert sent > 300, sent
    assert table_count(env) == before


def test_stored_markup_comes_back_as_inert_json(env, users):
    """Text an analyst stores is data. The API returns it unchanged as JSON with nosniff; the interface (React)
    escapes it on render. Nothing is ever served as HTML."""
    payload = "<script>alert('xss')</script><img src=x onerror=alert(1)>"
    r = users.lead.post("/incidents", {"title": payload, "severity": "low", "description": payload})
    assert r.status_code == 201, r.text
    iid = r.json()["id"]
    assert users.lead.post(f"/incidents/{iid}/notes", {"body": payload}).status_code == 201
    for path in (f"/incidents/{iid}", "/incidents", f"/incidents/{iid}/notes", "/audit/events"):
        r = (users.auditor if path == "/audit/events" else users.lead).get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith("application/json")
        assert r.headers["x-content-type-options"] == "nosniff"
    assert users.lead.get(f"/incidents/{iid}").json()["title"] == payload          # stored verbatim, not mangled


def test_unknown_and_privileged_fields_cannot_be_set(env, users):
    """Mass assignment: a client cannot set server-owned fields by adding them to a request."""
    other = users.analyst2.id
    r = users.analyst.post("/incidents", {"title": "t", "severity": "low", "id": UUID0, "reference": "INC-999999",
                                          "created_by": other, "status": "closed", "assigned_to": other,
                                          "created_at": "2000-01-01T00:00:00Z"})
    if r.status_code == 201:
        inc = r.json()
        assert inc["id"] != UUID0 and inc["reference"] != "INC-999999" and inc["status"] != "closed"
        assert not inc["created_at"].startswith("2000")
        row = env.sql("SELECT created_by, assigned_to FROM incidents WHERE id = :i", i=inc["id"])[0]
        assert str(row[0]) == users.analyst.id and row[1] is None
    else:
        assert r.status_code == 422, r.text
        assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0
    # A user cannot grant themselves a role or re-enable themselves through profile-shaped fields.
    r = users.analyst.patch(f"/admin/users/{users.analyst.id}", {"is_active": True, "roles": ["soc_admin"]})
    assert r.status_code == 403
    assert "soc_admin" not in [x["role"] if isinstance(x, dict) else x for x in users.analyst.get("/auth/me").json()["roles"]]


@pytest.mark.parametrize("raw,ctype", [
    (b"{not json", "application/json"), (b"\xff\xfe\x00\x01", "application/json"), (b"a=1&b=2", "application/x-www-form-urlencoded"),
    (b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><x>&e;</x>", "application/xml"),
    (b"[" * 100_000, "application/json"),
])
def test_malformed_bodies_are_rejected_cleanly(env, users, raw, ctype):
    me = users.lead.me
    r = users.lead.c.post("/api/v1/incidents", content=raw,
                          headers={"Origin": "https://soc.test", "X-CSRF-Token": me["csrf_token"], "Content-Type": ctype})
    assert r.status_code in (400, 413, 415, 422), r.status_code
    assert "root:" not in r.text and "Traceback" not in r.text
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_oversized_text_is_refused_not_stored(env, users):
    r = users.lead.post("/incidents", {"title": "x" * 1_000_000, "severity": "low"})
    assert r.status_code == 422
    r = users.lead.post("/incidents", {"title": "ok", "severity": "low", "description": "y" * 5_000_000})
    assert r.status_code in (413, 422)
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_like_wildcards_in_search_are_literal(env, users):
    """% and _ typed into a search box must not act as SQL wildcards that match everything."""
    assert users.lead.post("/incidents", {"title": "alpha", "severity": "low"}).status_code == 201
    assert users.lead.post("/incidents", {"title": "100% sure", "severity": "low"}).status_code == 201
    for q, expected in (("0%", ["100% sure"]), ("%%", []), ("__", []), ("a_p", []), ("alp", ["alpha"])):
        r = users.lead.get("/incidents", params={"q": q})
        assert r.status_code == 200, r.text
        assert sorted(i["title"] for i in r.json()["items"]) == expected, q


def test_audit_trail_cannot_be_changed_through_the_database_role(env):
    """The append-only trigger refuses UPDATE and DELETE on audit rows."""
    env.sql("INSERT INTO audit_events (actor_label, action, outcome) VALUES ('t', 'test.event', 'success')")
    for stmt in ("UPDATE audit_events SET actor_label = 'x'", "DELETE FROM audit_events"):
        with pytest.raises(Exception) as e:
            env.sql(stmt)
        assert "append-only" in str(e.value) or "not allowed" in str(e.value), str(e.value)[:200]
    assert env.sql("SELECT actor_label FROM audit_events WHERE action = 'test.event'")[0][0] == "t"


def test_a_value_the_database_cannot_store_is_a_400_with_a_correlation_id(env, users):
    r = users.lead.get("/incidents", params={"q": "ab\x00cd"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_input"
    assert r.json()["error"]["correlation_id"] == r.headers["x-request-id"]
    assert "\x00" not in r.text and "SELECT" not in r.text
    r = users.lead.post("/incidents", {"title": "nul \x00 inside", "severity": "low"})
    assert r.status_code in (400, 422), r.text
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_internal_errors_carry_the_correlation_id(env, users, monkeypatch):
    from soc_backend.api import dashboard

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(dashboard.sessions, "now", boom)
    r = users.analyst.get("/dashboard/summary")
    assert r.status_code == 500 and r.json()["error"]["correlation_id"] == r.headers["x-request-id"]


def test_database_outage_is_a_503_with_retry_after_and_no_details(env, users):
    """RDS failover or network loss: a signed-in request gets a temporary-failure answer, not a 500 and not a driver message."""
    from sqlalchemy import create_engine
    from soc_backend.db import make_session_factory
    assert users.analyst.get("/incidents").status_code == 200 and users.lead.me["csrf_token"]
    working = env.app.state.session_factory
    dead = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    env.app.state.session_factory = make_session_factory(dead)
    try:
        r = users.analyst.get("/incidents")
        assert r.status_code == 503 and r.json()["error"]["code"] == "database_unavailable"
        assert r.headers["retry-after"] == "15" and r.json()["error"]["correlation_id"] == r.headers["x-request-id"]
        assert "127.0.0.1" not in r.text and "nobody" not in r.text and "psycopg" not in r.text
        w = users.lead.post("/incidents", {"title": "t", "severity": "low"})
        assert w.status_code == 503
    finally:
        env.app.state.session_factory = working
        dead.dispose()
    assert users.analyst.get("/incidents").status_code == 200           # recovers without a restart
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_rotating_the_session_cookie_does_not_reset_the_rate_limit(engine, idp):
    """The limiter keys on the cookie before it is validated; a ceiling per client address stops cookie rotation."""
    from conftest import Env
    e = Env(engine, idp, rate_limit_per_minute=5, rate_limit_address_multiplier=2)
    c = e.client()
    codes = [c.get("/api/v1/auth/me", headers={"Cookie": f"__Host-soc_session=forged-{i}"}).status_code for i in range(14)]
    assert codes[:10] == [401] * 10 and codes[10:] == [429] * 4


def test_api_documentation_is_off_unless_switched_on(monkeypatch):
    from soc_backend.config import Settings
    assert Settings.__dataclass_fields__["docs_enabled"].default is False
