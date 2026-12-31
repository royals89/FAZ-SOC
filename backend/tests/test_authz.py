"""Authorization is enforced by the API, per endpoint, for every role."""
import re
import uuid

import pytest

from conftest import BASE

PUBLIC = {("GET", "/api/v1/health"), ("GET", "/api/v1/auth/login"), ("GET", "/api/v1/auth/callback")}
UUID0 = "00000000-0000-0000-0000-000000000000"


def routes(app):
    out = []
    for path, ops in app.openapi()["paths"].items():
        for method in ops:
            concrete = re.sub(r"\{[^}]*id[^}]*\}|\{faz_pk\}", UUID0, path)
            concrete = concrete.replace("{key}", "some_key").replace("{role_name}", "auditor")
            concrete = concrete.replace("/events/" + UUID0, "/events/01ARZ3NDEKTSV4RRFFQ69G5FAV")
            assert "{" not in concrete, concrete
            out.append((method.upper(), path, concrete))
    return out


def test_every_endpoint_except_health_and_login_requires_a_session(env):
    c = env.client()
    checked = 0
    for method, path, concrete in routes(env.app):
        if (method, path) in PUBLIC:
            continue
        r = c.request(method, concrete, json={}, headers={"Origin": BASE})
        assert r.status_code == 401, (method, path, r.status_code)
        checked += 1
    assert checked >= 55


def test_user_without_a_role_can_do_nothing(env, users):
    for method, path, concrete in routes(env.app):
        if (method, path) in PUBLIC or path.startswith("/api/v1/auth/"):
            continue
        r = users.nobody.c.request(method, concrete, json={}, headers={"Origin": BASE,
                                                                       "X-CSRF-Token": users.nobody.me["csrf_token"]})
        assert r.status_code == 403, (method, path, r.status_code)


def test_auditor_is_read_only_on_every_endpoint(env, users):
    """No state-changing endpoint may succeed for an auditor, whatever the payload."""
    before = env.sql("SELECT count(*) FROM audit_events WHERE outcome = 'success'")[0][0]
    n = 0
    for method, path, concrete in routes(env.app):
        if method == "GET" or path.startswith("/api/v1/auth/"):
            continue
        r = users.auditor.c.request(method, concrete, json={}, headers={
            "Origin": BASE, "X-CSRF-Token": users.auditor.me["csrf_token"]})
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        n += 1
    assert n >= 20
    assert env.sql("SELECT count(*) FROM audit_events WHERE outcome = 'success'")[0][0] == before
    assert env.sql("SELECT count(*) FROM audit_events WHERE outcome = 'denied'")[0][0] == n


# (method, path, body) -> roles that must be allowed; every other role must get 403.
MATRIX = [
    ("GET", "/dashboard/summary", None, {"admin", "lead", "analyst", "auditor"}),
    ("GET", "/incidents", None, {"admin", "lead", "analyst", "auditor"}),
    ("GET", "/sites", None, {"admin", "lead", "analyst", "auditor"}),
    ("GET", "/detections/rules", None, {"admin", "lead", "analyst", "auditor"}),
    ("GET", "/audit/events", None, {"admin", "auditor"}),
    ("GET", "/admin/users", None, {"admin"}),
    ("GET", "/admin/roles", None, {"admin"}),
    ("GET", "/admin/config", None, {"admin"}),
    ("POST", "/sites", {"code": "X1", "name": "x"}, {"admin"}),
    ("POST", "/firewalls", {"devid": "FGTESTSERIAL01"}, {"admin"}),
    ("POST", "/admin/fortianalyzers", {"faz_id": "faz-x", "name": "x"}, {"admin"}),
    ("PUT", "/admin/config/ui.banner", {"value": {"text": "hi"}}, {"admin"}),
    ("POST", "/incidents", {"title": "t", "severity": "low"}, {"lead", "analyst"}),
    ("POST", "/reports/schedules", {"name": "weekly", "report_type": "incident_summary", "format": "pdf",
                                    "cron_expression": "0 6 * * 1"}, {"admin", "lead"}),
]


