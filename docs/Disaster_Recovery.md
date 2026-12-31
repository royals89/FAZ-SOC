# Disaster recovery

**Status: nothing is deployed.** No Terraform has been applied (NOT APPLIED) and **no recovery has ever been exercised in AWS**. The only recovery work that has been run is local: a logical database backup and restore drill on a local PostgreSQL, and tests of the archive replay tool and the collector spool against emulated services. Every procedure below is a draft until it has been run once in the real environment.

Recovery time and data-loss objectives in this document are **proposals only**. They are taken from [`docs/milestone-9/Backup_and_Restore.md`](milestone-9/Backup_and_Restore.md) section 4 and are **UNVERIFIED**.

Related documents: [runbooks](runbooks/README.md), [Monitoring runbook](Monitoring_Runbook.md), [Troubleshooting](Troubleshooting.md), [Backup and restore](milestone-9/Backup_and_Restore.md).

## 1. What you must know first

| Fact | Detail |
|---|---|
| One EC2 host | Every container runs on one instance in one Availability Zone. It is a single point of failure for collection, detection, alerting and the interface |
| FortiAnalyzer buffering is UNVERIFIED | While the collector is unreachable, the only protection for new logs is FortiAnalyzer's own forwarding buffer. Project documents note about 12 to 15 GB, estimated at 5 to 6 hours at 60 GB per day. This has never been checked on a real unit. Whether it re-sends afterwards is also UNVERIFIED |
| No cross-region copy | All data is in one region (`ap-south-1`). By design; the owner must confirm |
| No EBS snapshot schedule | The spool and application data volumes are never snapshotted on a schedule (NOT IMPLEMENTED) |
| `/etc/soc` has no backup | Environment files, `broker.conf`, the TLS key and certificate, the RDS certificate bundle and the OIDC client secret file live on the host's root volume only. The root volume is deleted with the instance (NOT IMPLEMENTED) |
| OpenSearch snapshots are not configured or checked | Recovery of search is by rebuild only. Managed snapshots are UNVERIFIED |
| The S3 raw archive is the system of record | Raw logs for 90 days. Other stores can be rebuilt from it, within limits stated below |
| Every AWS-side step needs sign-off | Steps marked **REQUIRES APPROVAL** must not be run until the AWS account owner approves. The `Makefile` has no `apply` target on purpose |

## 2. What protects each data store, as built

Read from the Terraform defaults. All of it is NOT APPLIED.

| Data | Where | Protection in Terraform | Not protected against |
|---|---|---|---|
| Raw logs, 90 days | S3 bucket `soc-prod-raw-archive-<account-id>` | Versioning on. Bucket policy denies `s3:DeleteObject` and `s3:DeleteObjectVersion` for everyone except `archive_delete_allowed_principal_arns` (empty by default: nobody). `force_destroy = false`. KMS encryption. Noncurrent versions kept 7 days | Loss of the region. A wrong lifecycle setting. A principal allowed to change the bucket policy |
| Unpublished events | Collector spool, EBS volume, 500 GB, `/var/lib/soc/spool` | Separate from the instance, so it survives an instance replacement. Encrypted. Never force-detached. `final_snapshot = true` on the volume resource. Write-ahead segments with checksums | Loss of the volume. Loss of the Availability Zone. No snapshot schedule |
| Events, last 7 days | Kinesis stream `soc-fortigate-events-prod` | Retention 168 hours | Deletion of the stream. Loss of the region |
| Search index, 7 days | OpenSearch domain `soc-prod-events` | 3 data nodes with replicas. Zone awareness is on only if the supplied subnets span more than one Availability Zone (Terraform output `opensearch_zone_count`) | Loss of the domain. No snapshot is configured |
| Incidents, audit trail, users, alert records, AI results, worker positions | RDS PostgreSQL `soc-prod-db` | Multi-AZ on by default (`db_multi_az`). Automated backups 14 days (`db_backup_retention_days`). Deletion protection on. Final snapshot `soc-prod-db-final` on deletion. Encrypted | Loss of the region. Logical damage older than 14 days |
| Generated reports | S3 reports bucket | Versioning on. Noncurrent versions kept 30 days. No delete-deny policy | Deletion by a principal with access, after 30 days |
| Host configuration | `/etc/soc` on the root volume | **None** | Any loss of the host |
| Container images | ECR | Immutable tags | Loss of the region |
| Infrastructure definition | Git, and the Terraform state bucket (versioned) | State versions | Depends on where the state bucket is (`backend.hcl`) |

