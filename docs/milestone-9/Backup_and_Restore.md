# Backup and restore — Milestone 9

Nothing is deployed, so no AWS backup was taken or restored. This document states what each data store relies on, what was exercised locally, and what is still untested. Recovery objectives are **proposals** for the owner to accept or change; none has been demonstrated in AWS.

## 1. What holds data and how it comes back

| Data | Where | Protection as built (Terraform defaults) | Recovery path | Status |
|---|---|---|---|---|
| Raw logs, 90 days | S3 raw archive | Versioning on; object delete denied by bucket policy except named principals; KMS; lifecycle expiry at `raw_archive_retention_days` | This is the system of record. Other stores are rebuilt from it | Terraform tested with a mocked provider. NOT APPLIED |
| Events in flight | Collector spool (EBS, 500 GB) | Write-ahead segments with checksums; survives process and host restart; volume has `final_snapshot` | Publisher resumes from its position | VERIFIED locally (crash, torn tail, corrupt segment tests) |
| Events, last 7 days | Kinesis stream | 168 h retention | Consumers continue from stored positions | VERIFIED with an emulated stream |
| Search index, 7 days | OpenSearch | Replicas across 3 data nodes. Automated snapshots are an AWS service feature; not configured or checked here | Rebuild: remove the indexer positions (last 7 days from the stream), or replay older days from S3 with `soc_pipeline.replay` | Rebuild logic VERIFIED locally. Managed snapshots **UNVERIFIED** |
| Incidents, audit trail, configuration, positions | RDS PostgreSQL | Multi-AZ; automated backups 14 days (`db_backup_retention_days`); deletion protection; final snapshot | Point-in-time restore (runbook 10), or snapshot restore through `db_restore_snapshot_identifier` | **NOT TESTED** (needs AWS). Logical restore VERIFIED locally, section 2 |
| Generated reports | S3 reports bucket | Versioning on; kept `report_retention_days` (365) | Previous object versions; a report can also be generated again | NOT APPLIED |
| Host configuration `/etc/soc` (environment files, TLS key and certificate, broker configuration) | EC2 root volume | **None** | Re-create by hand | **GAP**, section 5 |
| Container images | ECR | Immutable tags | Pull again | NOT APPLIED |
| Infrastructure definition | Git + Terraform state bucket (versioned, KMS) | State versions kept 90 days | Previous state version | NOT APPLIED |

## 2. Database restore drill (`make restore-drill`)

Run on the local PostgreSQL 16 with DEMO DATA. Result file: [`data/db_restore_drill.json`](data/db_restore_drill.json).

| Step | Result |
|---|---|
| Source: migrations to head (`0005`), `database/roles.sql`, DEMO DATA seed | 33 tables, 187 rows |
| `pg_dump` custom format | 0.13 s, 124 KB |
| `pg_restore` into an empty database | 0.17 s |
| Every table: row count and content checksum | identical, 33 of 33 |
| Sequences, schema revision | identical |
| Triggers (15), constraints (106), indexes (101): identity, type and columns | identical |
| Role grants, table and column level (3,334) | identical |
| `alembic check` on the restored copy | no drift |
| Behaviour probes on source **and** restored copy, each must fail or succeed with the exact PostgreSQL error class | 8 of 8 as expected: audit trail update and delete refused by the trigger (42501), CHECK (23514), UNIQUE (23505), FOREIGN KEY (23503), `soc_indexer` cannot read `users` (42501), `soc_report` cannot write incidents (42501), `soc_api` can create an incident |
| New incident reference after restore | unique (the sequence continues) |

What this proves: a logical backup of this schema restores completely, including the append-only audit trigger and the least-privilege grants. Use it for a copy before a migration or a move between instances.

What it does not prove: RDS snapshot or point-in-time restore, restore time at production size, or IAM database login on a restored instance (runbook 10, step 4: the login policies are tied to the instance resource ID and must be re-applied).

Note found during the drill: after a dump and reload PostgreSQL shows `x IN (...)` CHECK expressions in a different but equivalent text form. Comparing constraint text reports false differences; the drill compares structure and tests behaviour instead.

## 3. Rebuilding from the archive (`soc_pipeline.replay`)

New tool. Sends archived events back into the stream byte for byte, so each keeps its event ID and consumers treat it as a duplicate of the original. Dry run by default; `--execute` is required to write. Procedure and effects: runbook 06, section E.

Tests (`pipeline/tests/test_replay.py`, emulated S3 and Kinesis, 8 tests): dry run writes nothing; every event arrives with identical bytes and the collector's partition key; order per device kept; rerun with a state file sends only new objects; corrupt and malformed lines are reported and never sent; throttling and outage are retried without loss or double sending; persistent failure stops with an error; records stay within Kinesis limits and the rate limit is honoured.

Known effect: replayed events are archived a second time by Firehose. NOT TESTED against AWS.

## 4. Proposed recovery objectives — UNVERIFIED

| Scenario | Data loss (RPO) | Time to recover (RTO) | Basis |
|---|---|---|---|
| Collector process crash | Up to one in-flight sender write (500 events in the test) unless FortiAnalyzer re-sends | Seconds (container restart) | Measured locally; FortiAnalyzer behaviour UNVERIFIED |
| AWS endpoint or link outage up to 5 days | None expected while the spool has space | Backlog cleared in about 22 h at 6 shards | 2 GB outage test: 0 lost; 5 days extrapolated |
| EC2 host lost | Events between the last publish and the failure stay on the spool volume; lost only if the volume is lost | Rebuild time (runbook 11), not measured | NOT TESTED |
| RDS damaged | Up to 5 minutes (AWS point-in-time restore granularity, per AWS documentation) | Not measured | NOT TESTED |
| OpenSearch domain lost | None (rebuilt from stream and archive) | Indexing 7 days at the measured local rate of about 6× real time would take more than a day with one indexer | Local measurement only |
| S3 archive object deleted | None while versions are kept (7 days for noncurrent versions) | Minutes | NOT APPLIED |

## 5. Gaps

| Gap | Risk | Proposed action (needs a decision) |
|---|---|---|
| `/etc/soc` has no backup | Host rebuild needs the TLS key, environment files and broker configuration re-created by hand; slow and error-prone | Keep non-secret files in the repository as templates (already the case for most), keep the TLS key and OIDC client secret in Secrets Manager and fetch them at boot. Design change: NOT IMPLEMENTED |
| No EBS snapshot schedule | Losing the spool volume during an outage loses the backlog | Data Lifecycle Manager policy for the spool and application volumes. Adds cost; NOT IMPLEMENTED |
| OpenSearch snapshots not configured or checked | Recovery depends on rebuild only | Accept (rebuild is the design), or register a manual snapshot repository |
| RDS restore never run | Runbook 10 is unproven | Run one point-in-time restore in the first week after deployment and record the time |
| Archive replay never run against AWS | Tool behaviour with real Firehose and limits unknown | Run one replay of a short period after deployment |
| No cross-region copy | A regional event loses everything | Out of scope by design (data stays in ap-south-1). Owner to confirm |
