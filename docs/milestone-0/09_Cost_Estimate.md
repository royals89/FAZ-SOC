# 09 — Detailed Cost Estimate (ap-south-1)

**This is an estimate, not an approved budget.** The earlier ₹2.5–3 lakh/month figure is not used as a target. No billing resources (budgets, alarms) were created.

## 1. Basis

- Unit prices: AWS Price List bulk API, ap-south-1 offer files published 2026-12-01 to 2026-12-30. 472 extracted rows with SKU, usage type and publication date are in [`data/aws_prices_ap-south-1_2026-12-31.json`](data/aws_prices_ap-south-1_2026-12-31.json). On-demand list prices, USD, excluding tax, support plan, Savings Plans/Reserved discounts and any enterprise discount.
- Volume: 60 GB/day = 1,825 GB/month. 730 hours/month.
- Excluded: Direct Connect (existing), FortiAnalyzer, people cost.
- Currency: USD only. Convert with your finance rate; no exchange rate was verified here.

## 2. Assumptions (all are sizing hypotheses until tested)

| # | Assumption | Low | Expected | High |
|---|---|---|---|---|
| A1 | Collector envelope overhead on raw bytes | 15% | 15% | 30% |
| A2 | Kinesis shards (provisioned) / retention | 4 / 24 h | 6 / 7 d | 10 / 7 d |
| A3 | Events aggregated per Kinesis record | yes | yes | no (700-byte events) |
| A4 | Firehose ingestion price | $0.034/GB | $0.0868/GB | $0.0868/GB |
| A5 | GZIP ratio of archived logs | 10:1 | 6:1 | 3:1 |
| A6 | S3 holds raw + normalized copies | 2x | 2x | 2x |
| A7 | OpenSearch data nodes / dedicated masters / gp3 | 3× r7g.large / none / 600 GB | 3× r7g.xlarge / 3× m7g.large / 1,200 GB | 3× r7g.2xlarge / 3× m7g.large / 2,400 GB |
| A8 | RDS | db.t4g.medium Single-AZ, 50 GB | db.m7g.large Multi-AZ, 100 GB | same, 200 GB + 100 GB backup |
| A9 | Interface endpoints × 2 AZ | 8 | 14 | 17 |
| A10 | AI investigations / month | 300 | 1,500 | 6,000 |
| A11 | Tokens per investigation (input / output) | 60k / 4k | 60k / 4k | 120k / 8k |
| A12 | Model | Haiku 4.5 in-region | Sonnet 5 in-region | Sonnet 5 in-region |
| A13 | AgentCore Runtime per investigation | 120 s, 0.5 vCPU avg, 1 GB (`-v2` SKUs) | same | 240 s |

A4: the price file contains two Firehose ingestion schemes for a Kinesis source ($0.034 tiered and $0.0868 "no-rounding"); which one a new stream is billed on is **UNVERIFIED**, so the expected case uses the higher one.

## 3. Monthly estimate (USD)

| Component | Low | Expected | High |
|---|---|---|---|
| EC2 r7i.2xlarge (1×, on-demand) | 399 | 399 | 399 |
| EBS gp3 (700 / 700 / 1,000 GB) + snapshots | 64 | 69 | 106 |
| Kinesis Data Streams | 53 | 182 | 350 |
| Firehose ingestion | 71 | 182 | 206 |
| S3 raw + normalized, 90 days | 31 | 52 | 103 |
| OpenSearch Service | 357 | 925 | 1,637 |
| RDS PostgreSQL | 68 | 376 | 412 |
| VPC interface endpoints + data | 173 | 287 | 344 |
| ALB (internal) | 20 | 23 | 35 |
| CloudWatch (logs, metrics, alarms) | 24 | 55 | 168 |
| KMS, Secrets Manager, ECR | 10 | 12 | 18 |
| SQS + SNS + EventBridge | 1 | 2 | 10 |
| Athena + Glue | 0 | 1 | 10 |
| Bedrock model + AgentCore Runtime | 27 | 268 | 2,144 |
| **Total per month** | **1,298** | **2,832** | **5,942** |
| **Total per year** | **15,579** | **33,982** | **71,301** |

Not included in the totals:

| Item | Why | Unit prices for reference |
|---|---|---|
| CloudTrail, GuardDuty, Security Hub, AWS Config | Account-level; may already be enabled organisation-wide. Incremental cost depends on account activity that has not been observed | CloudTrail data events $0.10 / 100k; GuardDuty flow/DNS logs $1.10/GB (first 500 GB); Config $0.003 per configuration item; Security Hub $0.001 per check |
| CloudWatch dashboards | No Mumbai SKU; global SKU is $3.00 per dashboard-month, first 3 free | — |
| Data transfer | Inbound over DX is not charged by AWS; UI traffic back over DX is small and billed at the DX rate (excluded) | — |
| NAT gateway | Design is private-only with endpoints. If a NAT is needed (e.g. OIDC IdP on the internet): $0.056/h + $0.056/GB | — |

## 4. Derived figures (expected case)

| Metric | Value |
|---|---|
| Cost per GB ingested (all-in) | $1.55 |
| Cost per GB ingested (excluding AI) | $1.40 |
| Cost per AI investigation — Sonnet 5 in-region | $0.18 |
| Cost per AI investigation — Haiku 4.5 in-region | $0.09 |
| S3 steady-state storage after 90 days (raw + normalized, 6:1) | ~2,070 GB → $52/month |
| S3 upper bound if logs did not compress at all (raw only, 5,400 GB) | $135/month |

## 5. Main cost drivers

1. **OpenSearch** (33% of expected) — driven by 7-day retention × replica count × fields indexed. The biggest lever is the index mapping (index only searchable fields) and measured bytes-per-event.
2. **EC2** (14%) — a 1-year Savings Plan would cut this, but only after sizing is proven.
3. **RDS Multi-AZ** (13%) — Single-AZ for the POC saves about $190/month at the cost of availability.
4. **VPC endpoints** (10%) — fixed per endpoint per AZ; reuse existing endpoints if discovery finds them.
5. **Kinesis + Firehose** (13%) — shard count, retention above 24 h, and the unresolved Firehose rate.
6. **Bedrock** — linear in investigation count and context size; the high case is dominated by it. Controlled by the SQS concurrency gate, a daily cap, and investigating only incidents above a severity threshold.

## 6. One-time implementation assumptions

| Item | Assumption |
|---|---|
| Load-test traffic (1×/5×/10×, 5-day spool recovery) | Runs through the same pipeline; roughly one extra week of ingestion-priced services if done in AWS. Not estimated in USD until the test plan is fixed |
| Initial ECR images, Terraform state bucket | < $5 |
| TLS certificate for the collector | Private CA or existing enterprise PKI — cost depends on choice (AWS Private CA is a significant fixed monthly fee; not assumed) |

## 7. What would change this estimate

- Measured average event size and compression ratio (A1, A3, A5).
- Whether the security baseline and some endpoints already exist.
- OpenSearch load-test results (A7).
- Firehose billing scheme (A4).
- AI investigation policy (A10–A12).

## 8. Budgets and alerts (proposal only — nothing created)

Proposed for approval in Milestone 8: one AWS Budget on the project cost-allocation tag at the approved monthly figure with 50/80/100% actual and 100% forecast notifications to the SNS operations topic, plus a Cost Anomaly Detection monitor on the same tag.
