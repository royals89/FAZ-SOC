"""Health worker.

Publishes what CloudWatch cannot see by itself, once a minute, to one custom namespace:

  HostMemoryUsedPercent                       from /proc/meminfo (the host's figures; containers share the kernel)
  RootDiskUsedPercent / DataDiskUsedPercent   from statvfs on read-only probe directories on those volumes
  ApiAvailable / FrontendAvailable            1 or 0: an HTTP probe of each service's health endpoint
  AuthenticationFailures                      failed sign-ins and denied requests in the audit trail since the last run
  AiInvestigationFailures / ReportFailures    investigations and reports that ended in failure since the last run
  AiOldestQueuedSeconds                       age of the oldest AI investigation still waiting
  AlertsAbandoned                             notifications given up on after all retries, since the last run
  StreamOldestRecordSeconds                   age of the oldest stream record a worker has not processed yet
  HealthWorkerHeartbeat                       always 1; its absence is itself an alarm

CloudWatch alarms on these (and on the AWS service metrics) send to the operations SNS topic. This worker
sends nothing itself, so an outage produces one alarm state change, not a message every minute.
A value that cannot be measured is not published: the alarm then sees missing data, not a made-up number.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from soc_backend import logging_setup
from soc_backend.models import WorkerHeartbeat

from .. import runtime

log = logging.getLogger("soc.health")
WORKER = "health-worker"


def memory_used_percent(meminfo_path: str = "/proc/meminfo") -> float | None:
    try:
        fields = {}
        with open(meminfo_path, encoding="ascii") as f:
            for ln in f:
                k, _, rest = ln.partition(":")
                fields[k] = float(rest.split()[0])
        total, available = fields["MemTotal"], fields["MemAvailable"]
        return round(100.0 * (total - available) / total, 2) if total > 0 else None
    except (OSError, KeyError, ValueError, IndexError):
        return None


def disk_used_percent(path: str) -> float | None:
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    used = st.f_blocks - st.f_bfree
    denominator = used + st.f_bavail            # what an unprivileged writer can use, as `df` reports it
    return round(100.0 * used / denominator, 2) if denominator > 0 else None


def http_ok(url: str, timeout: float = 5.0) -> bool:
    if not url.startswith(("http://", "https://")):
        raise ValueError("probe URLs must be http or https")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:    # noqa: S310  # nosec B310 - scheme checked above
            return 200 <= r.status < 300
    except Exception:
        return False


class HealthWorker:
    def __init__(self, factory: sessionmaker | None, *, api_url: str | None = None, frontend_url: str | None = None,
                 root_path: str | None = None, data_path: str | None = None, meminfo_path: str = "/proc/meminfo",
                 probe=http_ok, now=lambda: datetime.now(timezone.utc)) -> None:
        self.factory, self.api_url, self.frontend_url = factory, api_url, frontend_url
        self.root_path, self.data_path, self.meminfo_path = root_path, data_path, meminfo_path
        self.probe, self._now = probe, now
        self.since = now()
        self.stats = {"collections": 0, "database_failures": 0, "publish_failures": 0}
        self.last: dict[str, float] = {}
        self.last_ok = time.monotonic()

    def _database(self, since: datetime, now: datetime) -> dict[str, tuple[float, str]]:
        with self.factory() as db, db.begin():
            r = db.execute(text("""
                SELECT (SELECT count(*) FROM audit_events WHERE occurred_at > :s AND occurred_at <= :n AND outcome <> 'success'
                          AND (action LIKE 'auth.%' OR outcome = 'denied')) AS auth_failures,
                       (SELECT count(*) FROM ai_investigations WHERE completed_at > :s AND completed_at <= :n
                          AND status IN ('failed', 'timed_out')) AS ai_failures,
                       (SELECT EXTRACT(EPOCH FROM :n - min(created_at)) FROM ai_investigations WHERE status = 'queued') AS ai_oldest,
                       (SELECT count(*) FROM reports WHERE completed_at > :s AND completed_at <= :n AND status = 'failed') AS report_failures,
                       (SELECT count(*) FROM notification_records WHERE updated_at > :s AND updated_at <= :n AND status = 'failed') AS abandoned,
                       (SELECT EXTRACT(EPOCH FROM :n - min(arrival_at)) FROM stream_checkpoints WHERE NOT shard_ended) AS stream_oldest
                """), {"s": since, "n": now}).one()
            db.execute(insert(WorkerHeartbeat).values(worker=WORKER, beat_at=now)
                       .on_conflict_do_update(index_elements=["worker"], set_={"beat_at": now}))
        return {"AuthenticationFailures": (float(r.auth_failures), "Count"),
                "AiInvestigationFailures": (float(r.ai_failures), "Count"),
                "AiOldestQueuedSeconds": (max(0.0, float(r.ai_oldest or 0)), "Seconds"),
                "ReportFailures": (float(r.report_failures), "Count"),
                "AlertsAbandoned": (float(r.abandoned), "Count"),
                **({"StreamOldestRecordSeconds": (max(0.0, float(r.stream_oldest)), "Seconds")} if r.stream_oldest is not None else {})}

    def collect(self) -> dict[str, tuple[float, str]]:
        now = self._now()
        out: dict[str, tuple[float, str]] = {"HealthWorkerHeartbeat": (1.0, "Count")}
        mem = memory_used_percent(self.meminfo_path)
        if mem is not None:
            out["HostMemoryUsedPercent"] = (mem, "Percent")
        for name, path in (("RootDiskUsedPercent", self.root_path), ("DataDiskUsedPercent", self.data_path)):
            v = disk_used_percent(path) if path else None
            if v is not None:
                out[name] = (v, "Percent")
        for name, url in (("ApiAvailable", self.api_url), ("FrontendAvailable", self.frontend_url)):
            if url:
                out[name] = (1.0 if self.probe(url) else 0.0, "Count")
        if self.factory is not None:
            try:
                out.update(self._database(self.since, now))
                self.since = now               # advance only when the counts were read, so nothing is skipped
            except Exception as e:
                self.stats["database_failures"] += 1
                log.warning("database gauges not collected: %s", type(e).__name__)
        self.stats["collections"] += 1
        self.last = {k: v for k, (v, _) in out.items()}
        return out

    def publish(self, cw, namespace: str) -> bool:
        data = [{"MetricName": k, "Value": v, "Unit": u} for k, (v, u) in sorted(self.collect().items())]
        try:
            for i in range(0, len(data), 20):
                cw.put_metric_data(Namespace=namespace, MetricData=data[i:i + 20])
            self.last_ok = time.monotonic()
            return True
        except Exception as e:
            self.stats["publish_failures"] += 1
            log.warning("metric publish failed: %s", type(e).__name__)
            return False


def main() -> None:
    env = runtime.env
    logging_setup.configure(env("SOC_LOG_LEVEL", "INFO"))
    from soc_backend.awsauth import session as aws_session
    from soc_backend.config import DatabaseSettings
    from soc_backend.db import make_engine, make_session_factory

    region = runtime.require_env("AWS_REGION")
    namespace = env("SOC_CLOUDWATCH_NAMESPACE", "SOC/Platform")
    factory = make_session_factory(make_engine(DatabaseSettings.from_env())) if env("SOC_DB_HOST") or env("SOC_DATABASE_URL") else None
    worker = HealthWorker(factory, api_url=env("SOC_HEALTH_API_URL"), frontend_url=env("SOC_HEALTH_FRONTEND_URL"),
                          root_path=env("SOC_HEALTH_ROOT_PATH"), data_path=env("SOC_HEALTH_DATA_PATH"))
    cw = aws_session().client("cloudwatch", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_CLOUDWATCH"))
    interval = float(env("SOC_HEALTH_INTERVAL_SECONDS", "60"))
    stop = threading.Event()
    runtime.serve_health(lambda: {**worker.stats, **worker.last},
                         lambda: (time.monotonic() - worker.last_ok < 5 * interval, "ok"),
                         env("SOC_HEALTH_HOST", "127.0.0.1"), int(env("SOC_HEALTH_PORT", "9107")))
    runtime.install_signals(stop.set)
    log.info("health worker starting: namespace=%s database=%s", namespace, "on" if factory else "off")
    while True:
        worker.publish(cw, namespace)
        if stop.wait(interval):
            break
    log.info("health worker stopped")


if __name__ == "__main__":
    main()
