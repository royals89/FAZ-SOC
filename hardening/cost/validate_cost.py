"""Cost validation: monthly cost of what the Terraform in this repository would create, at its
default sizes, priced with the AWS price list rows recorded in Milestone 0.

    python hardening/cost/validate_cost.py [--gb-per-day 60] [--event-bytes 700] [--gzip-ratio 6]
                                           [--endpoints 0] [--azs 2] [--json out.json] [--markdown out.md]

Rules this script follows:
  * Every unit price is read from docs/milestone-0/data/aws_prices_ap-south-1_2026-12-31.json by
    service and item name. A missing row stops the run; no price is typed in here.
  * Every size is read from the `default` of a variable in environments/prod/variables.tf, or
    counted in the Terraform and worker source. Nothing was deployed, so these are the sizes the
    code would create, not a bill.
  * Usage figures that only production can give (compression ratio, log volume, AI use) are
    inputs with the Milestone 0 values as defaults, and are named as assumptions in the output.
  * Lines that cannot be priced from recorded data are listed as NOT PRICED with the reason.

This is an estimate for comparison with Milestone 0. It is not a quote and not an approved budget.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRICES = ROOT / "docs/milestone-0/data/aws_prices_ap-south-1_2026-12-31.json"
TF = ROOT / "infrastructure/terraform"
HOURS = 730
sys.path[:0] = [str(ROOT / "collector"), str(ROOT / "collector" / "tests")]

# Milestone 0, section 3, "Expected" column (docs/milestone-0/09_Cost_Estimate.md).
M0_EXPECTED = {"EC2": 399, "EBS": 69, "Kinesis Data Streams": 182, "Firehose": 182, "S3": 52, "OpenSearch Service": 925,
               "RDS PostgreSQL": 376, "VPC interface endpoints": 287, "ALB": 23, "CloudWatch": 55,
               "KMS, Secrets Manager, ECR": 12, "SQS + SNS + EventBridge": 2, "Athena + Glue": 1, "Bedrock + AgentCore": 268}


class Prices:
    def __init__(self):
        self.rows = json.loads(PRICES.read_text())
        self.used = []

    def get(self, service: str, item: str) -> float:
        hit = [r for r in self.rows if r["service"] == service and r["item"] == item]
        if len(hit) != 1 or hit[0]["price_usd"] is None:
            raise SystemExit(f"price row not found or ambiguous: {service} | {item}")
        self.used.append({"service": service, "item": item, "usd": hit[0]["price_usd"], "unit": hit[0]["unit"], "sku": hit[0]["sku"]})
        return float(hit[0]["price_usd"])


def tf_defaults() -> dict:
    text = (TF / "environments/prod/variables.tf").read_text()
    out = {}
    for m in re.finditer(r'variable "(\w+)" \{(.*?)\n\}', text, re.S):
        d = re.search(r"\n  default\s*=\s*([^\n]+)", m.group(2))
        if d:
            v = d.group(1).strip()
            out[m.group(1)] = json.loads(v) if re.fullmatch(r'-?\d+(\.\d+)?|true|false|null|"[^"]*"|\[\]', v) else v
    return out


def count(pattern: str, path: str) -> int:
    return len(re.findall(pattern, (ROOT / path).read_text(), re.M))


def set_names(path: str, start: str, end: str) -> set[str]:
    text = (ROOT / path).read_text()
    i = text.index(start)
    return set(re.findall(r'"(\w+)"', text[i:text.index(end, i)]))


def custom_metrics() -> dict:
    """Metric names each process publishes to CloudWatch, counted in the source."""
    det = "workers/soc_workers/detection/worker.py"
    idx = "workers/soc_workers/indexer/worker.py"
    ai = (ROOT / "ai/soc_ai/worker.py").read_text()
    col = (ROOT / "collector/soc_collector/publisher.py").read_text()
    health = (ROOT / "workers/soc_workers/health/worker.py").read_text()
    col_block = col[col.index("def _cloudwatch_loop"):col.index("last = {\"e\": m[")]
    return {
        "SOC/Collector": len(re.findall(r'^\s+\("([A-Z]\w+)",', col_block, re.M)),
        "SOC/Detection": len(set_names(det, "counters = {", "}")) + len(set_names(det, "metrics, counters, {", "}")),
        "SOC/Indexer": len(set_names(idx, "counters = {", "}")) + len(set_names(idx, "metrics, counters, {", "}")),
        "SOC/Reports": len(set_names("workers/soc_workers/reports/worker.py", '{"reports_completed", "reports_failed"', "}")),
        "SOC/AI": len(set(re.findall(r'"(ai_\w+)": 0', ai))) + len(set_names("ai/soc_ai/worker.py", "set(dispatcher.stats), {", "}")),
        "SOC/Platform": len(set(re.findall(r'"([A-Z][A-Za-z]+)"(?=: \(|, self\.|\] = )', health))),
    }


def envelope_ratio(event_bytes: int) -> float:
    """Bytes sent to Kinesis per byte of raw log, measured with the collector's own envelope code on SYNTHETIC events."""
    from fixtures import synthetic_fortigate as fx
    from soc_collector import envelope
    lines = [x.encode() for x in fx.generate(2000, pad_to=event_bytes)]
    return sum(len(envelope.build(x, "faz-1", "10.0.0.1", "FGT0000000000001")[1]) + 1 for x in lines) / sum(map(len, lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gb-per-day", type=float, default=60)
    ap.add_argument("--event-bytes", type=int, default=700, help="mean raw event size; sets the envelope overhead (UNVERIFIED until real logs are seen)")
    ap.add_argument("--gzip-ratio", type=float, default=6, help="Milestone 0 assumption A5 (UNVERIFIED)")
    ap.add_argument("--endpoints", type=int, default=None, help="interface endpoints; default = the Terraform default")
    ap.add_argument("--azs", type=int, default=2)
    ap.add_argument("--json")
    ap.add_argument("--markdown")
    a = ap.parse_args()
    p, v = Prices(), tf_defaults()
    lines, notes, not_priced = [], [], []

    def add(component, usd, how):
        lines.append({"component": component, "usd": round(usd, 2), "how": how})

    raw_gb = a.gb_per_day * 365 / 12
    ratio = envelope_ratio(a.event_bytes)
    env_gb = raw_gb * ratio

    it = v["instance_type"]
    add("EC2", p.get("EC2", f"{it} Linux shared on-demand") * HOURS, f"1 x {it}, on-demand, {HOURS} h")
    ebs = v["root_volume_gb"] + v["spool_volume_gb"] + v["appdata_volume_gb"]
    add("EBS", ebs * p.get("EBS", "gp3 storage"), f"{v['root_volume_gb']} + {v['spool_volume_gb']} + {v['appdata_volume_gb']} GB gp3; no snapshot schedule is defined")

    sh, ret = v["kinesis_shard_count"], v["kinesis_retention_hours"]
    kin = sh * HOURS * p.get("Kinesis Data Streams", "provisioned shard-hour")
    if ret > 24:
        kin += sh * HOURS * p.get("Kinesis Data Streams", "extended retention (24h-7d) per shard-hour")
    kin += env_gb * 1e9 / 25_000 * p.get("Kinesis Data Streams", "PUT payload units (25KB)")
    add("Kinesis Data Streams", kin, f"{sh} shards provisioned, {ret} h retention, {env_gb:,.0f} GB/month in aggregated records")

    fh_hi = env_gb * p.get("Firehose", "ingestion, Kinesis Data Streams source (no-rounding SKU)")
    fh_lo = env_gb * p.get("Firehose", "ingestion, Kinesis Data Streams source, first 500 TB (5KB-rounded SKU)")
    add("Firehose", fh_hi, f"{env_gb:,.0f} GB/month at the higher of the two recorded rates (which one applies is UNVERIFIED; the lower gives ${fh_lo:,.0f})")

    days = v["raw_archive_retention_days"]
    s3_gb = a.gb_per_day * ratio * days / a.gzip_ratio
    add("S3", s3_gb * p.get("S3", "Standard storage, first 50 TB"),
        f"raw archive only, {days} days, {s3_gb:,.0f} GB at gzip {a.gzip_ratio:g}:1 (assumption); no normalized copy is built")

    n, mn, vol = v["opensearch_data_instance_count"], v["opensearch_master_instance_count"], v["opensearch_volume_size_gb"]
    osd = n * HOURS * p.get("OpenSearch Service", f"{v['opensearch_data_instance_type']} on-demand")
    osd += mn * HOURS * p.get("OpenSearch Service", f"{v['opensearch_master_instance_type']} on-demand")
    osd += n * vol * p.get("OpenSearch Service", "gp3 storage")
    add("OpenSearch Service", osd, f"{n} x {v['opensearch_data_instance_type']}, {mn} x {v['opensearch_master_instance_type']} masters, {n} x {vol} GB gp3")

    az = "Multi-AZ" if v["db_multi_az"] else "Single-AZ"
    rds = HOURS * p.get("RDS PostgreSQL", f"{v['db_instance_class']} {az}") + v["db_allocated_storage_gb"] * p.get("RDS PostgreSQL", f"gp3 storage {az}")
    add("RDS PostgreSQL", rds, f"{v['db_instance_class']} {az}, {v['db_allocated_storage_gb']} GB gp3; backups within the free allocation assumed")

    eps = a.endpoints if a.endpoints is not None else len(v["interface_endpoint_services"] or [])
    add("VPC interface endpoints", eps * a.azs * HOURS * p.get("VPC", "interface endpoint per hour (per ENI/AZ)"),
        f"{eps} endpoints x {a.azs} AZ (Terraform default list is empty: the list is an open decision)")
    add("ALB", 0.0, "no load balancer is created; the reverse proxy runs on the host")

    alarms = count(r"^    [a-z0-9-]+ = \{$", "infrastructure/terraform/modules/monitoring/main.tf")
    cm = custom_metrics()
    cw = alarms * p.get("CloudWatch", "alarm, standard resolution") + sum(cm.values()) * p.get("CloudWatch", "custom metric, first 10,000")
    puts = (len(cm) + 2) * 60 * HOURS                       # one PutMetricData per process per minute; two namespaces need a second call
    cw += puts * p.get("CloudWatch", "API requests (PutMetricData etc.)")
    add("CloudWatch", cw, f"{alarms} alarms, {sum(cm.values())} custom metrics {cm}, about {puts:,} PutMetricData calls")
    not_priced += [
        "CloudWatch Logs (Firehose errors, OpenSearch logs, RDS Enhanced Monitoring at %s s): volume unknown before deployment; rate is $%s per GB ingested"
        % (v["db_enhanced_monitoring_interval"], p.get("CloudWatch", "Logs ingestion (Standard class, custom logs)")),
        "CloudWatch dashboard (1): no ap-south-1 row in the price file; the non-regional row is $3.00 per dashboard-month with the first 3 free",
        "ECR storage: image sizes are unknown until the images are built (Milestone 10); rate is $%s per GB-month" % p.get("ECR", "storage"),
        "KMS requests, S3 requests, SQS/SNS/Scheduler requests, Athena scans: usage-driven and small in Milestone 0; not re-derived",
        "CloudTrail, GuardDuty, Security Hub, AWS Config: account-level, not created by this Terraform",
    ]
    main_tf = (TF / "environments/prod/main.tf").read_text()
    kms_block = main_tf[main_tf.index('module "kms"'):]
    keys = len(re.findall(r"^    \w+\s*= \{ description", kms_block[:kms_block.index("\n}\n")], re.M))
    managed_secret = "manage_master_user_password" in (TF / "modules/rds/main.tf").read_text()
    add("KMS, Secrets Manager, ECR", keys * p.get("KMS", "customer managed key per month") + (p.get("Secrets Manager", "per secret per month") if managed_secret else 0),
        f"{keys} customer managed key(s)" + (", 1 RDS-managed secret" if managed_secret else ", no Secrets Manager secret in Terraform"))
    add("SQS + SNS + EventBridge", M0_EXPECTED["SQS + SNS + EventBridge"], "carried from Milestone 0 (usage-driven, not re-derived)")
    add("Athena + Glue", M0_EXPECTED["Athena + Glue"], "carried from Milestone 0 (usage-driven, not re-derived)")
    add("Bedrock + AgentCore", M0_EXPECTED["Bedrock + AgentCore"], "carried from Milestone 0 assumptions A10-A13; the model is still an open decision")

    total = sum(x["usd"] for x in lines)
    m0_total = sum(M0_EXPECTED.values())
    for x in lines:
        x["milestone_0_expected"] = M0_EXPECTED[x["component"]]
        x["difference"] = round(x["usd"] - x["milestone_0_expected"], 2)
    shard_mib = sh
    avg_mib = env_gb * 1e9 / (365 / 12 * 86400) / 1048576
    out = {
        "status": "ESTIMATE from code defaults and recorded list prices. Nothing is deployed. Not an approved budget.",
        "inputs": {"raw_gb_per_day": a.gb_per_day, "mean_event_bytes": a.event_bytes, "envelope_bytes_per_raw_byte": round(ratio, 3),
                   "gzip_ratio": a.gzip_ratio, "interface_endpoints": eps, "azs": a.azs, "hours_per_month": HOURS},
        "lines": lines, "total_usd_per_month": round(total, 2), "milestone_0_expected_total": m0_total,
        "difference_usd": round(total - m0_total, 2), "difference_percent": round((total - m0_total) / m0_total * 100, 1),
        "cost_per_raw_gb": round(total / raw_gb, 2),
        "kinesis_headroom": {"average_write_mib_s": round(avg_mib, 2), "provisioned_write_limit_mib_s": shard_mib,
                             "limit_over_average": round(shard_mib / avg_mib, 1)},
        "not_priced": not_priced, "prices_used": p.used,
    }
    md = ["| Component | As built (USD/month) | Milestone 0 expected | Difference | Basis |", "|---|---:|---:|---:|---|"]
    for x in lines:
        md.append(f"| {x['component']} | {x['usd']:,.0f} | {x['milestone_0_expected']:,} | {x['difference']:+,.0f} | {x['how']} |")
    md.append(f"| **Total** | **{total:,.0f}** | **{m0_total:,}** | **{total - m0_total:+,.0f}** | |")
    text = "\n".join(md)
    print(text)
    print(json.dumps({k: out[k] for k in ("inputs", "total_usd_per_month", "difference_percent", "cost_per_raw_gb", "kinesis_headroom")}, indent=1))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2))
    if a.markdown:
        Path(a.markdown).write_text(text + "\n")


if __name__ == "__main__":
    main()
