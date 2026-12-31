"""Health worker gauges and AI investigation notifications. Real PostgreSQL, emulated SNS (moto). SYNTHETIC rows."""
import json
from datetime import datetime, timedelta, timezone

import boto3
from moto import mock_aws

from soc_workers.alerts import AlertDispatcher
from soc_workers.health.worker import HealthWorker, disk_used_percent, http_ok, memory_used_percent

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)
TOPIC = "arn:aws:sns:ap-south-1:123456789012:soc-test-alerts"


class FakeCW:
    def __init__(self, fail=False):
        self.fail, self.sent = fail, []

    def put_metric_data(self, Namespace, MetricData):
        if self.fail:
            raise RuntimeError("synthetic outage")
        self.sent.append((Namespace, MetricData))


def test_host_gauges_are_read_or_left_out(tmp_path):
    f = tmp_path / "meminfo"
    f.write_text("MemTotal:       64000000 kB\nMemFree:         1000000 kB\nMemAvailable:   16000000 kB\n")
    assert memory_used_percent(str(f)) == 75.0
    f.write_text("MemTotal: 64000000 kB\n")
    assert memory_used_percent(str(f)) is None and memory_used_percent(str(tmp_path / "missing")) is None
    assert 0 <= disk_used_percent(str(tmp_path)) <= 100 and disk_used_percent(str(tmp_path / "missing")) is None
    assert http_ok("http://127.0.0.1:9/") is False
    try:
        http_ok("file:///etc/passwd")
        raise AssertionError("a non-HTTP probe URL was accepted")
    except ValueError:
        pass


def test_unmeasurable_values_are_not_published(tmp_path):
    w = HealthWorker(None, meminfo_path=str(tmp_path / "missing"), root_path=str(tmp_path / "missing"), now=lambda: NOW)
    assert set(w.collect()) == {"HealthWorkerHeartbeat"}


def test_probes_report_one_or_zero(tmp_path):
    w = HealthWorker(None, api_url="http://api/healthz", frontend_url="http://web/", meminfo_path=str(tmp_path / "x"),
                     probe=lambda url: "api" in url, now=lambda: NOW)
    m = w.collect()
    assert m["ApiAvailable"] == (1.0, "Count") and m["FrontendAvailable"] == (0.0, "Count")


def seed_incident(sql):
    return sql("INSERT INTO incidents (title, severity, source) VALUES ('Synthetic incident', 'high', 'manual') RETURNING id, reference")[0]


def test_database_gauges_count_each_event_once(factory, sql, tmp_path):
    clock = [NOW]
    w = HealthWorker(factory, meminfo_path=str(tmp_path / "x"), now=lambda: clock[0])
    iid, _ = seed_incident(sql)
    t = NOW + timedelta(seconds=30)
    sql("INSERT INTO audit_events (occurred_at, actor_label, action, outcome) VALUES (:t,'anonymous','auth.login','failure'), "
        "(:t,'synthetic-user','incident.update','denied'), (:t,'synthetic-user','auth.login','success'), "
        "(:t,'system:report-worker','report.generate','failure')", t=t)
    sql("INSERT INTO ai_investigations (incident_id, status, completed_at) VALUES (:i,'failed',:t), (:i,'timed_out',:t), (:i,'completed',:t)", i=iid, t=t)
    sql("INSERT INTO ai_investigations (incident_id, status, created_at) VALUES (:i,'queued',:c)", i=iid, c=NOW - timedelta(minutes=9))
    sql("INSERT INTO reports (report_type, format, status, completed_at) VALUES ('daily_soc','csv','failed',:t)", t=t)
    sql("INSERT INTO stream_checkpoints (consumer, stream, shard_id, sequence_number, arrival_at) VALUES ('detection','s','shardId-0','1',:a)",
        a=NOW - timedelta(seconds=40))
    clock[0] = NOW + timedelta(minutes=1)
    m = {k: v for k, (v, _) in w.collect().items()}
    assert m["AuthenticationFailures"] == 2 and m["AiInvestigationFailures"] == 2 and m["ReportFailures"] == 1
    assert m["AiOldestQueuedSeconds"] == 600 and m["StreamOldestRecordSeconds"] == 100 and m["AlertsAbandoned"] == 0
    clock[0] = NOW + timedelta(minutes=2)
    m2 = {k: v for k, (v, _) in w.collect().items()}
    assert m2["AuthenticationFailures"] == 0 and m2["AiInvestigationFailures"] == 0 and m2["ReportFailures"] == 0
    assert sql("SELECT worker FROM worker_heartbeats") == [("health-worker",)]


