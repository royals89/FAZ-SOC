"""Functional behaviour of the API modules. All data is synthetic."""
import json
import threading
import time

import pytest
from sqlalchemy import create_engine

from conftest import BASE, Env
from soc_backend.middleware import RateLimiter, client_ip, valid_ip
from test_authz import new_incident

ULID = "01ARZ3NDEKTSV4RRFFQ69G5FA%s"


# --- Incidents -----------------------------------------------------------------------------
def test_incident_lifecycle_is_recorded_in_the_audit_trail(env, users):
    inc = new_incident(users.lead, description="d", category="vpn")
    assert inc["reference"] == "INC-000001" and inc["status"] == "new" and inc["source"] == "manual"
    path = f"/incidents/{inc['id']}"
    v = inc["version"]
    for status in ("triaged", "investigating", "contained", "resolved"):
        r = users.lead.patch(path, {"version": v, "status": status})
        assert r.status_code == 200, r.text
        v = r.json()["version"]
    actions = [r[0] for r in env.sql("SELECT action FROM audit_events WHERE resource_type = 'incident' ORDER BY id")]
    assert actions == ["incident.create"] + ["incident.update"] * 4
    last = env.sql("SELECT details FROM audit_events ORDER BY id DESC LIMIT 1")[0][0]
    assert last == {"changes": {"status": {"from": "contained", "to": "resolved"}}}


