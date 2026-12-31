# Backup and recovery

**Status: nothing is deployed.** No Terraform has been applied (NOT APPLIED), so no AWS backup exists and **no restore has been performed in AWS (NOT PERFORMED)**. The only restore that has been run is a logical database drill on a local PostgreSQL with demo data.

Recovery time and data-loss objectives in this document are **proposals** and are **UNVERIFIED**. The settings below are Terraform defaults read from the code. They take effect only after an approved apply.

Detailed sources: [`milestone-9/Backup_and_Restore.md`](milestone-9/Backup_and_Restore.md), [`Disaster_Recovery.md`](Disaster_Recovery.md), [runbooks](runbooks/README.md).

## 1. Summary

| Data | Where | Backed up how | Kept how long | Restore path |
|---|---|---|---|---|
| Raw logs (system of record) | S3 raw archive bucket | Versioning; object delete denied by bucket policy | 90 days; old versions 7 days | Previous object version; other stores are rebuilt from here |
| Incidents, audit trail, configuration, worker positions | RDS PostgreSQL | Automated RDS backups; Multi-AZ standby; final snapshot on delete | 14 days | Point-in-time restore or snapshot restore ([runbook 10](runbooks/10_RDS_Recovery.md)) |
| Search index | OpenSearch domain | **No snapshot configuration in this repository** | 7-day search copy | Rebuild from the stream or the archive ([runbooks 08](runbooks/08_OpenSearch_Recovery.md), [06](runbooks/06_Kinesis_Replay.md)) |
| Events not yet published | Collector spool, EBS volume | **No snapshot schedule**. Final snapshot when the volume is destroyed | Until published | Publisher resumes ([runbook 05](runbooks/05_Spool_Recovery.md)) |
| Events in the stream | Kinesis | Stream retention | 168 hours | Consumers continue from stored positions ([runbook 06](runbooks/06_Kinesis_Replay.md)) |
| Generated reports | S3 reports bucket | Versioning | 365 days; old versions 30 days | Previous version, or generate again |
| Host configuration | `/etc/soc`, `/opt/soc/.env` on the EC2 root volume | **None** | — | Re-create by hand ([runbook 11](runbooks/11_EC2_Rebuild.md)) |
| Terraform state | S3 state bucket (bootstrap) | Versioning | Old versions 90 days | Previous state version |
| Container images | ECR | Immutable tags | — | Pull again |

## 2. RDS PostgreSQL

From `infrastructure/terraform/modules/rds/main.tf` and `environments/prod/variables.tf`.

| Setting | Value | Variable |
|---|---|---|
| Automated backup retention | 14 days (allowed 7 to 35) | `db_backup_retention_days` |
| Backup window | 19:00–20:00 UTC | module `backup_window` |
| Multi-AZ standby | On | `db_multi_az` (default `true`) |
| Deletion protection | On, fixed | — |
| Final snapshot on delete | Yes, named `<name_prefix>-db-final` (`skip_final_snapshot = false`) | — |
| Tags copied to snapshots | Yes | — |
| Storage encryption | KMS key, fixed on | — |
| Restore from snapshot | `db_restore_snapshot_identifier`, default `null` | Read only when the instance is created; later changes are ignored |

Restore options:

| Option | When | Notes |
|---|---|---|
| Wait for Multi-AZ failover | Instance or zone failure | No operator restore step. Failover was never observed. NOT PERFORMED |
| Point-in-time restore | Data damaged | Creates a **new** instance with a new endpoint. Done with the AWS CLI, outside Terraform. Steps: runbook 10, Fix step 5 |
| Snapshot restore through Terraform | Terraform should own the restored instance | Set `db_restore_snapshot_identifier` and apply. Gives the state of the snapshot, not a chosen time |

Known issue after any restore: database logins use IAM tokens, and the IAM policies name the instance resource ID. A restored instance has a new resource ID, so logins fail until the policies are updated. This step is **not designed** in the repository (runbook 10, Fix step 5.4).

Every RDS restore **requires approval from the AWS account owner**. All of it is NOT PERFORMED.

## 3. S3 raw archive

From `infrastructure/terraform/modules/s3` and `environments/prod/main.tf`.

| Protection | Value |
|---|---|
| Versioning | Enabled |
| Current objects expire | After `raw_archive_retention_days`: default 90, cannot be set below 90 |
| Noncurrent versions expire | After 7 days |
| Storage class change | None by default (`raw_archive_ia_transition_days` is `null`) |
| Delete protection | Bucket policy denies `s3:DeleteObject` and `s3:DeleteObjectVersion` to everyone except `archive_delete_allowed_principal_arns`. Default list is empty: only lifecycle expiry removes objects |
| Bucket destroy | `force_destroy = false` |
| Public access | Blocked; TLS-only bucket policy; KMS encryption |
| S3 Object Lock | NOT IMPLEMENTED |
| Cross-region copy | NOT IMPLEMENTED. Data stays in ap-south-1 by design; owner to confirm |

