"""Read models for the web interface: rule statistics, incident history, assignable users,
pipeline health, effective settings, saved views, extra event filters. Synthetic data."""
import json
import uuid
from datetime import datetime, timedelta, timezone

from fake_opensearch import FakeOpenSearch
from soc_backend.eventstore import OpenSearchEventStore
from soc_backend.opensearch import OpenSearchClient


def rule(env, key="test.rule_a", enabled=True):
    rid = env.sql("INSERT INTO detection_rules (rule_key, name, category, severity, enabled) VALUES (:k, :k, 'test', 'high', :e) "
                  "RETURNING id", k=key, e=enabled)[0][0]
    vid = env.sql("INSERT INTO detection_rule_versions (rule_id, version, definition, definition_sha256) VALUES "
                  "(:r, 1, '{}', :h) RETURNING id", r=rid, h="a" * 64)[0][0]
    return str(rid), vid


def incident(env, title="Synthetic", severity="high"):
    return str(env.sql("INSERT INTO incidents (title, severity, source) VALUES (:t, :s, 'detection') RETURNING id",
                       t=title, s=severity)[0][0])


def detection(env, version_id, incident_id=None, events=5, age_hours=1):
    env.sql("INSERT INTO detection_results (rule_version_id, incident_id, dedup_key, matched_at, event_count) VALUES "
            "(:v, :i, :k, now() - make_interval(hours => :h), :n)", v=version_id, i=incident_id, k=str(uuid.uuid4()),
            h=age_hours, n=events)


def test_rule_stats_count_detections_incidents_and_approved_verdicts(env, users):
    a, va = rule(env, "test.rule_a")
    b, vb = rule(env, "test.rule_b")
    rule(env, "test.rule_quiet")
    i1, i2, i3 = incident(env, "one"), incident(env, "two"), incident(env, "three")
    for inc in (i1, i1, i2, i3):
        detection(env, va, inc, events=10)
    detection(env, va, None, events=3)                       # observe mode: no incident
    detection(env, vb, None, events=1, age_hours=24 * 20)    # outside the default window
    users.lead.post(f"/incidents/{i1}/assign", {"assignee_id": users.analyst.me["id"]})
    users.lead.post(f"/incidents/{i2}/assign", {"assignee_id": users.analyst.me["id"]})
    d1 = users.analyst.post(f"/incidents/{i1}/decisions", {"decision": "false_positive", "rationale": "scanner"}).json()
    d2 = users.analyst.post(f"/incidents/{i2}/decisions", {"decision": "true_positive", "rationale": "confirmed"}).json()
    users.analyst.post(f"/incidents/{i3}/decisions", {"decision": "false_positive", "rationale": "pending only"})
    assert users.lead.post(f"/incidents/{i1}/decisions/{d1['id']}/review", {"approve": True}).status_code == 200
    assert users.lead.post(f"/incidents/{i2}/decisions/{d2['id']}/review", {"approve": True}).status_code == 200

    out = users.auditor.get("/detections/rule-stats").json()
    by = {r["rule_key"]: r for r in out["items"]}
    assert out["window_days"] == 7 and list(by) == ["test.rule_a", "test.rule_b", "test.rule_quiet"]
    ra = by["test.rule_a"]
    assert (ra["detections"], ra["events"], ra["incidents"]) == (5, 43, 3) and ra["rule_id"] == a and ra["last_matched_at"]
    assert (ra["true_positives"], ra["false_positives"], ra["undecided"]) == (1, 1, 1)      # a pending proposal is not a verdict
    assert by["test.rule_b"]["detections"] == 0 and by["test.rule_quiet"]["last_matched_at"] is None
    assert users.auditor.get("/detections/rule-stats", params={"days": 30}).json()["items"][1]["detections"] == 1
    assert users.nobody.get("/detections/rule-stats").status_code == 403
    assert users.analyst.get("/detections/rule-stats", params={"days": 400}).status_code == 422


