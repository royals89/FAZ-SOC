# Rollback Plan

**Status: NOT TESTED in AWS.** Nothing is deployed, so no rollback has been exercised on real infrastructure.
Database downgrade and restore were tested locally only (`database/migrations`, `hardening/backup/db_restore_drill.py`).
Every step that changes the AWS account or FortiAnalyzer is marked **REQUIRES APPROVAL**.

## 1. Principles

1. Stop and decide before acting. A rollback during an incident follows `docs/runbooks/12_Incident_Escalation.md`.
2. Roll back the smallest layer that fixes the problem: settings, then images, then database, then infrastructure.
3. Keep collecting. The collector and publisher stay running during every application rollback. Logs wait in the
   spool or in Kinesis (retention 168 hours by default) while consumers are stopped.
4. Record the image tag, the schema revision and the Terraform plan that were live before each change. A rollback
   needs these three values.

## 2. What to record before every change

| Value | How to read it |
|---|---|
| Image tag in use | `grep SOC_IMAGE_TAG /opt/soc/.env` |
| Image digests | `deployment/images/build-<tag>.txt` from the build |
| Schema revision | `docker compose --profile migrate run --rm db-migrate alembic current` |
| Settings | copy of `/opt/soc/.env` (holds no secrets) |
| Terraform | the reviewed plan file and `terraform output` before the change |
| Database | a manual RDS snapshot before any migration (**REQUIRES APPROVAL**, small cost) |

## 3. Rollback by layer

### 3.1 Settings

Restore the previous `/opt/soc/.env` and recreate the affected service.

```bash
docker compose up -d <service>
```

### 3.2 Container images

Old tags stay in ECR while they are among the most recent images of their repository (lifecycle rule in
`infrastructure/terraform/modules/ecr/main.tf`, variable `keep_image_count`). Tags are immutable. Untagged images
expire after 7 days.

1. Set `SOC_IMAGE_TAG` in `/opt/soc/.env` back to the previous tag.
2. If the compose file changed between the two versions, reinstall it from the previous commit:

```bash
sudo deployment/host/install-host.sh --roles function_role_arns.json
```

3. Recreate the services:

```bash
docker compose up -d
```

4. Verify with `docker compose ps` and the checks in `docs/Deployment_Guide.md` section 10.

Limit: an old image must not run against a newer schema unless the migration was additive. Check 3.3 first.

### 3.3 Database schema

Every migration `0001` to `0005` has a `downgrade()`. A downgrade can delete data that only the newer schema holds.

| From | To | Data lost by the downgrade |
|---|---|---|
| 0005 | 0004 | worker heartbeats; report scheduling columns (period, attempts, size, checksum, last run) |
| 0004 | 0003 | saved views and the `view.save` permission assignments |
| 0003 | 0002 | AI review state (review status, reviewer, note, trigger, attempts) and the `ai.review` permission assignments |
| 0002 | 0001 | stream checkpoints and dead letters (consumers then restart from their configured start position); notification retry columns; incident correlation keys |

Procedure. **REQUIRES APPROVAL.**

1. Stop everything that writes to the database (not the collector or publisher):

```bash
docker compose stop backend detection-worker opensearch-indexer ai-worker report-worker health-worker
```

2. Take a manual snapshot of the RDS instance.
3. Downgrade one revision using the **newer** image (it contains the newer migration file):

```bash
docker compose --profile migrate run --rm db-migrate alembic downgrade -1
```

4. Switch `SOC_IMAGE_TAG` to the previous tag and start the services (3.2).
5. Run `database/roles.sql` again (see `docs/Deployment_Guide.md` section 6).

If the downgrade fails or the data is damaged: restore from the snapshot with
`docs/runbooks/10_RDS_Recovery.md` (Terraform variable `db_restore_snapshot_identifier`). Changes made after the
snapshot are lost. Detections can be rebuilt by replaying the archive (`docs/runbooks/06_Kinesis_Replay.md`,
section E); analyst notes and decisions cannot.

### 3.4 OpenSearch