"`final_snapshot = true`" on the EBS volumes means a snapshot is taken when Terraform deletes the volume. It is not a backup schedule, and it does nothing if the volume is lost in another way. Its behaviour is UNVERIFIED here.

## 3. What has been exercised

| Exercise | Where | Result | What it does not prove |
|---|---|---|---|
| Logical database backup and restore (`make restore-drill`) | Local PostgreSQL 16, demo data | 33 of 33 tables identical; triggers, constraints, indexes and role grants identical; behaviour probes passed | RDS snapshot or point-in-time restore, restore time at production size, IAM login on a restored instance |
| Archive replay tool (`pipeline/soc_pipeline/replay.py`) | Emulated S3 and Kinesis (`make pipeline-test`) | Dry run writes nothing; events arrive byte for byte; rerun with a state file sends only new objects; throttling is retried | Behaviour with real Firehose, real limits and real permissions |
| Collector spool crash recovery | Local (`make collector-test`, `make perf-outage`) | Survives process crash, torn tail and a corrupt segment | Loss of the volume |
| Stream worker catch-up from saved positions | Emulated stream (`make workers-test`) | Workers continue after a restart | A real stream, a real re-shard |
| Any recovery in AWS | — | **Never run** | — |

## 4. Scenario summary

| # | Scenario | Collection stops? | Data permanently lost? | Procedure | Status |
|---|---|---|---|---|---|
| 1 | Loss of the EC2 host | Yes | Not in AWS. `/etc/soc` is lost. New logs depend on FortiAnalyzer buffering (UNVERIFIED) | [Runbook 11](runbooks/11_EC2_Rebuild.md) | NOT TESTED |
| 2 | Loss of the spool volume | Yes, until a volume is back | Yes: every event not yet published | No runbook for volume replacement | NOT IMPLEMENTED |
| 3 | Loss of the RDS instance | No | Up to about 5 minutes of database changes (proposal) | [Runbook 10](runbooks/10_RDS_Recovery.md) | NOT TESTED |
| 4 | Loss of the OpenSearch domain | No | No. Search is rebuilt | [Runbook 08](runbooks/08_OpenSearch_Recovery.md), [06](runbooks/06_Kinesis_Replay.md) | NOT TESTED |
| 5 | Accidental deletion in the S3 archive | No | No, while versions are kept (7 days) | This document, section 10 | NOT TESTED |
| 6 | Loss of an Availability Zone | Yes, if it is the host's zone | The spool content, if the zone does not return | [Runbook 03](runbooks/03_AWS_Outage.md), [11](runbooks/11_EC2_Rebuild.md) | NOT IMPLEMENTED for a move to another zone |
| 7 | Loss of the region | Yes | Everything in AWS | None | NOT IMPLEMENTED |
| 8 | Loss of Direct Connect | Yes | Not in AWS. New logs depend on FortiAnalyzer buffering (UNVERIFIED) | [Runbook 04](runbooks/04_Direct_Connect_Outage.md) | NOT TESTED |
| 9 | Compromised host | Yes, during containment and rebuild | Not by itself. Trust in spool content and secrets is lost | [Runbook 13](runbooks/13_Security_Compromise.md), then [11](runbooks/11_EC2_Rebuild.md) | NOT TESTED |

## 5. Proposed recovery objectives — UNVERIFIED

Copied from [`docs/milestone-9/Backup_and_Restore.md`](milestone-9/Backup_and_Restore.md) section 4. None has been demonstrated in AWS. The owner must accept or change each one.

| Scenario | Data loss (RPO) — proposal | Time to recover (RTO) — proposal | Basis |
|---|---|---|---|
| Collector process crash | Up to one in-flight sender write (500 events in the test) unless FortiAnalyzer re-sends | Seconds (container restart) | Measured locally; FortiAnalyzer behaviour UNVERIFIED |
| AWS endpoint or link outage up to 5 days | None expected while the spool has space | Backlog cleared in about 22 hours at 6 shards | 2 GB outage test: 0 lost; 5 days extrapolated |
| EC2 host lost | Events between the last publish and the failure stay on the spool volume; lost only if the volume is lost | Rebuild time (runbook 11), not measured | NOT TESTED |
| RDS damaged | Up to 5 minutes (AWS point-in-time restore granularity, per AWS documentation) | Not measured | NOT TESTED |
| OpenSearch domain lost | None (rebuilt from stream and archive) | Indexing 7 days at the measured local rate of about 6 times real time would take more than a day with one indexer | Local measurement only |
| S3 archive object deleted | None while versions are kept (7 days for noncurrent versions) | Minutes | NOT APPLIED |