@pytest.mark.parametrize("method, path, body, allowed", MATRIX, ids=[f"{m} {p}" for m, p, _, _ in MATRIX])
def test_role_matrix(env, users, method, path, body, allowed):
    for role in ("admin", "lead", "analyst", "auditor", "nobody"):
        u = getattr(users, role)
        r = u.get(path) if method == "GET" else u._unsafe(method, path, body)
        if role in allowed:
            assert r.status_code in (200, 201), (role, r.status_code, r.text)
            if method != "GET":                       # undo so the next role starts clean
                env.sql("DELETE FROM sites; DELETE FROM firewalls; DELETE FROM fortianalyzer_instances; "
                        "DELETE FROM system_configurations; DELETE FROM incidents; DELETE FROM report_schedules")
        else:
            assert r.status_code == 403, (role, r.status_code, r.text)


def test_denied_requests_are_audited_with_who_and_what(env, users):
    r = users.analyst.post("/sites", {"code": "X1", "name": "x"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    row = env.sql("SELECT actor_label, action, outcome, details, correlation_id FROM audit_events "
                  "WHERE outcome = 'denied'")[0]
    assert row[0] == "analyst-1@example.test" and row[1] == "authorization.denied"
    assert row[3] == {"method": "POST", "path": "/api/v1/sites", "required": ["inventory.manage"]}
    assert row[4] == r.headers["x-request-id"]
    assert env.sql("SELECT count(*) FROM sites")[0][0] == 0


# --- CSRF ------------------------------------------------------------------------------
def test_state_changing_requests_need_the_csrf_token(env, users):
    body = {"title": "t", "severity": "low"}
    assert users.lead.post("/incidents", body, csrf=False).json()["error"]["code"] == "csrf_failed"
    assert users.lead.post("/incidents", body, csrf=False, headers={"X-CSRF-Token": "guess"}).status_code == 403
    other = users.analyst.me["csrf_token"]                   # another user's token is not accepted
    assert users.lead.post("/incidents", body, csrf=False, headers={"X-CSRF-Token": other}).status_code == 403
    assert users.lead.post("/incidents", body).status_code == 201
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 1


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.test"}, {"Origin": "null"},
                                     {"Origin": "http://soc.test"}, {"Origin": "https://soc.test.evil.test"}])
def test_cross_site_requests_are_rejected_even_with_a_valid_token(env, users, headers):
    r = users.lead.post("/incidents", {"title": "t", "severity": "low"}, headers=headers)
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_failed"
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0


def test_referer_is_checked_when_origin_is_absent(env, users):
    h = {"X-CSRF-Token": users.lead.me["csrf_token"]}
    bad = users.lead.c.post("/api/v1/incidents", json={"title": "t", "severity": "low"},
                            headers={**h, "Referer": "https://evil.test/page"})
    good = users.lead.c.post("/api/v1/incidents", json={"title": "t", "severity": "low"},
                             headers={**h, "Referer": BASE + "/incidents"})
    assert (bad.status_code, good.status_code) == (403, 201)


