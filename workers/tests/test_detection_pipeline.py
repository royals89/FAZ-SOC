"""Detections -> detection results, incidents, audit trail, alerts. Real PostgreSQL, emulated SNS/Kinesis (moto),
SYNTHETIC events."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone

import boto3
import pytest
from moto import mock_aws

from conftest import RULES_DIR
from helpers import deny, event, ips, line, vpn_fail
from soc_workers import runtime
from soc_workers.alerts import MAX_ATTEMPTS, AlertDispatcher, EscalationPolicy
from soc_workers.detection.engine import Engine
from soc_workers.detection.rules import load_rules
from soc_workers.detection.sink import AiPolicy, AlertPolicy, DetectionSink
from soc_workers.detection.worker import DetectionWorker
from soc_workers.stream import Batch, Checkpoints, StreamConsumer

RULES = load_rules(RULES_DIR)
TOPIC = "arn:aws:sns:ap-south-1:123456789012:soc-test-alerts"


def make(factory, mode="enforce", **alert_kw):
    sink = DetectionSink(factory, mode=mode, alerts=AlertPolicy(**alert_kw))
    engine = Engine(RULES)
    engine.set_enabled(sink.sync_rules(RULES))
    return engine, sink


def detect(engine, sink, events):
    return [sink.record(d) for ev in events for d in engine.process(ev)]


def ips_events(n=1, **kw):
    return [event(ips(**kw), at=i) for i in range(n)]


# --- rule registration -------------------------------------------------------------------------------
def test_rules_are_registered_with_versions_and_file_defaults(factory, sql):
    _, sink = make(factory)
    rows = dict(sql("SELECT rule_key, enabled FROM detection_rules"))
    assert len(rows) == 16 and rows["c2.listed_indicator_repeated"] is False and rows["scan.port_scan"] is True
    assert sql("SELECT count(*), max(version) FROM detection_rule_versions")[0] == (16, 1)
    assert sql("SELECT count(*) FROM audit_events WHERE action = 'detection.rule.version' AND actor_label = 'detection-engine'")[0][0] == 16
    sink.sync_rules(RULES)                                              # restart with unchanged files
    assert sql("SELECT count(*) FROM detection_rule_versions")[0][0] == 16


def test_changed_rule_becomes_a_new_version_and_admin_choice_survives(factory, sql):
    _, sink = make(factory)
    sql("UPDATE detection_rules SET enabled = false WHERE rule_key = 'scan.port_scan'")      # administrator switch
    changed = [dataclasses.replace(r, sha256="f" * 64, definition={**r.definition, "threshold": 99})
               if r.id == "scan.port_scan" else r for r in RULES]
    enabled = sink.sync_rules(changed)
    assert "scan.port_scan" not in enabled and len(enabled) == 13
    assert sql("SELECT version, definition->>'threshold' FROM detection_rule_versions v JOIN detection_rules r ON r.id = v.rule_id "
               "WHERE r.rule_key = 'scan.port_scan' ORDER BY version") == [(1, "30"), (2, "99")]


def test_engine_follows_the_enabled_flag_in_the_database(factory, sql):
    engine, sink = make(factory)
    w = DetectionWorker(engine, sink, runtime.DeadLetters(factory, "detection"), enabled_refresh_seconds=0)
    sql("UPDATE detection_rules SET enabled = false WHERE rule_key = 'ips.high_severity_signature'")
    w.housekeeping()
    assert detect(engine, sink, ips_events()) == []
    sql("UPDATE detection_rules SET enabled = true WHERE rule_key = 'ips.high_severity_signature'")
    w.housekeeping()
    assert detect(engine, sink, [event(ips(), at=5)]) == ["created"]


# --- observe / enforce --------------------------------------------------------------------------------
def test_observe_mode_records_detections_without_incidents_or_alerts(factory, sql):
    engine, sink = make(factory, mode="observe", topic_arn=TOPIC)
    assert detect(engine, sink, ips_events()) == ["observed"]
    r = sql("SELECT incident_id, devid, event_count, details FROM detection_results")[0]
    assert r[0] is None and r[1] == "FGTESTSN00000002" and r[3]["mode"] == "observe"
    assert sql("SELECT (SELECT count(*) FROM incidents) + (SELECT count(*) FROM notification_records)")[0][0] == 0
    with pytest.raises(ValueError):
        DetectionSink(factory, mode="auto")


def test_detection_creates_an_incident_with_evidence_and_event_references(factory, sql):
    sql("INSERT INTO sites (code, name) VALUES ('T1', 'Synthetic site')")
    sql("INSERT INTO firewalls (devid, name, site_id) SELECT 'FGTESTSN00000001', 'edge', id FROM sites")
    engine, sink = make(factory)
    evs = [event(vpn_fail(user=f"u{i}"), at=i * 10) for i in range(10)]
    assert detect(engine, sink, evs) == ["created"]
    inc = sql("SELECT reference, title, severity, status, category, source, correlation_key, description, "
              "firewall_id IS NOT NULL, site_id IS NOT NULL, first_event_at, last_event_at, id FROM incidents")[0]
    assert inc[0] == "INC-000001" and inc[2:6] == ("medium", "new", "vpn_authentication", "detection")
    assert inc[1] == "Repeated SSL VPN login failures (actor_ip=203.0.113.50)" and inc[8] and inc[9]
    assert "vpn.sslvpn_login_failures" in inc[7] and "observed_count=10" in inc[7]
    assert (inc[11] - inc[10]).total_seconds() == 90
    res = sql("SELECT incident_id, event_count, matched_at, details FROM detection_results")[0]
    assert res[0] == inc[12] and res[1] == 10 and res[3]["correlation"] == {"actor_ip": "203.0.113.50"}
    assert res[3]["confidence"] == "medium" and res[3]["evidence"]["threshold"] == 10 and len(res[3]["event_ids"]) == 10
    links = sql("SELECT event_id, devid, summary FROM incident_events ORDER BY event_ts")
    assert [l[0] for l in links] == [e["event_id"] for e in evs] and links[0][2]["user"] == "u0"
    a = sql("SELECT actor_label, actor_user_id, details FROM audit_events WHERE action = 'incident.create'")[0]
    assert a[0] == "detection-engine" and a[1] is None and a[2]["rule_id"] == "vpn.sslvpn_login_failures"


def test_unknown_firewall_still_gets_an_incident_without_inventory_links(factory, sql):
    engine, sink = make(factory)
    assert detect(engine, sink, ips_events()) == ["created"]
    assert sql("SELECT firewall_id, site_id FROM incidents")[0] == (None, None)
    assert sql("SELECT count(*) FROM firewalls")[0][0] == 0             # serials from logs are not auto-registered


def test_replayed_detection_is_not_recorded_twice(factory, sql):
    engine, sink = make(factory)
    evs = ips_events()
    assert detect(engine, sink, evs) == ["created"]
    engine2, sink2 = make(factory)                                      # restart; same events read again
    assert detect(engine2, sink2, evs) == ["duplicate"]
    assert sql("SELECT (SELECT count(*) FROM incidents), (SELECT count(*) FROM detection_results), "
               "(SELECT count(*) FROM incident_events)")[0] == (1, 1, 1)


def test_later_detections_join_the_open_incident(factory, sql):
    engine, sink = make(factory)
    first = [event(vpn_fail(), at=i) for i in range(10)]
    later = [event(vpn_fail(), at=2000 + i) for i in range(10)]         # after the suppression window
    assert detect(engine, sink, first + later) == ["created", "joined"]
    assert sql("SELECT count(*), max(version) FROM incidents")[0] == (1, 2)
    assert sql("SELECT count(*) FROM incident_events")[0][0] == 20
    assert sql("SELECT count(DISTINCT incident_id), count(*) FROM detection_results")[0] == (1, 2)


def test_a_closed_incident_is_not_reopened_a_new_one_is_created(factory, sql):
    engine, sink = make(factory)
    detect(engine, sink, [event(vpn_fail(), at=i) for i in range(10)])
    sql("UPDATE incidents SET status = 'closed', closed_at = now()")
    assert detect(engine, sink, [event(vpn_fail(), at=2000 + i) for i in range(10)]) == ["created"]
    assert [r[0] for r in sql("SELECT status FROM incidents ORDER BY reference")] == ["closed", "new"]


def test_incident_event_links_are_capped(factory, sql, monkeypatch):
    from soc_workers.detection import sink as sink_mod
    monkeypatch.setattr(sink_mod, "MAX_EVENTS_PER_INCIDENT", 15)
    engine, sink = make(factory)
    detect(engine, sink, [event(vpn_fail(), at=i) for i in range(10)] + [event(vpn_fail(), at=2000 + i) for i in range(10)])
    assert sql("SELECT count(*) FROM incident_events")[0][0] == 15
    assert sql("SELECT sum(event_count) FROM detection_results")[0][0] == 20          # the full count is still recorded


def test_multi_firewall_detection_lists_every_device(factory, sql):
    engine, sink = make(factory)
    evs = [event(vpn_fail(dev=f"FGTESTSN0000000{i}"), at=i * 20) for i in (1, 2, 3)]
    outcomes = detect(engine, sink, evs)
    assert outcomes == ["created"]
    d = sql("SELECT devid, details FROM detection_results")[0]
    assert d[0] is None and d[1]["devices"] == ["FGTESTSN00000001", "FGTESTSN00000002", "FGTESTSN00000003"]


def test_failure_while_recording_leaves_no_partial_incident(factory, sql, monkeypatch):
    engine, sink = make(factory)
    monkeypatch.setattr(sink, "_link_events", lambda *a: (_ for _ in ()).throw(RuntimeError("db hiccup")))
    with pytest.raises(RuntimeError):
        detect(engine, sink, ips_events())
    assert sql("SELECT (SELECT count(*) FROM incidents) + (SELECT count(*) FROM detection_results) + "
               "(SELECT count(*) FROM audit_events WHERE action = 'incident.create')")[0][0] == 0


# --- alerting ---------------------------------------------------------------------------------------------
@pytest.fixture
def sns():
    with mock_aws():
        client = boto3.client("sns", region_name="ap-south-1")
        arn = client.create_topic(Name="soc-test-alerts")["TopicArn"]
        esc = client.create_topic(Name="soc-test-escalation")["TopicArn"]
        sqs = boto3.client("sqs", region_name="ap-south-1")
        q = sqs.create_queue(QueueName="inbox")["QueueUrl"]
        qarn = sqs.get_queue_attributes(QueueUrl=q, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        for t in (arn, esc):
            client.subscribe(TopicArn=t, Protocol="sqs", Endpoint=qarn)

        def received():
            out = []
            while True:
                msgs = sqs.receive_message(QueueUrl=q, MaxNumberOfMessages=10).get("Messages", [])
                if not msgs:
                    return out
                for m in msgs:
                    out.append(json.loads(m["Body"]))
                    sqs.delete_message(QueueUrl=q, ReceiptHandle=m["ReceiptHandle"])
        yield type("S", (), {"client": client, "topic": arn, "escalation": esc, "received": staticmethod(received)})


def test_high_severity_incident_is_alerted_once(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic, public_base_url="https://soc.test")
    detect(engine, sink, ips_events())
    n = sql("SELECT status, event_type, subject, target, payload FROM notification_records")[0]
    assert n[:2] == ("pending", "high_alert") and n[2] == "[SOC][HIGH] INC-000001 High-severity IPS detection" and n[3] == sns.topic
    d = AlertDispatcher(factory, sns.client)
    assert d.dispatch_once() == 1 and d.dispatch_once() == 0
    msg, = sns.received()
    body = json.loads(msg["Message"])
    assert msg["Subject"] == n[2] and body["incident"] == "INC-000001" and body["severity"] == "high"
    assert body["rule_id"] == "ips.high_severity_signature" and body["link"].startswith("https://soc.test/incidents/")
    assert body["correlation"]["src_ip"] == "203.0.113.77" and "raw" not in body
    assert msg["MessageAttributes"]["severity"]["Value"] == "high"
    assert sql("SELECT status, provider_message_id IS NOT NULL, sent_at IS NOT NULL FROM notification_records")[0] == ("sent", True, True)


def test_severity_below_the_minimum_creates_an_incident_but_no_alert(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic)
    assert detect(engine, sink, [event(vpn_fail(), at=i) for i in range(10)]) == ["created"]        # medium
    assert sql("SELECT count(*) FROM notification_records")[0][0] == 0
    engine, sink = make(factory, topic_arn=sns.topic, min_severity="medium")
    detect(engine, sink, [event(vpn_fail(ip="203.0.113.60"), at=i) for i in range(10)])
    assert sql("SELECT event_type FROM notification_records")[0][0] == "incident_created"


def test_repeat_detections_for_one_incident_do_not_alert_again(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic)
    detect(engine, sink, [event(ips(), at=0), event(ips(), at=700), event(ips(), at=1400)])          # suppress 600 s
    assert sql("SELECT (SELECT count(*) FROM incidents), (SELECT count(*) FROM detection_results), "
               "(SELECT count(*) FROM notification_records)")[0] == (1, 3, 1)


def test_no_topic_configured_is_recorded_not_invented(factory, sql, sns):
    engine, sink = make(factory)
    detect(engine, sink, ips_events())
    assert sql("SELECT status, target, error FROM notification_records")[0] == ("suppressed", "unconfigured", "no alert topic configured")
    assert AlertDispatcher(factory, sns.client).dispatch_once() == 0 and sns.received() == []


def test_alert_storm_is_capped_with_one_summary(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic, max_per_10_minutes=5)
    detect(engine, sink, [event(ips(src=f"203.0.113.{i + 1}"), at=i) for i in range(40)])
    assert sql("SELECT count(*) FROM incidents")[0][0] == 40                     # every incident exists
    by = dict(sql("SELECT event_type || ':' || status, count(*) FROM notification_records GROUP BY 1"))
    assert by == {"high_alert:pending": 5, "high_alert:suppressed": 35, "alert_storm:pending": 1}
    d = AlertDispatcher(factory, sns.client)
    assert d.dispatch_once(limit=100) == 6
    subjects = [m["Subject"] for m in sns.received()]
    assert len(subjects) == 6 and sum("Alert storm" in s for s in subjects) == 1


def test_delivery_failures_are_retried_with_backoff_then_abandoned(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic)
    detect(engine, sink, ips_events())

    class Broken:
        def publish(self, **kw):
            raise RuntimeError("sns unreachable")
    clock = {"now": datetime.now(timezone.utc)}
    d = AlertDispatcher(factory, Broken(), now=lambda: clock["now"])
    assert d.dispatch_once() == 0
    st = sql("SELECT status, attempts, error, next_attempt_at FROM notification_records")[0]
    assert st[:2] == ("pending", 1) and "sns unreachable" in st[2] and st[3] > clock["now"]
    assert d.dispatch_once() == 0 and sql("SELECT attempts FROM notification_records")[0][0] == 1     # not due yet
    clock["now"] += timedelta(hours=2)
    good = AlertDispatcher(factory, sns.client, now=lambda: clock["now"])
    assert good.dispatch_once() == 1 and len(sns.received()) == 1                                      # recovered
    sql("UPDATE notification_records SET status = 'pending', attempts = :a, next_attempt_at = NULL", a=MAX_ATTEMPTS - 1)
    assert d.dispatch_once() == 0
    assert sql("SELECT status, attempts FROM notification_records")[0] == ("failed", MAX_ATTEMPTS) and d.stats["alerts_abandoned"] == 1


def test_escalation_for_unassigned_incidents_fires_once(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic)
    detect(engine, sink, ips_events() + [event(vpn_fail(), at=i) for i in range(10)])      # one high, one medium
    pol = EscalationPolicy(topic_arn=sns.escalation, after_minutes={"critical": 15, "high": 60})
    d = AlertDispatcher(factory, sns.client, escalation=pol)
    assert d.escalate_once() == 0                                                   # too early
    sql("UPDATE incidents SET created_at = now() - interval '61 minutes'")
    assert d.escalate_once() == 1 and d.escalate_once() == 0                        # high only, once
    n = sql("SELECT event_type, target, subject FROM notification_records WHERE event_type = 'escalation'")[0]
    assert n[1] == sns.escalation and n[2] == "[SOC][ESCALATION][HIGH] INC-000001 not picked up"
    d.dispatch_once()
    assert sorted(json.loads(m["Message"])["event_type"] for m in sns.received()) == ["escalation", "high_alert"]


def test_no_escalation_once_someone_owns_or_triaged_the_incident(factory, sql, sns):
    engine, sink = make(factory, topic_arn=sns.topic)
    detect(engine, sink, [event(ips(src=f"203.0.113.{i + 1}"), at=i) for i in range(3)])
    sql("UPDATE incidents SET created_at = now() - interval '2 hours'")
    sql("INSERT INTO users (oidc_issuer, oidc_subject) VALUES ('i', 'analyst')")
    sql("INSERT INTO incident_assignments (incident_id, assignee_id, assigned_by) "
        "SELECT (SELECT id FROM incidents WHERE reference = 'INC-000001'), id, id FROM users")
    sql("UPDATE incidents SET status = 'triaged' WHERE reference = 'INC-000002'")
    d = AlertDispatcher(factory, sns.client, escalation=EscalationPolicy(topic_arn=sns.escalation))
    assert d.escalate_once() == 1
    assert sql("SELECT i.reference FROM notification_records n JOIN incidents i ON i.id = n.incident_id "
               "WHERE n.event_type = 'escalation'") == [("INC-000003",)]
    assert AlertDispatcher(factory, sns.client).escalate_once() == 0                # no escalation topic: nothing queued


# --- AI investigation queueing ----------------------------------------------------------------------
def test_ai_investigation_is_queued_with_the_incident_only_for_configured_severities(factory, sql):
    engine, sink = make(factory)                                         # default policy: nothing is queued
    assert detect(engine, sink, ips_events(1, severity="critical")) == ["created"]
    assert sql("SELECT count(*) FROM ai_investigations")[0][0] == 0

    sink = DetectionSink(factory, mode="enforce", ai=AiPolicy(severities=frozenset({"critical", "high"}), daily_limit=2))
    engine = Engine(RULES)
    engine.set_enabled(sink.sync_rules(RULES))
    out = detect(engine, sink, ips_events(1, severity="critical", src="203.0.113.201", dev="FGTESTSN00000011"))
    out += detect(engine, sink, ips_events(1, severity="critical", src="203.0.113.201", dev="FGTESTSN00000011"))   # joins
    assert out[0] == "created" and "created" not in out[1:]
    rows = sql("SELECT a.trigger, a.status, a.enqueued_at, a.requested_by, i.severity FROM ai_investigations a "
               "JOIN incidents i ON i.id = a.incident_id")
    assert len(rows) == 1 and rows[0][:4] == ("auto", "queued", None, None) and rows[0][4] in ("critical", "high")
    # the daily limit is a cost guard: the incident is still created, the investigation is not queued
    for k in range(3):
        detect(engine, sink, ips_events(1, severity="critical", src=f"203.0.113.{210 + k}", dev=f"FGTESTSN000000{20 + k}"))
    assert sql("SELECT count(*) FROM ai_investigations")[0][0] == 2 and sink.stats["ai_skipped_daily_limit"] == 2
    assert sql("SELECT count(*) FROM incidents")[0][0] == 5 and sink.stats["ai_queued"] == 2
    with pytest.raises(ValueError):
        AiPolicy(severities=frozenset({"urgent"}))


def test_observe_mode_never_queues_an_investigation(factory, sql):
    sink = DetectionSink(factory, mode="observe", ai=AiPolicy(severities=frozenset({"critical", "high"})))
    engine = Engine(RULES)
    engine.set_enabled(sink.sync_rules(RULES))
    assert detect(engine, sink, ips_events(1, severity="critical")) == ["observed"]
    assert sql("SELECT count(*) FROM ai_investigations")[0][0] == 0


# --- end to end ----------------------------------------------------------------------------------------------
STREAM = "soc-test-stream"


@pytest.fixture
def kinesis():
    with mock_aws():
        k = boto3.client("kinesis", region_name="ap-south-1")
        k.create_stream(StreamName=STREAM, ShardCount=2)
        yield k


def put(k, lines, key="FGTESTSN00000001", per=25):
    for i in range(0, len(lines), per):
        k.put_record(StreamName=STREAM, Data=b"\n".join(lines[i:i + per]) + b"\n", PartitionKey=key)


def run(k, factory, worker, **kw):
    c = StreamConsumer(k, STREAM, Checkpoints(factory, "detection", STREAM), worker.handle, sleep=lambda s: None, **kw)
    c.refresh_shards()
    for _ in range(6):
        for sh in c.shards.values():
            sh.next_poll = 0.0
        c.run_once()
    return c


def test_stream_to_incident_end_to_end(kinesis, factory, sql):
    sql("INSERT INTO firewalls (devid) VALUES ('FGTESTSN00000001')")
    engine, sink = make(factory)
    w = DetectionWorker(engine, sink, runtime.DeadLetters(factory, "detection"), enabled_refresh_seconds=0)
    lines = [line(deny(port=3000 + i), at=i) for i in range(30)]                 # port scan
    lines += [line('logid="0000000013" type="traffic" devid="FGTESTSN00000001" srcip=10.1.1.10 dstip=198.51.100.20 '
                   'dstport=443 action="close"', at=40 + i) for i in range(200)]   # ordinary traffic
    lines += [b"corrupt line", b'{"event_id": "x"}']
    put(kinesis, lines)
    run(kinesis, factory, w)
    assert w.stats["events"] == 230 and w.stats["bad_envelopes"] == 2
    assert sql("SELECT category, severity FROM incidents") == [("port_scan", "medium")]
    assert sql("SELECT reason, count(*) FROM pipeline_dead_letters GROUP BY 1") == [("bad_envelope", 2)]
    assert sql("SELECT last_seen_at IS NOT NULL, first_seen_at IS NOT NULL FROM firewalls")[0] == (True, True)
    assert set(w.metrics()) >= {"events", "engine_detections", "incidents_created", "tracked_keys", "dead_letters"}


def test_restart_mid_window_still_detects_and_never_reports_twice(kinesis, factory, sql):
    """6 failures, restart, 4 more: the window state is rebuilt from the stream, so the 10th failure fires."""
    engine, sink = make(factory)
    put(kinesis, [line(vpn_fail(), at=i) for i in range(6)])
    run(kinesis, factory, DetectionWorker(engine, sink, runtime.DeadLetters(factory, "detection")))
    assert sql("SELECT count(*) FROM detection_results")[0][0] == 0
    put(kinesis, [line(vpn_fail(), at=10 + i) for i in range(4)])
    engine2, sink2 = make(factory)                                      # new process, empty memory
    w2 = DetectionWorker(engine2, sink2, runtime.DeadLetters(factory, "detection"))
    run(kinesis, factory, w2, rewind_seconds=3600)
    assert w2.stats["warmup_events"] == 6 and sql("SELECT event_count FROM detection_results") == [(10,)]
    engine3, sink3 = make(factory)                                      # another restart: full replay as warm-up
    w3 = DetectionWorker(engine3, sink3, runtime.DeadLetters(factory, "detection"))
    run(kinesis, factory, w3, rewind_seconds=3600)
    assert w3.stats["warmup_detections_discarded"] == 1
    assert sql("SELECT (SELECT count(*) FROM detection_results), (SELECT count(*) FROM incidents)")[0] == (1, 1)


def test_database_outage_stops_progress_and_recovers_without_loss(kinesis, factory, sql, monkeypatch):
    engine, sink = make(factory)
    w = DetectionWorker(engine, sink, runtime.DeadLetters(factory, "detection"))
    put(kinesis, [line(ips())])
    real = sink.record
    monkeypatch.setattr(sink, "record", lambda d: (_ for _ in ()).throw(RuntimeError("database down")))
    c = run(kinesis, factory, w)
    assert c.stats["handler_failures"] > 0 and sql("SELECT count(*) FROM stream_checkpoints")[0][0] == 0
    monkeypatch.setattr(sink, "record", real)                          # database back; same process keeps going
    c = run(kinesis, factory, w)
    assert sql("SELECT count(*) FROM incidents")[0][0] == 1 and w.stats["redelivered_lines_skipped"] >= 1
    assert w.stats["events"] == 1 and sql("SELECT count(*) FROM stream_checkpoints")[0][0] == 1


def test_crash_during_a_database_outage_loses_nothing(kinesis, factory, sql, monkeypatch):
    engine, sink = make(factory)
    put(kinesis, [line(ips())])
    monkeypatch.setattr(sink, "record", lambda d: (_ for _ in ()).throw(RuntimeError("database down")))
    run(kinesis, factory, DetectionWorker(engine, sink, runtime.DeadLetters(factory, "detection")))
    engine2, sink2 = make(factory)                                      # process killed and restarted
    run(kinesis, factory, DetectionWorker(engine2, sink2, runtime.DeadLetters(factory, "detection")), rewind_seconds=3600)
    assert sql("SELECT count(*) FROM incidents")[0][0] == 1


def test_worker_role_can_do_its_job_and_nothing_else(factory, sql, db_engine):
    """database/roles.sql: soc_worker writes detections and incidents but cannot touch users, sessions or audit history."""
    import subprocess
    from pathlib import Path
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.orm import sessionmaker
    u = make_url(str(db_engine.url.render_as_string(hide_password=False)))
    script = Path(__file__).resolve().parents[2] / "database" / "roles.sql"
    r = subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-v", f"db={u.database}", "-h", u.host, "-p", str(u.port),
                        "-U", u.username, "-d", u.database, "-f", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    sql("INSERT INTO firewalls (devid) VALUES ('FGTESTSN00000002')")
    weng = create_engine(u.set(username="soc_worker"))
    try:
        wfactory = sessionmaker(bind=weng, expire_on_commit=False, autoflush=False)
        engine, sink = make(wfactory, topic_arn=TOPIC)
        assert detect(engine, sink, ips_events()) == ["created"]
        sink.touch_firewalls({"FGTESTSN00000002": 1_800_000_000.0})
        Checkpoints(wfactory, "detection", "s").save("shard-0", "1", None)
        runtime.DeadLetters(wfactory, "detection").write([{"reason": "bad_envelope", "error": "x"}])
        for stmt in ("DELETE FROM incidents", "UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events",
                     "INSERT INTO users (oidc_issuer, oidc_subject) VALUES ('i', 's')", "SELECT * FROM user_sessions",
                     "UPDATE firewalls SET is_active = false", "INSERT INTO user_role_assignments (user_id, role_id) VALUES (gen_random_uuid(), gen_random_uuid())",
                     "UPDATE system_configurations SET value = '{}'", "DELETE FROM detection_results", "DROP TABLE incidents",
                     "SELECT 1 FROM users", "SELECT action, details FROM audit_events", "SELECT 1 FROM incident_notes", "SELECT 1 FROM system_configurations",
                     "SELECT 1 FROM user_role_assignments", "SELECT 1 FROM reports"):
            with pytest.raises(DBAPIError, match="permission denied|must be owner"):
                with weng.begin() as c:
                    c.execute(text(stmt))
    finally:
        weng.dispose()
    assert sql("SELECT count(*) FROM incidents")[0][0] == 1
