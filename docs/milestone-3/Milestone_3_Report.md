# Milestone 3 — Streaming and archive: report

Date: 2026-12-31 · Branch: `claude/milestone-3-streaming`

**Nothing was applied. No AWS resource was created or changed. No `terraform plan` was run against the real account (no AWS access in the authoring session). All tests are offline: a mocked Terraform provider, moto emulations of Kinesis and S3, and a simulated Firehose.**

## 1. Implementation summary

| Part | Location | What it defines |
|---|---|---|
| Event stream | `infrastructure/terraform/modules/kinesis` | `soc-fortigate-events-prod`, KMS encryption, 6 shards, 7-day retention (all variables) |
| Delivery | `modules/firehose` | Kinesis source → S3, GZIP, hourly UTC prefixes, error prefix, delivery log group, its own least-privilege role |
| Buckets | `modules/s3` | Raw archive (versioned, 90-day expiry, object deletion denied by policy), Athena results (30 days), S3 access logs |
| Query layer | `modules/glue-athena` | Glue database `soc_prod`, table `raw_events` with partition projection, Athena workgroup with enforced 10 GiB per-query scan limit and KMS-encrypted results |
| Endpoints | `modules/vpc-endpoints` | Interface endpoints and S3 gateway endpoint — **creates nothing by default** (see section 6) |
| Wiring | `environments/prod/{main,variables,outputs}.tf` | The five modules, 14 new variables, 7 new outputs |
| Archive tools | `pipeline/soc_pipeline/` | `archive.py` (reader), `verify.py` (counts, duplicates, integrity, completeness), `testsend.py` (labelled synthetic test events + SHA-256 manifest) |

Archive layout:

```
s3://soc-prod-raw-archive-<account>/raw/source=fortianalyzer/year=YYYY/month=MM/day=DD/hour=HH/<object>.ndjson.gz
s3://soc-prod-raw-archive-<account>/errors/raw/<error-type>/year=.../   (records Firehose could not deliver)
```

No transformation step is needed: each Kinesis record written by the publisher is a set of complete NDJSON lines ending in a newline, and Firehose concatenates record payloads.

### Scope decision

The Milestone 0 plan listed OpenSearch under Milestone 3. It is **NOT IMPLEMENTED** here: this milestone was started as "streaming and archive", and the OpenSearch domain is the largest single cost item and is fed only by the detection worker (Milestone 5). It should be built with its consumer. Say if you want it pulled forward.

## 2. Files created / modified

Created: `infrastructure/terraform/modules/{kinesis,firehose,s3,glue-athena,vpc-endpoints}/`, `environments/prod/tests/streaming.tftest.hcl`, `pipeline/` (package, tests, `pyproject.toml`), `docs/milestone-3/`.

Modified: `environments/prod/{main,variables,outputs}.tf`, `docker-compose.yml` (endpoint URL settings for the publisher), `Makefile`, `README.md`.

## 3. Tests performed and results

| Check | Result |
|---|---|
| `terraform fmt -recursive -check` | PASS |
| `terraform validate` (prod, AWS provider 6.75.0) | PASS — every resource and argument exists in the provider schema |
| `terraform test` (mocked provider) | **17 passed, 0 failed** (9 foundation + 8 new) |
| `make pipeline-test` | **14 passed, 0 failed, 0 skipped** |
| `make collector-test` (regression) | 78 passed, 0 failed |

New Terraform tests assert: stream encrypted with 7-day retention; all three buckets have Block Public Access (4/4), ACLs off and default encryption; raw archive versioned with 90-day expiry; Firehose GZIP with the documented prefix, UTC and logging on; Glue table location template matches the Firehose prefix; workgroup limit enforced and results encrypted; no endpoint created by default; requested endpoints keep private DNS off; archive retention below 90 days rejected.

Pipeline tests cover: window selection across midnight, clean archive, missing events, identical lines counted as separate events, duplicates, same `event_id` with different content, tampered content caught by hash, malformed lines, truncated and non-gzip objects, Firehose error objects, non-UTF-8 events, CLI exit codes.

### Offline end-to-end trace

`pipeline/tests/test_end_to_end.py`: 3,000 labelled synthetic test events → real receiver → spool → real publisher → Kinesis (moto, 6 shards) → **simulated** Firehose → S3 (moto) → `verify`.

| Measure | Result |
|---|---|
| Events sent / found in archive | 3,000 / 3,000 |
| Missing | 0 |
| Duplicates | 0 |
| Hash mismatches, malformed lines, unreadable objects | 0 |

This shows the collector output, the archive layout and the verification tool agree with each other. It does **not** show how the real services behave.

## 4. Known limitations