An overwritten object can be recovered from its previous version for 7 days. There is no second copy of the archive. If the bucket or the region is lost, the raw logs are lost.

Delivery problems, as opposed to loss: [runbook 07](runbooks/07_S3_Delivery_Failure.md).

## 4. OpenSearch

There is **no snapshot configuration** in `infrastructure/terraform/modules/opensearch`. Whether the managed service takes its own automated snapshots, and whether they could be restored, is UNVERIFIED. The design does not depend on them: the index is a 7-day copy and is rebuilt.

| Period to rebuild | Source | Tool |
|---|---|---|
| Still in the stream (last 168 hours) | Kinesis | Re-index from the stream: runbook 06, section B |
| Older than the stream retention | S3 raw archive | `pipeline/soc_pipeline/replay.py`: runbook 06, "Replay a period from the S3 archive" |

Archive replay tool facts (verified in the code):

- Arguments: `--bucket`, `--stream`, `--start`, `--end` (all required), `--execute`, `--state`, `--rate-mib` (default 1.0), `--prefix-root`, `--json`, `--region`.
- Without `--execute` it writes nothing. It only reads the window and reports.
- It sends each archived line byte for byte, so each event keeps its event ID. Consumers treat it as a duplicate.
- Replayed events are archived a second time by Firehose.

Dry run (reads only; NOT TESTED against AWS):

```bash
python -m soc_pipeline.replay --bucket <raw-archive-bucket> --stream <stream-name> --start <utc-iso8601> --end <utc-iso8601>
```

Status: VERIFIED locally with emulated S3 and Kinesis (`pipeline/tests/test_replay.py`, 8 tests). NOT PERFORMED against AWS.

After a domain is re-created, the index template, retention policy and access roles must be set up again: runbook 08, Fix steps 3 and 6.

## 5. EBS volumes

| Volume | Size (default) | Protection | Gap |
|---|---|---|---|
| Root | 100 GB | Encrypted. Deleted when the instance is terminated | No backup |
| Spool `/var/lib/soc/spool` | 500 GB | Encrypted. Separate from the instance, so it survives a host rebuild. `final_snapshot = true` when the volume is destroyed | **No snapshot schedule** |
| Application data `/var/lib/soc/appdata` | 100 GB | Same as the spool | **No snapshot schedule** |

If the spool volume is lost during an outage, the backlog on it is lost. A snapshot schedule is proposed in the source document and is NOT IMPLEMENTED. It adds cost and needs a decision.

The spool protects itself against process crashes and partial writes: checksummed write-ahead segments, torn-tail repair, quarantine of damaged segments. VERIFIED locally (`make collector-test`).

## 6. Host configuration

| Path | Content | Secrets | Backup | How to re-create |
|---|---|---|---|---|
| `/opt/soc/.env` | Settings read by Docker Compose | **None.** No secrets and no AWS keys | None | From the template `deployment/compose/soc.env.example` and `terraform output` |
| `/opt/soc/docker-compose.yml`, credential broker, `/etc/soc/broker.conf` | Installed files | None | None needed | `deployment/host/install-host.sh` from the repository |
| `/etc/soc/host.env` | Written by the host bootstrap with `SOC_ENVIRONMENT`, `AWS_REGION` and `SOC_COLLECTOR_PORT` | None | None | Bootstrap writes these three again; anything added later is restored by hand |
| `/etc/soc/collector.env` | Named in older documents and runbooks. `docker-compose.yml` does not read it (no `env_file`); settings come from `/opt/soc/.env` | None | None | Not needed by the compose file as written |
| `/etc/soc/tls` | TLS certificate and **private key** | Yes | **None** | Re-issue or restore by hand |
| `/etc/soc/secrets/backend` | OIDC client secret file, if the client has one | Yes | **None** | From the identity provider owner |
| `/etc/soc/rds/global-bundle.pem` | RDS certificate bundle | None | None | Download again |

This is a known **gap**. A host rebuild needs the TLS key and settings re-created by hand, which is slow and error-prone. Runbook 11 tells the operator to copy `/etc/soc` to an approved place before replacing a host that still answers. A design that keeps the key and client secret in Secrets Manager is proposed and NOT IMPLEMENTED.

## 7. Terraform state

From `infrastructure/terraform/bootstrap/main.tf`.

