"""Report worker: statistics, content, files, scheduling, retries, audit. Real PostgreSQL, emulated S3 (moto),
a real local OpenSearch node when SOC_TEST_OPENSEARCH_URL is set (otherwise those tests are reported as
skipped). SYNTHETIC events and incidents only."""
import csv
import hashlib
import io
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import boto3
import pytest
from moto import mock_aws
from openpyxl import load_workbook

from conftest import RULES_DIR
from helpers import T0, deny, event, ips, line, vpn_fail
from soc_backend.opensearch import OpenSearchClient
from soc_backend.reports import BadReportRequest, period_days, validate_parameters
from soc_backend.reportstore import DirectoryStore, S3Store
from soc_workers import runtime
from soc_workers.detection.engine import Engine
from soc_workers.detection.rules import load_rules
from soc_workers.detection.sink import AlertPolicy, DetectionSink
from soc_workers.reports import render
from soc_workers.reports.build import Builder, ReportDoc, Section
from soc_workers.reports.schedule import BadSchedule, due, latest_occurrence
from soc_workers.reports.stats import Stats, StatsUnavailable, compute_day, ensure_days
from soc_workers.reports.worker import MAX_ATTEMPTS, ReportWorker, archive_health

UTC = ZoneInfo("UTC")
IST = ZoneInfo("Asia/Kolkata")
DAY = datetime.fromtimestamp(T0, tz=timezone.utc).date()            # the day the synthetic events carry
NOW = datetime.fromtimestamp(T0, tz=timezone.utc) + timedelta(days=2)
URL = os.environ.get("SOC_TEST_OPENSEARCH_URL")
needs_node = pytest.mark.skipif(not URL, reason="SOC_TEST_OPENSEARCH_URL not set: real-OpenSearch report tests NOT RUN")


# --- periods and request validation ------------------------------------------------------------------
def test_default_periods_cover_whole_days_that_have_ended():
    now = datetime(2026, 3, 10, 2, 0, tzinfo=timezone.utc)                       # 07:30 on 10 March in India
    assert period_days("daily_soc", {}, now, IST) == (date(2026, 3, 9), date(2026, 3, 9))
    assert period_days("weekly_soc", {}, now, IST) == (date(2026, 3, 3), date(2026, 3, 9))
    assert period_days("monthly_soc", {}, now, IST) == (date(2026, 2, 1), date(2026, 2, 28))
    assert period_days("threat_trend", {}, now, IST) == (date(2026, 2, 8), date(2026, 3, 9))
    late = datetime(2026, 3, 9, 20, 0, tzinfo=timezone.utc)                      # already 10 March in India
    assert period_days("daily_soc", {}, late, IST)[0] == date(2026, 3, 9)
    assert period_days("daily_soc", {}, late, UTC)[0] == date(2026, 3, 8)
    assert period_days("daily_soc", {"from": "2026-01-01", "to": "2026-01-03"}, now, IST) == (date(2026, 1, 1), date(2026, 1, 3))


def test_parameters_are_validated():
    assert validate_parameters("daily_soc", {}) == {}
    for bad in ({"from": "2026-01-01"}, {"from": "x", "to": "y"}, {"from": "2026-01-02", "to": "2026-01-01"},
                {"from": "2025-01-01", "to": "2025-12-31"}, {"other": 1}):
        with pytest.raises(BadReportRequest):
            validate_parameters("daily_soc", bad)
    with pytest.raises(BadReportRequest):
        validate_parameters("made_up", {})


# --- schedules ---------------------------------------------------------------------------------------
def test_schedule_occurrences_follow_the_schedule_time_zone():
    now = datetime(2026, 3, 10, 2, 0, tzinfo=timezone.utc)                       # 07:30 IST
    assert latest_occurrence("30 6 * * *", "Asia/Kolkata", now) == datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc)
    assert latest_occurrence("30 6 * * *", "UTC", now) == datetime(2026, 3, 9, 6, 30, tzinfo=timezone.utc)
    exact = datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc)
    assert latest_occurrence("30 6 * * *", "Asia/Kolkata", exact) == exact       # due at the exact minute
    assert latest_occurrence("0 7 1 * *", "UTC", now) == datetime(2026, 3, 1, 7, 0, tzinfo=timezone.utc)


