#!/usr/bin/env python3
"""Local stack for working on the web interface. DEVELOPMENT ONLY. Never run this against a real database.

Starts, all on the loopback interface:
  * a DEV-ONLY identity provider (plain HTTP, throwaway key, pick-a-persona sign-in page) on :9400
  * the real backend API on :8400, signed in through that provider (secure cookies only when the
    interface URL is https, e.g. behind scripts/dev/run-local-proxy.sh)
and loads DEMO DATA into a throwaway PostgreSQL database (and a local OpenSearch test node if one is given).

Everything it inserts is synthetic and labelled DEMO: serial numbers start with FGDEMO, site codes with DEMO-,
addresses come from the documentation ranges (RFC 5737). Nothing here is production data.

    eval "$(scripts/dev/start-test-postgres.sh)"
    eval "$(scripts/dev/start-test-opensearch.sh plain)"        # optional: without it, event search shows "not connected"
    python scripts/dev/ui_stack.py                                # then: cd frontend && npm run dev

Safety rails: the database name must contain "test"; the schema is dropped and rebuilt; both servers bind to
127.0.0.1 only; the script refuses to start when SOC_ENVIRONMENT is "prod".
"""
from __future__ import annotations

import dataclasses
import html
import json
import os
import random
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[2]
for p in ("backend", "backend/tests", "workers", "collector"):
    sys.path.insert(0, str(ROOT / p))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from fake_idp import CLIENT_ID, FakeIdp  # noqa: E402
from soc_backend import models as m  # noqa: E402
from soc_backend.config import DatabaseSettings, OidcSettings, Settings  # noqa: E402
from soc_backend.main import create_app  # noqa: E402
from soc_backend.opensearch import OpenSearchClient  # noqa: E402
from soc_backend.platform_metrics import CloudWatchMetrics  # noqa: E402
from soc_backend.reportstore import DirectoryStore  # noqa: E402
from soc_workers.reports.worker import ReportWorker  # noqa: E402
from soc_backend.security.oidc import OidcClient  # noqa: E402

IDP_PORT = int(os.environ.get("SOC_DEV_IDP_PORT", "9400"))
API_PORT = int(os.environ.get("SOC_DEV_API_PORT", "8400"))
UI_URL = os.environ.get("SOC_DEV_UI_URL", "http://127.0.0.1:5173")
ISSUER = f"http://127.0.0.1:{IDP_PORT}"
NOW = datetime.now(timezone.utc)

# sub -> (display name, identity-provider groups). The backend maps groups to roles.
PERSONAS = {
    "demo-analyst": ("Asha Analyst (DEMO)", ["demo-analysts"]),
    "demo-analyst-2": ("Ravi Analyst (DEMO)", ["demo-analysts"]),
    "demo-lead": ("Leela Lead (DEMO)", ["demo-leads"]),
    "demo-admin": ("Adil Admin (DEMO)", []),                      # bootstrap administrator
    "demo-auditor": ("Anu Auditor (DEMO)", ["demo-auditors"]),
    "demo-norole": ("Nobody (DEMO, no role)", []),
}
GROUP_ROLES = {"demo-analysts": "soc_analyst", "demo-leads": "soc_lead", "demo-auditors": "auditor"}