def test_incident_history_lists_changes_without_addresses(env, users):
    inc = users.analyst.post("/incidents", {"title": "History test", "severity": "medium"}).json()
    users.lead.post(f"/incidents/{inc['id']}/assign", {"assignee_id": users.analyst.me["id"]})
    version = users.analyst.get(f"/incidents/{inc['id']}").json()["version"]            # assignment changed it
    assert users.analyst.patch(f"/incidents/{inc['id']}", {"version": version, "status": "triaged"}).status_code == 200
    users.analyst.post(f"/incidents/{inc['id']}/notes", {"body": "checked"})
    h = users.analyst.get(f"/incidents/{inc['id']}/history").json()
    assert [e["action"] for e in h] == ["incident.note", "incident.update", "incident.assign", "incident.create"]
    assert all(set(e) == {"id", "occurred_at", "actor_label", "action", "outcome", "details"} for e in h)   # no ip, no user agent
    assert h[1]["details"]["changes"]["status"] if "changes" in (h[1]["details"] or {}) else h[1]["details"] is not None
    assert users.analyst.get(f"/incidents/{uuid.uuid4()}/history").status_code == 404
    assert users.nobody.get(f"/incidents/{inc['id']}/history").status_code == 403


def test_assignable_users_are_active_analysts_and_leads_for_assigners_only(env, users):
    r = users.lead.get("/users/assignable")
    assert r.status_code == 200
    ids = {u["id"] for u in r.json()}
    assert ids == {users.analyst.me["id"], users.analyst2.me["id"], users.lead.me["id"], users.lead2.me["id"]}
    assert all(set(u) == {"id", "display_name", "email"} for u in r.json())
    env.sql("UPDATE users SET is_active = false WHERE id = :i", i=users.analyst2.me["id"])
    assert users.analyst2.me["id"] not in {u["id"] for u in users.lead.get("/users/assignable").json()}
    for u in (users.analyst, users.auditor, users.admin, users.nobody):          # no incident.assign
        assert u.get("/users/assignable").status_code == 403


def test_pipeline_health_reports_what_the_workers_recorded(env, users):
    empty = users.analyst.get("/health/pipeline").json()
    assert empty["consumers"] == [] and empty["recent_failures"] == [] and empty["dead_letters_24h"] == {}
    env.sql("INSERT INTO stream_checkpoints (consumer, stream, shard_id, sequence_number, arrival_at, shard_ended) VALUES "
            "('detection', 's', 'shard-0', '1', now() - interval '90 seconds', false), "
            "('detection', 's', 'shard-1', '2', now() - interval '10 seconds', false), "
            "('detection', 's', 'shard-old', '3', now() - interval '3 days', true), "
            "('indexer', 's', 'shard-0', '1', NULL, false)")
    env.sql("INSERT INTO pipeline_dead_letters (consumer, reason, error) VALUES ('indexer', 'index_rejected', :e), "
            "('indexer', 'index_rejected', 'x'), ('detection', 'bad_envelope', NULL)", e="mapper_parsing_exception " + "y" * 600)
    inc = incident(env)
    env.sql("INSERT INTO notification_records (incident_id, channel, target, dedup_key, status, error) VALUES "
            "(:i, 'sns', 'arn:aws:sns:ap-south-1:111122223333:t', 'k1', 'failed', 'AuthorizationError'), "
            "(:i, 'sns', 'arn:aws:sns:ap-south-1:111122223333:t', 'k2', 'sent', NULL)", i=inc)
    env.sql("INSERT INTO ai_investigations (incident_id, status, error, completed_at) VALUES (:i, 'timed_out', 'no answer', now())", i=inc)
    h = users.auditor.get("/health/pipeline").json()
    det, idx = h["consumers"]
    assert (det["consumer"], det["shards"], det["shards_ended"]) == ("detection", 3, 1) and 85 <= det["lag_seconds"] <= 120
    assert idx["lag_seconds"] is None and idx["oldest_event_arrival_at"] is None        # nothing read yet: unknown, not zero
    assert h["dead_letters_24h"] == {"indexer:index_rejected": 2, "detection:bad_envelope": 1}
    assert h["notifications_24h"] == {"failed": 1, "sent": 1} and h["ai_investigations_24h"] == {"timed_out": 1}
    comps = [f["component"] for f in h["recent_failures"]]
    assert sorted(comps) == ["ai investigation", "alert delivery", "detection", "indexer", "indexer"]
    assert all(len(f["detail"] or "") <= 300 for f in h["recent_failures"])
    assert "arn:aws" not in json.dumps(h)                                              # targets are not exposed here
    assert users.nobody.get("/health/pipeline").status_code == 403