# --- Incident-level rules ---------------------------------------------------------------
def new_incident(user, **kw):
    r = user.post("/incidents", {"title": "Synthetic test incident", "severity": "high", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_analyst_can_only_update_incidents_assigned_to_them(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}"
    upd = {"version": inc["version"], "status": "triaged"}
    r = users.analyst.patch(path, upd)
    assert r.status_code == 403 and "not assigned" in r.json()["error"]["message"]
    assert users.analyst.post(path + "/notes", {"body": "n"}).status_code == 403
    assert users.analyst.post(path + "/decisions", {"decision": "benign_expected", "rationale": "r"}).status_code == 403
    assert users.analyst.post(path + "/events", {"event_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV"}).status_code == 403

    a = users.lead.post(path + "/assign", {"assignee_id": users.analyst.id})
    assert a.status_code == 200 and a.json()["assignee"]["id"] == users.analyst.id
    assert users.analyst.patch(path, {"version": a.json()["version"], "status": "triaged"}).status_code == 200
    assert users.analyst.post(path + "/notes", {"body": "working on it"}).status_code == 201
    assert users.analyst2.post(path + "/notes", {"body": "not mine"}).status_code == 403    # other analyst
    assert users.analyst2.get(path).status_code == 200                                      # but may read

    users.lead.post(path + "/assign", {"assignee_id": users.analyst2.id})                   # reassigned
    assert users.analyst.post(path + "/notes", {"body": "still mine?"}).status_code == 403
    assert users.analyst2.post(path + "/notes", {"body": "mine now"}).status_code == 201
    denied = env.sql("SELECT count(*) FROM audit_events WHERE outcome = 'denied' AND resource_type = 'incident'")[0][0]
    assert denied == 6


def test_only_leads_assign_and_only_to_users_who_can_work_incidents(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}/assign"
    assert users.analyst.post(path, {"assignee_id": users.analyst.id}).status_code == 403     # no self-assignment
    assert users.admin.post(path, {"assignee_id": users.analyst.id}).status_code == 403
    for target in (users.auditor, users.nobody, users.admin):
        assert users.lead.post(path, {"assignee_id": target.id}).status_code == 422
    assert users.lead.post(path, {"assignee_id": str(uuid.uuid4())}).status_code == 422
    env.sql("UPDATE users SET is_active = false WHERE id = :u", u=users.analyst2.id)
    assert users.lead.post(path, {"assignee_id": users.analyst2.id}).status_code == 422
    assert users.lead.post(path, {"assignee_id": users.analyst.id}).status_code == 200
    assert users.lead.delete(f"/incidents/{inc['id']}/assignment").json()["assignee"] is None
    assert env.sql("SELECT count(*), count(unassigned_at) FROM incident_assignments")[0] == (1, 1)


def test_decisions_need_a_second_person_and_closing_needs_an_approved_decision(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}"
    v = users.lead.post(path + "/assign", {"assignee_id": users.analyst.id}).json()["version"]
    r = users.analyst.patch(path, {"version": v, "status": "closed"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "decision_required"

    d = users.analyst.post(path + "/decisions", {"decision": "false_positive", "rationale": "synthetic rationale"})
    assert d.status_code == 201 and d.json()["status"] == "pending"
    review = f"{path}/decisions/{d.json()['id']}/review"
    assert users.analyst.post(path + "/decisions", {"decision": "benign_expected", "rationale": "x"}).status_code == 409
    assert users.analyst.post(review, {"approve": True}).status_code == 403                 # analysts cannot approve
    assert users.analyst.patch(path, {"version": v, "status": "closed"}).status_code == 409  # still pending

    ok = users.lead.post(review, {"approve": True, "comment": "agreed"})
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    assert ok.json()["reviewer"]["id"] == users.lead.id and ok.json()["reviewed_at"]
    assert users.lead2.post(review, {"approve": False}).status_code == 409                   # reviewed once only
    closed = users.analyst.patch(path, {"version": v, "status": "closed"})
    assert closed.status_code == 200 and closed.json()["closed_at"]

    # reopening is for leads only
    assert users.analyst.patch(path, {"version": closed.json()["version"], "status": "investigating"}).status_code == 403
    re_ = users.lead.patch(path, {"version": closed.json()["version"], "status": "investigating"})
    assert re_.status_code == 200 and re_.json()["closed_at"] is None


def test_a_lead_cannot_approve_their_own_proposal(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}"
    d = users.lead.post(path + "/decisions", {"decision": "true_positive", "rationale": "r"}).json()
    r = users.lead.post(f"{path}/decisions/{d['id']}/review", {"approve": True})
    assert r.status_code == 403 and "proposed" in r.json()["error"]["message"]
    assert env.sql("SELECT details->>'reason' FROM audit_events WHERE outcome = 'denied'")[0][0] == "four_eyes"
    assert users.lead2.post(f"{path}/decisions/{d['id']}/review", {"approve": False, "comment": "no"}).json()["status"] == "rejected"
    # a rejected decision does not allow closing
    v = users.lead.get(path).json()["version"]
    assert users.lead.patch(path, {"version": v, "status": "closed"}).json()["error"]["code"] == "decision_required"