| Protection | Value |
|---|---|
| Bucket versioning | Enabled |
| Noncurrent state versions | Kept 90 days |
| Encryption | Dedicated KMS key |
| Bucket destroy | `prevent_destroy = true` |
| Locking | `use_lockfile = true` in `backend.hcl.example` |

The bootstrap itself is NOT APPLIED. It creates a paid bucket and key and needs approval.

## 8. Restore procedures

Read [`runbooks/README.md`](runbooks/README.md) first. It lists the rules, the placeholders and the resource names. No runbook has been exercised.

| Situation | Runbook |
|---|---|
| Spool full, quarantined or dead-lettered data, re-publish from the spool | [05 Spool recovery](runbooks/05_Spool_Recovery.md) |
| Consumer behind; re-index; replay from the stream or the archive | [06 Kinesis replay](runbooks/06_Kinesis_Replay.md) |
| Firehose not writing the archive | [07 S3 delivery failure](runbooks/07_S3_Delivery_Failure.md) |
| Search down or domain lost | [08 OpenSearch recovery](runbooks/08_OpenSearch_Recovery.md) |
| Database unavailable or damaged | [10 RDS recovery](runbooks/10_RDS_Recovery.md) |
| Host lost or replaced | [11 EC2 rebuild](runbooks/11_EC2_Rebuild.md) |
| AWS service or zone outage | [03 AWS outage](runbooks/03_AWS_Outage.md) |

## 9. Local restore drill

Script: `hardening/backup/db_restore_drill.py`. Result file: [`milestone-9/data/db_restore_drill.json`](milestone-9/data/db_restore_drill.json). It needs `SOC_TEST_DATABASE_URL` pointing at a local throwaway PostgreSQL.

```bash
make restore-drill
```

| Step | Result |
|---|---|
| Scope | Local PostgreSQL, logical backup (`pg_dump` custom format), DEMO DATA |
| Source database | 33 tables, 187 rows, schema revision `0005` |
| Backup | 0.13 s, 123,507 bytes |
| Restore into an empty database | 0.17 s |
| Tables, sequences, schema revision | Identical |
| Triggers (15), constraints (106), indexes (101), grants (3,334) | Identical |
| Behaviour checks on the restored copy | 10 of 10 passed: no schema drift, audit trail still append-only, constraints enforced, least-privilege roles still restricted, new incident reference unique |
| Overall | `passed: true`. VERIFIED (local drill) |

What it proves: a logical backup of this schema restores completely, including the audit trigger and role grants.

What it does **not** prove: RDS snapshot restore, point-in-time restore, restore time at production size, or IAM login on a restored instance. Those are NOT PERFORMED.

## 10. Proposed recovery objectives — UNVERIFIED

Proposals for the owner to accept or change. None has been demonstrated in AWS. Full table and basis: [`milestone-9/Backup_and_Restore.md`](milestone-9/Backup_and_Restore.md) section 4.

| Scenario | Proposed data loss | Proposed time to recover |
|---|---|---|
| Collector process crash | Up to one in-flight sender write (500 events in the local test) unless FortiAnalyzer re-sends | Seconds |
| AWS or link outage up to 5 days, collector up | None expected while the spool has space | About 22 h to clear the backlog at 6 shards (extrapolated) |
| EC2 host lost | None if the spool volume survives | Rebuild time; not measured |
| RDS damaged | Up to 5 minutes, as stated in the source document | Not measured |
| OpenSearch domain lost | None (rebuilt) | More than a day with one indexer at the local rate |
| Archive object overwritten | None while the old version is kept (7 days) | Minutes |

An outage **between FortiAnalyzer and the collector** is not covered by any of this. Only the FortiAnalyzer buffer protects it: [`FortiAnalyzer_Forwarding.md`](FortiAnalyzer_Forwarding.md) section 5.

## 11. Gaps and actions

| Gap | Status | Action (needs a decision) |
|---|---|---|
| No backup of `/etc/soc` | NOT IMPLEMENTED | Move the TLS key and client secret to a managed secret store, or define a manual copy procedure |
| No EBS snapshot schedule | NOT IMPLEMENTED | Decide whether to add one for the spool and application volumes |
| OpenSearch snapshots | UNVERIFIED | Accept rebuild as the design, or add a snapshot repository |
| RDS restore never run | NOT PERFORMED | Run one point-in-time restore in the first week after deployment and record the time |
| IAM login on a restored database | Not designed | Design and review before the first restore |
| Archive replay never run against AWS | NOT PERFORMED | Replay a short period after deployment |
| No cross-region copy | NOT IMPLEMENTED, by design | Owner to confirm |
| Recovery objectives | UNVERIFIED | Owner to accept or change, then test |
