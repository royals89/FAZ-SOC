# 10 — RDS recovery

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Restore the PostgreSQL database (`soc-prod-db` with default variables). It holds incidents, detections, users and sessions, the audit trail, alert records, AI investigations and the stream positions of the workers. It holds no raw logs.

Design facts (from `infrastructure/terraform/modules/rds`):

- Multi-AZ by default (`var.db_multi_az`). Failover to the standby is automatic and done by RDS.
- Automated backups kept 14 days by default (`var.db_backup_retention_days`).
- Deletion protection is on. A final snapshot is taken on deletion.
- Storage encrypted with the `rds` KMS key. TLS is forced (`rds.force_ssl`).
- Applications log in with short-lived IAM tokens as `soc_api`, `soc_worker` (detection), `soc_indexer`, `soc_report`, `soc_health`, `soc_migrator`, `soc_ai`, `soc_ai_reader`. The master user `soc_master` is break-glass only; its password is managed by RDS in Secrets Manager.

## How you find out

- The database-unavailable alarm, or RDS alarms on CPU, storage or connections.
- `GET /api/v1/health` answers `503` with `{"status":"unavailable"}`.
- The interface does not load or sign-in fails.
- Worker logs show `handler failed for shard ...; will retry from the checkpoint`.
- An RDS event notification (failover, storage full, maintenance).

Alarm names: `soc-prod-db-cpu-high`, `soc-prod-db-storage-low`, `soc-prod-db-connections-high`, `soc-prod-api-unavailable`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no alarm on database availability itself (NOT IMPLEMENTED); an unreachable database shows as `soc-prod-api-unavailable` because the API health check fails.

## Impact

| Component | During a database outage |
|---|---|
| Collector, publisher, Firehose, archive | Not affected. Logs keep flowing to Kinesis and S3 |
| Detection worker | Detections found are held in memory. The stream position does not advance. Batches are retried. After recovery it continues; nothing is lost while the outage is shorter than the stream retention (default 168 hours). If the worker also crashes, the events are read again |
| Indexer | Cannot save positions or dead letters; batches fail and are re-read |
| Alerts | Not sent. Alert records live in the database |
| API and interface | Down. No sign-in, no incident work |
| AI | Stopped. Requests are rows in this database |

After a restore to an earlier point in time, everything written after that point is gone from the database: incidents, notes, decisions, audit entries, user changes. Worker positions also go back, so the workers re-read the stream from the older position and rebuild detections for that period (within stream retention). Manual analyst work in that period is not rebuilt.

## Diagnose

All AWS commands here are NOT TESTED against AWS.

Instance state:

```bash
aws rds describe-db-instances --db-instance-identifier <db-instance-identifier>
```

Read `DBInstanceStatus`, `MultiAZ`, `Endpoint`, `LatestRestorableTime`.

Recent events (failover, restart, storage):

```bash
aws rds describe-events --source-identifier <db-instance-identifier> --source-type db-instance
```

From the host, API health:

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

Backend log:

```bash
docker compose logs --since 30m backend
```

Credential files for the database users:

```bash
ls -l /run/soc/creds/backend/credentials.json
```

```bash
journalctl -u soc-credential-broker.service --since "1 hour ago"
```

RDS certificate bundle present:

```bash
ls -l /etc/soc/rds/global-bundle.pem
```

Once signed in, `GET /api/v1/health/details` shows `database.schema_revision` against `expected_schema_revision`. A mismatch means a migration is missing, not an outage.

### Likely causes

| Sign | Likely cause |
|---|---|
| A failover event in the event list, short outage | Multi-AZ failover. Applications reconnect by themselves |
| Authentication errors for one service only | That service's credential file is stale, or `rds_iam` was not granted to its database user |
| Authentication errors for all services after a restore | The IAM policies name the old instance resource ID. See Fix step 5 |
| Certificate errors | Missing or outdated `/etc/soc/rds/global-bundle.pem` |
| Storage full | Allocated storage exhausted |

## Fix

1. Failover or brief restart: wait. Then check that every service reconnected:

```bash
docker compose ps
```

Restart a service only if it stays unhealthy:

```bash
docker compose restart backend
```

2. Credential problem: run the broker once.

```bash
systemctl start soc-credential-broker.service
```

3. Schema behind the code:

