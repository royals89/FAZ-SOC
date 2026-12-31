# SOC platform runbooks

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

Nothing in this project is deployed. No Terraform has been applied. No runbook here has been exercised. Treat every procedure as a draft until it has been run once in the real environment and this line is updated.

## Index

| # | Runbook | Use when |
|---|---|---|
| 01 | [Collector failure](01_Collector_Failure.md) | The `collector` or `kinesis-publisher` container is down, unhealthy or not delivering |
| 02 | [Log ingestion interruption](02_Log_Ingestion_Interruption.md) | Events have stopped or dropped and the failing stage is not yet known |
| 03 | [AWS outage](03_AWS_Outage.md) | An AWS service or the Availability Zone is degraded |
| 04 | [Direct Connect outage](04_Direct_Connect_Outage.md) | FortiAnalyzer cannot reach the collector over the network |
| 05 | [Spool recovery](05_Spool_Recovery.md) | The spool is filling, full, or has quarantined or dead-lettered data |
| 06 | [Kinesis replay](06_Kinesis_Replay.md) | A consumer fell behind or data must be read again |
| 07 | [S3 delivery failure](07_S3_Delivery_Failure.md) | Firehose is not writing the raw archive |
| 08 | [OpenSearch recovery](08_OpenSearch_Recovery.md) | Event search is down, stale or the domain is unhealthy |
| 09 | [AI service failure](09_AI_Service_Failure.md) | AI investigations fail, time out or queue up |
| 10 | [RDS recovery](10_RDS_Recovery.md) | The PostgreSQL database is unavailable or damaged |
| 11 | [EC2 rebuild](11_EC2_Rebuild.md) | The shared host is lost or must be replaced |
| 12 | [Incident escalation](12_Incident_Escalation.md) | How alerts and escalations are sent, and what to do when they are not |
| 13 | [Security compromise](13_Security_Compromise.md) | A user session, the host, a container or a credential is suspected compromised |

## Rules that apply to every runbook

1. No infrastructure change without explicit approval. Steps marked **REQUIRES APPROVAL from the AWS account owner** must not be run until that approval is given. The `Makefile` has no `apply` target on purpose.
2. Never change Direct Connect, routing, or any FortiAnalyzer or FortiGate setting from these runbooks.
3. FortiAnalyzer-side steps are performed by the FortiAnalyzer administrator. The exact procedures are UNVERIFIED in this project (see `docs/milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md`).
4. Every AWS-side procedure is NOT TESTED against AWS.
5. Do not paste secrets, tokens or credential files into tickets or chat.

## Placeholders the owner must fill in

These runbooks contain no names, phone numbers, email addresses, ticket systems or response-time targets. None are defined in this repository. The owner must fill in each of these before the runbooks are used:

| Placeholder | Meaning |
|---|---|
| `<on-call SOC lead>` | Person who decides on SOC operations and analyst-facing impact |
| `<AWS account owner>` | Person who approves any infrastructure change |
| `<network team>` | Team that owns Direct Connect, routing and on-premises firewalls |
| `<Direct Connect provider>` | Carrier or partner for the circuit, reached through the network team |
| `<FortiAnalyzer administrator>` | Person who operates the FortiAnalyzer units |
| `<identity provider owner>` | Person who operates the single sign-on (OIDC) provider |
| `<security lead>` | Person who leads a security incident on the platform itself |
| `<platform engineer>` | Person who maintains this repository and the host |
| `<compose-dir>` | `/opt/soc`. `deployment/host/install-host.sh` installs `docker-compose.yml` there. Settings are in `/opt/soc/.env` (template `deployment/compose/soc.env.example`), which Docker Compose reads by itself. NOT TESTED on a real host |

## Facts not defined in this repository (UNVERIFIED)

| Item | State |
|---|---|
| Alarm names | Defined in `infrastructure/terraform/modules/monitoring` as `soc-<environment>-<alarm>`; the runbooks use the `prod` names. They exist only after Terraform is applied (NOT APPLIED), and deliver nothing until `operations_subscriptions` has recipients. Alarms that a runbook would want but that do not exist are marked NOT IMPLEMENTED in that runbook |
| `<compose-dir>` | `/opt/soc`. `deployment/host/install-host.sh` installs `docker-compose.yml` there. Settings are in `/opt/soc/.env` (template `deployment/compose/soc.env.example`), which Docker Compose reads by itself. NOT TESTED on a real host |
| Host access | The instance role has the `AmazonSSMManagedInstanceCore` policy and the design says administration is through SSM Session Manager. Whether Session Manager is reachable from the private subnet is UNVERIFIED |
| `psql` and AWS CLI v2 on the host | Not installed by `deployment/cloud-init/host-bootstrap.sh.tftpl`. The credential broker needs AWS CLI v2 |
| Backup of `/etc/soc` | Not defined. See runbook 11 and `docs/milestone-9/Backup_and_Restore.md` section 5 |
| Restore drills | Database: logical backup and restore drill run on a local PostgreSQL (`make restore-drill`). RDS snapshot and point-in-time restore: NOT TESTED |
| CloudTrail, GuardDuty | Not created by this Terraform. Whether an organisation baseline exists is UNVERIFIED |

