"""AI investigation endpoints: queueing, reading, analyst review, authorization, audit.
The AI worker is not part of these tests; rows are completed by SQL to stand in for it."""
import json
import uuid

import pytest
from conftest import Env


@pytest.fixture
def ai_env(engine, idp):
    return Env(engine, idp, ai_enabled=True, ai_daily_limit=3)


@pytest.fixture
def ai_users(ai_env):
    class U:
        admin = ai_env.login("admin-sub")
        lead = ai_env.login("lead-1", groups=["grp-leads"])
        analyst = ai_env.login("analyst-1", groups=["grp-analysts"])
        auditor = ai_env.login("auditor-1", groups=["grp-auditors"])
        nobody = ai_env.login("no-role-1")
    return U


def incident(env, title="Synthetic incident", severity="high"):
    return str(env.sql("INSERT INTO incidents (title, severity, source) VALUES (:t, :s, 'manual') RETURNING id",
                       t=title, s=severity)[0][0])


def complete(env, inv_id, suggested="low"):
    out = {"submission": {"suggested_severity": suggested, "assessment": "likely_benign", "confidence": "medium"},
           "detection_severity": "high"}
    env.sql("UPDATE ai_investigations SET status = 'completed', completed_at = now(), summary = 'Synthetic summary', "
            "model_id = 'fake.model', prompt_version = 'test', output = CAST(:o AS jsonb) WHERE id = :i", i=inv_id, o=json.dumps(out))
    env.sql("INSERT INTO ai_tool_calls (investigation_id, sequence, tool_name, arguments, status, duration_ms, result_summary) "
            "VALUES (:i, 1, 'get_incident_context', '{}', 'ok', 4, 'found')", i=inv_id)
    env.sql("INSERT INTO ai_evidence_references (investigation_id, event_id, claim, validated) VALUES "
            "(:i, '01TESTEVENT000000000000001', 'Synthetic claim', true)", i=inv_id)


def test_request_queues_one_investigation_and_is_audited(ai_env, ai_users):
    inc = incident(ai_env)
    r = ai_users.analyst.post("/ai/investigations", {"incident_id": inc})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "queued" and body["trigger"] == "analyst" and body["review_status"] == "pending"
    assert body["suggested_severity"] is None and body["incident_id"] == inc
    row = ai_env.sql("SELECT status, trigger, enqueued_at, requested_by IS NOT NULL FROM ai_investigations")[0]
    assert row == ("queued", "analyst", None, True)                       # the AI worker sends it to the queue
    again = ai_users.lead.post("/ai/investigations", {"incident_id": inc})
    assert again.status_code == 409 and again.json()["error"]["code"] == "investigation_in_progress"
    a = ai_env.sql("SELECT action, resource_id, details FROM audit_events WHERE action LIKE 'ai.%'")
    assert a == [("ai.investigation.request", body["id"], {"incident_id": inc})]
    missing = ai_users.analyst.post("/ai/investigations", {"incident_id": str(uuid.uuid4())})
    assert missing.status_code == 404
    assert ai_users.analyst.post("/ai/investigations", {"incident_id": inc, "model": "x"}).status_code == 422


def test_daily_limit_stops_further_requests(ai_env, ai_users):
    for k in range(3):
        assert ai_users.analyst.post("/ai/investigations", {"incident_id": incident(ai_env, f"i{k}")}).status_code == 202
    r = ai_users.analyst.post("/ai/investigations", {"incident_id": incident(ai_env, "one too many")})
    assert r.status_code == 429 and r.json()["error"]["code"] == "ai_daily_limit_reached"
    assert ai_env.sql("SELECT count(*) FROM ai_investigations")[0][0] == 3