def test_due_runs_only_the_latest_missed_occurrence():
    now = datetime(2026, 3, 10, 2, 0, tzinfo=timezone.utc)
    week_ago = now - timedelta(days=7)
    assert due("30 6 * * *", "Asia/Kolkata", week_ago, now) == datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc)
    assert due("30 6 * * *", "Asia/Kolkata", datetime(2026, 3, 10, 1, 0, tzinfo=timezone.utc), now) is None
    for expr, tz in (("not cron", "UTC"), ("30 6 * * *", "Mars/Olympus")):
        with pytest.raises(BadSchedule):
            due(expr, tz, week_ago, now)


# --- files -------------------------------------------------------------------------------------------
def doc(**kw):
    d = ReportDoc("Daily SOC report", "daily_soc", "2026-01-01", "UTC", datetime(2026, 1, 2, tzinfo=timezone.utc),
                  summary=[("Events", 1234), ("Note", "=1+1")],
                  sections=[Section("Incidents", ["Reference", "Title", "Count"],
                                    [["INC-1", "=HYPERLINK(\"http://x\",\"click\")", 5], ["INC-2", "+cmd|' /C calc'!A0", 7],
                                     ["INC-3", "@SUM(A1)", -3], ["INC-4", "<b>bold</b> & more", 0]], note="A note"),
                            Section("Nothing here", ["A"], [])], **kw)
    return d


def test_spreadsheet_formulas_in_data_are_neutralised():
    assert render.safe_cell("=1+1") == "'=1+1" and render.safe_cell("-2+3") == "'-2+3" and render.safe_cell("\tx") == "'\tx"
    assert render.safe_cell(-3) == -3 and render.safe_cell(None) == "" and render.safe_cell("plain") == "plain"
    rows = list(csv.reader(io.StringIO(render.to_csv(doc()).decode("utf-8-sig"))))
    cells = [c for r in rows for c in r]
    assert "'=HYPERLINK(\"http://x\",\"click\")" in cells and "'+cmd|' /C calc'!A0" in cells and "'@SUM(A1)" in cells
    assert not any(c.startswith(("=", "+", "@")) for c in cells)
    assert ["INC-3", "'@SUM(A1)", "-3"] in rows                                 # numbers stay numbers
    assert ["No records in this period"] in rows

    wb = load_workbook(io.BytesIO(render.to_xlsx(doc())))
    assert wb.sheetnames == ["Summary", "Incidents", "Nothing here"]
    for ws in wb:
        for row in ws.iter_rows():
            for c in row:
                assert c.data_type != "f", f"formula cell {c.coordinate} in {ws.title}"
    inc = wb["Incidents"]
    values = [[c.value for c in r] for r in inc.iter_rows()]
    assert ["INC-3", "'@SUM(A1)", -3] in values and ["INC-1", "'=HYPERLINK(\"http://x\",\"click\")", 5] in values


def test_pdf_is_a_pdf_treats_data_as_text_and_marks_demo_data():
    pdf = render.to_pdf(doc())
    assert pdf.startswith(b"%PDF-") and len(pdf) > 1500
    from pypdf import PdfReader
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)
    assert "Daily SOC report" in text and "<b>bold</b> & more" in text and "INC-4" in text
    assert "DEMO DATA" not in text
    demo = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(render.to_pdf(doc(demo_data=True)))).pages)
    assert "DEMO DATA" in demo
    assert "DEMO DATA" in render.to_csv(doc(demo_data=True)).decode()
    big = doc()
    big.sections[0].rows = [["INC", "t", i] for i in range(render.PDF_MAX_ROWS + 50)]
    long = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(render.to_pdf(big))).pages)
    assert f"first {render.PDF_MAX_ROWS} of {render.PDF_MAX_ROWS + 50} rows" in long


# --- statistics --------------------------------------------------------------------------------------
class FakeSearch:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.bodies = response, error, []

    def request(self, method, path, body=None, params=None, **kw):
        self.bodies.append(body)
        if self.error:
            raise self.error
        return self.response