def test_effective_settings_are_admin_only_and_hold_no_secret(env, users):
    s = users.admin.get("/admin/settings").json()
    assert s["ai"] == {"enabled": False, "daily_limit": 200} and s["event_search"] == {"configured": False, "retention_days": 7}
    assert s["identity_provider"]["configured"] is True and s["archive"]["retention_days"] == 90
    assert "secret" not in json.dumps(s).lower() and "password" not in json.dumps(s).lower()
    for u in (users.analyst, users.lead, users.auditor, users.nobody):
        assert u.get("/admin/settings").status_code == 403


def test_saved_views_are_private_named_and_bounded(env, users):
    v = users.analyst.post("/views", {"page": "incidents", "name": " Open critical ", "params": {"status": "new", "severity": "critical"}})
    assert v.status_code == 201 and v.json()["name"] == "Open critical"
    assert users.analyst.post("/views", {"page": "incidents", "name": "Open critical", "params": {}}).status_code == 409
    assert users.analyst.post("/views", {"page": "events", "name": "Open critical", "params": {"action": "deny"}}).status_code == 201
    assert users.analyst2.post("/views", {"page": "incidents", "name": "Open critical", "params": {}}).status_code == 201
    mine = users.analyst.get("/views").json()
    assert [(m["page"], m["name"]) for m in mine] == [("events", "Open critical"), ("incidents", "Open critical")]
    assert users.analyst.get("/views", params={"page": "incidents"}).json()[0]["params"] == {"status": "new", "severity": "critical"}
    # another user's view cannot be read or deleted
    assert users.analyst2.delete(f"/views/{v.json()['id']}").status_code == 404
    assert len(users.analyst.get("/views").json()) == 2
    assert users.analyst.delete(f"/views/{v.json()['id']}").status_code == 204
    assert users.analyst.delete(f"/views/{v.json()['id']}").status_code == 404
    for bad in ({"page": "admin", "name": "x", "params": {}}, {"page": "events", "name": "", "params": {}},
                {"page": "events", "name": "x", "params": {"k": "v" * 301}}, {"page": "events", "name": "x", "params": {"k": {"nested": 1}}},
                {"page": "events", "name": "x" * 81, "params": {}}, {"page": "events", "name": "x", "params": {}, "user_id": str(uuid.uuid4())}):
        assert users.analyst.post("/views", bad).status_code == 422, bad
    anon = env.client()
    assert anon.get("/api/v1/views").status_code == 401
    assert env.client().post("/api/v1/views", json={"page": "events", "name": "x", "params": {}}).status_code in (401, 403)
    assert users.nobody.post("/views", {"page": "events", "name": "mine", "params": {}}).status_code == 403   # no role, no access
    assert users.auditor.post("/views", {"page": "audit", "name": "mine", "params": {}}).status_code == 403  # auditors stay read-only
    assert users.auditor.get("/views").json() == [] and users.admin.post("/views", {"page": "audit", "name": "a", "params": {}}).status_code == 201
    assert env.sql("SELECT count(*) FROM saved_views")[0][0] == 3