# --- DEV-ONLY identity provider ---------------------------------------------------------------
def serve_idp(idp: FakeIdp) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, status, body=b"", ctype="text/html; charset=utf-8", headers=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _delegate(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            resp = idp._handle(httpx.Request(method, ISSUER + self.path, content=self.rfile.read(n) if n else b""))
            self._send(resp.status_code, resp.content, "application/json")

        def do_POST(self):
            self._delegate("POST")

        def do_GET(self):
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/authorize":
                links = "".join(
                    f'<li><a data-persona="{html.escape(sub)}" href="/pick?{html.escape(urlencode({**q, "persona": sub}))}">'
                    f"{html.escape(name)}</a></li>" for sub, (name, _) in PERSONAS.items())
                page = ("<!doctype html><meta charset=utf-8><title>DEV identity provider</title>"
                        "<body style='font:16px system-ui;max-width:32rem;margin:4rem auto'>"
                        "<h1>DEV-ONLY identity provider</h1><p>Not a real sign-in. Pick a demo persona:</p>"
                        f"<ul style='line-height:2'>{links}</ul></body>")
                return self._send(200, page.encode())
            if u.path == "/pick" and q.get("persona") in PERSONAS:
                sub = q.pop("persona")
                name, groups = PERSONAS[sub]
                code, state = idp.authorize(f"{ISSUER}/authorize?{urlencode(q)}", sub=sub, email=f"{sub}@example.test",
                                            name=name, groups=groups)
                return self._send(302, headers={"Location": f'{q["redirect_uri"]}?{urlencode({"code": code, "state": state})}'})
            if u.path == "/logout":
                return self._send(302, headers={"Location": UI_URL + "/"})
            self._delegate("GET")

    srv = ThreadingHTTPServer(("127.0.0.1", IDP_PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# --- DEMO DATA --------------------------------------------------------------------------------
def ago(**kw) -> datetime:
    return NOW - timedelta(**kw)


def seed_database(engine) -> dict:
    rnd = random.Random(7)
    with Session(engine) as db, db.begin():
        users = {sub: m.User(oidc_issuer=ISSUER, oidc_subject=sub, email=f"{sub}@example.test", display_name=name)
                 for sub, (name, _) in PERSONAS.items()}
        db.add_all(users.values())
        sites = [m.Site(code=c, name=n, country="IN", timezone="Asia/Kolkata") for c, n in (
            ("DEMO-MUM", "Mumbai data centre (DEMO)"), ("DEMO-BLR", "Bengaluru office (DEMO)"), ("DEMO-DEL", "Delhi branch (DEMO)"))]
        db.add_all(sites)
        db.flush()
        faz = m.FortiAnalyzerInstance(faz_id="DEMO-FAZ-01", name="FortiAnalyzer (DEMO)", site_id=sites[0].id,
                                      source_cidr="192.0.2.0/28", firmware_version="7.6.9", last_seen_at=ago(minutes=1))
        db.add(faz)
        db.flush()
        fws = []
        for i, (site, seen) in enumerate(((0, ago(seconds=40)), (0, ago(minutes=3)), (1, ago(minutes=2)), (1, ago(hours=5)),
                                          (2, ago(days=3)), (2, None))):
            fws.append(m.Firewall(devid=f"FGDEMO{i + 1:010d}", name=f"demo-fw-{sites[site].code[5:].lower()}-{i + 1}",
                                  site_id=sites[site].id, fortianalyzer_id=faz.id, first_seen_at=ago(days=30) if seen else None,
                                  last_seen_at=seen))
        db.add_all(fws)

        rules, versions = [], []
        for key, name, cat, sev, on in (
                ("demo.vpn_bruteforce", "SSL VPN brute force (DEMO)", "authentication", "high", True),
                ("demo.ips_critical", "Critical IPS signature (DEMO)", "intrusion", "critical", True),
                ("demo.admin_login_failed", "Repeated admin login failure (DEMO)", "authentication", "medium", True),
                ("demo.malware_detected", "Malware blocked (DEMO)", "malware", "high", True),
                ("demo.config_change", "Firewall configuration change (DEMO)", "change", "low", False)):
            rules.append(m.DetectionRule(rule_key=key, name=name, category=cat, severity=sev, enabled=on))
        db.add_all(rules)
        db.flush()
        for r in rules:
            versions.append(m.DetectionRuleVersion(rule_id=r.id, version=1, definition_sha256="0" * 64, definition={
                "demo": True, "match": {"event_type": "event"}, "threshold": {"count": 10, "window_seconds": 300}}))
        db.add_all(versions)
        db.flush()

        incidents = []
        spec = [  # title, severity, status, rule index, firewall index, age hours, assignee
            ("DEMO: SSL VPN brute force from 203.0.113.50", "high", "investigating", 0, 0, 3, "demo-analyst"),
            ("DEMO: Critical IPS signature on demo-fw-mum-2", "critical", "new", 1, 1, 1, None),
            ("DEMO: Repeated admin login failures", "medium", "triaged", 2, 2, 20, "demo-analyst-2"),
            ("DEMO: Malware blocked on Bengaluru uplink", "high", "contained", 3, 3, 30, "demo-analyst"),
            ("DEMO: Critical IPS signature on demo-fw-blr-3", "critical", "resolved", 1, 2, 50, "demo-lead"),
            ("DEMO: SSL VPN brute force from 198.51.100.77", "high", "closed", 0, 0, 100, "demo-analyst"),
            ("DEMO: Admin login failures, Delhi", "low", "closed", 2, 4, 170, "demo-analyst-2"),
            ("DEMO: Suspicious outbound traffic (manual)", "medium", "new", None, 3, 6, None),
        ]
        for i, (title, sev, status, ri, fi, age, owner) in enumerate(spec):
            created = ago(hours=age)
            inc = m.Incident(title=title, severity=sev, status=status, source="detection" if ri is not None else "manual",
                             category=rules[ri].category if ri is not None else "traffic", site_id=fws[fi].site_id,
                             firewall_id=fws[fi].id, description="DEMO DATA. Synthetic incident for interface development.",
                             first_event_at=created - timedelta(minutes=8), last_event_at=created, created_at=created,
                             updated_at=created + timedelta(minutes=rnd.randint(5, 50)),
                             closed_at=created + timedelta(hours=4) if status == "closed" else None,
                             created_by=None if ri is not None else users["demo-analyst"].id)
            db.add(inc)
            db.flush()
            incidents.append(inc)
            if owner:
                db.add(m.IncidentAssignment(incident_id=inc.id, assignee_id=users[owner].id, assigned_by=users["demo-lead"].id,
                                            assigned_at=created + timedelta(minutes=4)))
            if ri is not None:
                db.add(m.DetectionResult(rule_version_id=versions[ri].id, incident_id=inc.id, dedup_key=f"demo-{i}", devid=fws[fi].devid,
                                         matched_at=created, event_count=rnd.randint(12, 240),
                                         details={"demo": True, "srcip": "203.0.113.50", "count": rnd.randint(12, 240)}))
            for j in range(rnd.randint(2, 5)):
                db.add(m.IncidentEvent(incident_id=inc.id, event_id=f"01DEM0{i:010d}{j:010d}", event_ts=created - timedelta(minutes=j),
                                       devid=fws[fi].devid, summary={"srcip": "203.0.113.50", "action": "deny", "demo": True}))
        # observe-only detections of the disabled rule, and extra matches for statistics
        for k in range(14):
            db.add(m.DetectionResult(rule_version_id=versions[k % 4].id, incident_id=None, dedup_key=f"demo-extra-{k}",
                                     devid=fws[k % 4].devid, matched_at=ago(hours=k * 9 + 2), event_count=rnd.randint(10, 90),
                                     details={"demo": True}))
        a, lead = users["demo-analyst"], users["demo-lead"]
        db.add_all([
            m.IncidentNote(incident_id=incidents[0].id, author_id=a.id, created_at=ago(hours=2),
                           body="DEMO note: source address is outside India; 214 failed logins in 5 minutes against 3 accounts."),
            m.IncidentNote(incident_id=incidents[0].id, author_id=lead.id, created_at=ago(hours=1),
                           body="DEMO note: confirm whether any login succeeded before containment."),
            m.IncidentDecision(incident_id=incidents[0].id, decision="true_positive", rationale="DEMO: pattern matches credential stuffing.",
                               proposed_by=a.id, status="pending", created_at=ago(minutes=50)),
            m.IncidentDecision(incident_id=incidents[5].id, decision="true_positive", rationale="DEMO: confirmed and blocked.",
                               proposed_by=a.id, status="approved", reviewed_by=lead.id, reviewed_at=ago(hours=90)),
            m.IncidentDecision(incident_id=incidents[6].id, decision="false_positive", rationale="DEMO: monitoring probe with an expired password.",
                               proposed_by=users["demo-analyst-2"].id, status="approved", reviewed_by=lead.id, reviewed_at=ago(hours=160)),
            m.IncidentDecision(incident_id=incidents[4].id, decision="true_positive", rationale="DEMO: exploit attempt blocked by IPS.",
                               proposed_by=lead.id, status="approved", reviewed_by=users["demo-admin"].id, reviewed_at=ago(hours=40)),
        ])
        ev = [f"01DEM0{0:010d}{j:010d}" for j in range(2)]
        sub = {"summary": "DEMO: 214 failed SSL VPN logins from 203.0.113.50 against three accounts in five minutes, no successful login found.",
               "assessment": "suspicious", "suggested_severity": "high", "confidence": "medium",
               "affected_sites": ["DEMO-MUM"], "affected_firewalls": [fws[0].devid],
               "timeline": [{"ts": ago(hours=3, minutes=8).isoformat(), "description": "First failed login from 203.0.113.50"},
                            {"ts": ago(hours=3).isoformat(), "description": "Rule threshold reached"}],
               "findings": [{"title": "Password guessing against VPN accounts", "detail": "DEMO: many failures, three user names, one source.", "event_ids": ev},
                            {"title": "No successful login from the source", "detail": "DEMO: no tunnel-up event for this address.", "event_ids": ["01DEM0UNVALIDATED0000000001"[:26]]}],
               "alternative_explanations": ["A user with a stale saved password on several devices"],
               "missing_evidence": ["Identity-provider sign-in logs for the three accounts"],
               "recommended_actions": [{"action": "Block 203.0.113.50 at the perimeter", "rationale": "DEMO: stops the guessing", "kind": "contain"}]}
        inv = m.AiInvestigation(incident_id=incidents[0].id, requested_by=a.id, trigger="analyst", status="completed",
                                model_id="demo-model (DEMO DATA, no model was called)", prompt_version="demo", summary=sub["summary"],
                                output={"submission": sub, "validation": {"unvalidated_event_ids": 1}}, input_tokens=18240, output_tokens=1310,
                                enqueued_at=ago(hours=2, minutes=40), started_at=ago(hours=2, minutes=39), completed_at=ago(hours=2, minutes=38),
                                created_at=ago(hours=2, minutes=40))
        failed = m.AiInvestigation(incident_id=incidents[3].id, trigger="auto", status="timed_out", error="DEMO: the runtime did not answer in time",
                                   enqueued_at=ago(hours=29), started_at=ago(hours=29), completed_at=ago(hours=28, minutes=50), created_at=ago(hours=29))
        db.add_all([inv, failed])
        db.flush()
        db.add_all([m.AiEvidenceReference(investigation_id=inv.id, event_id=ev[0], claim="DEMO: failed login, user alice", validated=True),
                    m.AiEvidenceReference(investigation_id=inv.id, event_id=ev[1], claim="DEMO: failed login, user bob", validated=True),
                    m.AiEvidenceReference(investigation_id=inv.id, event_id="01DEM0UNVA11DATED000000001", claim="DEMO: claim without a tool result", validated=False),
                    m.AiToolCall(investigation_id=inv.id, sequence=1, tool_name="get_incident", arguments={"incident_id": str(incidents[0].id)},
                                 result_summary="DEMO: incident and 2 linked events", status="ok", duration_ms=41),
                    m.AiToolCall(investigation_id=inv.id, sequence=2, tool_name="search_events", arguments={"srcip": "203.0.113.50", "hours": 6},
                                 result_summary="DEMO: 214 events", status="ok", duration_ms=380)])
        db.add_all([
            m.StreamCheckpoint(consumer="detection", stream="demo-stream", shard_id="shardId-000000000000", sequence_number="1", arrival_at=ago(seconds=6)),
            m.StreamCheckpoint(consumer="detection", stream="demo-stream", shard_id="shardId-000000000001", sequence_number="2", arrival_at=ago(seconds=11)),
            m.StreamCheckpoint(consumer="indexer", stream="demo-stream", shard_id="shardId-000000000000", sequence_number="1", arrival_at=ago(seconds=420)),
            m.PipelineDeadLetter(consumer="indexer", shard_id="shardId-000000000000", reason="index_rejected",
                                 error="DEMO: mapper_parsing_exception: failed to parse field [dst_ip]", created_at=ago(hours=4)),
            m.NotificationRecord(incident_id=incidents[1].id, channel="sns", target="demo-topic", dedup_key="demo-1", event_type="incident_created", status="sent", sent_at=ago(hours=1)),
            m.NotificationRecord(incident_id=incidents[0].id, channel="sns", target="demo-topic", dedup_key="demo-2", event_type="incident_created", status="failed",
                                 error="DEMO: AuthorizationError", attempts=5, updated_at=ago(hours=3)),
            m.SystemConfiguration(key="ui.banner", value={"text": "DEMO environment", "enabled": True}, description="DEMO entry"),
        ])
        devids = [f.devid for f in fws]
    return {"firewalls": devids}


def seed_events(endpoint: str, devids: list[str]) -> int:
    from soc_workers.indexer.mapping import index_name
    from soc_workers.indexer.setup import apply_template
    client = OpenSearchClient(endpoint, auth="none", allow_insecure=True)
    client.request("DELETE", "/soc-events-*", ok=(200, 404))
    apply_template(client, 1, 0)
    rnd = random.Random(11)
    lines, n = [], 0
    kinds = [("traffic", "forward", "notice", "accept", "session closed"), ("traffic", "forward", "notice", "deny", "policy violation"),
             ("utm", "ips", "alert", "dropped", "IPS signature matched (DEMO)"), ("utm", "virus", "warning", "blocked", "malware blocked (DEMO)"),
             ("event", "vpn", "error", "ssl-login-fail", "SSL VPN login failed (DEMO)"), ("event", "system", "information", "login", "administrator login (DEMO)"),
             ("event", "system", "critical", "failover", "HA failover (DEMO)")]
    weights = [60, 18, 4, 3, 9, 5, 1]
    for minute in range(24 * 60, 0, -2):
        burst = 6 if 170 < minute < 190 else 1                      # the brute-force burst three hours ago
        for _ in range(rnd.randint(0, 2) * burst + (burst > 1) * 4):
            ts = NOW - timedelta(minutes=minute, seconds=rnd.randint(0, 119))
            t, sub, level, action, msg = kinds[4] if burst > 1 and rnd.random() < 0.8 else rnd.choices(kinds, weights)[0]
            dev = devids[0] if burst > 1 else rnd.choices(devids[:4], [5, 3, 3, 1])[0]
            eid = f"01DEM0{n:020d}"
            src = "203.0.113.50" if t == "event" and sub == "vpn" else f"198.51.100.{rnd.randint(2, 250)}"
            doc = {"event_id": eid, "@timestamp": ts.isoformat().replace("+00:00", "Z"), "device_id": dev,
                   "device_name": "demo-" + dev[-4:], "vdom": "root", "log_id": "0101039426", "event_type": t, "event_subtype": sub,
                   "severity": level, "action": action, "src_ip": src, "dst_ip": f"192.0.2.{rnd.randint(2, 200)}",
                   "src_port": rnd.randint(1024, 65000), "dst_port": rnd.choice([443, 10443, 22, 53, 3389]),
                   "user": rnd.choice(["alice", "bob", "carol"]) if sub == "vpn" else None, "message": msg,
                   "raw": f'DEMO date={ts:%Y-%m-%d} time={ts:%H:%M:%S} devid="{dev}" type="{t}" subtype="{sub}" level="{level}" '
                          f'srcip={src} action="{action}" msg="{msg}"',
                   "extra": {"demo": True}}
            lines.append(json.dumps({"index": {"_index": index_name(ts.timestamp()), "_id": eid}}))
            lines.append(json.dumps({k: v for k, v in doc.items() if v is not None}))
            n += 1
    client.request("POST", "/_bulk", body=("\n".join(lines) + "\n").encode(), ndjson=True, params={"refresh": "true"})
    return n


DEMO_RESOURCES = {"kinesis_stream": "demo-events", "firehose_stream": "demo-archive", "ai_queue": "demo-ai-investigations",
                  "ec2_instance_id": "i-demo0000000000000"}      # no database or search domain: shown as "not configured"


class DemoCloudWatch:
    """DEV ONLY stand-in for CloudWatch: fixed DEMO DATA values so the Health page can be exercised without AWS.
    One metric deliberately has no data points and one is in warning."""
    VALUES = {"PublishedEvents": 208_000.0, "SecondsSinceLastPublish": 4.0, "SpoolUtilization": 61.0, "FailedRecords": 0.0,
              "IncomingRecords": 208_000.0, "WriteProvisionedThroughputExceeded": 0.0, "GetRecords.IteratorAgeMilliseconds": 1800.0,
              "DeliveryToS3.Success": 1.0, "DeliveryToS3.DataFreshness": 75.0, "DeliveryToS3.Records": 207_500.0,
              "ApproximateNumberOfMessagesVisible": 2.0, "ApproximateAgeOfOldestMessage": 40.0, "CPUUtilization": 37.5,
              "HostMemoryUsedPercent": 58.0, "RootDiskUsedPercent": 41.0, "ApiAvailable": 1.0, "FrontendAvailable": 1.0,
              "AuthenticationFailures": 1.0, "AiInvestigationFailures": 0.0}       # DataDiskUsedPercent: no data

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, **kw):
        out = []
        for q in MetricDataQueries:
            v = self.VALUES.get(q["MetricStat"]["Metric"]["MetricName"])
            times = [EndTime - timedelta(minutes=5 * i) for i in range(12, 0, -1)] if v is not None else []
            out.append({"Id": q["Id"], "Timestamps": times, "Values": [v] * len(times)})
        return {"MetricDataResults": out}


def report_loop(worker) -> None:
    while True:
        try:
            worker.tick()
            for _ in range(15):
                while worker.run_once():
                    pass
                time.sleep(2)
        except Exception as e:       # dev convenience: keep serving the interface
            print(f"dev report worker: {type(e).__name__}: {e}", flush=True)
            time.sleep(5)


def main() -> int:
    if os.environ.get("SOC_ENVIRONMENT", "dev") == "prod":
        sys.exit("Refusing to run: SOC_ENVIRONMENT is prod. This script is for local development only.")
    url = os.environ.get("SOC_UI_DATABASE_URL") or os.environ.get("SOC_TEST_DATABASE_URL")
    if not url or "test" not in url.rsplit("/", 1)[-1] or not any(h in url for h in ("@127.0.0.1", "@localhost")):
        sys.exit("Set SOC_TEST_DATABASE_URL to a throwaway local database whose name contains 'test' "
                 "(scripts/dev/start-test-postgres.sh). The schema is dropped and rebuilt.")
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "database" / "alembic.ini"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    seeded = seed_database(engine)
    os_url = os.environ.get("SOC_TEST_OPENSEARCH_URL")
    events = seed_events(os_url, seeded["firewalls"]) if os_url else 0

    idp = FakeIdp(issuer=ISSUER)
    serve_idp(idp)
    oidc = OidcSettings(issuer=ISSUER, client_id=CLIENT_ID, redirect_uri=f"{UI_URL}/api/v1/auth/callback", group_role_map=GROUP_ROLES,
                        bootstrap_admin_subjects=frozenset({"demo-admin"}), post_logout_redirect_uri=UI_URL + "/")
    settings = Settings(database=DatabaseSettings(url=url), oidc=oidc, public_base_url=UI_URL, environment="dev", demo_data=True, cookie_secure=UI_URL.startswith("https://"),
                        trusted_proxy_hops=0, rate_limit_per_minute=100_000, auth_rate_limit_per_minute=100_000,
                        stream_poll_seconds=1.0, opensearch_endpoint=os_url, opensearch_auth="none" if os_url else "sigv4")
    # Reports: the REAL report worker runs in this process and writes to a temporary directory.
    report_dir = tempfile.mkdtemp(prefix="soc-dev-reports-")
    store = DirectoryStore(report_dir)
    settings = dataclasses.replace(settings, reports_enabled=True)
    worker = ReportWorker(sessionmaker(bind=engine, expire_on_commit=False, autoflush=False), store,
                          search=OpenSearchClient(os_url, auth="none", allow_insecure=True) if os_url else None,
                          tz="Asia/Kolkata", demo_data=True)
    threading.Thread(target=report_loop, args=(worker,), name="dev-report-worker", daemon=True).start()
    app = create_app(settings, engine=engine, oidc_client=OidcClient(oidc, allow_insecure=True), report_store=store,
                     platform_metrics=CloudWatchMetrics(DemoCloudWatch(), DEMO_RESOURCES, cache_seconds=5))
    print(f"DEV stack ready. DEMO DATA loaded ({events} demo events{'' if os_url else '; no OpenSearch: event search not connected'}).\n"
          f"  API  http://127.0.0.1:{API_PORT}   identity provider (DEV ONLY) {ISSUER}   interface expected at {UI_URL}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=API_PORT, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