```bash
docker compose --profile migrate run --rm db-migrate
```

Then re-run `database/roles.sql` as the master user so grants cover new tables:

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -v ON_ERROR_STOP=1 -v db=soc -f database/roles.sql
```

4. Instance class, storage or parameter changes are Terraform changes. **REQUIRES APPROVAL from the AWS account owner.**

5. Data damaged or instance lost: restore to a point in time.

**REQUIRES APPROVAL from the AWS account owner.** This is destructive in effect: all database changes after the chosen time are abandoned. It creates a new, billed instance with a new endpoint. It has never been exercised in this project and the Terraform has no restore path, so the steps below are an outline, not a tested procedure.

   1. Stop every service that writes to the database, so nothing is written during the restore. Collection and archiving continue.

```bash
docker compose stop backend detection-worker opensearch-indexer
```

```bash
docker compose --profile ai stop ai-worker
```

```bash
docker compose --profile reports stop report-worker
```

```bash
docker compose stop health-worker
```

   2. Choose the restore time (UTC) with the `<on-call SOC lead>` and `<security lead>`. It must be before the damage and not later than `LatestRestorableTime`.

   3. Restore into a new instance. Do not delete or overwrite the damaged instance; it is evidence and the fallback.

```bash
aws rds restore-db-instance-to-point-in-time --source-db-instance-identifier <db-instance-identifier> --target-db-instance-identifier <new-db-instance-identifier> --restore-time <utc-iso8601> --db-subnet-group-name <db-subnet-group-name>
```

   The subnet group in Terraform is `soc-prod-db` (`"${var.name_prefix}-db"`). The new instance must also get the database security group, the parameter group, Multi-AZ, IAM authentication and deletion protection that the Terraform module sets. Compare with `infrastructure/terraform/modules/rds/main.tf`.

   Alternative when Terraform should own the restored instance: restore from a **snapshot** by setting `db_restore_snapshot_identifier` (added in Milestone 9) and applying. Terraform reads this value only when it creates the instance, so it applies to a new instance, not to the existing one. This path gives the state of the snapshot, not a chosen point in time. **REQUIRES APPROVAL from the AWS account owner.** NOT TESTED against AWS.

   4. The IAM policies for database login are built from the instance resource ID (`module.rds.resource_id`). A restored instance has a different resource ID, so IAM token logins fail until the policies name the new instance. Bringing the restored instance under Terraform (import, or a planned replacement) is an infrastructure change and must be designed and reviewed by `<platform engineer>`. This step is not designed in the repository.

   5. Set `SOC_DB_HOST` to the new endpoint in the host environment and recreate the services:

```bash
docker compose up -d backend detection-worker opensearch-indexer health-worker
```

   Start `ai-worker` and `report-worker` again with their profiles if they were running before.

   6. The workers continue from the positions stored in the restored database and re-read the stream from there.

## Verify

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

Expected: `{"status":"ok"}`.

- Sign in to the interface. `GET /api/v1/health/details` shows `database.ok: true`.
- Workers: `lag_ms` falls to near zero.
- Positions are moving:

```sql
SELECT consumer, shard_id, sequence_number, arrival_at, updated_at FROM stream_checkpoints;
```

- Alerts that waited are being sent:

```sql
SELECT status, event_type, count(*) FROM notification_records GROUP BY 1, 2;
```

- After a restore: the newest audit entry is at or just before the restore time.

```sql
SELECT max(occurred_at) FROM audit_events;
```

## Rollback / if it does not work

- Steps 1 to 3 change no data.
- Point-in-time restore: the original instance is untouched as long as nobody deletes it. To go back, point `SOC_DB_HOST` at the original endpoint and recreate the services. Deleting either instance is destructive: **REQUIRES APPROVAL from the AWS account owner.** Deletion protection must stay on.
- **Never run `alembic downgrade base`** as a recovery step. It drops all application tables and data.
- Do not edit or delete rows in `audit_events`. The table rejects UPDATE, DELETE and TRUNCATE by trigger.

## Escalate to

- `<AWS account owner>` — approval for a restore or any instance change; AWS Support.
- `<platform engineer>` — restore design, Terraform, IAM.
- `<on-call SOC lead>` — choice of restore time and the list of analyst work that must be redone.
- `<security lead>` — if the damage may be deliberate. See [13](13_Security_Compromise.md).