def answer(total=10, failed=0, timed_out=False):
    return {"timed_out": timed_out, "_shards": {"failed": failed}, "hits": {"total": {"value": total}}, "aggregations": {
        "severity": {"buckets": [{"key": "warning", "doc_count": 7}, {"key": "alert", "doc_count": 3}]},
        "action": {"buckets": [{"key": "deny", "doc_count": 10}]},
        "type": {"buckets": [{"key": "traffic", "doc_count": 10, "sub": {"buckets": [{"key": "forward", "doc_count": 10}]}}]},
        "device": {"sum_other_doc_count": 0, "buckets": [
            {"key": "FGTESTSN00000001", "doc_count": 10, "severity": {"buckets": [{"key": "alert", "doc_count": 3}]}}]}}}


def test_day_statistics_query_one_local_day_and_refuse_partial_answers():
    s = FakeSearch(answer())
    rows = compute_day(s, date(2026, 3, 9), IST)
    rng = s.bodies[0]["query"]["bool"]["filter"][0]["range"]["@timestamp"]
    assert rng == {"gte": "2026-03-08T18:30:00.000Z", "lt": "2026-03-09T18:30:00.000Z"} and s.bodies[0]["size"] == 0
    assert ("total", "events", 10) in rows and ("subtype", "traffic/forward", 10) in rows
    assert ("device_severity", "FGTESTSN00000001|alert", 3) in rows
    for broken in (FakeSearch(answer(failed=1)), FakeSearch(answer(timed_out=True)), FakeSearch(error=RuntimeError("down"))):
        with pytest.raises(StatsUnavailable):
            compute_day(broken, date(2026, 3, 9), IST)


def test_days_are_stored_once_and_missing_days_stay_missing(factory, sql):
    s = FakeSearch(answer())
    added = ensure_days(factory, s, UTC, NOW, retention_days=7)
    assert added == [NOW.date() - timedelta(days=n) for n in (5, 4, 3, 2, 1)]     # the two oldest days are not trusted
    assert ensure_days(factory, s, UTC, NOW, retention_days=7) == [] and len(s.bodies) == 5
    with factory() as db:
        st = Stats(db, NOW.date() - timedelta(days=9), NOW.date() - timedelta(days=1))
    assert len(st.covered) == 5 and len(st.missing) == 4 and st.total() == 50
    assert st.day_total(st.missing[0]) is None and st.sum("severity") == {"warning": 35, "alert": 15}
    with factory() as db:
        empty = Stats(db, date(2020, 1, 1), date(2020, 1, 2))
    assert empty.total() is None                                                 # unknown, not zero


@needs_node
def test_statistics_from_a_real_node_match_what_was_indexed(factory):
    from soc_workers.indexer import setup
    from soc_workers.indexer.worker import Indexer
    from soc_workers.stream import Batch
    assert "127.0.0.1" in URL or "localhost" in URL
    c = OpenSearchClient(URL, auth="none", allow_insecure=True, timeout=30)
    c.request("DELETE", "/soc-events-*", ok=(200, 404))
    try:
        setup.apply_template(c, 1, 0)
        lines = [line(deny(port=2000 + i) + ' level="warning"', at=i) for i in range(12)]
        lines += [line(vpn_fail(user=f"u{i}"), at=20 + i) for i in range(5)]             # no level field
        lines += [line(ips(dev="FGTESTSN00000002"), at=40 + i) for i in range(3)]
        Indexer(c, runtime.DeadLetters(factory, "indexer"), sleep=lambda s: None).handle(
            Batch("shardId-0", [(str(i), ln) for i, ln in enumerate(lines)], "999", None, None))
        c.request("POST", "/soc-events-*/_refresh")
        rows = compute_day(c, DAY, UTC)
        d = {(dim, k): n for dim, k, n in rows}
        assert d[("total", "events")] == 20
        assert d[("device", "FGTESTSN00000001")] == 17 and d[("device", "FGTESTSN00000002")] == 3
        assert d[("severity", "warning")] == 12 and d[("severity", "(not set)")] == 8
        assert d[("action", "deny")] == 12
        assert sum(n for (dim, _), n in d.items() if dim == "event_type") == 20
        assert compute_day(c, DAY - timedelta(days=1), UTC) == [("total", "events", 0)]
        assert ensure_days(factory, c, UTC, NOW, retention_days=7)
        with factory() as db:
            assert Stats(db, DAY, DAY).total() == 20
    finally:
        c.request("DELETE", "/soc-events-*", ok=(200, 404))
        c.request("DELETE", "/_index_template/soc-events", ok=(200, 404))