def test_publish_sends_one_namespace_and_survives_outages(factory, tmp_path):
    w = HealthWorker(factory, meminfo_path=str(tmp_path / "x"), now=lambda: NOW)
    cw = FakeCW()
    assert w.publish(cw, "SOC/Platform") is True
    ns, data = cw.sent[0]
    assert ns == "SOC/Platform" and {d["MetricName"] for d in data} >= {"HealthWorkerHeartbeat", "AuthenticationFailures"}
    assert all("Dimensions" not in d for d in data)
    assert w.publish(FakeCW(fail=True), "SOC/Platform") is False and w.stats["publish_failures"] == 1

    class Broken:
        def __call__(self):
            raise RuntimeError("database down")
    w2 = HealthWorker(Broken(), meminfo_path=str(tmp_path / "x"), now=lambda: NOW)
    assert set(w2.collect()) == {"HealthWorkerHeartbeat"} and w2.stats["database_failures"] == 1


# --- AI investigation notifications -----------------------------------------------------------------
def test_ai_outcomes_are_notified_once_without_model_text(factory, sql):
    iid, ref = seed_incident(sql)
    out = json.dumps({"submission": {"assessment": "likely_true_positive", "confidence": "medium"}})
    sql("INSERT INTO ai_investigations (incident_id, status, completed_at, output, summary) VALUES "
        "(:i,'completed',:t, CAST(:o AS jsonb), 'SYNTHETIC free text that must not be sent'), (:i,'failed',:t,NULL,NULL), "
        "(:i,'timed_out',:t,NULL,NULL), (:i,'running',NULL,NULL,NULL), (:i,'failed',:old,NULL,NULL)",
        i=iid, t=NOW - timedelta(minutes=1), old=NOW - timedelta(days=3), o=out)
    with mock_aws():
        sns = boto3.client("sns", region_name="ap-south-1")
        sns.create_topic(Name="soc-test-alerts")
        d = AlertDispatcher(factory, sns, ai_topic_arn=TOPIC, public_base_url="https://soc.example.internal", now=lambda: NOW)
        assert d.notify_ai_once() == 3 and d.notify_ai_once() == 0
        rows = sql("SELECT event_type, subject, payload FROM notification_records ORDER BY event_type, subject")
        assert [r[0] for r in rows] == ["ai_investigation_completed", "ai_investigation_failed", "ai_investigation_failed"]
        done = rows[0][2]
        assert done["assessment"] == "likely_true_positive" and done["incident"] == ref and done["link"].endswith(str(iid))
        assert "SYNTHETIC free text" not in json.dumps([r[2] for r in rows])
        assert "timed out" in rows[2][1] or "timed out" in rows[1][1]
        assert d.dispatch_once() == 3
        assert sql("SELECT count(*) FROM notification_records WHERE status = 'sent'")[0][0] == 3


def test_ai_notifications_can_be_limited_to_failures_or_switched_off(factory, sql):
    iid, _ = seed_incident(sql)
    sql("INSERT INTO ai_investigations (incident_id, status, completed_at) VALUES (:i,'completed',:t), (:i,'failed',:t)",
        i=iid, t=NOW - timedelta(minutes=1))
    assert AlertDispatcher(factory, None, now=lambda: NOW).notify_ai_once() == 0                       # no topic
    assert AlertDispatcher(factory, None, ai_topic_arn=TOPIC, ai_events=frozenset(), now=lambda: NOW).notify_ai_once() == 0
    assert AlertDispatcher(factory, None, ai_topic_arn=TOPIC, ai_events=frozenset({"failed"}), now=lambda: NOW).notify_ai_once() == 1
    assert sql("SELECT event_type FROM notification_records") == [("ai_investigation_failed",)]