def test_result_shows_ai_severity_next_to_and_not_instead_of_detection_severity(ai_env, ai_users):
    inc = incident(ai_env, severity="high")
    inv = ai_users.analyst.post("/ai/investigations", {"incident_id": inc}).json()["id"]
    complete(ai_env, inv, suggested="low")
    d = ai_users.auditor.get(f"/ai/investigations/{inv}").json()
    assert (d["status"], d["suggested_severity"], d["assessment"], d["confidence"]) == ("completed", "low", "likely_benign", "medium")
    assert d["output"]["detection_severity"] == "high" and d["model_id"] == "fake.model" and d["prompt_version"] == "test"
    assert d["tool_calls"][0]["tool_name"] == "get_incident_context" and d["evidence"][0]["validated"] is True
    assert ai_users.analyst.get(f"/incidents/{inc}").json()["severity"] == "high"          # unchanged
    listed = ai_users.analyst.get("/ai/investigations", params={"incident_id": inc}).json()
    assert listed["total"] == 1 and listed["items"][0]["suggested_severity"] == "low" and "output" not in listed["items"][0]
    # a finished investigation no longer blocks a new one
    assert ai_users.analyst.post("/ai/investigations", {"incident_id": inc}).status_code == 202


def test_analyst_review_is_recorded_once_and_audited(ai_env, ai_users):
    inv = ai_users.analyst.post("/ai/investigations", {"incident_id": incident(ai_env)}).json()["id"]
    early = ai_users.analyst.post(f"/ai/investigations/{inv}/review", {"decision": "accepted"})
    assert early.status_code == 409 and early.json()["error"]["code"] == "not_reviewable"
    complete(ai_env, inv)
    assert ai_users.analyst.post(f"/ai/investigations/{inv}/review", {"decision": "approved"}).status_code == 422
    r = ai_users.lead.post(f"/ai/investigations/{inv}/review", {"decision": "rejected", "note": "Evidence too thin"})
    assert r.status_code == 200 and r.json()["review_status"] == "rejected" and r.json()["reviewed_at"]
    assert ai_users.analyst.get(f"/ai/investigations/{inv}").json()["review_note"] == "Evidence too thin"
    twice = ai_users.analyst.post(f"/ai/investigations/{inv}/review", {"decision": "accepted"})
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "already_reviewed"
    a = ai_env.sql("SELECT actor_label, details FROM audit_events WHERE action = 'ai.investigation.review'")
    assert len(a) == 1 and a[0][1]["decision"] == "rejected"
    assert ai_env.sql("SELECT reviewed_by IS NOT NULL FROM ai_investigations WHERE id = :i", i=inv)[0][0] is True


def test_authorization_is_enforced_by_the_api(ai_env, ai_users):
    inc = incident(ai_env)
    inv = ai_users.analyst.post("/ai/investigations", {"incident_id": inc}).json()["id"]
    complete(ai_env, inv)
    for u in (ai_users.auditor, ai_users.admin, ai_users.nobody):                  # no ai.request, no ai.review
        assert u.post("/ai/investigations", {"incident_id": inc}).status_code == 403
        assert u.post(f"/ai/investigations/{inv}/review", {"decision": "accepted"}).status_code == 403
    assert ai_users.nobody.get("/ai/investigations").status_code == 403
    assert ai_users.nobody.get(f"/ai/investigations/{inv}").status_code == 403
    anon = ai_env.client()
    assert anon.get("/api/v1/ai/investigations").status_code == 401
    assert anon.post(f"/api/v1/ai/investigations/{inv}/review", json={"decision": "accepted"}).status_code in (401, 403)
    assert ai_env.sql("SELECT review_status FROM ai_investigations WHERE id = :i", i=inv)[0][0] == "pending"


def test_health_reports_queue_state_only_when_enabled(ai_env, ai_users, env, users):
    assert users.analyst.get("/health/details").json()["ai_investigation"] == {
        "ok": False, "detail": "not enabled (SOC_AI_ENABLED is not set)"}
    h = ai_users.analyst.get("/health/details").json()["ai_investigation"]
    assert h["ok"] is True and h["queued"] == 0 and h["last_completed_at"] is None
    inv = ai_users.analyst.post("/ai/investigations", {"incident_id": incident(ai_env)}).json()["id"]
    ai_env.sql("UPDATE ai_investigations SET created_at = now() - interval '45 minutes' WHERE id = :i", i=inv)
    h = ai_users.analyst.get("/health/details").json()["ai_investigation"]
    assert h["ok"] is False and h["queued"] == 1 and h["oldest_queued_seconds"] >= 2700