| # | Item | Status |
|---|---|---|
| 1 | `terraform plan` against the real account | **NOT PERFORMED** |
| 2 | Real Firehose: concatenation of records, prefix expressions, `.ndjson.gz` extension, buffering, error output | **UNVERIFIED** — written from the provider schema and from memory of the service; AWS documentation was not reachable from the authoring session |
| 3 | Athena partition projection with zero-padded `string` partition columns and `integer` projection type | **UNVERIFIED** until a real query runs |
| 4 | Athena reading the GZIP NDJSON objects with the OpenX JSON SerDe | **UNVERIFIED** |
| 5 | IAM and bucket policy content | Syntax validated only. The mocked provider cannot evaluate policy documents; no policy simulator run |
| 6 | Whether S3 server access logs can be written to an SSE-KMS bucket | Not relied on — the access-log bucket uses SSE-S3 |
| 7 | Partition time is Firehose arrival time, not event time | By design; queries on a time range should include one extra hour on each side |
| 8 | Firehose delivery delay | Up to the buffering interval (300 s default) before an event is in S3 |
| 9 | Normalized-data bucket and table | NOT IMPLEMENTED (Milestone 5, with the detection worker) |
| 10 | Alarms on stream throttling, iterator age, Firehose freshness | NOT IMPLEMENTED (Milestone 8) |
| 11 | `verify` holds all event IDs of the window in memory | Fine for hours; not for a full day at production volume |
| 12 | OpenSearch | NOT IMPLEMENTED (see scope decision) |

## 5. Security findings

| # | Finding | Severity | Handling |
|---|---|---|---|
| 1 | Interface endpoints with private DNS would change AWS name resolution for every workload in the shared VPC | High if enabled unnoticed | Off by default; separate variable; test asserts it stays off |
| 2 | An S3 gateway endpoint adds routes to existing route tables | Medium | Off by default; needs explicit approval and route table IDs |
| 3 | Log archive tampering | High | `s3:DeleteObject` and `s3:DeleteObjectVersion` denied to all principals by bucket policy (break-glass list empty by default), versioning on, lifecycle is the only deleter. Object Lock is still an open decision (cannot be removed once set) |
| 4 | The account root and administrators can still change the bucket policy | Medium | Needs CloudTrail data events and an alarm on policy change (Milestone 8); an organisation SCP would be stronger |
| 5 | Firehose role | Low | Trust limited to the Firehose service with this account as external ID; read on one stream, write on one bucket, KMS only through Kinesis and S3 |
| 6 | Unbounded Athena cost or data pull | Medium | Workgroup enforces a 10 GiB scan limit per query; results encrypted, expire after 30 days |
| 7 | Access-log bucket uses SSE-S3, not the customer key | Low | Holds request metadata only, no log content |
| 8 | No reader role for the archive yet | — | Created with the first consumer; today only administrators can read it |

## 6. Decision needed: how the private host reaches AWS APIs

The publisher must reach Kinesis from a subnet with no internet route. Which endpoints already exist in the VPC is unknown (discovery not run).

| Option | Pros | Cons |
|---|---|---|
| A. New interface endpoints, private DNS **off** (module default when services are listed) | No effect on other workloads; SOC uses endpoint-specific URLs (`SOC_KINESIS_ENDPOINT_URL`, already supported) | Every SOC service needs its endpoint URL configured; USD 9.49 per endpoint per AZ per month |
| B. New interface endpoints, private DNS **on** | No per-service URL configuration | Changes resolution for the whole VPC; other workloads would hit an endpoint whose security group only admits the SOC host; fails if an endpoint with private DNS already exists |
| C. Reuse existing endpoints / NAT | No new cost | Depends on discovery output; may need a rule added to someone else's security group |

Recommendation: **A**, unless discovery shows suitable endpoints already exist (then C).

## 7. Cost impact

Nothing is deployed, so no cost now. At list prices (Mumbai, price file of 2026-12-31) once applied:

| Item | Basis | USD / month |
|---|---|---|
| Kinesis, 6 shards, 7-day retention | (0.0175 + 0.0238) × 6 × 730 h | 181 |
| Firehose ingestion | see finding below | 156 – 216 |
| S3 raw archive, 90 days | unchanged from Milestone 0 (depends on unmeasured compression) | 52 (estimate) |
| Interface endpoint | 0.013 × 730 h, per endpoint per AZ | 9.49 each |
| Athena | USD 5 per TB scanned; at most USD 0.05 per query at the 10 GiB limit | usage |
| Glue catalog, S3 access logs, Firehose log group | below free tier / negligible | ~0 |

**Cost finding (new):** the collector envelope adds about 266 bytes per event (measured on synthetic lines). For 700-byte events that is 1.38× the raw volume through Kinesis and Firehose: 60 GB/day of logs becomes about 83 GB/day billed by Firehose — USD 216/month instead of USD 156 at the USD 0.0868/GB rate. The Milestone 0 expected case (USD 182) sits between the two. Real event size is still unmeasured. If this matters, the envelope can be shortened (for example by dropping the hex SHA-256, 75 bytes) — a trade-off against tamper evidence.

## 8. Open items needed from you

1. Output of the read-only discovery script (blocks the endpoint decision and the real plan).
2. Decision on section 6.
3. Whether to pull OpenSearch forward.
4. Object Lock on the raw archive: yes or no.
5. Still open from earlier: FortiAnalyzer sources and port, sample logs, TLS decision.

## 9. Next milestone

Milestone 4 — Backend and database: FastAPI service, PostgreSQL schema and migrations, OIDC login, roles, audit log, event and incident APIs. Needs your identity provider details for real login; development can proceed against a test issuer.