No objective is proposed for: loss of the spool volume, loss of an Availability Zone, loss of the region, loss of Direct Connect, or a compromised host. For these the honest answer today is "not defined".

In every scenario where the collector is unreachable, the data-loss figure also depends on FortiAnalyzer buffering, which is UNVERIFIED.

---

## 6. Scenario 1 — Loss of the EC2 host

### What is lost

- Collection stops. FortiAnalyzer cannot deliver. What it buffers is UNVERIFIED.
- Detection, alerts, search interface, reports and AI stop. They all run on this host.
- The root volume: everything under `/etc/soc`, `/opt/soc` (the Compose file and its `.env` settings), the credential broker installation and container logs. The Compose file, the broker and `broker.conf` can be put back with `deployment/host/install-host.sh`; the settings and secrets cannot.
- All custom CloudWatch metrics stop. The only alarm designed to catch this is `soc-prod-health-worker-silent`. There is no EC2 status-check alarm (NOT IMPLEMENTED).

### What is not lost

- The spool volume and the application data volume, if only the instance is lost. They are separate EBS volumes.
- Kinesis, S3, OpenSearch, RDS, SNS, SQS. Firehose keeps archiving what is already in the stream.

### What protects it as built

- Data volumes outside the instance lifecycle (`modules/ebs`). Attachments are never force-detached.
- The bootstrap formats a volume only if it is blank, so an existing spool is mounted as it is.
- Termination protection on the instance (`disable_api_termination = true`).
- Nothing protects `/etc/soc`.

### Recovery procedure

Follow [runbook 11 EC2 rebuild](runbooks/11_EC2_Rebuild.md). In outline:

1. Tell `<FortiAnalyzer administrator>` and `<on-call SOC lead>` that ingestion is down.
2. **REQUIRES APPROVAL** from the AWS account owner: remove termination protection, plan a replacement of the instance only, review the plan, apply it. The plan must show no change to the `aws_ebs_volume` resources.
3. Check the bootstrap log on the new host.
4. Install AWS CLI v2 by hand. Then run `deployment/host/install-host.sh` on the host. It installs `/opt/soc/docker-compose.yml`, the credential broker and `/etc/soc/broker.conf`, with one entry for each of the nine function roles from `terraform output -json function_role_arns`. Restore the rest of `/etc/soc` and `/opt/soc/.env` (template `deployment/compose/soc.env.example`) by hand.
5. Start the services in the order given in runbook 11 step 5. That step includes `health-worker` and `report-worker`. The publisher drains what was left in the spool.
6. If the private IP changed, FortiAnalyzer must be pointed at the new address. FortiAnalyzer-side step, performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED.

Check the spool survived:

```bash
df -h /var/lib/soc/spool
```

Check the publisher is draining it:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

### Known gaps in the procedure

| Gap | Effect |
|---|---|
| The bootstrap does not install AWS CLI v2 | The credential broker cannot run, and `install-host.sh` stops, until it is installed by hand |
| `deployment/host/install-host.sh` has not been run on a real host | The install of the compose file, the broker and `broker.conf` is NOT TESTED there |
| The private subnet may have no route to Docker's and Ubuntu's package sources | The bootstrap fails at the Docker step. Open decision |
| The private IP is not fixed | FortiAnalyzer forwarding and the interface DNS record may need changing |
| The TLS key, OIDC client secret and settings files must be re-created | Slow and error-prone. `/opt/soc/.env` has a template with no secrets (`deployment/compose/soc.env.example`), but its values must be filled in again. No source is defined for the TLS key and the client secret |
| The first build has never been done | The rebuild is a draft of a draft |

### Status

NOT TESTED. Proposed objective: no loss of spooled events; rebuild time not measured.

---

## 7. Scenario 2 — Loss of the spool volume

### What is lost

- Every event the collector accepted but the publisher had not yet sent to Kinesis. These exist nowhere else in AWS.
- Published segments kept for replay, and the files in `quarantine/` and `deadletter/`.
- The publisher position (`state/checkpoint.json`).