# --- content from real rows --------------------------------------------------------------------------
def seed(factory, sql):
    """Synthetic detections and incidents through the real detection sink, then dated to DAY."""
    rules = load_rules(RULES_DIR)
    sink = DetectionSink(factory, mode="enforce", alerts=AlertPolicy())
    engine = Engine(rules)
    engine.set_enabled(sink.sync_rules(rules))
    for ev in [event(ips(severity="critical"), at=1)] + [event(vpn_fail(user=f"u{i}"), at=10 + i) for i in range(40)]:
        for d in engine.process(ev):
            sink.record(d)
    sql("INSERT INTO sites (code, name) VALUES ('TEST-SITE-1', 'Synthetic site')")
    sql("INSERT INTO firewalls (devid, name, site_id) SELECT 'FGTESTSN00000001', 'fw-test-1', id FROM sites")
    sql("INSERT INTO firewalls (devid, name) VALUES ('FGTESTSN00000009', 'fw-silent')")
    sql("UPDATE incidents SET severity = 'critical' WHERE id = (SELECT id FROM incidents ORDER BY created_at, id LIMIT 1)")
    at = datetime.combine(DAY, datetime.min.time(), timezone.utc) + timedelta(hours=9)
    sql("UPDATE incidents SET created_at = :t, site_id = (SELECT id FROM sites), firewall_id = (SELECT id FROM firewalls WHERE devid='FGTESTSN00000001')", t=at)
    sql("UPDATE detection_results SET matched_at = :t", t=at)
    sql("UPDATE incidents SET status = 'closed', closed_at = :t WHERE severity <> 'critical'", t=at + timedelta(hours=3))
    sql("INSERT INTO event_daily_stats (day, dimension, key, events) VALUES (:d,'total','events',1000), (:d,'severity','warning',900), "
        "(:d,'severity','alert',100), (:d,'subtype','utm/ips',100), (:d,'subtype','traffic/forward',900), (:d,'event_type','utm',100), "
        "(:d,'device','FGTESTSN00000001',700), (:d,'device','FGTUNREGISTERED01',300), (:d,'device_severity','FGTESTSN00000001|alert',100)", d=DAY)
    return sql("SELECT severity, count(*) FROM incidents GROUP BY severity")


def build(factory, report_type, start=DAY, end=DAY):
    with factory() as db:
        return Builder(db, report_type, start, end, UTC, NOW).build()


def section(doc_, title):
    return next(s for s in doc_.sections if s.title == title)


def test_daily_report_contains_every_required_section_with_real_numbers(factory, sql):
    by_sev = dict(seed(factory, sql))
    assert by_sev.get("critical", 0) >= 1
    d = build(factory, "daily_soc")
    assert [s.title for s in d.sections] == [
        "Event volume by day", "Security event categories", "Severity breakdown (FortiGate log level)", "Top sites",
        "Top firewalls", "Critical incidents", "High incidents", "Incident resolution statistics",
        "Detection-rule statistics", "AI investigation summary", "Ingestion health", "Archive health"]
    summary = dict(d.summary)
    assert summary["Events"] == 1000 and summary["Events at error level or above"] == 100
    assert summary["Incidents created"] == sum(by_sev.values()) and summary["Critical incidents"] == by_sev["critical"]
    assert section(d, "Event volume by day").rows == [[DAY.isoformat(), 1000]]
    assert section(d, "Top sites").rows == [["TEST-SITE-1", 700, 100, 1], ["(device not registered)", 300, 0, 1]]
    assert section(d, "Top firewalls").rows[0] == ["fw-test-1 (FGTESTSN00000001)", "TEST-SITE-1", 700, 100]
    crit = section(d, "Critical incidents").rows
    assert len(crit) == by_sev["critical"] and crit[0][2] == "new" and crit[0][7] == "unassigned"
    rules = {r[0]: r for r in section(d, "Detection-rule statistics").rows}
    assert len(rules) == 16 and sum(r[4] for r in rules.values()) == sql("SELECT count(*) FROM detection_results")[0][0]
    res = {r[0]: r for r in section(d, "Incident resolution statistics").rows}
    closed = sql("SELECT count(*) FROM incidents WHERE status='closed'")[0][0]
    assert sum(r[2] for r in res.values()) == closed and res["critical"][5] == by_sev["critical"]
    if closed:
        assert any(r[3] == 3.0 for r in res.values())
    health = dict(section(d, "Ingestion health").rows)
    assert health["Firewalls sending logs"] == "2 seen; 1 of 2 registered firewalls"
    assert "fw-silent" in health["Registered firewalls with no events"]
    assert health["Devices sending logs that are not registered"] == "FGTUNREGISTERED01"
    arch = section(d, "Archive health")
    assert arch.rows == [] and "Not available" in arch.note                      # no CloudWatch configured: said, not invented