The index template and retention policy are rewritten by the set-up job; running the previous image's job restores
the previous template for new daily indices. Existing indices keep their mapping. If an index is unusable, delete it
and rebuild it from the archive (`docs/runbooks/08_OpenSearch_Recovery.md`). Search data older than 7 days is not kept
in OpenSearch by design.

### 3.5 Detection rules

Rules ship inside the workers image. Roll back with 3.2. To stop alerts quickly without a rollback, set
`SOC_DETECTION_MODE=observe` and recreate `detection-worker`: detections are still recorded, no incident is created
and no alert is sent.

### 3.6 AI investigation

Set `SOC_AI_ENABLED=false`, recreate `backend`, stop `ai-worker`. Incidents and detection do not depend on it. To
remove the runtime, set `ai_runtime_image = null` and apply (**REQUIRES APPROVAL**). See
`docs/runbooks/09_AI_Service_Failure.md`.

### 3.7 Terraform (infrastructure) — REQUIRES APPROVAL

1. Check out the previous commit of `infrastructure/terraform` and the previous `terraform.tfvars`.
2. Run `infrastructure/terraform/preplan-check.sh`, then `make tf-plan`.
3. Review the plan. Look for `destroy` and `replace` lines. Apply only the reviewed plan file.

Never run `terraform destroy` on this environment. Several resources refuse deletion on purpose.

### 3.8 FortiAnalyzer forwarding — REQUIRES APPROVAL

Performed by the FortiAnalyzer administrator: disable or remove the forwarding entry that points at the collector.
The exact procedure is UNVERIFIED in this project (`docs/FortiAnalyzer_Forwarding.md`). This stops new logs reaching
the platform; it does not affect FortiAnalyzer's own log storage.

## 4. What cannot be rolled back

| Item | Why | Mitigation |
|---|---|---|
| Logs already sent to SNS recipients (alerts) | Delivered messages cannot be recalled | Start in `observe` mode; send a correction |
| Objects in the raw archive | Versioned, with a bucket policy that denies deletion | Wrong data is superseded, not removed; lifecycle expires it after 90 days |
| Audit trail entries | Append-only by trigger and by privileges | By design |
| A database downgrade's deleted tables | Data is dropped with the table | Snapshot before every migration |
| RDS instance, KMS keys, archive bucket deletion | Deletion protection (RDS), key deletion window (KMS), `force_destroy = false` and a delete-deny bucket policy (archive) | Removal is a separate, approved decommissioning task |
| Kinesis records older than the retention period | Expired by the service | Replay from the S3 archive |
| An image tag once pushed | ECR tags are immutable | Build a new tag from the fixed commit |
| Cost already incurred | - | Budget alarm once a limit is approved (`monthly_budget_limit_usd` is unset) |

## 5. Full withdrawal (stop using the platform)

Order matters: stop the source first, keep the evidence.

1. FortiAnalyzer administrator disables forwarding (3.8).
2. Wait until the spool is empty and the consumers have caught up (`docs/Monitoring_Runbook.md`).
3. Stop the containers: `docker compose down` on the host.
4. Keep the archive bucket, the database snapshot and the audit trail for the agreed retention period.
5. Removing AWS resources is a separate change with its own approval. It is not part of a rollback.

## 6. Status of this plan

| Part | Evidence | Status |
|---|---|---|
| Image rollback by tag | Compose file takes the tag from one variable; policy test `hardening/tests/test_container_policy.py` | NOT TESTED (no Docker host) |
| Migration downgrade | Round trip tested locally on PostgreSQL 16: `backend/tests/test_schema.py::test_migration_downgrade_and_upgrade_round_trip` | NOT TESTED on RDS |
| Database restore | Local dump and restore drill passed (`docs/milestone-9/Backup_and_Restore.md`) | NOT PERFORMED in AWS |
| Archive replay | `pipeline/tests/test_replay.py` (emulated AWS) | NOT PERFORMED in AWS |
| Terraform rollback | Mocked-provider tests only | NOT PERFORMED |
| FortiAnalyzer rollback | - | UNVERIFIED |