How much that is depends on the backlog at the time. In normal operation the backlog is small. During an AWS or endpoint outage the spool can hold days of logs, and losing it then loses all of them.

### What is not lost

- Everything already in Kinesis, S3, OpenSearch and RDS.
- Logs still held by FortiAnalyzer. Whether they can be sent again is UNVERIFIED.

### What protects it as built

- Encrypted gp3 volume, separate from the instance.
- `final_snapshot = true`: a snapshot when Terraform deletes the volume. UNVERIFIED.
- **No snapshot schedule.** No copy of the spool exists anywhere.

### Recovery procedure

There is no runbook for replacing a data volume (NOT IMPLEMENTED). What the code and Terraform allow:

1. Confirm the state of the volume (NOT TESTED against AWS). Volume IDs are in the Terraform output `data_volume_ids`:

```bash
aws ec2 describe-volumes --volume-ids <spool-volume-id>
```

2. If the volume exists but the file system is damaged, do not format it. Stop the two collector containers and ask `<platform engineer>`. Intact records can be recovered from a damaged segment with the salvage tool; see [runbook 05](runbooks/05_Spool_Recovery.md) section B.

```bash
docker compose stop collector kinesis-publisher
```

3. If the volume is gone, a new one must be created by Terraform. **REQUIRES APPROVAL** from the AWS account owner. The bootstrap finds volumes by volume ID and formats a blank one, so a new volume also means new instance user data. Whether that replaces the instance is UNVERIFIED. Read the plan before anything is applied.
4. Start the collector containers. With an empty spool the publisher starts from nothing.

```bash
docker compose up -d collector kinesis-publisher
```

5. Ask the `<FortiAnalyzer administrator>` whether the lost period can be forwarded again. FortiAnalyzer-side step; exact procedure UNVERIFIED.
6. Record the lost time range in UTC. Check the archive for the gap with `python -m soc_pipeline.verify` (see [runbook 07](runbooks/07_S3_Delivery_Failure.md)).

### Status

NOT IMPLEMENTED: no snapshot schedule, no replacement runbook. No objective is defined. Proposed action in `Backup_and_Restore.md` section 5: a Data Lifecycle Manager policy for the two volumes. It needs a decision and adds cost. Note that a snapshot taken on a schedule still loses everything written since the last snapshot.

---

## 8. Scenario 3 — Loss of the RDS instance

### What is lost

- While the database is down: the interface, sign-in, alerts, AI and reports stop. Detection holds its findings in memory and does not advance its stream position.
- After a restore to an earlier time: everything written after that time. That is incidents, notes, decisions, audit entries and user changes. Analyst work in that period is not rebuilt.

### What is not lost

- Raw logs. The database holds none. Collection, Kinesis, Firehose and the archive are not affected.
- Detections for the lost period, within stream retention: the worker positions go back with the restore, so the workers re-read the stream and rebuild them.

### What protects it as built

- Multi-AZ standby (default on). Failover is done by RDS. UNVERIFIED here.
- Automated backups for 14 days, with point-in-time restore.
- Deletion protection. Final snapshot `soc-prod-db-final`.
- `db_restore_snapshot_identifier` lets Terraform create the instance from a snapshot.

### Recovery procedure

Follow [runbook 10 RDS recovery](runbooks/10_RDS_Recovery.md).

| Case | Path |
|---|---|
| Failover or brief restart | Wait. Applications reconnect. Runbook 10 Fix step 1 |
| Data damaged, instance still there | Point-in-time restore into a **new** instance. Runbook 10 Fix step 5. **REQUIRES APPROVAL** from the AWS account owner |
| Instance deleted | Restore from the final snapshot or an automated backup, through `db_restore_snapshot_identifier`. **REQUIRES APPROVAL** from the AWS account owner. This gives the state of the snapshot, not a chosen time |
| A copy before a migration, or a move between instances | Logical dump and restore, as in the local drill ([`Backup_and_Restore.md`](milestone-9/Backup_and_Restore.md) section 2) |

Before a restore, stop everything that writes to the database (runbook 10 Fix step 5, sub-step 1). Collection continues.

After a restore:

1. IAM token logins fail until the login policies name the new instance. They are built from the instance resource ID, and a restored instance has a different one. **This step is not designed in the repository.** It must be designed and reviewed by `<platform engineer>` before a restore is attempted.
2. Set `SOC_DB_HOST` to the new endpoint and recreate the services.
3. Check the schema revision. If it is behind, run the migration job; see [Troubleshooting](Troubleshooting.md) section 12.