def test_missing_statistics_are_stated_not_reported_as_zero(factory, sql):
    seed(factory, sql)
    d = build(factory, "weekly_soc", DAY - timedelta(days=6), DAY)
    cov = section(d, "Event volume by day")
    assert [r[1] for r in cov.rows] == ["no statistics"] * 6 + [1000]
    assert "No event statistics for 6 of 7 days" in cov.note
    assert dict(d.summary)["Days with event statistics"] == "1 of 7"
    empty = build(factory, "daily_soc", DAY - timedelta(days=30), DAY - timedelta(days=30))
    assert dict(empty.summary)["Events"] == "no statistics for this period" and dict(empty.summary)["Incidents created"] == 0
    assert dict(section(empty, "Ingestion health").rows)["Firewalls sending logs"] == "no statistics for this period"


def test_every_report_type_builds_and_renders_in_every_format(factory, sql):
    seed(factory, sql)
    from soc_backend.reports import REPORT_TYPES
    for key in REPORT_TYPES:
        d = build(factory, key)
        assert d.sections, key
        for fmt, fn in render.RENDERERS.items():
            assert len(fn(d)) > 200, (key, fmt)
    trend = build(factory, "threat_trend")
    assert section(trend, "Incidents created per day by severity").rows[0][0] == DAY.isoformat()
    assert sum(section(trend, "Detections per day by rule category").rows[0][1:]) == sql("SELECT count(*) FROM detection_results")[0][0]