def test_event_search_filters_by_severity_and_type_and_dashboard_names_top_firewalls(env, users):
    fos = FakeOpenSearch()
    now = datetime.now(timezone.utc)
    idx = fos.indices.setdefault("soc-events-" + now.strftime("%Y.%m.%d"), {})
    for i in range(12):
        eid = f"01TEST{i:020d}"
        idx[eid] = {"event_id": eid, "@timestamp": (now - timedelta(minutes=5 + i)).isoformat().replace("+00:00", "Z"),
                    "device_id": "FGTESTSN00000001" if i < 9 else "FGTESTSN00000099", "event_type": "utm" if i % 2 else "traffic",
                    "severity": "critical" if i < 3 else "notice", "action": "deny", "message": "synthetic"}
    env.app.state.event_store = OpenSearchEventStore(OpenSearchClient("http://stub:9200", auth="none", allow_insecure=True,
                                                                      transport=fos.transport))
    w = {"start": (now - timedelta(hours=1)).isoformat(), "end": now.isoformat(), "limit": 100}
    assert len(users.analyst.get("/events/search", params={**w, "severity": "critical"}).json()["items"]) == 3
    assert len(users.analyst.get("/events/search", params={**w, "event_type": "utm"}).json()["items"]) == 6
    assert len(users.analyst.get("/events/search", params={**w, "event_type": "utm", "severity": "critical"}).json()["items"]) == 1
    assert users.analyst.get("/events/search", params={**w, "severity": "crit'ical"}).status_code == 422
    site = users.admin.post("/sites", {"code": "MUM1", "name": "Mumbai DC (synthetic)"}).json()
    users.admin.post("/firewalls", {"devid": "FGTESTSN00000001", "name": "fw-test-1", "site_id": site["id"]})
    r = users.analyst.get("/dashboard/summary")
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["event_metrics"]["events"] == 12 and m["event_metrics"]["by_severity"] == {"notice": 9, "critical": 3}
    top = m["event_metrics"]["top_firewalls"]
    assert top[0] == {"devid": "FGTESTSN00000001", "name": "fw-test-1", "firewall_id": top[0]["firewall_id"], "site_code": "MUM1", "events": 9}
    assert top[1] == {"devid": "FGTESTSN00000099", "name": None, "firewall_id": None, "site_code": None, "events": 3}   # not in inventory: nothing invented
    assert m["event_metrics"]["top_sites"] == [{"site_code": "MUM1", "events": 9}] and m["ai_investigations_24h"] == {}


def test_list_filters_for_rule_results_and_investigation_status_and_event_count(env, users):
    a, va = rule(env, "test.rule_a")
    b, vb = rule(env, "test.rule_b")
    inc = incident(env)
    detection(env, va, inc)
    detection(env, va, None)
    detection(env, vb, None)
    assert users.analyst.get("/detections/results", params={"rule_id": a}).json()["total"] == 2
    assert users.analyst.get("/detections/results", params={"rule_id": b}).json()["total"] == 1
    env.sql("INSERT INTO ai_investigations (incident_id, status, completed_at, review_status, reviewed_at) VALUES "
            "(:i, 'completed', now(), 'accepted', now()), (:i, 'failed', now(), 'pending', NULL), (:i, 'queued', NULL, 'pending', NULL)", i=inc)
    lst = lambda **p: users.analyst.get("/ai/investigations", params=p).json()["total"]        # noqa: E731
    assert (lst(), lst(status="queued"), lst(status=["failed", "completed"]), lst(review_status="accepted")) == (3, 1, 2, 1)
    assert users.analyst.get("/ai/investigations", params={"status": "bogus"}).status_code == 422
    assert users.analyst.get(f"/incidents/{inc}").json()["event_count"] == 0
    users.lead.post(f"/incidents/{inc}/events", {"event_id": "01TEST00000000000000000001"})
    users.lead.post(f"/incidents/{inc}/events", {"event_id": "01TEST00000000000000000002"})
    assert users.analyst.get(f"/incidents/{inc}").json()["event_count"] == 2
    assert users.analyst.get("/incidents").json()["items"][0]["event_count"] == 2


def test_demo_data_flag_is_off_unless_configured_and_reaches_the_interface(engine, idp, users):
    from conftest import Env
    assert users.analyst.me["demo_data"] is False
    demo = Env(engine, idp, demo_data=True)
    assert demo.login("analyst-9", groups=["grp-analysts"]).me["demo_data"] is True
