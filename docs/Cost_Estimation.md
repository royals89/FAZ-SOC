# Cost estimation

**Status: nothing is deployed.** There is no AWS spend to report. Every figure here is an **estimate** built from Terraform defaults and recorded list prices. It is not a bill and **not an approved budget**. No billing resource (budget, alarm, anomaly monitor) was created.

Sources, in order of authority:

| Source | What it holds |
|---|---|
| [`milestone-9/Cost_Validation.md`](milestone-9/Cost_Validation.md) | As-built estimate: what the Terraform in this repository would create |
| [`milestone-9/data/cost_as_built.json`](milestone-9/data/cost_as_built.json) | The same result with unrounded figures and every price row used |
| [`milestone-0/09_Cost_Estimate.md`](milestone-0/09_Cost_Estimate.md) | First estimate with low, expected and high cases and all assumptions |
| `hardening/cost/validate_cost.py` | Script that produced the as-built figures |

Every number in this document is copied from those sources. Nothing was re-priced here.

## 1. Where the prices come from

| Point | Fact |
|---|---|
| Price source | AWS Price List bulk offer files for ap-south-1, published 2026-12-01 to 2026-12-30, recorded in Milestone 0 in `docs/milestone-0/data/aws_prices_ap-south-1_2026-12-31.json` |
| Live prices | **Not fetched live for the as-built estimate.** The script reads the recorded file only and makes no network call. Prices have not been refreshed since Milestone 0 |
| Price type | On-demand list prices in USD |
| Not applied | Tax, support plan, Savings Plans, Reserved Instances, any enterprise discount |
| Currency | USD only. No exchange rate was verified. Convert with the finance rate |
| Actual AWS charges | None. UNVERIFIED until something is deployed |

Reproduce the as-built estimate (local, no AWS access):

```bash
make cost-validate
```

The script stops if a price row is missing. It never substitutes a guess.

## 2. Assumptions

| Assumption | Value | Status |
|---|---|---|
| Raw log volume | 60 GB/day = 1,825 GB/month | Project baseline |
| Hours per month | 730 | Convention |
| Mean event size | 700 bytes | Assumption. Real size UNVERIFIED (no FortiAnalyzer 7.6.9 sample logs) |
| Bytes sent per raw byte (collector envelope) | 1.37 at 700 bytes | Measured on SYNTHETIC events |
| Volume sent to Kinesis and Firehose | 2,505 GB/month in aggregated records | Derived from the two rows above |
| Compression of archived logs | gzip 6:1 | Assumption. UNVERIFIED on real logs |
| Raw archive retention | 90 days, raw copy only | Terraform default |
| Kinesis | 6 provisioned shards, 168 h retention | Terraform default; a sizing hypothesis |
| Availability Zones for endpoints | 2 | Script default |
| Interface endpoints | 0 | Terraform default list is empty: an open decision |
| AI investigations | Milestone 0 assumptions A10–A13 (1,500 per month in the expected case) | Carried, not re-derived. The model is an open decision |

All assumptions for the low and high cases: [`milestone-0/09_Cost_Estimate.md`](milestone-0/09_Cost_Estimate.md) section 2.

## 3. As-built monthly estimate (USD)

Expected case. "Milestone 0 expected" is the first estimate for comparison.

| Component | As built (USD/month) | Milestone 0 expected | Difference | Basis |
|---|---:|---:|---:|---|
| EC2 | 399 | 399 | -0 | 1 x r7i.2xlarge, on-demand, 730 h |
| EBS | 64 | 69 | -5 | 100 + 500 + 100 GB gp3; no snapshot schedule is defined |
| Kinesis Data Streams | 183 | 182 | +1 | 6 shards provisioned, 168 h retention, 2,505 GB/month in aggregated records |
| Firehose | 217 | 182 | +35 | 2,505 GB/month at the higher of the two recorded rates (which one applies is UNVERIFIED; the lower gives $85) |
| S3 | 31 | 52 | -21 | Raw archive only, 90 days, 1,236 GB at gzip 6:1 (assumption); no normalized copy is built |
| OpenSearch Service | 925 | 925 | -0 | 3 x r7g.xlarge.search, 3 x m7g.large.search masters, 3 x 400 GB gp3 |
| RDS PostgreSQL | 376 | 376 | -0 | db.m7g.large Multi-AZ, 100 GB gp3; backups within the free allocation assumed |
| VPC interface endpoints | 0 | 287 | -287 | 0 endpoints x 2 AZ (Terraform default list is empty) |
| ALB | 0 | 23 | -23 | No load balancer is created; the reverse proxy runs on the host |
| CloudWatch | 29 | 55 | -26 | 30 alarms, 74 custom metrics, about 350,400 PutMetricData calls |
| KMS, Secrets Manager, ECR | 8 | 12 | -4 | 8 customer managed keys, 1 RDS-managed secret |
| SQS + SNS + EventBridge | 2 | 2 | +0 | Carried from Milestone 0 (usage-driven, not re-derived) |
| Athena + Glue | 1 | 1 | +0 | Carried from Milestone 0 (usage-driven, not re-derived) |
| Bedrock + AgentCore | 268 | 268 | +0 | Carried from Milestone 0 assumptions A10–A13; the model is still an open decision |
| **Total** | **2,502** | **2,833** | **-331** | |

Cost per GB of raw log: **$1.37** as built (Milestone 0: $1.55).

The unrounded total in `cost_as_built.json` is 2,502.16. The Milestone 0 document gives its expected total as 2,832; the validation document uses 2,833. The one-dollar difference is rounding between the two sources.

