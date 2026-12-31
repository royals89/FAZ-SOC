"""Indexer, API and report-worker measurements on SYNTHETIC data, against a LOCAL PostgreSQL and a
LOCAL single-node OpenSearch. Numbers describe this machine only; they are not a capacity claim
for the AWS services (managed OpenSearch, RDS) that production would use.

    SOC_TEST_DATABASE_URL=... SOC_TEST_OPENSEARCH_URL=... python hardening/perf/pipeline_perf.py [--events 200000] [--json out.json]

The database named in SOC_TEST_DATABASE_URL is dropped and rebuilt (its name must contain "test").
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in ("backend", "backend/tests", "workers", "workers/tests", "collector"):
    sys.path.insert(0, str(ROOT / p))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from helpers import deny, ips, line, vpn_fail  # noqa: E402
from soc_backend.opensearch import OpenSearchClient  # noqa: E402
from soc_backend.reportstore import DirectoryStore  # noqa: E402
from soc_workers import runtime  # noqa: E402
from soc_workers.indexer import setup  # noqa: E402
from soc_workers.indexer.worker import Indexer  # noqa: E402
from soc_workers.reports.worker import ReportWorker  # noqa: E402
from soc_workers.stream import Batch  # noqa: E402


def pct(values, p):
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * p))] * 1000, 1)


def synthetic(n, t0):
    out = []
    for i in range(n):
        at = (i / n) * 86400 * 3                      # spread over three days
        if i % 50 == 0:
            raw = deny(src=f"203.0.{i % 200}.{i % 250 + 1}", dst=f"10.1.{i % 30}.{i % 200 + 1}", port=1 + i % 60000, dev=f"FGPERF{i % 40:010d}")
        elif i % 997 == 0:
            raw = vpn_fail(ip=f"198.51.100.{i % 250 + 1}", dev=f"FGPERF{i % 40:010d}")
        elif i % 4999 == 0:
            raw = ips(src=f"203.0.113.{i % 250 + 1}", dev=f"FGPERF{i % 40:010d}")
        else:
            raw = (f'date=2027-01-15 time=08:00:00 logid="0000000013" type="traffic" subtype="forward" level="notice" '
                   f'devid="FGPERF{i % 40:010d}" vd="root" srcip=10.{i % 200}.{i % 250}.{i % 250 + 1} srcport={1024 + i % 60000} '
                   f'srcintf="port1" dstip=198.51.{i % 100}.{i % 250 + 1} dstport=443 dstintf="wan1" policyid=12 sessionid={i} '
                   f'proto=6 action="close" service="HTTPS" duration=12 sentbyte={i % 90000} rcvdbyte={i % 500000} app="HTTPS.BROWSER"')
        out.append(line(raw, at=at - 86400 * 4 + (t0 - 1_800_000_000.0)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", type=int, default=200_000)
    ap.add_argument("--incidents", type=int, default=5000)
    ap.add_argument("--json")
    a = ap.parse_args()
    url, os_url = os.environ["SOC_TEST_DATABASE_URL"], os.environ["SOC_TEST_OPENSEARCH_URL"]
    assert "test" in url.rsplit("/", 1)[-1] and ("127.0.0.1" in url or "localhost" in url), "local throwaway database only"
    assert "127.0.0.1" in os_url or "localhost" in os_url, "local throwaway OpenSearch only"
    out = {"synthetic": True, "cpu_count": os.cpu_count()}

    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "database" / "alembic.ini"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)

    # --- indexer ---------------------------------------------------------------------------
    client = OpenSearchClient(os_url, auth="none", allow_insecure=True, timeout=60)
    client.request("DELETE", "/soc-events-*", ok=(200, 404))
    setup.apply_template(client, 1, 0)
    now = time.time()
    lines = synthetic(a.events, now)
    size = sum(len(x) for x in lines)
    ix = Indexer(client, runtime.DeadLetters(factory, "indexer"))
    t0 = time.perf_counter()
    step = 5000
    for i in range(0, len(lines), step):
        chunk = lines[i:i + step]
        ix.handle(Batch("shardId-0", [(str(i + j), ln) for j, ln in enumerate(chunk)], str(i + len(chunk)), None, None))
    dt = time.perf_counter() - t0
    client.request("POST", "/soc-events-*/_refresh")
    stored = client.request("POST", "/soc-events-*/_search", body={"size": 0, "track_total_hits": True})["hits"]["total"]["value"]
    out["indexer"] = {"events": a.events, "indexed": ix.stats["indexed"], "found_in_opensearch": stored, "rejected": ix.stats["rejected"],
                      "seconds": round(dt, 1), "events_per_second": round(a.events / dt), "envelope_mb_per_second": round(size / dt / 1e6, 1),
                      "bulk_requests": ix.stats["bulk_requests"], "avg_envelope_bytes": size // a.events,
                      "note": "one indexer process, one local OpenSearch node on the same machine"}

    # --- database content for API and reports --------------------------------------------
    with engine.begin() as c:
        c.execute(text("INSERT INTO users (oidc_issuer, oidc_subject, email, display_name) VALUES ('perf', 'perf', 'perf@example.test', 'Perf (SYNTHETIC)')"))
        c.execute(text("INSERT INTO sites (code, name) SELECT 'PERF-' || g, 'Site ' || g FROM generate_series(1, 20) g"))
        c.execute(text("INSERT INTO firewalls (devid, name, site_id) SELECT 'FGPERF' || lpad((g - 1)::text, 10, '0'), 'fw-' || g, "
                       "(SELECT id FROM sites ORDER BY code OFFSET (g % 20) LIMIT 1) FROM generate_series(1, 40) g"))
        c.execute(text(
            "INSERT INTO incidents (title, severity, status, source, created_at, updated_at) "
            "SELECT 'SYNTHETIC incident ' || g, (ARRAY['critical','high','medium','low'])[1 + g % 4], "
            "(ARRAY['new','triaged','investigating','contained','resolved'])[1 + g % 5], 'manual', "
            "now() - (g || ' minutes')::interval, now() - (g || ' minutes')::interval FROM generate_series(1, :n) g"), {"n": a.incidents})

    # --- API latency (in-process client: application + database + OpenSearch, no network or TLS) ---
    import importlib.util
    spec = importlib.util.spec_from_file_location("backend_conftest", ROOT / "backend" / "tests" / "conftest.py")
    bc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bc)
    Env, FakeIdp = bc.Env, bc.FakeIdp
    env = Env(engine, FakeIdp(), opensearch_endpoint=os_url, opensearch_auth="none")
    user = env.login("admin-sub")
    assert user.ok
    api = {}
    end = datetime.now(timezone.utc)
    rng = {"start": (end - timedelta(days=4)).isoformat(), "end": end.isoformat()}
    for name, path, params in (
        ("dashboard summary", "/dashboard/summary", None),
        ("incident list (50 of %d)" % a.incidents, "/incidents", {"limit": 50}),
        ("incident list filtered", "/incidents", {"limit": 50, "severity": "critical", "status": "new"}),
        ("incident search", "/incidents", {"q": "incident 49"}),
        ("event search, last 4 days, newest 100 of %d" % a.events, "/events/search", {**rng, "limit": 100}),
        ("event search by source IP", "/events/search", {**rng, "limit": 100, "srcip": "203.0.113.5"}),
        ("event search by firewall", "/events/search", {**rng, "limit": 100, "devid": "FGPERF0000000007"}),
        ("audit trail", "/audit/events", {"limit": 100}),
        ("health details", "/health/details", None),
    ):
        times, status = [], None
        for _ in range(60):
            t = time.perf_counter()
            r = user.get(path, params=params)
            times.append(time.perf_counter() - t)
            status = r.status_code
        api[name] = {"status": status, "p50_ms": pct(times, 0.5), "p95_ms": pct(times, 0.95), "max_ms": round(max(times) * 1000, 1)}
    out["api_latency"] = {"requests_per_endpoint": 60, "concurrency": 1, "endpoints": api,
                          "note": "sequential requests through the in-process test client; excludes proxy, TLS and network"}

    # --- reports ---------------------------------------------------------------------------
    with tempfile.TemporaryDirectory() as d:
        w = ReportWorker(factory, DirectoryStore(d), search=client, tz="Asia/Kolkata")
        t0 = time.perf_counter()
        w.tick()
        stats_s = time.perf_counter() - t0
        with engine.begin() as c:
            for fmt in ("pdf", "xlsx", "csv"):
                c.execute(text("INSERT INTO reports (report_type, format) VALUES ('weekly_soc', :f)"), {"f": fmt})
        reports = {}
        for _ in range(3):
            t0 = time.perf_counter()
            assert w.run_once()
            dt = time.perf_counter() - t0
            with engine.connect() as c:
                fmt, status, size_b = c.execute(text("SELECT format, status, size_bytes FROM reports WHERE status <> 'queued' "
                                                     "ORDER BY completed_at DESC LIMIT 1")).one()
            reports[fmt] = {"status": status, "seconds": round(dt, 2), "size_kb": round((size_b or 0) / 1024, 1)}
        out["reports"] = {"type": "weekly_soc", "incidents_in_database": a.incidents, "event_days_with_statistics": w.stats.get("stat_days_stored"),
                          "daily_statistics_seconds": round(stats_s, 2), "by_format": reports}
    client.request("DELETE", "/soc-events-*", ok=(200, 404))
    print(json.dumps(out, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
