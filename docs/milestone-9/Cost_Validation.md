# Cost validation — Milestone 9

**This is an estimate, not a bill and not an approved budget.** Nothing is deployed, so there is no actual spend to validate against. What was validated: the sizes the Terraform in this repository would create, priced with the AWS list prices recorded in Milestone 0, compared with the Milestone 0 estimate. USD only.

Reproduce: `make cost-validate`. The script reads every size from Terraform defaults or counts it in the source, and every unit price from `docs/milestone-0/data/aws_prices_ap-south-1_2026-12-31.json`. It stops if a price row is missing. Full output with the price rows used: [`data/cost_as_built.json`](data/cost_as_built.json).

## 1. As built against Milestone 0 (expected case)

Inputs: 60 GB/day raw, 700-byte mean event (assumption), gzip 6:1 (assumption), 730 hours.

| Component | As built (USD/month) | Milestone 0 expected | Difference | Basis |
|---|---:|---:|---:|---|
| EC2 | 399 | 399 | -0 | 1 x r7i.2xlarge, on-demand, 730 h |
| EBS | 64 | 69 | -5 | 100 + 500 + 100 GB gp3; no snapshot schedule is defined |
| Kinesis Data Streams | 183 | 182 | +1 | 6 shards provisioned, 168 h retention, 2,505 GB/month in aggregated records |
| Firehose | 217 | 182 | +35 | 2,505 GB/month at the higher of the two recorded rates (which one applies is UNVERIFIED; the lower gives $85) |
| S3 | 31 | 52 | -21 | raw archive only, 90 days, 1,236 GB at gzip 6:1 (assumption); no normalized copy is built |
| OpenSearch Service | 925 | 925 | -0 | 3 x r7g.xlarge.search, 3 x m7g.large.search masters, 3 x 400 GB gp3 |
| RDS PostgreSQL | 376 | 376 | -0 | db.m7g.large Multi-AZ, 100 GB gp3; backups within the free allocation assumed |
| VPC interface endpoints | 0 | 287 | -287 | 0 endpoints x 2 AZ (Terraform default list is empty: the list is an open decision) |
| ALB | 0 | 23 | -23 | no load balancer is created; the reverse proxy runs on the host |
| CloudWatch | 29 | 55 | -26 | 30 alarms, 74 custom metrics {'SOC/Collector': 9, 'SOC/Detection': 22, 'SOC/Indexer': 10, 'SOC/Reports': 7, 'SOC/AI': 14, 'SOC/Platform': 12}, about 350,400 PutMetricData calls |
| KMS, Secrets Manager, ECR | 6 | 12 | -6 | 6 customer managed key(s), 1 RDS-managed secret |
| SQS + SNS + EventBridge | 2 | 2 | +0 | carried from Milestone 0 (usage-driven, not re-derived) |
| Athena + Glue | 1 | 1 | +0 | carried from Milestone 0 (usage-driven, not re-derived) |
| Bedrock + AgentCore | 268 | 268 | +0 | carried from Milestone 0 assumptions A10-A13; the model is still an open decision |
| **Total** | **2,500** | **2,833** | **-333** | |

Cost per GB of raw log: **$1.37** (Milestone 0: $1.55).

## 2. Why it differs

| Change | Effect per month | Note |
|---|---:|---|
| Interface endpoints: Terraform default list is empty | −287 | Not a saving yet. The list is an open decision that needs the discovery output. With the 14 endpoints assumed in Milestone 0 the line is +266 and the total is **$2,766** |
| No load balancer: the reverse proxy runs on the host | −23 | Design decision from Milestone 7 |
| S3: only the raw archive is stored; no normalized copy | −21 | Milestone 0 assumed two copies |
| CloudWatch: counted, not assumed | −26 | 30 alarms, 74 custom metrics, about 350,000 metric calls. Log ingestion not priced (section 4) |
| KMS, Secrets Manager, ECR | −6 | 6 keys and 1 secret counted. ECR storage not priced |
| Firehose: envelope overhead measured higher than assumed | +35 | Section 3 |
| EBS: no snapshot schedule defined | −5 | Also a backup gap |
| RDS Enhanced Monitoring (added this milestone) | not priced | Billed as CloudWatch Logs ingestion; volume unknown before deployment |

## 3. Finding: envelope overhead

Milestone 0 assumed the collector's envelope adds 15% to raw bytes (30% in the high case). Measured with the collector's own code on SYNTHETIC events, the envelope adds about 260 bytes per event, so the overhead depends on event size:

| Mean raw event | Bytes sent per raw byte | Kinesis + Firehose + S3 per month | Total per month | Kinesis limit ÷ average write |
|---:|---:|---:|---:|---:|
| 330 bytes | 1.79 | 506 | 2,576 | 5.1 |
| 700 bytes | 1.37 | 431 | 2,500 | 6.6 |
| 1,500 bytes | 1.17 | 394 | 2,464 | 7.7 |

Effect on money is small (about $110/month across the range). Effect on capacity matters more: it drives spool size (Performance report, section 3) and Kinesis headroom. Six shards hold the average rate 5 to 8 times over, but a 10× burst exceeds six shards in every case; the spool absorbs it and the publisher drains afterwards. The real mean event size from FortiAnalyzer 7.6.9 is **UNVERIFIED** (no sample logs).

## 4. Not priced

- CloudWatch Logs (Firehose errors, OpenSearch logs, RDS Enhanced Monitoring): volume unknown before deployment. Rate: $0.67 per GB ingested.
- CloudWatch dashboard (1): no ap-south-1 row in the price file; the non-regional row is $3.00 per dashboard-month, first 3 free.
- ECR storage: image sizes unknown until the images are built. Rate: $0.10 per GB-month.
- KMS, S3, SQS, SNS, Scheduler requests and Athena scans: usage-driven; the Milestone 0 figures ($2 and $1) are carried, not re-derived.
- Bedrock and AgentCore: the Milestone 0 figure ($268, assumptions A10–A13) is carried. The model is still an open decision.
- CloudTrail, GuardDuty, Security Hub, AWS Config: account-level, not created here.
- Load-test traffic in AWS, data transfer over Direct Connect, people.

## 5. Still unverified

| Item | Why it matters |
|---|---|
| Firehose ingestion rate ($0.034 or $0.0868 per GB) | $85 or $217 per month |
| Compression ratio of real logs (6:1 assumed) | S3 line; synthetic data compresses better than real logs will and was not used |
| Mean event size | Section 3 |
| OpenSearch sizing | Largest line (37%). Needs a load test in AWS |
| Number of interface endpoints | $0 to about $325 per month |
| AI investigations per month and model | $27 to $2,144 in the Milestone 0 range |
| Any actual AWS charge | Nothing is deployed |

## 6. Budget controls

Terraform defines an AWS Budget and notifications, created only when `monthly_budget_limit_usd` is set. It is `null`: no billing resource exists and none was created. The amount is an owner decision.
