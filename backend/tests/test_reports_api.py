"""Report requests, downloads, worker heartbeat and CloudWatch-backed metrics. SYNTHETIC data only."""
import hashlib
from datetime import datetime, timedelta, timezone

import pytest

from conftest import Env
from soc_backend.platform_metrics import METRICS, BadMonitoringConfig, CloudWatchMetrics, parse_resources
from soc_backend.reportstore import DirectoryStore


@pytest.fixture
def renv(engine, idp, tmp_path):
    return Env(engine, idp, report_store=DirectoryStore(str(tmp_path)), reports_enabled=True)


def _login(env):
    class U:
        admin = env.login("admin-sub")
        lead = env.login("lead-1", groups=["grp-leads"])
        analyst = env.login("analyst-1", groups=["grp-analysts"])
        auditor = env.login("auditor-1", groups=["grp-auditors"])
        nobody = env.login("no-role-1")
    return U


def test_request_is_refused_when_reports_are_not_enabled(env, users):
    r = users.lead.post("/reports", {"report_type": "daily_soc", "format": "pdf"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "report_worker_not_configured"
    assert env.sql("SELECT count(*) FROM reports")[0][0] == 0
    assert users.lead.get("/health/details").json()["report_worker"]["ok"] is False


def test_request_queues_a_validated_report_and_audits_it(renv):
    u = _login(renv)
    r = u.lead.post("/reports", {"report_type": "weekly_soc", "format": "xlsx", "parameters": {"from": "2026-01-01", "to": "2026-01-07"}})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "queued" and body["downloadable"] is False and body["attempts"] == 0
    assert renv.sql("SELECT action, outcome FROM audit_events WHERE action = 'report.request'") == [("report.request", "success")]
    for bad in ({"report_type": "nonexistent", "format": "pdf"},
                {"report_type": "daily_soc", "format": "pdf", "parameters": {"from": "2026-01-01"}},
                {"report_type": "daily_soc", "format": "pdf", "parameters": {"from": "2026-02-01", "to": "2026-01-01"}},
                {"report_type": "daily_soc", "format": "pdf", "parameters": {"from": "2025-01-01", "to": "2026-01-01"}},
                {"report_type": "daily_soc", "format": "pdf", "parameters": {"sql": "x"}},
                {"report_type": "daily_soc", "format": "exe"}):
        assert u.lead.post("/reports", bad).status_code == 422, bad
    assert renv.sql("SELECT count(*) FROM reports")[0][0] == 1
    assert {t["key"] for t in u.auditor.get("/reports/types").json()} >= {"daily_soc", "weekly_soc", "monthly_soc"}


def test_only_lead_and_admin_may_request_and_everyone_with_a_role_may_read(renv):
    u = _login(renv)
    body = {"report_type": "daily_soc", "format": "csv"}
    assert u.analyst.post("/reports", body).status_code == 403
    assert u.auditor.post("/reports", body).status_code == 403
    assert u.nobody.post("/reports", body).status_code == 403
    assert u.nobody.get("/reports").status_code == 403
    assert u.admin.post("/reports", body).status_code == 202
    assert u.lead.post("/reports", body, csrf=False).status_code == 403
    assert renv.client().get("/api/v1/reports").status_code == 401


def test_waiting_reports_are_bounded(renv):
    u = _login(renv)
    for _ in range(20):
        assert u.lead.post("/reports", {"report_type": "daily_soc", "format": "csv"}).status_code == 202
    r = u.lead.post("/reports", {"report_type": "daily_soc", "format": "csv"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_reports"


def test_download_serves_the_stored_file_checks_it_and_audits(renv):
    u = _login(renv)
    rid = u.lead.post("/reports", {"report_type": "daily_soc", "format": "csv"}).json()["id"]
    assert u.analyst.get(f"/reports/{rid}/download").status_code == 409            # still queued
    data = b"\xef\xbb\xbfReport,SYNTHETIC\r\n"
    renv.app.state.report_store.put("reports/2026/01/daily_soc/x.csv", data, "text/csv")
    renv.sql("UPDATE reports SET status='completed', storage_key='reports/2026/01/daily_soc/x.csv', sha256=:h, size_bytes=:n, "
             "completed_at=now() WHERE id=:i", h=hashlib.sha256(data).hexdigest(), n=len(data), i=rid)
    assert u.analyst.get(f"/reports/{rid}").json()["downloadable"] is True
    r = u.auditor.get(f"/reports/{rid}/download")
    assert r.status_code == 200 and r.content == data
    assert r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    assert u.nobody.get(f"/reports/{rid}/download").status_code == 403
    assert renv.client().get(f"/api/v1/reports/{rid}/download").status_code == 401
    assert renv.sql("SELECT count(*) FROM audit_events WHERE action='report.download' AND outcome='success'")[0][0] == 1

    renv.sql("UPDATE reports SET sha256=:h WHERE id=:i", h="0" * 64, i=rid)        # stored file no longer matches
    r = u.auditor.get(f"/reports/{rid}/download")
    assert r.status_code == 500 and r.json()["error"]["code"] == "report_integrity"
    assert renv.sql("SELECT count(*) FROM audit_events WHERE action='report.download' AND outcome='failure'")[0][0] == 1

    renv.sql("UPDATE reports SET storage_key='reports/gone.csv' WHERE id=:i", i=rid)
    assert u.auditor.get(f"/reports/{rid}/download").json()["error"]["code"] == "report_file_missing"
    assert u.auditor.get("/reports/00000000-0000-0000-0000-000000000000/download").status_code == 404


def test_directory_store_refuses_keys_outside_its_root(tmp_path):
    with pytest.raises(ValueError):
        DirectoryStore(str(tmp_path / "a")).put("../b/x", b"x", "text/plain")


def test_schedules_validate_type_parameters_and_time_zone(renv):
    u = _login(renv)
    base = {"name": "Daily", "report_type": "daily_soc", "format": "pdf", "cron_expression": "30 6 * * *", "timezone": "Asia/Kolkata"}
    s = u.lead.post("/reports/schedules", base)
    assert s.status_code == 201 and s.json()["last_run_at"] is None
    assert u.lead.post("/reports/schedules", {**base, "name": "a", "report_type": "nope"}).status_code == 422
    assert u.lead.post("/reports/schedules", {**base, "name": "b", "timezone": "Mars/Olympus"}).status_code == 422
    assert u.lead.post("/reports/schedules", {**base, "name": "c", "parameters": {"x": 1}}).status_code == 422
    assert u.lead.patch(f"/reports/schedules/{s.json()['id']}", {"timezone": "Nowhere/None"}).status_code == 422


def test_health_details_follows_the_worker_heartbeat(renv):
    u = _login(renv)
    assert "never reported" in u.analyst.get("/health/details").json()["report_worker"]["detail"]
    renv.sql("INSERT INTO worker_heartbeats (worker, beat_at) VALUES ('report-worker', now())")
    d = u.analyst.get("/health/details").json()["report_worker"]
    assert d["ok"] is True and d["queued"] == 0
    renv.sql("UPDATE worker_heartbeats SET beat_at = now() - interval '1 hour'")
    assert u.analyst.get("/health/details").json()["report_worker"]["ok"] is False


# --- CloudWatch-backed metrics ------------------------------------------------------------------

class FakeCloudWatch:
    """Answers GetMetricData from a table of SYNTHETIC values keyed by metric name."""

    def __init__(self, values, now, stale=()):
        self.values, self.now, self.stale, self.calls = values, now, set(stale), 0

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, **kw):
        self.calls += 1
        out = []
        for q in MetricDataQueries:
            name = q["MetricStat"]["Metric"]["MetricName"]
            v = self.values.get(name)
            at = self.now - (timedelta(hours=1) if name in self.stale else timedelta(minutes=5))
            out.append({"Id": q["Id"], "Timestamps": [at] if v is not None else [], "Values": [v] if v is not None else []})
        return {"MetricDataResults": out}


def test_metrics_report_values_thresholds_missing_data_and_unconfigured_resources():
    now = datetime(2026, 1, 10, 12, 0, 30, tzinfo=timezone.utc)
    cw = FakeCloudWatch({"SpoolUtilization": 85.0, "SecondsSinceLastPublish": 20.0, "IncomingRecords": 1200.0,
                         "DeliveryToS3.Success": 0.5, "PublishedEvents": 900.0, "ApiAvailable": 1.0}, now,
                        stale={"PublishedEvents"})
    src = CloudWatchMetrics(cw, {"kinesis_stream": "soc-test-events", "firehose_stream": "soc-test-archive"})
    snap = {m["key"]: m for m in src.snapshot(now)["metrics"]}
    assert len(snap) == len(METRICS)
    assert snap["collector_spool"]["state"] == "critical" and snap["collector_spool"]["value"] == 85.0
    assert snap["collector_last_publish"]["state"] == "ok"
    assert snap["kinesis_incoming"]["state"] == "info"
    assert snap["firehose_success"]["state"] == "critical"                  # lower is worse
    assert snap["api_available"]["state"] == "ok"
    assert snap["collector_events"]["state"] == "no_data" and snap["collector_events"]["value"] is None   # stale point
    assert snap["host_memory"]["state"] == "no_data"
    assert snap["rds_cpu"]["state"] == "not_configured" and snap["search_red"]["state"] == "not_configured"
    src.snapshot(now)
    assert cw.calls == 1                                                    # cached


def test_monitoring_configuration_is_validated():
    assert parse_resources(None) == {}
    assert parse_resources('{"kinesis_stream": "s", "ai_queue": ""}') == {"kinesis_stream": "s"}
    for bad in ("not json", '["a"]', '{"unknown": "x"}', '{"kinesis_stream": 5}'):
        with pytest.raises(BadMonitoringConfig):
            parse_resources(bad)


def test_metrics_endpoint_needs_configuration_and_a_role(engine, idp, env, users):
    assert users.analyst.get("/health/metrics").json()["error"]["code"] == "metrics_not_configured"
    now = datetime.now(timezone.utc)
    e2 = Env(engine, idp, platform_metrics=CloudWatchMetrics(FakeCloudWatch({"SpoolUtilization": 10.0}, now), {}))
    u = _login(e2)
    r = u.auditor.get("/health/metrics")
    assert r.status_code == 200 and any(m["key"] == "collector_spool" and m["state"] == "ok" for m in r.json()["metrics"])
    assert u.nobody.get("/health/metrics").status_code == 403
    assert e2.client().get("/api/v1/health/metrics").status_code == 401

    class Broken:
        def get_metric_data(self, **kw):
            raise RuntimeError("synthetic outage with internal detail")
    e3 = Env(engine, idp, platform_metrics=CloudWatchMetrics(Broken(), {}))
    r = _login(e3).analyst.get("/health/metrics")
    assert r.status_code == 503 and "internal detail" not in r.text
