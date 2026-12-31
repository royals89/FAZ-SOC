"""Infrastructure figures for the Health page, read from Amazon CloudWatch.

Which resources to read is configuration (SOC_MONITORED_RESOURCES, a JSON object written from the
Terraform outputs). A resource that is not configured is reported as "not configured"; a metric with
no data points is reported as "no data". Nothing is estimated.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

RESOURCE_KEYS = {"kinesis_stream", "firehose_stream", "ai_queue", "report_queue", "ec2_instance_id", "rds_instance_id",
                 "opensearch_domain", "aws_account_id"}
PERIOD = 300
WINDOW = timedelta(hours=3)


class BadMonitoringConfig(ValueError):
    pass


def parse_resources(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise BadMonitoringConfig("SOC_MONITORED_RESOURCES is not valid JSON") from e
    if not isinstance(data, dict) or set(data) - RESOURCE_KEYS or not all(isinstance(v, str) for v in data.values()):
        raise BadMonitoringConfig(f"SOC_MONITORED_RESOURCES may contain only the text keys {sorted(RESOURCE_KEYS)}")
    return {k: v for k, v in data.items() if v}


@dataclass(frozen=True)
class Metric:
    key: str
    group: str
    label: str
    namespace: str
    name: str
    stat: str
    unit: str
    needs: tuple[str, ...] = ()               # resource keys this metric needs
    dimensions: tuple[tuple[str, str], ...] = ()   # (dimension name, resource key)
    warn: float | None = None                 # at or above: warning (below, when lower_is_worse)
    crit: float | None = None
    lower_is_worse: bool = False


def _m(key, group, label, namespace, name, stat, unit, dims=(), **kw) -> Metric:
    return Metric(key, group, label, namespace, name, stat, unit, tuple(r for _, r in dims), tuple(dims), **kw)


# Display thresholds for the Health page. They are set here and are NOT read from the CloudWatch alarms in
# infrastructure/terraform/modules/monitoring; the two can differ. The alarms are what notify people.
METRICS: tuple[Metric, ...] = (
    _m("collector_events", "Collector", "Events published (5 min)", "SOC/Collector", "PublishedEvents", "Sum", "count"),
    _m("collector_last_publish", "Collector", "Seconds since last publish", "SOC/Collector", "SecondsSinceLastPublish",
       "Maximum", "seconds", warn=300, crit=900),
    _m("collector_spool", "Collector", "Spool used", "SOC/Collector", "SpoolUtilization", "Maximum", "percent", warn=50, crit=80),
    _m("collector_failed", "Collector", "Records failed to publish (5 min)", "SOC/Collector", "FailedRecords", "Sum", "count"),
    _m("kinesis_incoming", "Kinesis", "Incoming records (5 min)", "AWS/Kinesis", "IncomingRecords", "Sum", "count",
       (("StreamName", "kinesis_stream"),)),
    _m("kinesis_write_throttled", "Kinesis", "Write throttles (5 min)", "AWS/Kinesis", "WriteProvisionedThroughputExceeded",
       "Sum", "count", (("StreamName", "kinesis_stream"),), warn=1),
    _m("kinesis_iterator_age", "Kinesis", "Consumer lag (oldest record)", "AWS/Kinesis", "GetRecords.IteratorAgeMilliseconds",
       "Maximum", "milliseconds", (("StreamName", "kinesis_stream"),), warn=300_000, crit=3_600_000),
    _m("firehose_success", "S3 archive", "Delivery success", "AWS/Firehose", "DeliveryToS3.Success", "Minimum", "ratio",
       (("DeliveryStreamName", "firehose_stream"),), warn=1, crit=0.99, lower_is_worse=True),
    _m("firehose_freshness", "S3 archive", "Oldest undelivered record", "AWS/Firehose", "DeliveryToS3.DataFreshness", "Maximum",
       "seconds", (("DeliveryStreamName", "firehose_stream"),), warn=900, crit=3600),
    _m("firehose_records", "S3 archive", "Records delivered (5 min)", "AWS/Firehose", "DeliveryToS3.Records", "Sum", "count",
       (("DeliveryStreamName", "firehose_stream"),)),
    _m("ai_queue_depth", "Queues", "AI queue: messages waiting", "AWS/SQS", "ApproximateNumberOfMessagesVisible", "Maximum",
       "count", (("QueueName", "ai_queue"),), warn=50, crit=200),
    _m("ai_queue_age", "Queues", "AI queue: oldest message", "AWS/SQS", "ApproximateAgeOfOldestMessage", "Maximum", "seconds",
       (("QueueName", "ai_queue"),), warn=900, crit=3600),
    _m("report_queue_age", "Queues", "Report scheduler queue: oldest message", "AWS/SQS", "ApproximateAgeOfOldestMessage",
       "Maximum", "seconds", (("QueueName", "report_queue"),), warn=1200, crit=3600),
    _m("host_cpu", "Host", "CPU", "AWS/EC2", "CPUUtilization", "Average", "percent", (("InstanceId", "ec2_instance_id"),),
       warn=80, crit=95),
    _m("host_memory", "Host", "Memory used", "SOC/Platform", "HostMemoryUsedPercent", "Maximum", "percent", warn=85, crit=95),
    _m("host_disk_root", "Host", "Root volume used", "SOC/Platform", "RootDiskUsedPercent", "Maximum", "percent", warn=80, crit=90),
    _m("host_disk_data", "Host", "Data volume used", "SOC/Platform", "DataDiskUsedPercent", "Maximum", "percent", warn=80, crit=90),
    _m("rds_cpu", "Database", "CPU", "AWS/RDS", "CPUUtilization", "Average", "percent",
       (("DBInstanceIdentifier", "rds_instance_id"),), warn=80, crit=95),
    _m("rds_free_storage", "Database", "Free storage", "AWS/RDS", "FreeStorageSpace", "Minimum", "bytes",
       (("DBInstanceIdentifier", "rds_instance_id"),)),
    _m("rds_connections", "Database", "Connections", "AWS/RDS", "DatabaseConnections", "Maximum", "count",
       (("DBInstanceIdentifier", "rds_instance_id"),)),
    _m("search_red", "Search", "Cluster status red", "AWS/ES", "ClusterStatus.red", "Maximum", "flag",
       (("DomainName", "opensearch_domain"), ("ClientId", "aws_account_id")), crit=1),
    _m("search_yellow", "Search", "Cluster status yellow", "AWS/ES", "ClusterStatus.yellow", "Maximum", "flag",
       (("DomainName", "opensearch_domain"), ("ClientId", "aws_account_id")), warn=1),
    _m("search_free_storage", "Search", "Free storage (lowest node)", "AWS/ES", "FreeStorageSpace", "Minimum", "megabytes",
       (("DomainName", "opensearch_domain"), ("ClientId", "aws_account_id"))),
    _m("api_available", "Application", "API reachable", "SOC/Platform", "ApiAvailable", "Minimum", "flag", crit=1, warn=1,
       lower_is_worse=True),
    _m("frontend_available", "Application", "Web interface reachable", "SOC/Platform", "FrontendAvailable", "Minimum", "flag",
       crit=1, warn=1, lower_is_worse=True),
    _m("auth_failures", "Application", "Sign-in failures (5 min)", "SOC/Platform", "AuthenticationFailures", "Sum", "count", warn=20),
    _m("ai_failures", "Application", "AI investigations failed (5 min)", "SOC/Platform", "AiInvestigationFailures", "Sum",
       "count", warn=1),
)


def _state(m: Metric, v: float | None) -> str:
    if v is None:
        return "no_data"
    if m.lower_is_worse:
        if m.crit is not None and v < m.crit:
            return "critical"
        if m.warn is not None and v < m.warn:
            return "warning"
    else:
        if m.crit is not None and v >= m.crit:
            return "critical"
        if m.warn is not None and v >= m.warn:
            return "warning"
    return "ok" if (m.warn is not None or m.crit is not None) else "info"


class CloudWatchMetrics:
    """One GetMetricData call for every configured metric; the answer is cached for a minute."""

    def __init__(self, client, resources: dict[str, str], cache_seconds: float = 60.0) -> None:
        self.cw, self.resources, self.cache_seconds = client, resources, cache_seconds
        self._lock = threading.Lock()
        self._cached: tuple[float, dict] | None = None

    def snapshot(self, now: datetime | None = None) -> dict:
        with self._lock:
            if self._cached and time.monotonic() - self._cached[0] < self.cache_seconds:
                return self._cached[1]
            snap = self._read(now or datetime.now(timezone.utc))
            self._cached = (time.monotonic(), snap)
            return snap

    def _read(self, now: datetime) -> dict:
        end = now.replace(second=0, microsecond=0)
        queries, active = [], {}
        for i, m in enumerate(METRICS):
            if all(self.resources.get(r) for r in m.needs):
                active[f"m{i}"] = m
                queries.append({"Id": f"m{i}", "ReturnData": True, "MetricStat": {
                    "Period": PERIOD, "Stat": m.stat, "Metric": {"Namespace": m.namespace, "MetricName": m.name, "Dimensions": [
                        {"Name": d, "Value": self.resources[r]} for d, r in m.dimensions]}}})
        results: dict[str, dict] = {}
        token = None
        while queries:
            kw = {"NextToken": token} if token else {}
            res = self.cw.get_metric_data(MetricDataQueries=queries, StartTime=end - WINDOW, EndTime=end,
                                          ScanBy="TimestampAscending", **kw)
            for r in res.get("MetricDataResults", []):
                slot = results.setdefault(r["Id"], {"t": [], "v": []})
                slot["t"] += r.get("Timestamps", []); slot["v"] += r.get("Values", [])
            token = res.get("NextToken")
            if not token:
                break
        out = []
        for i, m in enumerate(METRICS):
            item = {"key": m.key, "group": m.group, "label": m.label, "unit": m.unit, "warn": m.warn, "crit": m.crit,
                    "lower_is_worse": m.lower_is_worse, "value": None, "at": None, "series": []}
            if f"m{i}" not in active:
                item["state"] = "not_configured"
            else:
                r = results.get(f"m{i}", {"t": [], "v": []})
                item["series"] = [{"t": t.astimezone(timezone.utc).isoformat(), "v": v} for t, v in zip(r["t"], r["v"])]
                # A metric that stopped reporting 15 minutes ago is "no data", not its last good value.
                if r["t"] and end - r["t"][-1].astimezone(timezone.utc) <= timedelta(minutes=15):
                    item["value"], item["at"] = r["v"][-1], r["t"][-1].astimezone(timezone.utc).isoformat()
                item["state"] = _state(m, item["value"])
            out.append(item)
        return {"generated_at": now.isoformat(), "period_seconds": PERIOD, "metrics": out}
