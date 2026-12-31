# 04 — AWS Service Availability Report (ap-south-1)

## Evidence basis — read this first

| Evidence | What it supports | Level |
|---|---|---|
| AWS Price List bulk API, ap-south-1 offer files (published 2026-12-01 … 2026-12-30), read directly | A SKU priced for Mumbai exists | **PRICED-IN-MUMBAI** — strong evidence the service/instance is offered in the region; does not prove per-AZ or per-account availability |
| Search-result summaries of official AWS / Fluent Bit / Strands pages | Limits, behaviours, API shapes | **PARTIAL** — the pages themselves could not be opened from the build session (docs.aws.amazon.com, aws.amazon.com and docs.fluentbit.io are outside its network allowlist) |
| Nothing found / third-party only / sources conflict | — | **UNVERIFIED** |

**No item below is account-verified.** The read-only discovery script (doc 01) closes most gaps: instance offerings per AZ, OpenSearch versions, RDS versions, Bedrock models/profiles, quotas.

## 1. Service availability summary

| Service | Mumbai | Level | Note |
|---|---|---|---|
| EC2 r7i.2xlarge | Yes | PRICED-IN-MUMBAI ($0.546/h) | Per-AZ availability UNVERIFIED → `r7i_offerings.json` |
| Ubuntu 24.04 AMI via SSM parameter `/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id` | Path documented by Canonical | PARTIAL | Resolution in ap-south-1 → `ubuntu_2404_ami.json` |
| Kinesis Data Streams (provisioned + on-demand) | Yes | PRICED-IN-MUMBAI | |
| Amazon Data Firehose | Yes | PRICED-IN-MUMBAI | |
| S3 | Yes | PRICED-IN-MUMBAI | |
| OpenSearch Service — r7g, r8g, m7g, or1, or2 `.search` | Yes | PRICED-IN-MUMBAI | Latest engine reported as OpenSearch 3.9 (PARTIAL) → `opensearch_versions.json` |
| OpenSearch Ingestion (OSIS) | Yes | PRICED-IN-MUMBAI (OCU-hour SKU) | Kinesis source support in Mumbai UNVERIFIED |
| RDS PostgreSQL — db.m7g, db.m8g, db.t4g | Yes | PRICED-IN-MUMBAI | Version/class pairing UNVERIFIED (see §6) |
| SQS, SNS, EventBridge (+ Scheduler) | Yes | PRICED-IN-MUMBAI | |
| Athena, Glue | Yes | PRICED-IN-MUMBAI | |
| CloudWatch, KMS, Secrets Manager, ECR, ALB | Yes | PRICED-IN-MUMBAI | |
| CloudTrail, GuardDuty, Config, Security Hub | Yes | PRICED-IN-MUMBAI | May already be enabled organisation-wide |
| Bedrock (Claude, Nova models) | Yes | PRICED-IN-MUMBAI | Detail in doc 05 |
| Bedrock AgentCore Runtime, Gateway, Memory, Browser, Code Interpreter, Policy, Evaluations SKUs | Yes | PRICED-IN-MUMBAI | Official regions page reportedly says Policy and Evaluations are **not** supported in Mumbai (PARTIAL) — conflict; neither is needed by this design |

## 2. Kinesis Data Streams limits

| Fact | Level |
|---|---|
| PutRecords: up to 500 records per call; response carries `FailedRecordCount` and a per-record `ErrorCode` (`ProvisionedThroughputExceededException` / `InternalFailure`); a failed record does not stop later records, so in-call ordering is not guaranteed | PARTIAL |
| Max record size raised from 1 MiB to 10 MiB (Oct 2025), opt-in per stream; PutRecords request cap 10 MiB | PARTIAL |
| Per-shard write 1 MB/s | PARTIAL (one page reportedly conflicts) — design on 1 MB/s |
| Per-shard write 1,000 records/s; 5 GetRecords calls/s | UNVERIFIED (not seen) — design assumes them as the conservative values |
| Per-shard read 2 MB/s (shared consumers) | PARTIAL |
| Retention default 24 h, max 8,760 h | PARTIAL |
| Default shard quota for ap-south-1 | UNVERIFIED → `kinesis_limits.json` |

Design decisions that follow: the publisher inspects every per-record result and re-queues only failed records; the default 1 MiB record limit is kept (no opt-in needed); consumers are idempotent on `event_id`.

## 3. Firehose (Kinesis source → S3)

| Fact | Level |
|---|---|
| Buffering hints 1–128 MB / 0–900 s (defaults 5 MB / 300 s) | PARTIAL |
| Compression GZIP, Snappy, Zip, Hadoop-Snappy or none | PARTIAL |
| Prefix namespaces `!{timestamp:…}` and `!{firehose:…}`; timestamp = approximate arrival time of the oldest record in the object; UTC by default | PARTIAL |
| Error prefix supports `!{firehose:error-output-type}` | PARTIAL |
| Records are concatenated with **no delimiter** unless a newline delimiter is configured | PARTIAL |
| Whether the delimiter option needs dynamic partitioning | UNVERIFIED |

Design decision: the collector emits newline-terminated NDJSON inside each Kinesis record, so correct S3 framing does not depend on any Firehose delimiter feature. The partition prefix uses Firehose arrival time (UTC), which is *not* event time — Athena queries filter on the partition **and** the event timestamp.

## 4. Collector evaluation — Fluent Bit

Requirement: never acknowledge before durable on disk; never silently drop; stable-identity partition key; per-record retry.

