"""Report worker.

  * on-demand reports: the API inserts a row with status 'queued'; this worker claims it, builds the
    file, stores it and marks the row 'completed' (or retries, then 'failed');
  * scheduled reports: an EventBridge Scheduler rule puts a tick on an SQS queue every few minutes; on
    each tick the worker turns due schedules into queued rows (one per schedule occurrence, enforced
    by a unique index) and copies daily event statistics out of the 7-day search store.

Every outcome is written to the audit trail. A report that cannot be produced never yields an empty
or partial file.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from soc_backend import audit, logging_setup
from soc_backend.models import Report, ReportSchedule, WorkerHeartbeat
from soc_backend.reportstore import DirectoryStore, S3Store
from soc_backend.reports import FORMATS, REPORT_TYPES, period_days, validate_parameters

from .. import runtime
from .build import Builder
from .render import RENDERERS
from .schedule import BadSchedule, due
from .stats import ensure_days

log = logging.getLogger("soc.reports")
WORKER = "report-worker"
ACTOR = audit.Actor(user_id=None, label="system:report-worker")
MAX_ATTEMPTS = 3
STALE_RUNNING = timedelta(minutes=20)      # a report 'running' this long belongs to a worker that died


def archive_health(cw, delivery_stream: str, start: datetime, end: datetime) -> tuple[list[list] | None, str | None]:
    """Firehose-to-S3 delivery figures for the period from CloudWatch. (None, reason) when unavailable."""
    def q(i, metric, stat):
        return {"Id": i, "ReturnData": True, "MetricStat": {"Stat": stat, "Period": 86400, "Metric": {
            "Namespace": "AWS/Firehose", "MetricName": metric,
            "Dimensions": [{"Name": "DeliveryStreamName", "Value": delivery_stream}]}}}
    try:
        res = cw.get_metric_data(StartTime=start, EndTime=end, MetricDataQueries=[
            q("records", "DeliveryToS3.Records", "Sum"), q("success", "DeliveryToS3.Success", "Minimum"),
            q("fresh", "DeliveryToS3.DataFreshness", "Maximum")])
    except Exception as e:
        return None, f"Not available: CloudWatch could not be read ({type(e).__name__})."
    v = {r["Id"]: r.get("Values", []) for r in res.get("MetricDataResults", [])}
    if not v.get("records"):
        return None, "Not available: CloudWatch holds no delivery data points for this period."
    rows = [["Records delivered to the S3 archive", int(sum(v["records"]))]]
    if v.get("success"):
        rows.append(["Lowest daily delivery success", f"{min(v['success']) * 100:.2f}%"])
    if v.get("fresh"):
        rows.append(["Longest delivery delay", f"{int(max(v['fresh']))} s"])
    return rows, f"Source: CloudWatch metrics of delivery stream {delivery_stream}."


class ReportWorker:
    def __init__(self, factory: sessionmaker, store, *, search=None, cloudwatch=None, delivery_stream: str | None = None,
                 tz: str = "Asia/Kolkata", retention_days: int = 7, demo_data: bool = False,
                 now=lambda: datetime.now(timezone.utc)) -> None:
        self.factory, self.store, self.search, self.cw = factory, store, search, cloudwatch
        self.delivery_stream, self.tz, self.retention_days = delivery_stream, ZoneInfo(tz), retention_days
        self.demo, self._now = demo_data, now
        self.stats = {"reports_completed": 0, "reports_failed": 0, "report_retries": 0, "reports_scheduled": 0,
                      "ticks": 0, "stat_days_stored": 0, "stat_failures": 0, "schedule_errors": 0}
        self.last_tick = 0.0

    # --- scheduling -------------------------------------------------------------------------
    def tick(self) -> int:
        """Heartbeat, daily statistics, due schedules. Returns the number of reports queued."""
        now = self._now()
        self.stats["ticks"] += 1
        self.last_tick = time.monotonic()
        with self.factory() as db, db.begin():
            db.execute(insert(WorkerHeartbeat).values(worker=WORKER, beat_at=now, detail=dict(self.stats))
                       .on_conflict_do_update(index_elements=["worker"], set_={"beat_at": now, "detail": dict(self.stats)}))
        if self.search is not None:
            try:
                self.stats["stat_days_stored"] += len(ensure_days(self.factory, self.search, self.tz, now, self.retention_days))
            except Exception as e:      # statistics are retried at the next tick; reports say which days are missing
                self.stats["stat_failures"] += 1
                log.warning("daily statistics not stored: %s", e)
        queued = 0
        with self.factory() as db, db.begin():
            for s in db.scalars(select(ReportSchedule).where(ReportSchedule.enabled).with_for_update(skip_locked=True)):
                try:
                    occurrence = due(s.cron_expression, s.timezone, s.last_run_at or s.created_at, now)
                    if occurrence is None:
                        continue
                    if s.report_type not in REPORT_TYPES:
                        raise BadSchedule(f"unknown report type {s.report_type!r}")
                    params = validate_parameters(s.report_type, s.parameters or {})
                except ValueError as e:
                    self.stats["schedule_errors"] += 1
                    log.error("schedule %s skipped: %s", s.name, e)
                    continue
                res = db.execute(insert(Report).values(
                    report_type=s.report_type, format=s.format, parameters=params, schedule_id=s.id,
                    scheduled_for=occurrence).on_conflict_do_nothing().returning(Report.id)).all()
                s.last_run_at = occurrence
                if res:
                    queued += 1
                    audit.record(db, ACTOR, "report.schedule.run", resource_type="report", resource_id=res[0][0],
                                 details={"schedule": s.name, "scheduled_for": occurrence.isoformat()})
        self.stats["reports_scheduled"] += queued
        return queued

    # --- generation -------------------------------------------------------------------------
    def _claim(self):
        now = self._now()
        with self.factory() as db, db.begin():
            r = db.scalars(select(Report).where(
                ((Report.status == "queued") & ((Report.next_attempt_at.is_(None)) | (Report.next_attempt_at <= now)))
                | ((Report.status == "running") & (Report.started_at < now - STALE_RUNNING)))
                .order_by(Report.created_at).limit(1).with_for_update(skip_locked=True)).first()
            if r is None:
                return None
            r.status, r.started_at, r.attempts, r.error = "running", now, r.attempts + 1, None
            return r.id, r.report_type, r.format, dict(r.parameters or {}), r.attempts, r.scheduled_for

    def _generate(self, report_type: str, fmt: str, params: dict, reference: datetime) -> tuple[bytes, datetime, datetime]:
        if report_type not in REPORT_TYPES or fmt not in RENDERERS:
            raise ValueError(f"unsupported report: {report_type}/{fmt}")
        start, end = period_days(report_type, validate_parameters(report_type, params), reference, self.tz)
        with self.factory() as db:
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))    # one consistent snapshot
            b = Builder(db, report_type, start, end, self.tz, self._now(), demo_data=self.demo)
            if report_type.endswith("_soc"):
                if self.cw is not None and self.delivery_stream:
                    b.archive, b.archive_note = archive_health(self.cw, self.delivery_stream, b.ps, b.pe)
            doc = b.build()
            return RENDERERS[fmt](doc), b.ps, b.pe

    def run_once(self) -> bool:
        """Produce one queued report. Returns False when there was nothing to do."""
        claim = self._claim()
        if claim is None:
            return False
        rid, report_type, fmt, params, attempt, scheduled_for = claim
        try:
            # A scheduled report covers the period that ended at its scheduled time, even if it runs late.
            data, ps, pe = self._generate(report_type, fmt, params, scheduled_for or self._now())
            key = f"reports/{ps:%Y/%m}/{report_type}/{rid}.{fmt}"
            self.store.put(key, data, FORMATS[fmt])
            digest = hashlib.sha256(data).hexdigest()
            with self.factory() as db, db.begin():
                r = db.get(Report, rid, with_for_update=True)
                r.status, r.storage_key, r.size_bytes, r.sha256 = "completed", key, len(data), digest
                r.period_start, r.period_end, r.completed_at, r.next_attempt_at = ps, pe, self._now(), None
                audit.record(db, ACTOR, "report.generate", resource_type="report", resource_id=rid,
                             details={"report_type": report_type, "format": fmt, "size_bytes": len(data), "sha256": digest,
                                      "attempt": attempt})
            self.stats["reports_completed"] += 1
            log.info("report %s completed: %s %s %d bytes", rid, report_type, fmt, len(data))
        except Exception as e:
            err = f"{type(e).__name__}: {e}"[:1000]
            final = attempt >= MAX_ATTEMPTS or isinstance(e, ValueError)        # a bad request never succeeds on retry
            with self.factory() as db, db.begin():
                r = db.get(Report, rid, with_for_update=True)
                r.error = err
                if final:
                    r.status, r.completed_at = "failed", self._now()
                    audit.record(db, ACTOR, "report.generate", resource_type="report", resource_id=rid, outcome="failure",
                                 details={"report_type": report_type, "format": fmt, "attempts": attempt, "error": err[:300]})
                else:
                    r.status, r.next_attempt_at = "queued", self._now() + timedelta(seconds=60 * 2 ** attempt)
            self.stats["reports_failed" if final else "report_retries"] += 1
            log.error("report %s %s (attempt %d): %s", rid, "failed" if final else "will be retried", attempt, err,
                      exc_info=not isinstance(e, ValueError))
        return True


def main() -> None:
    env = runtime.env
    logging_setup.configure(env("SOC_LOG_LEVEL", "INFO"))
    from soc_backend.awsauth import session as aws_session
    from soc_backend.config import DatabaseSettings
    from soc_backend.db import make_engine, make_session_factory
    from soc_backend.opensearch import OpenSearchClient

    region = runtime.require_env("AWS_REGION")
    aws = aws_session()
    factory = make_session_factory(make_engine(DatabaseSettings.from_env()))
    if env("SOC_REPORT_BUCKET"):
        store = S3Store(aws.client("s3", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_S3")), env("SOC_REPORT_BUCKET"))
    elif env("SOC_REPORT_LOCAL_DIR") and env("SOC_ENVIRONMENT", "prod") != "prod":
        store = DirectoryStore(env("SOC_REPORT_LOCAL_DIR"))
    else:
        raise SystemExit("configuration error: SOC_REPORT_BUCKET is required")
    search = None
    if env("SOC_OPENSEARCH_ENDPOINT"):
        auth = env("SOC_OPENSEARCH_AUTH", "sigv4")
        search = OpenSearchClient(env("SOC_OPENSEARCH_ENDPOINT"), auth=auth, region=region, aws_session=aws, timeout=90.0,
                                  allow_insecure=auth == "none")
    cw = aws.client("cloudwatch", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_CLOUDWATCH"))
    worker = ReportWorker(
        factory, store, search=search, cloudwatch=cw if env("SOC_FIREHOSE_STREAM") else None,
        delivery_stream=env("SOC_FIREHOSE_STREAM"), tz=env("SOC_REPORT_TIMEZONE", "Asia/Kolkata"),
        retention_days=int(env("SOC_EVENT_RETENTION_DAYS", "7")), demo_data=env("SOC_DEMO_DATA", "false").lower() == "true")
    queue_url = env("SOC_REPORT_QUEUE_URL")
    sqs = aws.client("sqs", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_SQS")) if queue_url else None
    fallback_interval = float(env("SOC_REPORT_TICK_SECONDS", "300"))
    stop = threading.Event()

    def healthy() -> tuple[bool, str]:
        # Ticks come from EventBridge every few minutes; none for 20 minutes means scheduling has stopped.
        return (time.monotonic() - worker.last_tick < 1200), "ok"

    runtime.serve_health(lambda: dict(worker.stats), healthy, env("SOC_HEALTH_HOST", "127.0.0.1"), int(env("SOC_HEALTH_PORT", "9106")))
    if env("SOC_CLOUDWATCH_NAMESPACE"):
        threading.Thread(target=runtime.cloudwatch_loop, name="metrics", daemon=True, args=(
            stop, cw, env("SOC_CLOUDWATCH_NAMESPACE"), lambda: dict(worker.stats),
            {"reports_completed", "reports_failed", "report_retries", "reports_scheduled", "ticks", "stat_failures",
             "schedule_errors"}, set())).start()
    runtime.install_signals(stop.set)
    log.info("report worker starting: scheduling by %s, statistics %s", "SQS ticks" if sqs else "internal timer (no queue set)",
             "on" if search else "off (no search endpoint)")
    worker.tick()
    while not stop.is_set():
        try:
            if sqs is not None:
                msgs = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=10).get("Messages", [])
                if msgs:
                    worker.tick()                # any number of queued ticks is one tick
                    sqs.delete_message_batch(QueueUrl=queue_url, Entries=[
                        {"Id": str(i), "ReceiptHandle": m["ReceiptHandle"]} for i, m in enumerate(msgs)])
            else:
                if time.monotonic() - worker.last_tick >= fallback_interval:
                    worker.tick()
                stop.wait(5)
            while not stop.is_set() and worker.run_once():
                pass
        except Exception:
            log.error("report worker loop error", exc_info=True)
            stop.wait(15)
    log.info("report worker stopped")


if __name__ == "__main__":
    main()