# --- worker ------------------------------------------------------------------------------------------
@pytest.fixture
def s3store():
    with mock_aws():
        s3 = boto3.client("s3", region_name="ap-south-1")
        s3.create_bucket(Bucket="soc-test-reports", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        yield S3Store(s3, "soc-test-reports")


def queue(sql, report_type="daily_soc", fmt="csv", params=None):
    import json
    return sql("INSERT INTO reports (report_type, format, parameters) VALUES (:t, :f, CAST(:p AS jsonb)) RETURNING id",
               t=report_type, f=fmt, p=json.dumps(params if params is not None else {"from": DAY.isoformat(), "to": DAY.isoformat()}))[0][0]


def test_queued_report_is_generated_stored_checksummed_and_audited(factory, sql, s3store):
    seed(factory, sql)
    w = ReportWorker(factory, s3store, tz="UTC", now=lambda: NOW)
    rid = queue(sql, fmt="xlsx")
    assert w.run_once() is True and w.run_once() is False
    status, key, size, sha, attempts, ps, pe = sql(
        "SELECT status, storage_key, size_bytes, sha256, attempts, period_start, period_end FROM reports WHERE id=:i", i=rid)[0]
    assert status == "completed" and attempts == 1 and key == f"reports/{DAY:%Y/%m}/daily_soc/{rid}.xlsx"
    data = s3store.get(key)
    assert len(data) == size and hashlib.sha256(data).hexdigest() == sha
    assert (pe - ps) == timedelta(days=1) and ps.date() == DAY
    assert load_workbook(io.BytesIO(data))["Summary"]["B1"].value == "Daily SOC report"
    a = sql("SELECT actor_label, outcome, details->>'sha256' FROM audit_events WHERE action='report.generate'")
    assert a == [("system:report-worker", "success", sha)]
    assert w.stats["reports_completed"] == 1


def test_storage_failure_is_retried_with_backoff_then_marked_failed(factory, sql):
    class Failing:
        calls = 0

        def put(self, key, data, content_type):
            self.calls += 1
            raise RuntimeError("synthetic storage outage")
    clock = [NOW]
    store = Failing()
    w = ReportWorker(factory, store, tz="UTC", now=lambda: clock[0])
    rid = queue(sql)
    assert w.run_once() is True
    status, attempts, nxt, err = sql("SELECT status, attempts, next_attempt_at, error FROM reports WHERE id=:i", i=rid)[0]
    assert status == "queued" and attempts == 1 and nxt > NOW and "synthetic storage outage" in err
    assert w.run_once() is False                                                 # not before the back-off ends
    for _ in range(MAX_ATTEMPTS - 1):
        clock[0] += timedelta(hours=1)
        assert w.run_once() is True
    status, attempts, key = sql("SELECT status, attempts, storage_key FROM reports WHERE id=:i", i=rid)[0]
    assert status == "failed" and attempts == MAX_ATTEMPTS and key is None and store.calls == MAX_ATTEMPTS
    assert sql("SELECT outcome FROM audit_events WHERE action='report.generate'") == [("failure",)]
    assert w.stats == {**w.stats, "reports_failed": 1, "report_retries": MAX_ATTEMPTS - 1}
    clock[0] += timedelta(hours=1)
    assert w.run_once() is False                                                 # a failed report is not picked up again


def test_invalid_stored_request_fails_at_once_and_abandoned_runs_are_reclaimed(factory, sql, tmp_path):
    w = ReportWorker(factory, DirectoryStore(str(tmp_path)), tz="UTC", now=lambda: NOW)
    bad = queue(sql, report_type="made_up")
    assert w.run_once() is True
    assert sql("SELECT status, attempts FROM reports WHERE id=:i", i=bad)[0] == ("failed", 1)
    stuck = queue(sql)
    sql("UPDATE reports SET status='running', started_at=:t, attempts=1 WHERE id=:i", t=NOW - timedelta(minutes=5), i=stuck)
    assert w.run_once() is False                                                 # still within the allowed running time
    sql("UPDATE reports SET started_at=:t WHERE id=:i", t=NOW - timedelta(hours=1), i=stuck)
    assert w.run_once() is True
    assert sql("SELECT status, attempts FROM reports WHERE id=:i", i=stuck)[0] == ("completed", 2)
    assert list(tmp_path.rglob("*.csv"))


def test_tick_queues_one_report_per_occurrence_and_writes_a_heartbeat(factory, sql, tmp_path):
    created = NOW - timedelta(days=5)
    sql("INSERT INTO report_schedules (name, report_type, format, cron_expression, timezone, created_at) VALUES "
        "('Daily', 'daily_soc', 'pdf', '30 6 * * *', 'UTC', :c), ('Off', 'daily_soc', 'pdf', '30 6 * * *', 'UTC', :c), "
        "('Bad zone', 'daily_soc', 'pdf', '30 6 * * *', 'Mars/Olympus', :c), ('Future', 'monthly_soc', 'csv', '0 7 1 * *', 'UTC', :c)", c=created)
    sql("UPDATE report_schedules SET enabled = false WHERE name = 'Off'")
    clock = [NOW.replace(hour=7)]
    w = ReportWorker(factory, DirectoryStore(str(tmp_path)), tz="UTC", now=lambda: clock[0])
    assert w.tick() == 1 and w.tick() == 0                                       # five missed days -> one report
    rows = sql("SELECT r.report_type, r.scheduled_for, s.name FROM reports r JOIN report_schedules s ON s.id = r.schedule_id")
    assert rows == [("daily_soc", NOW.replace(hour=6, minute=30), "Daily")]
    assert w.stats["schedule_errors"] == 2                                       # the bad zone is reported at each tick
    assert sql("SELECT count(*) FROM audit_events WHERE action='report.schedule.run'")[0][0] == 1
    assert sql("SELECT worker, detail->>'ticks' FROM worker_heartbeats") == [("report-worker", "2")]
    assert w.run_once() is True
    ps, pe, status = sql("SELECT period_start, period_end, status FROM reports")[0]
    assert status == "completed" and ps.date() == NOW.date() - timedelta(days=1)  # the day before the scheduled time
    clock[0] += timedelta(days=1)
    assert w.tick() == 1 and sql("SELECT count(*) FROM reports")[0][0] == 2


def test_two_workers_never_produce_the_same_scheduled_report(factory, sql, tmp_path):
    sql("INSERT INTO report_schedules (name, report_type, format, cron_expression, timezone, created_at) VALUES "
        "('Daily', 'daily_soc', 'csv', '30 6 * * *', 'UTC', :c)", c=NOW - timedelta(days=2))
    sid = sql("SELECT id FROM report_schedules")[0][0]
    at = NOW.replace(hour=6, minute=30)
    sql("INSERT INTO reports (report_type, format, schedule_id, scheduled_for) VALUES ('daily_soc', 'csv', :s, :t)", s=sid, t=at)
    w = ReportWorker(factory, DirectoryStore(str(tmp_path)), tz="UTC", now=lambda: NOW.replace(hour=7))
    assert w.tick() == 0 and sql("SELECT count(*) FROM reports")[0][0] == 1
    assert sql("SELECT last_run_at FROM report_schedules")[0][0] == at


def test_statistics_outage_does_not_stop_scheduling(factory, sql, tmp_path):
    sql("INSERT INTO report_schedules (name, report_type, format, cron_expression, timezone, created_at) VALUES "
        "('Daily', 'daily_soc', 'csv', '30 6 * * *', 'UTC', :c)", c=NOW - timedelta(days=2))
    w = ReportWorker(factory, DirectoryStore(str(tmp_path)), search=FakeSearch(error=RuntimeError("down")), tz="UTC",
                     now=lambda: NOW.replace(hour=7))
    assert w.tick() == 1 and w.stats["stat_failures"] == 1
    assert sql("SELECT count(*) FROM event_daily_stats")[0][0] == 0


def test_archive_health_reads_cloudwatch_and_says_when_it_cannot():
    class CW:
        def __init__(self, values=None, error=None):
            self.values, self.error, self.kw = values or {}, error, None

        def get_metric_data(self, **kw):
            self.kw = kw
            if self.error:
                raise self.error
            return {"MetricDataResults": [{"Id": q["Id"], "Values": self.values.get(q["Id"], [])} for q in kw["MetricDataQueries"]]}
    start, end = NOW - timedelta(days=1), NOW
    cw = CW({"records": [1000.0, 500.0], "success": [1.0, 0.98], "fresh": [60.0, 420.0]})
    rows, note = archive_health(cw, "soc-test-archive", start, end)
    assert rows == [["Records delivered to the S3 archive", 1500], ["Lowest daily delivery success", "98.00%"],
                    ["Longest delivery delay", "420 s"]] and "soc-test-archive" in note
    assert cw.kw["MetricDataQueries"][0]["MetricStat"]["Metric"]["Dimensions"] == [{"Name": "DeliveryStreamName", "Value": "soc-test-archive"}]
    assert archive_health(CW(), "s", start, end) == (None, "Not available: CloudWatch holds no delivery data points for this period.")
    rows, note = archive_health(CW(error=RuntimeError("secret detail")), "s", start, end)
    assert rows is None and "secret detail" not in note


# --- least-privilege database roles -----------------------------------------------------------------
def test_report_and_health_workers_run_with_their_own_database_roles(tmp_path):
    """database/roles.sql in deployment order, then the real workers connected as soc_report / soc_health."""
    import shutil
    import subprocess
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.orm import sessionmaker
    from soc_workers.health.worker import HealthWorker

    if shutil.which("psql") is None:
        pytest.fail("psql is required to apply database/roles.sql in this test")
    root = Path(__file__).resolve().parents[2]
    u = make_url(os.environ["SOC_TEST_DATABASE_URL"])
    name = "soc_test_report_roles"
    admin = create_engine(u, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        c.execute(text(f"CREATE DATABASE {name}"))

    def roles():
        r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"db={name}", "-h", u.host, "-p", str(u.port),
                            "-U", u.username, "-d", name, "-f", str(root / "database" / "roles.sql")], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    engines = {r: create_engine(u.set(username=r, database=name)) for r in ("soc_migrator", "soc_report", "soc_health", "soc_api", "soc_indexer")}
    try:
        roles()
        cfg = Config(str(root / "database" / "alembic.ini"))
        with engines["soc_migrator"].begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "head")
        roles()
        with engines["soc_api"].begin() as c:
            c.execute(text("INSERT INTO report_schedules (name, report_type, format, cron_expression, timezone, created_at) "
                           "VALUES ('Daily', 'daily_soc', 'csv', '30 6 * * *', 'UTC', :c)"), {"c": NOW - timedelta(days=2)})
            c.execute(text("INSERT INTO reports (report_type, format) VALUES ('weekly_soc', 'pdf')"))
        w = ReportWorker(sessionmaker(bind=engines["soc_report"], expire_on_commit=False, autoflush=False),
                         DirectoryStore(str(tmp_path)), search=FakeSearch(answer()), tz="UTC", now=lambda: NOW.replace(hour=7))
        assert w.tick() == 1 and w.stats["stat_days_stored"] == 5
        assert w.run_once() and w.run_once() and not w.run_once()
        with engines["soc_api"].connect() as c:
            assert c.execute(text("SELECT status, error FROM reports ORDER BY created_at")).all() == [("completed", None)] * 2
            assert c.execute(text("SELECT count(*) FROM audit_events WHERE action = 'report.generate'")).scalar() == 2
        for forbidden in ("SELECT * FROM user_sessions", "SELECT details FROM audit_events", "SELECT oidc_subject FROM users",
                          "DELETE FROM reports", "UPDATE incidents SET title = 'x'", "UPDATE report_schedules SET enabled = false"):
            with pytest.raises(DBAPIError, match="permission denied"):
                with engines["soc_report"].begin() as c:
                    c.execute(text(forbidden))

        h = HealthWorker(sessionmaker(bind=engines["soc_health"]), meminfo_path=str(tmp_path / "x"), now=lambda: NOW)
        assert "AuthenticationFailures" in h.collect() and h.stats["database_failures"] == 0
        for forbidden in ("SELECT details FROM audit_events", "SELECT actor_label FROM audit_events", "SELECT title FROM incidents",
                          "SELECT summary FROM ai_investigations", "SELECT * FROM users", "UPDATE reports SET status = 'failed'"):
            with pytest.raises(DBAPIError, match="permission denied"):
                with engines["soc_health"].begin() as c:
                    c.execute(text(forbidden))

        # The indexer's role: its own checkpoints and dead letters, and nothing else in the database.
        from soc_workers import runtime
        from soc_workers.stream import Checkpoints
        ix = sessionmaker(bind=engines["soc_indexer"], expire_on_commit=False)
        cp = Checkpoints(ix, "indexer", "s")
        cp.save("shard-0", "100", NOW)
        cp.save("shard-0", "200", NOW)
        assert cp.load()["shard-0"].sequence_number == "200"
        runtime.DeadLetters(ix, "indexer").write([{"shard_id": "shard-0", "sequence_number": "1", "reason": "index_rejected",
                                                  "error": "synthetic"}])
        with engines["soc_api"].connect() as c:
            assert c.execute(text("SELECT count(*) FROM pipeline_dead_letters WHERE consumer = 'indexer'")).scalar() == 1
        for forbidden in ("SELECT title FROM incidents", "SELECT * FROM users", "SELECT * FROM audit_events", "SELECT * FROM user_sessions",
                          "SELECT * FROM system_configurations", "INSERT INTO incidents (title, severity) VALUES ('x', 'low')",
                          "DELETE FROM stream_checkpoints", "DELETE FROM pipeline_dead_letters", "SELECT error FROM pipeline_dead_letters",
                          "UPDATE detection_rules SET enabled = false"):
            with pytest.raises(DBAPIError, match="permission denied"):
                with engines["soc_indexer"].begin() as c:
                    c.execute(text(forbidden))
    finally:
        for e in engines.values():
            e.dispose()
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE {name}"))
        admin.dispose()