| Requirement | Fluent Bit (current stable reported as 5.2.x) | Level |
|---|---|---|
| Stable partition key per firewall | `kinesis_streams` output "will always use a random partition key" | PARTIAL |
| Per-record retry on partial failure | Whole chunk is retried → duplicates | PARTIAL |
| No silent drop at disk limit | At `storage.total_limit_size` the oldest chunk is discarded | PARTIAL |
| No drop after retries | Discarded when retries exhausted unless `Retry_Limit no_limits`; `storage.keep.rejected` exists | PARTIAL |
| Backpressure to the sender | Docs warn pausing TCP inputs "will almost certainly lead to log loss"; open GitHub issues report silent loss on syslog TCP at limits | PARTIAL |
| fsync before reading more from the socket | No statement found | UNVERIFIED |
| Syslog TCP, octet-counting + newline framing, source address key, raw message key, TLS/mTLS on inputs | Supported | PARTIAL |

| Option | Pros | Cons |
|---|---|---|
| A. Fluent Bit only | Mature, low CPU, no custom code | Random partition key; chunk-level retry; documented drop-oldest and TCP-pause loss — fails three stated requirements |
| B. Fluent Bit as receiver + custom publisher | Reuses input/TLS code | Two buffers with different semantics; the weak point (input-side backpressure) remains |
| C. Purpose-built collector (Python asyncio receiver → fsync'd segmented write-ahead spool → separate Kinesis publisher process) | Meets every stated requirement by construction; spool format doubles as the replay source; testable failure semantics | Custom code to maintain; throughput must be proven by load test (target ≥ 10x burst ≈ 7 MB/s) |
| D. Vector | Disk buffers, Kinesis sink | Not evaluated in this milestone — UNVERIFIED |

**Pick: C.** Fluent Bit was evaluated first as required and is rejected as the sole collector on the documented evidence above. If Milestone 2 load tests show Python cannot sustain the 10x burst, the receiver hot path is the part to replace; the spool format and publisher stay.

Note on "acknowledge": plain TCP syslog has no application-level acknowledgement. The enforceable guarantee is that the collector reads from a connection only as fast as it can fsync to the spool, so pressure propagates to the FAZ through TCP flow control and the FAZ's own forwarding buffer takes over (doc 03 §4).

## 5. OpenSearch Service

| Fact | Level |
|---|---|
| Fine-grained access control cannot be disabled once enabled; common pattern is VPC + FGAC + IAM master user | PARTIAL |
| ISM supports `min_index_age` transitions and a `delete` action via `ism_template` | PARTIAL |
| OR1/OR2 need Graviton dedicated masters | PARTIAL |
| Per-instance maximum EBS size | UNVERIFIED → check before fixing node size |

## 6. RDS PostgreSQL

| Fact | Level |
|---|---|
| Majors 14–18 supported | PARTIAL |
| PostgreSQL 18 may not be offered on db.m7g / db.m8g / db.t4g | UNVERIFIED (third-party) |

Decision: plan on **PostgreSQL 17** on Graviton until `rds describe-orderable-db-instance-options` is run in the account (not in the current discovery script's output for classes — added as a prerequisite).

## 7. VPC endpoints

Service names seen on AWS pages (PARTIAL): `kinesis-streams`, `kinesis-firehose`, `athena`, `events`, `monitoring`, `ecr.api`, `ecr.dkr`, `bedrock-agentcore`. Not retrieved but long-standing (UNVERIFIED in this review): `sqs`, `sns`, `secretsmanager`, `kms`, `logs`, `sts`, `glue`, `ssm`, `ssmmessages`, `ec2messages`, `bedrock-runtime`, S3 gateway.

Availability of each in ap-south-1 is UNVERIFIED — AWS does not publish per-region tables. Confirm with the read-only call `aws ec2 describe-vpc-endpoint-services --region ap-south-1` (covered by the `ec2:Describe*` permission; to be added to the discovery run).

## 8. Direct Connect encryption

| Fact | Level |
|---|---|
| "AWS Direct Connect does not encrypt your traffic that is in transit by default." | PARTIAL |
| MACsec: dedicated connections/LAGs only, not hosted; protects only the hop to AWS | PARTIAL |
| IPsec: Site-to-Site VPN over DX (public VIF) or Private IP VPN to a Transit Gateway (transit VIF) | PARTIAL |

Design position: application-layer TLS from FAZ to the collector is the primary control because it is end-to-end and needs no network change. MACsec/IPsec are fallbacks if FAZ TLS proves unusable (doc 03 item 3).

## 9. Athena

Partition projection (`projection.enabled`, `date`/`integer` types, `storage.location.template`) and a per-query data-scanned limit per workgroup that cancels the query are documented (PARTIAL). API field name for the limit is UNVERIFIED and will be taken from the Terraform provider schema in Milestone 3.

## Sources

Price files: `https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/<OfferCode>/current/ap-south-1/index.json` — extracted rows in [`data/aws_prices_ap-south-1_2026-12-31.json`](data/aws_prices_ap-south-1_2026-12-31.json).

Pages seen through search summaries only: AWS docs for Kinesis (`API_PutRecords`, service limits, large records), Firehose (buffering hints, S3 prefixes, object names), OpenSearch Service (FGAC, ISM, supported instance types, limits), Direct Connect (encryption in transit, MACsec), Athena (partition projection, workgroup limits), PrivateLink supported services; Fluent Bit manual (Kinesis output, syslog input, buffering and storage, backpressure, scheduling and retries) and GitHub issues fluent/fluent-bit #8455, #9115, #8723.