Check the API after recovery:

```bash
docker compose exec backend python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health').read())"
```

### Status

NOT TESTED. Proposed objective: up to 5 minutes of data loss (per AWS documentation, UNVERIFIED); recovery time not measured. Proposed action: run one point-in-time restore in the first week after deployment and record the time.

---

## 9. Scenario 4 — Loss of the OpenSearch domain

### What is lost

- The 7-day search copy. Analysts cannot search events until it is rebuilt.
- Configuration inside the domain: the index template, the retention policy and the access roles.
- AI investigations still run, but their search tools return an error and results list missing evidence.

### What is not lost

- Nothing permanent. OpenSearch is not the system of record. Events are in the stream (168 hours) and in S3 (90 days).
- Collection, the archive, detection, incidents and alerts. Detection has no OpenSearch dependency.

### What protects it as built

- 3 data nodes with replicas. Zone awareness only if the subnets span more than one zone.
- No snapshot is configured or checked. Automated snapshots are an AWS service feature and are UNVERIFIED here.

### Recovery procedure

Follow [runbook 08 OpenSearch recovery](runbooks/08_OpenSearch_Recovery.md) Fix step 6. Re-creating the domain is a Terraform change: **REQUIRES APPROVAL** from the AWS account owner.

1. Set `SOC_OPENSEARCH_ENDPOINT` to the new endpoint (Terraform output `opensearch_endpoint`).
2. Run the set-up job:

```bash
docker compose --profile setup run --rm opensearch-setup --security
```

3. Re-index what the stream still holds: [runbook 06](runbooks/06_Kinesis_Replay.md) section B. This deletes the indexer's saved positions; agree it with `<platform engineer>`.
4. Recreate the two services so they use the new endpoint:

```bash
docker compose up -d backend opensearch-indexer
```

5. Only if days older than the stream retention are needed: replay them from the archive into the stream with `pipeline/soc_pipeline/replay.py`. Follow [runbook 06](runbooks/06_Kinesis_Replay.md) section "E. Replay a period from the S3 archive". **REQUIRES APPROVAL** from the SOC lead before `--execute`.

Dry run. Nothing is written:

```bash
python -m soc_pipeline.replay --bucket <raw-archive-bucket> --stream soc-fortigate-events-prod --start <start-utc-iso8601> --end <end-utc-iso8601> --json replay-dryrun.json
```

Send, after approval:

```bash
python -m soc_pipeline.replay --bucket <raw-archive-bucket> --stream soc-fortigate-events-prod --start <start-utc-iso8601> --end <end-utc-iso8601> --rate-mib 1 --state replay.state --execute --json replay.json
```

Effects of a replay, from runbook 06:

- Replayed events are archived a second time by Firehose. Archive queries must count distinct `event_id`.
- `--start` and `--end` select by arrival time in UTC, not event time.
- Rules that count events in a time window can raise alerts for the old period.
- The tool is not in a container image. Which role runs it in production is not defined. UNVERIFIED.

### Status

NOT TESTED. Rebuild logic was verified locally only. Proposed objective: no data loss; more than a day to index 7 days with one indexer (local measurement).

---

## 10. Scenario 5 — Accidental deletion in the S3 archive

### What is lost

With the bucket policy as built, an accidental delete by API is refused. Nothing is lost.

Objects can still go missing in these ways:

| Way | What happens |
|---|---|
| A principal listed in `archive_delete_allowed_principal_arns` deletes an object | On a versioned bucket a plain delete adds a delete marker. The data becomes a noncurrent version and is kept **7 days**, then removed for good |
| The same principal deletes a specific version | That version is gone at once. No recovery |
| Someone changes the bucket policy, then deletes | Same as above. Changing the policy needs IAM rights outside this platform |
| `raw_archive_retention_days` is lowered by mistake and applied | S3 lifecycle expires current objects early. They stay 7 days as noncurrent versions |
| The bucket itself | Terraform cannot destroy a non-empty bucket (`force_destroy = false`) |

Lifecycle expiry at 90 days is normal operation, not a loss.

### What protects it as built