def test_invalid_status_transitions_are_refused(env, users):
    inc = new_incident(users.lead)
    r = users.lead.patch(f"/incidents/{inc['id']}", {"version": 1, "status": "resolved"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "invalid_transition"
    assert users.lead.patch(f"/incidents/{inc['id']}", {"version": 1, "status": "deleted"}).status_code == 422


def test_concurrent_edits_are_detected(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}"
    assert users.lead.patch(path, {"version": 1, "title": "first editor"}).status_code == 200
    stale = users.lead2.patch(path, {"version": 1, "title": "second editor"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert users.lead.get(path).json()["title"] == "first editor"
    same = users.lead.patch(path, {"version": 2, "title": "first editor"})           # no change: no new version
    assert same.json()["version"] == 2


def test_incident_list_filters_and_pagination(env, users):
    ids = [new_incident(users.lead, title=f"Synthetic {i:02d}", severity="critical" if i % 2 else "low")["id"]
           for i in range(7)]
    users.lead.post(f"/incidents/{ids[0]}/assign", {"assignee_id": users.analyst.id})
    users.lead.patch(f"/incidents/{ids[1]}", {"version": 1, "status": "triaged"})
    g = users.analyst.get
    page = g("/incidents", params={"limit": 3, "offset": 0}).json()
    assert (page["total"], len(page["items"]), page["limit"]) == (7, 3, 3)
    assert len(g("/incidents", params={"limit": 3, "offset": 6}).json()["items"]) == 1
    assert g("/incidents", params={"severity": "critical"}).json()["total"] == 3
    assert g("/incidents", params={"status": ["triaged", "closed"]}).json()["total"] == 1
    assert [i["id"] for i in g("/incidents", params={"assignee": "me"}).json()["items"]] == [ids[0]]
    assert g("/incidents", params={"assignee": "none"}).json()["total"] == 6
    assert g("/incidents", params={"assignee": users.analyst.id}).json()["total"] == 1
    assert g("/incidents", params={"q": "synthetic 03"}).json()["total"] == 1
    assert g("/incidents", params={"q": "INC-000005"}).json()["total"] == 1
    assert g("/incidents", params={"limit": 201}).status_code == 422
    assert g("/incidents", params={"assignee": "not-a-uuid"}).status_code == 422
    assert g("/incidents", params={"severity": "extreme"}).status_code == 422


@pytest.mark.parametrize("q", ["%", "__", "' OR '1'='1", "'; DROP TABLE incidents; --", "\\", "%%%' --"])
def test_search_text_is_literal_not_sql_or_wildcards(env, users, q):
    new_incident(users.lead, title="ordinary title")
    r = users.lead.get("/incidents", params={"q": q if len(q) > 1 else q * 2})
    assert r.status_code == 200 and r.json()["total"] == 0
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 1


def test_notes_and_linked_events(env, users):
    inc = new_incident(users.lead)
    path = f"/incidents/{inc['id']}"
    n = users.lead.post(path + "/notes", {"body": "  <script>alert(1)</script> note  "})
    assert n.status_code == 201 and n.json()["body"] == "<script>alert(1)</script> note"     # stored as data, returned as JSON
    assert n.json()["author"]["id"] == users.lead.id
    assert users.lead.post(path + "/notes", {"body": "   "}).status_code == 422
    assert users.lead.post(path + "/notes", {"body": "x" * 10_001}).status_code == 422
    assert users.auditor.get(path + "/notes").json()["total"] == 1

    e1 = users.lead.post(path + "/events", {"event_id": ULID % "V", "event_ts": "2027-01-05T10:00:00Z",
                                           "devid": "FGTESTSERIAL01", "summary": {"action": "deny"}})
    assert e1.status_code == 201
    users.lead.post(path + "/events", {"event_id": ULID % "W", "event_ts": "2027-01-05T09:00:00Z"})
    assert users.lead.post(path + "/events", {"event_id": ULID % "V"}).json()["error"]["code"] == "already_linked"
    assert users.lead.post(path + "/events", {"event_id": "not-a-ulid"}).status_code == 422
    assert users.lead.post(path + "/events", {"event_id": ULID % "X", "summary": {"raw": "r" * 5000}}).status_code == 422
    got = users.lead.get(path).json()
    assert got["first_event_at"].startswith("2027-01-05T09:00") and got["last_event_at"].startswith("2027-01-05T10:00")
    assert [e["event_id"][-1] for e in users.lead.get(path + "/events").json()["items"]] == ["W", "V"]


def test_unknown_fields_and_bad_references_are_rejected(env, users):
    assert users.lead.post("/incidents", {"title": "t", "severity": "low", "status": "closed"}).status_code == 422
    assert users.lead.post("/incidents", {"title": "t", "severity": "low", "reference": "INC-999999"}).status_code == 422
    r = users.lead.post("/incidents", {"title": "t", "severity": "low",
                                       "site_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 422 and "site_id" in r.json()["error"]["message"]
    assert users.lead.get("/incidents/not-a-uuid").status_code == 422
    assert users.lead.get("/incidents/00000000-0000-0000-0000-000000000000").json()["error"]["code"] == "not_found"


# --- Dashboard ---------------------------------------------------------------------------------
def test_dashboard_summary_counts_real_records(env, users):
    a = new_incident(users.lead, severity="critical")
    new_incident(users.lead, severity="low")
    users.lead.post(f"/incidents/{a['id']}/assign", {"assignee_id": users.analyst.id})
    users.analyst.post(f"/incidents/{a['id']}/decisions", {"decision": "true_positive", "rationale": "r"})
    users.admin.post("/firewalls", {"devid": "FGTESTSERIAL01"})
    s = users.auditor.get("/dashboard/summary").json()
    assert s["incidents_by_status"]["new"] == 2 and s["incidents_by_status"]["closed"] == 0
    assert s["open_incidents_by_severity"] == {"informational": 0, "low": 1, "medium": 0, "high": 0, "critical": 1}
    assert (s["open_incidents_unassigned"], s["decisions_pending_review"], s["incidents_created_24h"]) == (1, 1, 2)
    assert (s["firewalls_total"], s["firewalls_active"], s["firewalls_seen_24h"]) == (1, 1, 0)
    assert s["event_metrics"] is None and s["event_metrics_status"].startswith("unavailable")
    trend = users.auditor.get("/dashboard/incident-trend", params={"days": 3}).json()
    assert len(trend) == 3 and trend[-1]["created"] == 2 and trend[0]["created"] == 0
    assert users.auditor.get("/dashboard/incident-trend", params={"days": 91}).status_code == 422


# --- Inventory -----------------------------------------------------------------------------------
def test_sites_firewalls_and_metadata(env, users):
    ad = users.admin
    site = ad.post("/sites", {"code": "BLR-DC1", "name": "Synthetic site", "timezone": "Asia/Kolkata"}).json()
    assert ad.post("/sites", {"code": "BLR-DC1", "name": "dup"}).json()["error"]["code"] == "conflict"
    assert ad.post("/sites", {"code": "bad code!", "name": "x"}).status_code == 422
    faz = ad.post("/admin/fortianalyzers", {"faz_id": "faz-dc1", "name": "Synthetic FAZ", "site_id": site["id"],
                                            "source_cidr": "10.10.5.20/32", "firmware_version": "7.6.9"}).json()
    fw = ad.post("/firewalls", {"devid": "FGTESTSERIAL01", "name": "edge-1", "site_id": site["id"],
                                "fortianalyzer_id": faz["id"]})
    assert fw.status_code == 201 and fw.json()["metadata"] == {}
    fid = fw.json()["id"]
    assert ad.post("/firewalls", {"devid": "FGTESTSERIAL01"}).status_code == 409
    assert ad.post("/firewalls", {"devid": "FGTESTSERIAL02",
                                  "site_id": "00000000-0000-0000-0000-000000000000"}).status_code == 422
    assert ad.put(f"/firewalls/{fid}/metadata/model", {"value": "FortiGate-100F"}).json()["metadata"] == {"model": "FortiGate-100F"}
    ad.put(f"/firewalls/{fid}/metadata/model", {"value": "FortiGate-200F"})
    ad.put(f"/firewalls/{fid}/metadata/owner_team", {"value": "network"})
    assert users.analyst.get(f"/firewalls/{fid}").json()["metadata"] == {"model": "FortiGate-200F", "owner_team": "network"}
    assert ad.put(f"/firewalls/{fid}/metadata/Bad-Key", {"value": "x"}).status_code == 422
    assert ad.delete(f"/firewalls/{fid}/metadata/owner_team").json()["metadata"] == {"model": "FortiGate-200F"}
    assert ad.delete(f"/firewalls/{fid}/metadata/owner_team").status_code == 404
    upd = ad.patch(f"/firewalls/{fid}", {"is_active": False, "name": "edge-1-retired"})
    assert upd.json()["is_active"] is False
    assert users.analyst.get("/firewalls", params={"active": True}).json()["total"] == 0
    assert users.analyst.get("/firewalls", params={"q": "serial01", "site_id": site["id"]}).json()["total"] == 1
    d = env.sql("SELECT details FROM audit_events WHERE action = 'firewall.update'")[0][0]
    assert d["changes"]["is_active"] == {"from": True, "to": False}
    assert ad.patch(f"/sites/{site['id']}", {"is_active": False}).json()["is_active"] is False
    assert users.auditor.get("/sites", params={"active": False}).json()["total"] == 1


@pytest.mark.parametrize("cidr", ["0.0.0.0/0", "10.0.0.0/8", "10.10.5.20/24", "not-a-cidr", "999.1.1.1/32"])
def test_fortianalyzer_source_must_be_a_narrow_valid_network(env, users, cidr):
    r = users.admin.post("/admin/fortianalyzers", {"faz_id": "faz-x", "name": "x", "source_cidr": cidr})
    assert r.status_code == 422


# --- Administration --------------------------------------------------------------------------------
def test_user_and_role_administration(env, users):
    ad = users.admin
    listing = ad.get("/admin/users").json()
    assert listing["total"] == 7
    me = next(u for u in listing["items"] if u["id"] == ad.id)
    assert me["roles"] == [{"role": "soc_admin", "source": "bootstrap"}]
    roles = {r["name"]: r["permissions"] for r in ad.get("/admin/roles").json()}
    assert set(roles) == {"soc_analyst", "soc_lead", "soc_admin", "auditor"} and "audit.read" in roles["auditor"]

    target = users.nobody
    assert ad.post(f"/admin/users/{target.id}/roles", {"role": "superuser"}).status_code == 422
    r = ad.post(f"/admin/users/{target.id}/roles", {"role": "soc_analyst"})
    assert r.json()["roles"] == [{"role": "soc_analyst", "source": "manual"}]
    assert target.get("/incidents").status_code == 200                       # effective immediately
    assert ad.delete(f"/admin/users/{target.id}/roles/soc_analyst").json()["roles"] == []
    assert target.get("/incidents").status_code == 403
    assert ad.delete(f"/admin/users/{target.id}/roles/soc_analyst").status_code == 404
    acts = [r[0] for r in env.sql("SELECT action FROM audit_events WHERE action LIKE 'user.role.%' ORDER BY id")]
    assert acts == ["user.role.assign", "user.role.remove"]


def test_disabling_a_user_ends_their_sessions_at_once(env, users):
    assert users.analyst.get("/incidents").status_code == 200
    r = users.admin.patch(f"/admin/users/{users.analyst.id}", {"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    assert users.analyst.get("/incidents").status_code == 401
    assert env.sql("SELECT details FROM audit_events WHERE action = 'user.disable'")[0][0] == {"sessions_revoked": 1}
    users.admin.patch(f"/admin/users/{users.analyst.id}", {"is_active": True})
    assert users.analyst.get("/incidents").status_code == 401                # old session stays revoked
    assert env.login("analyst-1", groups=["grp-analysts"]).get("/incidents").status_code == 200


def test_administrators_cannot_lock_everyone_out(env, users):
    ad = users.admin
    assert ad.patch(f"/admin/users/{ad.id}", {"is_active": False}).json()["error"]["code"] == "self_lockout"
    assert ad.delete(f"/admin/users/{ad.id}/roles/soc_admin").json()["error"]["code"] == "self_lockout"
    ad.post(f"/admin/users/{users.lead.id}/roles", {"role": "soc_admin"})
    second = users.lead
    # the second admin may not remove or disable the only other admin if that leaves none... it leaves one (themselves)
    assert second.delete(f"/admin/users/{ad.id}/roles/soc_admin").status_code == 200
    assert second.delete(f"/admin/users/{second.id}/roles/soc_admin").json()["error"]["code"] == "self_lockout"
    assert env.sql("SELECT count(*) FROM user_role_assignments a JOIN roles r ON r.id = a.role_id "
                   "WHERE r.name = 'soc_admin'")[0][0] == 1


def test_configuration_entries_are_versioned_and_values_stay_out_of_the_audit_trail(env, users):
    ad = users.admin
    c = ad.put("/admin/config/alerting.thresholds", {"value": {"critical": 1}, "description": "synthetic"})
    assert c.status_code == 200 and c.json()["version"] == 1
    assert ad.put("/admin/config/alerting.thresholds", {"value": {"critical": 2}}).json()["error"]["code"] == "version_conflict"
    u = ad.put("/admin/config/alerting.thresholds", {"value": {"critical": 2}, "version": 1})
    assert u.json()["version"] == 2 and u.json()["value"] == {"critical": 2}
    assert ad.put("/admin/config/alerting.thresholds", {"value": {"critical": 3}, "version": 1}).status_code == 409
    assert ad.put("/admin/config/Bad Key", {"value": {}}).status_code in (404, 422)
    assert ad.put("/admin/config/x.y", {"value": "not-an-object"}).status_code == 422
    assert [r[0] for r in env.sql("SELECT details FROM audit_events WHERE resource_type = 'config' ORDER BY id")] == [
        {"version": 1}, {"version": 2}]


# --- Detections, AI, reports: records and honest "not implemented" answers ---------------------------
def test_detection_rules_read_and_toggle(env, users):
    env.sql("INSERT INTO detection_rules (rule_key, name, category, severity) VALUES "
            "('test.synthetic_rule', 'SYNTHETIC TEST RULE', 'authentication', 'high')")
    rid = str(env.sql("SELECT id FROM detection_rules")[0][0])
    env.sql("INSERT INTO detection_rule_versions (rule_id, version, definition, definition_sha256) VALUES "
            "(:r, 1, '{\"synthetic\": true}', repeat('0', 64)), (:r, 2, '{\"synthetic\": true}', repeat('1', 64))", r=rid)
    assert users.analyst.get("/detections/rules", params={"category": "authentication"}).json()["total"] == 1
    assert [v["version"] for v in users.analyst.get(f"/detections/rules/{rid}").json()["versions"]] == [2, 1]
    assert users.lead.patch(f"/detections/rules/{rid}", {"enabled": False}).status_code == 403
    assert users.admin.patch(f"/detections/rules/{rid}", {"enabled": False}).json()["enabled"] is False
    assert users.analyst.get("/detections/rules", params={"enabled": True}).json()["total"] == 0
    assert env.sql("SELECT action, details FROM audit_events WHERE resource_type = 'detection_rule'")[0] == (
        "detection.rule.disable", {"rule_key": "test.synthetic_rule"})
    assert users.analyst.get("/detections/results").json() == {"items": [], "total": 0, "limit": 50, "offset": 0}


def test_unbuilt_features_say_so_instead_of_pretending(env, users):
    cases = [
        (users.analyst.get("/events/search", params={"start": "2027-01-05T00:00:00Z", "end": "2027-01-05T01:00:00Z"}),
         "event_store_not_configured"),
        (users.analyst.get("/events/" + ULID % "V"), "event_store_not_configured"),
        (users.analyst.post("/ai/investigations", {"incident_id": "00000000-0000-0000-0000-000000000000"}),
         "ai_not_configured"),
        (users.lead.post("/reports", {"report_type": "incident_summary", "format": "pdf"}),
         "report_worker_not_configured"),
    ]
    for r, code in cases:
        assert r.status_code == 503 and r.json()["error"]["code"] == code
    assert env.sql("SELECT (SELECT count(*) FROM ai_investigations) + (SELECT count(*) FROM reports)")[0][0] == 0
    assert users.analyst.get("/ai/investigations").json()["total"] == 0
    assert users.analyst.get("/reports").json()["total"] == 0
    h = users.analyst.get("/health/details").json()
    assert h["event_store"]["ok"] is False and h["ai_investigation"]["ok"] is False and h["database"]["ok"] is True


def test_event_search_validates_its_time_range(env, users):
    g = users.analyst.get
    assert g("/events/search").status_code == 422
    assert g("/events/search", params={"start": "2027-01-05T01:00:00Z", "end": "2027-01-05T00:00:00Z"}).status_code == 422
    assert g("/events/search", params={"start": "2027-01-01T00:00:00Z", "end": "2027-01-09T00:00:00Z"}).status_code == 422
    assert g("/events/search", params={"start": "2027-01-05T00:00:00Z", "end": "2027-01-05T01:00:00Z",
                                       "srcip": "1.2.3.4; DROP"}).status_code == 422


def test_report_schedules(env, users):
    body = {"name": "Weekly summary", "report_type": "incident_summary", "format": "pdf", "cron_expression": "0 6 * * 1"}
    s = users.lead.post("/reports/schedules", body)
    assert s.status_code == 201 and s.json()["timezone"] == "UTC"
    assert users.lead.post("/reports/schedules", body).status_code == 409
    for bad in ("every monday", "0 6 * *", "* * * * * *", "0 6 * * 1; rm -rf /"):
        assert users.lead.post("/reports/schedules", {**body, "name": "x", "cron_expression": bad}).status_code == 422
    assert users.lead.post("/reports/schedules", {**body, "name": "y", "format": "exe"}).status_code == 422
    sid = s.json()["id"]
    assert users.lead.patch(f"/reports/schedules/{sid}", {"enabled": False}).json()["enabled"] is False
    assert users.auditor.get("/reports/schedules").json()[0]["name"] == "Weekly summary"
    assert users.lead.delete(f"/reports/schedules/{sid}").status_code == 204
    assert users.auditor.get("/reports/schedules").json() == []


# --- Audit API -----------------------------------------------------------------------------------------
def test_audit_trail_api_filters_and_pages(env, users):
    for i in range(5):
        new_incident(users.lead, title=f"Synthetic {i}")
    users.analyst.post("/sites", {"code": "X", "name": "x"})                       # denied
    au = users.auditor.get
    allr = au("/audit/events", params={"limit": 500}).json()
    assert allr["next_before_id"] is None and len(allr["items"]) == 7 + 5 + 1     # logins + creates + denial
    assert [e["id"] for e in allr["items"]] == sorted((e["id"] for e in allr["items"]), reverse=True)
    assert au("/audit/events", params={"action": "incident.create"}).json()["items"][0]["details"]["severity"] == "high"
    denied = au("/audit/events", params={"outcome": "denied"}).json()["items"]
    assert len(denied) == 1 and denied[0]["actor_label"] == "analyst-1@example.test"
    assert len(au("/audit/events", params={"actor_user_id": users.lead.id}).json()["items"]) == 6
    p1 = au("/audit/events", params={"limit": 4}).json()
    p2 = au("/audit/events", params={"limit": 4, "before_id": p1["next_before_id"]}).json()
    assert len(p1["items"]) == 4 and not {e["id"] for e in p1["items"]} & {e["id"] for e in p2["items"]}
    assert au("/audit/events", params={"limit": 501}).status_code == 422
    assert au("/audit/events", params={"outcome": "maybe"}).status_code == 422
    # there is no API to change or delete audit entries
    assert users.admin.delete("/audit/events").status_code == 405
    assert users.admin.patch("/audit/events", {}).status_code == 405


# --- Platform behaviour ------------------------------------------------------------------------------------
def test_error_shape_correlation_id_and_security_headers(env, users):
    r = users.analyst.get("/incidents/00000000-0000-0000-0000-000000000000",
                          headers={"X-Request-ID": "client-supplied-id-123"})
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "not_found", "message": "incident not found",
                                  "correlation_id": "client-supplied-id-123"}}
    assert r.headers["x-request-id"] == "client-supplied-id-123"
    hostile = users.analyst.get("/incidents", headers={"X-Request-ID": "x\"><script>alert(1)</script>"})
    assert "script" not in hostile.headers["x-request-id"] and len(hostile.headers["x-request-id"]) == 32
    for h, v in {"x-content-type-options": "nosniff", "x-frame-options": "DENY", "cache-control": "no-store",
                 "referrer-policy": "no-referrer"}.items():
        assert r.headers[h] == v
    assert "max-age=31536000" in r.headers["strict-transport-security"]
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert env.client().get("/api/v1/nope").json()["error"]["code"] == "not_found"


def test_internal_errors_do_not_leak_details(env, users, monkeypatch):
    from soc_backend.api import dashboard

    def boom(*a, **k):
        raise RuntimeError("secret internal detail: password=hunter2 at /srv/app/db.py")
    monkeypatch.setattr(dashboard.sessions, "now", boom)
    r = users.analyst.get("/dashboard/summary")
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error" and r.json()["error"]["message"] == "Internal server error"
    assert "hunter2" not in r.text and "Traceback" not in r.text and "db.py" not in r.text


def test_a_failed_request_changes_nothing(env, users, monkeypatch):
    """The incident row and its audit row are one transaction: an error after the insert rolls both back."""
    from soc_backend.api import incidents

    def boom(*a, **k):
        raise RuntimeError("failure after the insert")
    monkeypatch.setattr(incidents.audit, "record", boom)
    assert users.lead.post("/incidents", {"title": "t", "severity": "low"}).status_code == 500
    assert env.sql("SELECT count(*) FROM incidents")[0][0] == 0
    assert env.sql("SELECT count(*) FROM audit_events WHERE action = 'incident.create'")[0][0] == 0


def test_rate_limiting(engine, idp):
    e = Env(engine, idp, rate_limit_per_minute=5, auth_rate_limit_per_minute=3)
    u = e.login("rate-1")                                     # 2 auth requests
    codes = [u.get("/auth/me").status_code for _ in range(8)]
    assert codes == [200] * 5 + [429] * 3
    r = u.get("/auth/me")
    assert r.json()["error"]["code"] == "rate_limited" and 1 <= int(r.headers["retry-after"]) <= 60
    c = e.client()
    assert [c.get("/api/v1/auth/login").status_code for _ in range(3)] == [302, 429, 429]
    assert e.client().get("/api/v1/health").status_code == 200      # health checks are never limited


def test_rate_limiter_windows():
    t = {"now": 120.0}
    rl = RateLimiter(clock=lambda: t["now"])
    assert [rl.allow("k", 2)[0] for _ in range(3)] == [True, True, False]
    assert rl.allow("other", 2)[0] is True
    t["now"] += 60
    assert rl.allow("k", 2)[0] is True


def test_client_address_is_taken_from_the_trusted_proxy_position_only():
    def scope(xff=None, peer="10.0.0.9"):
        h = [(b"x-forwarded-for", xff.encode())] if xff else []
        return {"type": "http", "client": (peer, 1234), "headers": h}
    assert client_ip(scope("1.1.1.1, 203.0.113.7"), 0) == "10.0.0.9"                  # no proxy trusted
    assert client_ip(scope("6.6.6.6, 203.0.113.7"), 1) == "203.0.113.7"               # spoofed left entry ignored
    assert client_ip(scope("6.6.6.6, 203.0.113.7, 10.0.0.2"), 2) == "203.0.113.7"
    assert client_ip(scope("203.0.113.7"), 2) == "10.0.0.9"                           # fewer hops than expected
    assert client_ip(scope(), 1) == "10.0.0.9"
    assert valid_ip("203.0.113.7") == "203.0.113.7" and valid_ip("2001:db8::1") == "2001:db8::1"
    assert valid_ip("<script>") is None and valid_ip("testclient") is None and valid_ip(None) is None


def test_health_reports_database_outage_without_details(engine, idp):
    e = Env(engine, idp)
    assert e.client().get("/api/v1/health").json() == {"status": "ok"}
    dead = create_engine("postgresql+psycopg://nobody@127.0.0.1:1/none", connect_args={"connect_timeout": 1})
    from soc_backend.main import create_app
    app = create_app(e.settings, engine=dead)
    from fastapi.testclient import TestClient
    r = TestClient(app, base_url=BASE).get("/api/v1/health")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}


def test_health_detects_a_schema_that_does_not_match_the_code(env, users, monkeypatch):
    from soc_backend.api import system
    monkeypatch.setattr(system, "EXPECTED_SCHEMA_REVISION", "9999")
    assert env.client().get("/api/v1/health").status_code == 503
    d = users.analyst.get("/health/details").json()["database"]
    assert d["ok"] is False and d["schema_revision"] == "0003" and d["expected_schema_revision"] == "9999"


def test_openapi_document_describes_every_endpoint_family(env):
    doc = env.client().get("/api/openapi.json").json()
    paths = list(doc["paths"])
    for family in ("auth", "dashboard", "events", "incidents", "detections", "ai/investigations", "sites", "firewalls",
                   "reports", "audit", "admin"):
        assert any(p.startswith(f"/api/v1/{family}") for p in paths), family
    assert "/api/v1/health" in paths and "/api/v1/stream" in paths
    assert all(op.get("summary") for ops in doc["paths"].values() for op in ops.values())
    off = Env(env.engine, env.idp, docs_enabled=False).client()
    assert off.get("/api/openapi.json").status_code == 404 and off.get("/api/docs").status_code == 404


def test_rds_iam_authentication_supplies_a_fresh_token_per_connection(monkeypatch):
    from soc_backend import db
    from soc_backend.config import DatabaseSettings
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")                    # the token is signed locally; no AWS call is made
    s = DatabaseSettings(host="soc.cluster-example.ap-south-1.rds.amazonaws.com", user="soc_api", auth="iam",
                         sslrootcert="/etc/ssl/rds-ca.pem")
    token = db._iam_token(s)
    assert token.startswith("soc.cluster-example.ap-south-1.rds.amazonaws.com:5432/?") and "X-Amz-Signature=" in token
    assert "DBUser=soc_api" in token
    eng = db.make_engine(s)
    assert eng.url.query == {"sslmode": "verify-full", "sslrootcert": "/etc/ssl/rds-ca.pem"} and eng.url.password is None
    seen = {}
    monkeypatch.setattr(db, "_iam_token", lambda _s: "fresh-token")
    from sqlalchemy import event
    for fn in list(eng.dialect.dispatch.do_connect):
        params = {}
        fn(eng.dialect, None, [], params)
        seen.update(params)
    assert seen == {"password": "fresh-token"}


def test_password_file_mode_reads_the_secret_at_connect_time(tmp_path, monkeypatch):
    from soc_backend import db
    from soc_backend.config import ConfigError, DatabaseSettings
    f = tmp_path / "pw"
    f.write_text("first\n")
    eng = db.make_engine(DatabaseSettings(host="db.internal", auth="password_file", password_file=str(f)))
    fn = list(eng.dialect.dispatch.do_connect)[0]
    p = {}
    fn(eng.dialect, None, [], p)
    f.write_text("rotated\n")
    p2 = {}
    fn(eng.dialect, None, [], p2)
    assert (p["password"], p2["password"]) == ("first", "rotated")
    monkeypatch.delenv("SOC_DATABASE_URL", raising=False)
    monkeypatch.setenv("SOC_DB_HOST", "db.internal")
    monkeypatch.setenv("SOC_DB_AUTH", "password_file")
    with pytest.raises(ConfigError):
        DatabaseSettings.from_env()