## Conventions used in the commands

Run `docker compose` commands on the host, in `<compose-dir>`.

Open a shell on the host (NOT TESTED against AWS). The instance ID is the Terraform output `host_instance_id`:

```bash
aws ssm start-session --target <host-instance-id>
```

Service names are the ones in `docker-compose.yml`: `collector`, `kinesis-publisher`, `backend`, `detection-worker`, `opensearch-indexer`, `ai-worker` (profile `ai`), `frontend`, `reverse-proxy`, and the one-shot jobs `db-migrate` (profile `migrate`) and `opensearch-setup` (profile `setup`).

Health and metrics endpoints are inside the containers and are not published on the host:

| Service | Port | Paths |
|---|---|---|
| `collector` | 9101 | `/healthz`, `/metrics` |
| `kinesis-publisher` | 9102 | `/healthz`, `/metrics` |
| `detection-worker` | 9103 | `/healthz`, `/metrics` |
| `opensearch-indexer` | 9104 | `/healthz`, `/metrics` |
| `ai-worker` | 9105 | `/healthz`, `/metrics` |
| `report-worker` | 9106 | `/healthz`, `/metrics` |
| `health-worker` | 9107 | `/healthz`, `/metrics` |
| `backend` | 8000 | `/api/v1/health`, `/api/v1/health/details` (signed in, permission `dashboard.read`) |

Resource names come from Terraform (`infrastructure/terraform/environments/prod/main.tf`), with `local.name_prefix = "soc-${var.environment}"` and `var.environment` default `prod`:

| Resource | Name | Source |
|---|---|---|
| Kinesis stream | `soc-fortigate-events-prod` | `var.kinesis_stream_name` default |
| Firehose delivery stream | `soc-prod-raw-archive` | `"${local.name_prefix}-raw-archive"`; output `firehose_delivery_stream_name` |
| Firehose log group | `/aws/kinesisfirehose/soc-prod-raw-archive`, log stream `S3Delivery` | `modules/firehose` |
| Raw archive bucket | `soc-prod-raw-archive-<account-id>` | `local.bucket_names.raw`; output `bucket_names` |
| Archive prefix / error prefix | `raw/source=fortianalyzer/` / `errors/raw/` | `local.raw_prefix_root`; `modules/firehose` `error_prefix_root` default |
| Athena table / workgroup | `soc_prod.raw_events` / `soc-prod` | `modules/glue-athena` |
| RDS instance | `soc-prod-db` | `"${var.name_prefix}-db"` in `modules/rds` |
| OpenSearch domain | `soc-prod-events` | `local.opensearch_domain_name` |
| SNS topics | `soc-prod-alerts`, `soc-prod-escalation` | `modules/sns`; output `alert_topic_arns` |
| AI queue and dead-letter queue | `soc-prod-ai-investigations`, `soc-prod-ai-investigations-dlq` | `local.ai_queue_name`; output `ai_queue_url` |
| Host instance | `soc-prod-host` | `module.host`; outputs `host_instance_id`, `host_private_ip` |

If `var.environment` or `var.kinesis_stream_name` is changed in `terraform.tfvars`, these names change with it. Confirm with `terraform output` after the first approved apply.

Break-glass database session as the master user `soc_master` (`modules/rds` `master_username` default). The password is in the Secrets Manager secret named by the Terraform output `database_master_secret_arn`. Use it only when a runbook says so:

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem"
```

## Data safety summary

| Stage | What protects the data |
|---|---|
| FortiAnalyzer to collector | Only the FortiAnalyzer's own forwarding buffer. Its behaviour is UNVERIFIED (documented as roughly 12 to 15 GB; see `docs/milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md` section 4) |
| Collector | Every accepted event is written and synced to the spool (`/var/lib/soc/spool`, separate 500 GB EBS volume) before more is read. Unpublished data is never deleted to make room |
| Kinesis | Retains records for `var.kinesis_retention_hours` (default 168 hours) |
| S3 raw archive | System of record for 90 days (`var.raw_archive_retention_days`). Versioned. Bucket policy denies object deletion |
| OpenSearch | 7-day search copy. Can be rebuilt from the stream while the stream still holds the data |
| PostgreSQL | Incidents, detections, audit trail, checkpoints. Automated backups for `var.db_backup_retention_days` (default 14) |