The zero on the interface endpoint line is **not a saving**. It means the endpoint list has not been decided. See section 5.

### Milestone 0 range

| Case | Per month (USD) | Per year (USD) |
|---|---:|---:|
| Low | 1,298 | 15,579 |
| Expected | 2,832 | 33,982 |
| High | 5,942 | 71,301 |

The high case is dominated by AI usage (2,144 of 5,942). Per-component low and high figures: [`milestone-0/09_Cost_Estimate.md`](milestone-0/09_Cost_Estimate.md) section 3.

## 4. What is excluded

| Item | Why |
|---|---|
| AI model usage as a firm figure | **No model has been chosen.** The $268 line is a carried placeholder from Milestone 0 assumptions, not a priced decision. Milestone 0 gives a range of $27 to $2,144 per month for this line |
| Data transfer over Direct Connect | Excluded. Milestone 0 states inbound over Direct Connect is not charged by AWS and that return UI traffic is small |
| Direct Connect itself, FortiAnalyzer, people | Existing or outside the scope |
| Support plan, taxes, discounts | List prices only |
| CloudWatch Logs ingestion (Firehose errors, OpenSearch logs, RDS Enhanced Monitoring) | Volume unknown before deployment. Recorded rate: $0.67 per GB ingested |
| CloudWatch dashboard (1) | No ap-south-1 row in the price file. The non-regional row is $3.00 per dashboard-month, first 3 free |
| ECR storage | Image sizes unknown until images are built. Recorded rate: $0.10 per GB-month |
| KMS, S3, SQS, SNS and Scheduler requests; Athena scans | Usage-driven. The Milestone 0 figures ($2 and $1) are carried |
| CloudTrail, GuardDuty, Security Hub, AWS Config | Account-level. Not created by this Terraform |
| NAT gateway | Not in the design. Milestone 0 records $0.056/h + $0.056/GB if one is ever needed |
| Load-test traffic in AWS | Not estimated until the test plan is fixed |
| Collector TLS certificate | Depends on the choice of certificate authority; not assumed |
| EBS snapshots | No snapshot schedule is defined (also a backup gap, see [`Backup_Recovery.md`](Backup_Recovery.md)) |

## 5. Sensitivity

### Interface endpoints

| Case | Endpoint line (USD/month) | Total (USD/month) |
|---|---:|---:|
| As built: empty list | 0 | 2,502 |
| The 14 endpoints assumed in Milestone 0 | 266 | 2,768 |
| Range stated in the validation | 0 to about 325 | — |

The list depends on which endpoints already exist in the VPC. That needs the read-only discovery output. Open decision.

### Event size

The collector adds about 260 bytes of envelope per event. Measured on SYNTHETIC events.

| Mean raw event | Bytes sent per raw byte | Kinesis + Firehose + S3 per month | Total per month | Kinesis limit ÷ average write |
|---:|---:|---:|---:|---:|
| 330 bytes | 1.79 | 506 | 2,577 | 5.1 |
| 700 bytes | 1.37 | 431 | 2,502 | 6.6 |
| 1,500 bytes | 1.17 | 394 | 2,466 | 7.7 |

The effect on money is small: about $110 per month across the range. The effect on capacity matters more. It drives spool size and Kinesis headroom ([`Collector_Configuration.md`](Collector_Configuration.md) section 5). A 10× burst exceeds six shards in every case; the spool absorbs it.

### Other items that move the total

| Item | Effect | Status |
|---|---|---|
| Firehose ingestion rate ($0.034 or $0.0868 per GB) | $85 or $217 per month | UNVERIFIED which one applies |
| Compression ratio of real logs | Changes the S3 line. Milestone 0 gives $135 per month as the raw-only upper bound if logs did not compress at all | UNVERIFIED |
| OpenSearch sizing | Largest line: 37% of the as-built total | Needs a load test in AWS. NOT PERFORMED |
| RDS Single-AZ instead of Multi-AZ | Milestone 0: saves about $190 per month, at the cost of availability | Owner decision |
| AI investigations per month and model | $27 to $2,144 in the Milestone 0 range | Open decision |

## 6. Budget

| Point | Fact |
|---|---|
| Approved budget | **None.** No amount has been approved |
| Earlier rough figure | INR 2.5–3 lakh per month was mentioned early in the project. It is **not** an approved budget and is not used as a target |
| Terraform | `monthly_budget_limit_usd` defaults to `null` (`infrastructure/terraform/environments/prod/variables.tf`). With `null`, no AWS Budget is created |
| Notifications | `budget_notification_emails` is empty by default. Terraform would notify at 80% and 100% actual and 100% forecast |
| Billing resources created | None. NOT APPLIED |
| Cost Anomaly Detection | Proposed in Milestone 0. NOT IMPLEMENTED in Terraform |

The budget amount is an owner decision. Set `monthly_budget_limit_usd` only after the amount is approved.

## 7. What must happen before these figures can be trusted

| # | Action | Status |
|---|---|---|
| 1 | Measure the real mean event size and compression ratio from FortiAnalyzer 7.6.9 logs | NOT PERFORMED |
| 2 | Decide the interface endpoint list from the discovery output | Open decision |
| 3 | Confirm which Firehose ingestion rate applies | UNVERIFIED |
| 4 | Load-test OpenSearch sizing in AWS | NOT PERFORMED |
| 5 | Choose the AI model and the investigation policy | Open decision |
| 6 | Refresh the recorded prices before approval | NOT PERFORMED |
| 7 | Approve a budget amount | Open decision |
| 8 | Compare with the first real AWS bill | NOT PERFORMED |