- Versioning on.
- Bucket policy statement `DenyObjectDeletion`: denies `s3:DeleteObject` and `s3:DeleteObjectVersion` to everyone not on the break-glass list. The list is empty by default.
- Noncurrent versions kept 7 days.
- S3 server access logging to the access-log bucket, to see who did what.
- No copy in another region or account. No Object Lock.

### Recovery procedure

There is no runbook for this. All steps are NOT TESTED against AWS.

1. Find out what is missing. Run the archive check for the time window, from a workstation with this repository and the `pipeline` package installed:

```bash
python -m soc_pipeline.verify --bucket <raw-archive-bucket> --start <start-utc-iso8601> --end <end-utc-iso8601> --json report.json
```

The tool checks what is present. It does not know what should be present unless you pass `--expected-sha256`. To see a gap, compare event counts per hour with the neighbouring hours (Athena query in [runbook 02](runbooks/02_Log_Ingestion_Interruption.md), Verify).

2. List versions and delete markers under the affected prefix:

```bash
aws s3api list-object-versions --bucket <raw-archive-bucket> --prefix raw/source=fortianalyzer/year=<yyyy>/month=<mm>/day=<dd>/hour=<hh>/
```

3. If a delete marker hides an object, the object comes back when the delete marker is removed. Removing a delete marker is itself a version delete, so the bucket policy refuses it unless the caller is on the break-glass list. **REQUIRES APPROVAL** from the AWS account owner and the `<security lead>`:

```bash
aws s3api delete-object --bucket <raw-archive-bucket> --key <object-key> --version-id <delete-marker-version-id>
```

4. This must be done within 7 days of the deletion. After that the noncurrent version has been removed by the lifecycle rule.
5. If the object is gone for good and the period is still inside the stream retention: there is no procedure in this repository to make Firehose deliver older stream data again (UNVERIFIED). The events are still in OpenSearch for 7 days, and may still be in FortiAnalyzer local storage (UNVERIFIED).
6. Treat an unexplained deletion as a security event: [runbook 13](runbooks/13_Security_Compromise.md).

### Status

NOT TESTED and NOT APPLIED. Proposed objective: no loss while versions are kept (7 days); minutes to recover.

---

## 11. Scenario 6 — Loss of an Availability Zone

### What is lost

It depends on which zone.

| Component | If its zone is lost |
|---|---|
| EC2 host | Collection, detection, alerts and the interface stop. Same as scenario 1 |
| Spool volume | It is in the same zone as the host (`modules/ebs` takes the host subnet's zone). It is unreachable while the zone is down. If the zone does not return, its content is lost as in scenario 2 |
| RDS | With Multi-AZ on, RDS fails over to the standby in another zone. Applications reconnect by themselves. AWS behaviour, UNVERIFIED here |
| OpenSearch | If the domain spans more than one zone, it should keep serving from the other zones. If all subnets are in one zone, the domain is down. Check the Terraform output `opensearch_zone_count`. UNVERIFIED |
| Kinesis, Firehose, S3, SQS, SNS | These are regional services and are expected to survive the loss of one zone. AWS behaviour, UNVERIFIED here |

So if the lost zone is the host's zone, collection stops and the platform is down even though most of the data stores survive.

### What protects it as built

- RDS Multi-AZ.
- OpenSearch zone awareness, only when the subnets allow it.
- Nothing for the host or the spool. There is no second host, no standby in another zone, and no snapshot from which to create the spool in another zone.

### Recovery procedure

1. Confirm it is a zone event: [runbook 03 AWS outage](runbooks/03_AWS_Outage.md). Do not restart containers in a loop and do not change configuration.
2. If the zone is expected back: wait. When the host returns, the publisher drains the spool by itself. Then check for gaps (runbook 03, Verify).
3. If the zone will be down for long: the only path in this design is to rebuild the host. Rebuilding **in another zone** is not designed:
   - The host subnet is chosen by `var.host_subnet_index`. Changing it is a Terraform change. **REQUIRES APPROVAL** from the AWS account owner.
   - An EBS volume cannot be attached to an instance in another zone. The existing spool cannot move without a snapshot, and no snapshot exists. The new host would start with an empty spool and the old spool's content would be reachable only if the zone returns.
   - The collector's private IP changes, so FortiAnalyzer forwarding and the security group rules must follow.
   - None of this has a runbook. NOT IMPLEMENTED.
4. Tell `<FortiAnalyzer administrator>` and `<on-call SOC lead>` at once. The FortiAnalyzer buffer (UNVERIFIED) is the only protection for new logs.

### Status

NOT IMPLEMENTED for the host and spool. NOT TESTED for RDS failover and OpenSearch. No objective is defined.

---

## 12. Scenario 7 — Loss of the region

### What is lost

Everything in AWS: the host, the spool, the stream, the raw archive, the search index, the database, the reports, the container images and the alarms.

### What is not lost

- This repository: Terraform, application code, runbooks.
- Logs still held in FortiAnalyzer local storage. How long it keeps them, and whether they can be forwarded again, is UNVERIFIED.
- The Terraform state, only if the state bucket is in another region. Its location is set in `backend.hcl`, which is not in the repository.

### What protects it as built

Nothing. There is no cross-region replication for S3, no cross-region database backup, no second-region infrastructure. The region is fixed by the project brief (`var.aws_region` default `ap-south-1`), and data is meant to stay in it.

### Recovery procedure

None exists (NOT IMPLEMENTED). If the region returns, treat each service as in [runbook 03](runbooks/03_AWS_Outage.md). If it does not, the platform would have to be built again from this repository in another region, which is a new deployment needing every approval again, and the stored data would be gone.

### Status

NOT IMPLEMENTED. Out of scope by design. **The owner must confirm in writing that a regional loss is an accepted risk**, or ask for a cross-region design.

---

## 13. Scenario 8 — Loss of Direct Connect

### What is lost

- The collector receives nothing. It cannot pull logs; it only waits for FortiAnalyzer to connect.
- New logs beyond what FortiAnalyzer buffers (UNVERIFIED, estimated 5 to 6 hours) do not reach AWS. They may still exist in FortiAnalyzer local storage; a procedure to re-send them is UNVERIFIED.
- No detection and no alerts for new activity during the outage.
- Analysts on the corporate network probably cannot reach the interface, because it uses the same private path.

### What is not lost

- Everything already in the spool, Kinesis, S3, OpenSearch and RDS. The publisher and the workers keep processing what they have.
- Alerts through SNS do not depend on Direct Connect.

### What protects it as built

Nothing in this repository. Direct Connect is not managed or monitored here. No backup path (for example a VPN) is defined (NOT IMPLEMENTED). There is no alarm on Direct Connect; the outage shows as `soc-prod-collector-offline` and `soc-prod-ingestion-stopped` while the collector containers are healthy.

### Recovery procedure

Follow [runbook 04 Direct Connect outage](runbooks/04_Direct_Connect_Outage.md). There is nothing to fix on the platform.

1. Confirm the platform itself is healthy:

```bash
docker compose ps collector kinesis-publisher
```

2. Confirm no FortiAnalyzer is connected (`active_connections` is 0, `spool.blocked` is false):

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

3. Call the `<network team>`. Tell the `<FortiAnalyzer administrator>` and the `<on-call SOC lead>`.
4. Leave `collector` and `kinesis-publisher` running. Do not restart them. Do not change the listener port, TLS settings or `SOC_FAZ_SOURCES`.
5. Never change Direct Connect, routing or FortiAnalyzer settings from the platform side.
6. When the link returns, record the start and end time in UTC and check for a gap (runbook 04, Verify).

### Status

NOT TESTED. No objective is defined. The data-loss figure depends entirely on FortiAnalyzer buffering, which is UNVERIFIED.

---

## 14. Scenario 9 — Compromised host

### What is lost

- Trust, not data, at first. Every secret on the host must be treated as leaked: the TLS key, the OIDC client secret, and the role credentials under `/run/soc/creds`.
- Trust in the spool content. It cannot be checked for tampering before it was written.
- Service, during containment: collection and everything else on the host stops while it is isolated and rebuilt. FortiAnalyzer buffering is UNVERIFIED.
- The root volume, when the instance is replaced. Take evidence first.

### What is not lost

- The S3 archive, unless the attacker had a principal on the delete break-glass list (empty by default). The host's roles cannot delete archive objects under the bucket policy.
- The audit trail in PostgreSQL is append-only by trigger. Whether a compromised role could get around that is outside what was tested.

### What protects it as built

- Each container has its own short-lived role, valid one hour, with the least privilege its function needs.
- Containers are read-only, drop all capabilities and cannot gain privileges.
- The receiver has no AWS permissions.
- CloudTrail and GuardDuty are **not** created by this Terraform. Whether an organisation baseline exists is UNVERIFIED.
- No isolation security group is defined in Terraform.

### Recovery procedure

Follow [runbook 13 Security compromise](runbooks/13_Security_Compromise.md) sections B, C and D, then [runbook 11 EC2 rebuild](runbooks/11_EC2_Rebuild.md). The `<security lead>` leads.

1. Collect evidence first (runbook 13 Diagnose B and section D). Read "What NOT to do" in runbook 13 before touching anything.
2. Contain one container by stopping it. Stopping keeps its file system and logs:

```bash
docker compose stop <service>
```

3. Cut the host's AWS access without touching AWS by stopping the broker timer. Existing credentials still work for up to one hour:

```bash
systemctl stop soc-credential-broker.timer
```

4. Network isolation, stopping the instance, snapshots for forensics, and revoking role sessions are changes in AWS. Each **REQUIRES APPROVAL** from the AWS account owner.
5. Rotate every credential listed in runbook 13 section C.
6. Rebuild with runbook 11. **Do not copy the old `/etc/soc` secrets onto the new host.** Issue new ones.
7. Whether to re-attach the old spool volume and publish its content is a decision of the `<security lead>`.
8. Check the archive for the incident period with `python -m soc_pipeline.verify`, and the audit trail for actions taken with the host's roles.

### Status

NOT TESTED. No objective is defined.

---

## 15. Gaps and decisions for the owner

| # | Gap | Risk | Status |
|---|---|---|---|
| 1 | Single EC2 host in one Availability Zone | Any host or zone failure stops collection, detection, alerting and the interface | Known design limit of the proof of concept |
| 2 | FortiAnalyzer buffering and re-send never checked on a real unit | The true data loss for scenarios 1, 2, 6, 8 and 9 is unknown | UNVERIFIED |
| 3 | `/etc/soc` and `/opt/soc/.env` have no backup | A rebuild needs the TLS key, the OIDC client secret and the settings files re-created by hand. The broker configuration is written again by `install-host.sh` | NOT IMPLEMENTED |
| 4 | No EBS snapshot schedule | Losing the spool volume loses the whole backlog; the spool cannot move to another zone | NOT IMPLEMENTED |
| 5 | No cross-region copy of anything | A regional event loses everything | NOT IMPLEMENTED, by design. Needs written acceptance |
| 6 | No recovery has been run in AWS | Runbooks 10 and 11 and the replay tool are unproven against real services | NOT TESTED |
| 7 | IAM database login after an RDS restore is not designed | A restored database cannot be used by the applications until this is solved | NOT IMPLEMENTED |
| 8 | OpenSearch snapshots not configured or checked | Search recovery is by rebuild only, and takes more than a day for 7 days of data | UNVERIFIED |
| 9 | Moving the host to another Availability Zone is not designed | A long zone outage has no recovery path | NOT IMPLEMENTED |
| 10 | No replacement procedure for a lost data volume | Scenario 2 has no runbook | NOT IMPLEMENTED |
| 11 | No alarm on EC2 status checks, RDS availability or Direct Connect | A disaster is noticed late, through secondary alarms | NOT IMPLEMENTED. See [Monitoring runbook](Monitoring_Runbook.md) section 8 |
| 12 | CloudTrail and GuardDuty not created here | Evidence for scenario 9 may not exist | UNVERIFIED |
| 13 | Recovery objectives are proposals | Nobody has agreed what loss and downtime are acceptable | Owner decision |

## 16. First exercises to run after deployment

Each is an AWS-side action and **REQUIRES APPROVAL** from the AWS account owner. Record the time taken and update this document and the runbook with the result.

| # | Exercise | Proves |
|---|---|---|
| 1 | One RDS point-in-time restore into a new instance, including IAM login | Runbook 10; the database objectives |
| 2 | One replay of a short archive period with `soc_pipeline.replay` | The replay tool against real Firehose and limits |
| 3 | One instance replacement with the spool holding data | Runbook 11; that the spool survives and drains |
| 4 | One re-index of the stream into OpenSearch | Runbook 06 section B; the search rebuild time |
| 5 | One removal of a delete marker in the archive by a break-glass principal | Scenario 5 |
| 6 | One planned stop of the collector with FortiAnalyzer forwarding, with the FortiAnalyzer administrator | FortiAnalyzer buffering and re-send. This closes the largest UNVERIFIED item |
