# IAM Permissions Reference

> **Status: NOT APPLIED.** No role, policy or database role described here exists. The Terraform has only been validated and tested offline with a mocked provider. The database script has been run on a local PostgreSQL 16 only, never on Amazon RDS (`database/roles.sql:27`).
> Every statement below is read from the code. Nothing has been checked with the IAM policy simulator or against a real account.

Status words: **NOT APPLIED** (defined, never created), **UNVERIFIED** (depends on something not available), **NOT IMPLEMENTED** (not in the code).

Source of truth:

- `infrastructure/terraform/modules/iam/main.tf` (instance role, function roles, trust)
- `infrastructure/terraform/environments/prod/main.tf:86-528` (function role policies)
- `infrastructure/terraform/modules/ai-runtime/main.tf`, `modules/firehose/main.tf`, `modules/report-scheduler/main.tf`, `modules/rds/main.tf`
- Resource policies: `modules/kms/main.tf`, `modules/s3/main.tf`, `modules/sns/main.tf`, `modules/sqs/main.tf`, `modules/opensearch/main.tf`
- `database/roles.sql`, `deployment/host/soc-credential-broker.*`, `docker-compose.yml`
- `scripts/discovery/discovery-readonly-policy.json`

Names below assume the default prefix `soc-prod`. `<account>` is the account ID. Region is `ap-south-1`.

---

## 1. Model in one page

1. The EC2 host has one instance role, `soc-prod-host`. It can pull images, write host logs, use Systems Manager, and assume the function roles. It has no data permissions of its own.
2. Each container workload has its own function role. Only the instance role may assume a function role.
3. Containers cannot read instance credentials. IMDSv2 hop limit is 1 (`modules/ec2/main.tf:26-31`).
4. A script on the host (the credential broker) assumes each function role and writes short-lived credentials to a file. Each file is mounted read-only into one container.
5. Database logins use IAM tokens. Each function role may connect as exactly one PostgreSQL role.
6. Three roles are assumed by AWS services, not by the host: Firehose delivery, EventBridge Scheduler, RDS Enhanced Monitoring. One is assumed by Bedrock AgentCore: the agent role.

No IAM users, no access keys, no groups, no permission boundaries and no customer managed policies are defined. Every policy is an inline role policy, except two AWS managed policies (sections 2 and 6).

---

## 2. Instance role `soc-prod-host`

File: `modules/iam/main.tf:11-81`. Instance profile: `soc-prod-host`.

**Trust:** `ec2.amazonaws.com`. No condition.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| Managed policy | `AmazonSSMManagedInstanceCore` (AWS managed) | as defined by AWS | |
| `EcrAuth` | `ecr:GetAuthorizationToken` | `*` | |
| `EcrPull` | `ecr:BatchCheckLayerAvailability`, `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer` | the six SOC repositories | |
| `HostLogs` | `logs:CreateLogStream`, `logs:PutLogEvents`, `logs:DescribeLogStreams` | log groups `/soc/prod/*` | |
| `AssumeFunctionRoles` | `sts:AssumeRole` | the nine function role ARNs | |

Notes:

- Used by: the host operating system (Docker image pull, SSM agent, credential broker).
- `HostLogs` has no `logs:CreateLogGroup`. The only groups Terraform creates under `/soc/prod/` are the two OpenSearch groups. No host or container log group exists, and nothing in the code ships host logs. The permission is currently unused.
- Any process on the host that can reach instance metadata can assume **any** of the nine function roles, including `opensearch-admin` and `db-migrator`. Separation between containers depends on the hop limit and on host file permissions, not on IAM.

---

## 3. Function roles

File: `modules/iam/main.tf:83-110`. Policies: `environments/prod/main.tf`.

**Trust (all nine):** the instance role `soc-prod-host` (`AWS` principal). No condition, no external ID, no session tag. Maximum session duration 3600 seconds. Each role has one inline policy named `least-privilege`.

### 3.1 `soc-prod-collector-publisher`

Used by: container `kinesis-publisher`. Policy: `main.tf:89-122`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `PublishToEventStream` | `kinesis:PutRecords`, `kinesis:PutRecord`, `kinesis:DescribeStreamSummary`, `kinesis:ListShards` | stream `soc-fortigate-events-prod` | |
| `EncryptForStream` | `kms:GenerateDataKey` | `data` key | `kms:ViaService = kinesis.ap-south-1.amazonaws.com` |
| `CollectorMetrics` | `cloudwatch:PutMetricData` | `*` | `cloudwatch:namespace = SOC/Collector` |

No database access. No S3 access. The `collector` (receiver) container has no role and no credentials at all.

### 3.2 `soc-prod-backend`

Used by: container `backend`. Policy: `main.tf:241-273`. Database role: `soc_api`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:<db resource id>/soc_api` | |
| `SearchEvents` | `es:ESHttpPost` | `domain/soc-prod-events/soc-events-*/_search` | |
| `DownloadReports` | `s3:GetObject` | `soc-prod-reports-<account>/reports/*` | |
| `DecryptReports` | `kms:Decrypt` | `data` key | `kms:ViaService = s3.ap-south-1.amazonaws.com` |
| `ReadMetricsForHealthPage` | `cloudwatch:GetMetricData` | `*` (no resource-level control exists for this action) | |

The backend has no SQS permission. It requests AI investigations and reports by writing database rows.

### 3.3 `soc-prod-detection-worker`

Used by: container `detection-worker`. Policy: `main.tf:152-209`. Database role: `soc_worker`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ReadEventStream` | `kinesis:GetRecords`, `kinesis:GetShardIterator`, `kinesis:ListShards`, `kinesis:DescribeStreamSummary` | the stream | |
| `DecryptStream` | `kms:Decrypt` | `data` key | `kms:ViaService = kinesis...` |
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_worker` | |
| `PublishAlerts` | `sns:Publish` | topics `soc-prod-alerts`, `soc-prod-escalation` | |
| `EncryptAlerts` | `kms:GenerateDataKey`, `kms:Decrypt` | `data` key | `kms:ViaService = sns...` |
| `DetectionMetrics` | `cloudwatch:PutMetricData` | `*` | namespace `SOC/Detection` |

### 3.4 `soc-prod-opensearch-indexer`

Used by: container `opensearch-indexer`. Policy: `main.tf:211-239`. Database role: `soc_indexer`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ReadEventStream`, `DecryptStream` | same as 3.3 | | |
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_indexer` | |
| `BulkIndex` | `es:ESHttpPost` | `domain/soc-prod-events/_bulk` | |
| `CheckIndexTemplate` | `es:ESHttpGet` | `domain/soc-prod-events/_index_template/soc-events` | |
| `IndexerMetrics` | `cloudwatch:PutMetricData` | `*` | namespace `SOC/Indexer` |

### 3.5 `soc-prod-opensearch-admin`

Used by: one-shot container `opensearch-setup` (compose profile `setup`). Policy: `main.tf:275-281`.

| Statement | Actions | Resource |
|---|---|---|
| `AdministerSearchDomainOverHttp` | `es:ESHttp*` | `domain/soc-prod-events/*` |

This role is also the fine-grained access control **master user** of the domain (`modules/opensearch/main.tf:151-157`). It can do anything inside the domain. It has no database access. Its credentials file is refreshed by the broker because `deployment/host/install-host.sh` writes a line for every function role, this one included, to `/etc/soc/broker.conf`.

### 3.6 `soc-prod-db-migrator`

Used by: one-shot container `db-migrate` (compose profile `migrate`). Policy: `main.tf:129-141`.

| Statement | Actions | Resource |
|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_migrator` |

`soc_migrator` owns the schema. Nothing else is granted in AWS.

### 3.7 `soc-prod-ai-worker`

Used by: container `ai-worker` (compose profile `ai`). Policy: `main.tf:370-406`. Database role: `soc_ai`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_ai` | |
| `InvestigationQueue` | `sqs:SendMessage`, `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:ChangeMessageVisibility`, `sqs:GetQueueAttributes` | queue `soc-prod-ai-investigations` (not the dead-letter queue) | |
| `QueueEncryption` | `kms:GenerateDataKey`, `kms:Decrypt` | `data` key | `kms:ViaService = sqs...` |
| `InvokeInvestigationAgent` | `bedrock-agentcore:InvokeAgentRuntime` | `runtime/soc_prod_investigator-*` | |
| `AiMetrics` | `cloudwatch:PutMetricData` | `*` | namespace `SOC/AI` |

It cannot call a model, search events or read the archive. Whether the ARN pattern `runtime/soc_prod_investigator-*` matches the real runtime and endpoint ARNs is UNVERIFIED.

### 3.8 `soc-prod-report-worker`

Used by: container `report-worker` (compose profile `reports`). Policy: `main.tf:292-341`. Database role: `soc_report`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_report` | |
| `StoreReports` | `s3:PutObject`, `s3:GetObject` | `soc-prod-reports-<account>/reports/*` | |
| `EncryptReports` | `kms:GenerateDataKey`, `kms:Decrypt` | `data` key | `kms:ViaService` = S3 or SQS |
| `SchedulerTicks` | `sqs:ReceiveMessage`, `sqs:DeleteMessage`, `sqs:GetQueueAttributes` | queue `soc-prod-report-ticks` | |
| `DailyEventStatistics` | `es:ESHttpPost` | `domain/soc-prod-events/soc-events-*/_search` | |
| `ArchiveDeliveryFigures` | `cloudwatch:GetMetricData` | `*` | |
| `ReportMetrics` | `cloudwatch:PutMetricData` | `*` | namespace `SOC/Reports` |

### 3.9 `soc-prod-health-worker`

Used by: container `health-worker`. Policy: `main.tf:343-356`. Database role: `soc_health`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_health` | |
| `PlatformMetrics` | `cloudwatch:PutMetricData` | `*` | namespace `SOC/Platform` |

### 3.10 Containers with no AWS role

`collector`, `frontend`, `reverse-proxy`. They mount no credentials file (services `collector`, `frontend` and `reverse-proxy` in `docker-compose.yml`).

---

## 4. Agent role `soc-prod-ai-agent`

File: `modules/ai-runtime/main.tf:26-91`. Evidence policy: `environments/prod/main.tf:410-481`. Always created, even when the runtime is not. Database role: `soc_ai_reader`.

**Trust:** `bedrock-agentcore.amazonaws.com`, with `aws:SourceAccount = <account>` and `aws:SourceArn` like `arn:aws:bedrock-agentcore:ap-south-1:<account>:*`. The module says the trust policy follows AWS documentation and is UNVERIFIED in the target account.

Used by: the agent container running in Bedrock AgentCore Runtime. It does not run on the host and the host cannot assume this role.

Inline policy `agentcore-platform`:

| Statement | Actions | Resource |
|---|---|---|
| `EcrAuth` | `ecr:GetAuthorizationToken` | `*` |
| `PullAgentImage` | `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer` | repository `soc-prod/ai-agent` |
| `RuntimeLogGroups` | `logs:CreateLogGroup`, `logs:DescribeLogStreams` | log groups `/aws/bedrock-agentcore/runtimes/*` |
| `RuntimeLogStreams` | `logs:CreateLogStream`, `logs:PutLogEvents` | log streams in those groups |

Inline policy `least-privilege`:

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ConnectAsOneDatabaseUser` | `rds-db:connect` | `dbuser:.../soc_ai_reader` | |
| `InvokeApprovedModelsOnly` | `bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream` | exactly the ARNs in `ai_model_resource_arns` | Statement is absent while the list is empty (the default) |
| `ApplyGuardrail` | `bedrock:ApplyGuardrail` | `ai_guardrail_arn` | Statement is absent while the ARN is null (the default) |
| `SearchEvents` | `es:ESHttpPost` | `domain/soc-prod-events/soc-events-*/_search` | |
| `ArchiveQueries` | `athena:StartQueryExecution`, `athena:GetQueryExecution`, `athena:GetQueryResults`, `athena:StopQueryExecution` | workgroup `soc-prod` | |
| `ArchiveCatalog` | `glue:GetDatabase`, `glue:GetTable`, `glue:GetPartitions` | the catalog, database `soc_prod`, table `soc_prod/raw_events` | |
| `ReadRawArchive` | `s3:GetObject` | raw bucket, prefix `raw/source=fortianalyzer/` | |
| `ListArchiveBuckets` | `s3:ListBucket`, `s3:GetBucketLocation` | raw bucket, Athena results bucket | |
| `AthenaResults` | `s3:GetObject`, `s3:PutObject`, `s3:AbortMultipartUpload` | Athena results bucket, all keys | |
| `ArchiveEncryption` | `kms:Decrypt`, `kms:GenerateDataKey` | `data` key | `kms:ViaService = s3...` |

The role has no write access to any SOC data store except Athena result files. No SNS, SQS, Kinesis, IAM, EC2 or SSM. Model ARNs may not contain a wildcard in the model name (`variables.tf:359-362`). No model is approved in the code.

---

## 5. Service roles

### 5.1 `soc-prod-raw-archive-delivery` (Firehose)

File: `modules/firehose/main.tf:37-117`.

**Trust:** `firehose.amazonaws.com`, with `sts:ExternalId = <account>`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `ReadSourceStream` | `kinesis:DescribeStream`, `kinesis:GetShardIterator`, `kinesis:GetRecords`, `kinesis:ListShards` | the stream | |
| `DecryptSourceStream` | `kms:Decrypt` | `data` key | `kms:ViaService = kinesis...` |
| `WriteArchiveObjects` | `s3:AbortMultipartUpload`, `s3:GetBucketLocation`, `s3:GetObject`, `s3:ListBucket`, `s3:ListBucketMultipartUploads`, `s3:PutObject` | raw bucket and its objects | |
| `EncryptArchiveObjects` | `kms:GenerateDataKey`, `kms:Decrypt` | `data` key | `kms:ViaService = s3...` |
| `WriteDeliveryLogs` | `logs:PutLogEvents` | streams of `/aws/kinesisfirehose/soc-prod-raw-archive` | |

### 5.2 `soc-prod-report-scheduler` (EventBridge Scheduler)

File: `modules/report-scheduler/main.tf:8-48`.

**Trust:** `scheduler.amazonaws.com`, with `aws:SourceAccount = <account>`.

| Statement | Actions | Resource | Condition |
|---|---|---|---|
| `SendTick` | `sqs:SendMessage` | queue `soc-prod-report-ticks` | |
| `EncryptTick` | `kms:GenerateDataKey`, `kms:Decrypt` | `data` key | **none** (no `kms:ViaService`, unlike every other role) |

### 5.3 `soc-prod-rds-monitoring` (RDS Enhanced Monitoring)

File: `modules/rds/main.tf:68-89`. Created only when `db_enhanced_monitoring_interval > 0` (default 60).

**Trust:** `monitoring.rds.amazonaws.com`. No condition.
**Policy:** AWS managed `AmazonRDSEnhancedMonitoringRole`.

### 5.4 OpenSearch service-linked role

`AWSServiceRoleForAmazonOpenSearchService` is created only when `opensearch_create_service_linked_role = true` (default `false`). Whether the account already has it is UNVERIFIED.

---

## 6. Resource policies

These limit access from the resource side.

| Resource | Statement | Effect |
|---|---|---|
| All 8 KMS keys (`modules/kms/main.tf:9-17`) | `EnableIamPolicies` | Account root gets `kms:*`. Key use is then decided by role policies. |
| KMS `ops` key | `AllowServiceUse` | `cloudwatch.amazonaws.com` may encrypt and decrypt, same account only |
| KMS `logs` key | `AllowServiceUse` | `logs.ap-south-1.amazonaws.com` may encrypt and decrypt, same account only |
| All 4 S3 buckets (`modules/s3/main.tf:118-186`) | `DenyInsecureTransport` | Deny all S3 actions without TLS |
| Raw archive bucket | `DenyObjectDeletion` | Deny `s3:DeleteObject`, `s3:DeleteObjectVersion` for everyone. Exception only for ARNs in `archive_delete_allowed_principal_arns` (default empty). Lifecycle expiry still works. |
| Access-log bucket | `AllowS3ServerAccessLogs` | `logging.s3.amazonaws.com` may write under `s3-access/`, same account, from the other three buckets only |
| State bucket (`bootstrap/main.tf:96-118`) | `DenyInsecureTransport` | Deny all S3 actions without TLS |
| SNS `alerts`, `escalation` (`modules/sns/main.tf`) | `PublishersOnly` | `soc-prod-detection-worker` may publish |
| SNS `operations` | `ServicePublishers` | `cloudwatch.amazonaws.com` may publish, same account only |
| All SNS topics | `DenyInsecureTransport` | Deny publish without TLS |
| All 4 SQS queues (`modules/sqs/main.tf:36-64`) | `DenyInsecureTransport` | Deny all SQS actions without TLS. No allow statement: access comes from role policies. |
| OpenSearch domain (`modules/opensearch/main.tf:90-100`) | `NamedRolesOnly` | `es:ESHttp*` allowed for five roles only: `opensearch-admin`, `opensearch-indexer`, `backend`, `report-worker`, `ai-agent` |
| CloudWatch Logs resource policy `soc-prod-opensearch-logs` | `OpenSearchLogDelivery` | `es.amazonaws.com` may write to the two OpenSearch log groups, for this domain only |

OpenSearch has a second layer. Inside the domain, fine-grained access control roles (`soc_indexer`, `soc_reader`) decide what each IAM role may do. These are **not** Terraform resources. They are applied by `python -m soc_workers.indexer.setup --security` using `SOC_INDEXER_ROLE_ARN` and `SOC_READER_ROLE_ARN` (service `opensearch-setup` in `docker-compose.yml`, `outputs.tf:112-115`). Until that job has run, the client roles pass the domain policy but have no rights inside the domain. NOT APPLIED.

---

## 7. Database login model

### 7.1 How a container logs in

1. RDS has IAM database authentication on and `rds.force_ssl = 1` (`modules/rds/main.tf:44-47,113`).
2. The container reads its role credentials from `/run/creds/credentials.json`.
3. It asks the RDS SDK for a short-lived login token (`backend/soc_backend/db.py:15`). The token is signed locally with the role credentials.
4. It connects to PostgreSQL with `SOC_DB_AUTH=iam`, `SOC_DB_SSLMODE=verify-full`, and the RDS certificate bundle at `/etc/soc/rds/global-bundle.pem`.
5. RDS accepts the token only if the role has `rds-db:connect` for that exact database user.

No database password is stored for any application role. The only password is the master password, generated and kept by RDS in Secrets Manager (`modules/rds/main.tf:109-112`). It is needed once, to run `database/roles.sql`. No role in this Terraform is granted `secretsmanager:GetSecretValue`, so reading it is a manual, break-glass action by an administrator.

### 7.2 One IAM role, one database role

Source: `environments/prod/main.tf:129-141`. Resource form: `arn:aws:rds-db:ap-south-1:<account>:dbuser:<db resource id>/<user>`.

| IAM role | May connect as | Container | `SOC_DB_USER` in compose |
|---|---|---|---|
| `soc-prod-backend` | `soc_api` | `backend` | `soc_api` |
| `soc-prod-db-migrator` | `soc_migrator` | `db-migrate` | `soc_migrator` |
| `soc-prod-detection-worker` | `soc_worker` | `detection-worker` | `soc_worker` |
| `soc-prod-opensearch-indexer` | `soc_indexer` | `opensearch-indexer` | `soc_indexer` |
| `soc-prod-ai-worker` | `soc_ai` | `ai-worker` | `soc_ai` |
| `soc-prod-ai-agent` | `soc_ai_reader` | agent runtime | `soc_ai_reader` (set by Terraform, `main.tf:781`) |
| `soc-prod-report-worker` | `soc_report` | `report-worker` | `soc_report` |
| `soc-prod-health-worker` | `soc_health` | `health-worker` | `soc_health` |

`collector-publisher` and `opensearch-admin` have no database access.

### 7.3 PostgreSQL roles and grants

Source: `database/roles.sql`. Run by a database administrator, before the first migration and again after every migration. On RDS, `GRANT rds_iam TO ...` must also be run for all eight roles (`roles.sql:25-26`). NOT APPLIED. NOT TESTED on RDS.

All eight roles are `LOGIN` roles with no password and `CONNECT` on the database.

| Role | Grants |
|---|---|
| `soc_migrator` | `USAGE, CREATE` on schema `public`. Owns the objects it creates. Used only for migrations. |
| `soc_api` | `SELECT, INSERT, UPDATE, DELETE` on all tables; `USAGE, SELECT` on all sequences. Then revoked: `UPDATE, DELETE, TRUNCATE` on `audit_events`; `INSERT, UPDATE, DELETE` on `roles`, `permissions`, `role_permissions`, `alembic_version`. |
| `soc_worker` | `SELECT` on `incidents`, `incident_events`, `detection_rules`, `detection_rule_versions`, `detection_results`, `notification_records`, `stream_checkpoints`, `pipeline_dead_letters`, `firewalls`, `ai_investigations`. `INSERT, UPDATE` on `incidents`, `incident_events`, `detection_rules`, `detection_rule_versions`, `detection_results`, `notification_records`, `stream_checkpoints`, `pipeline_dead_letters`. `UPDATE (first_seen_at, last_seen_at)` on `firewalls`. `INSERT` on `ai_investigations`. `INSERT` and `SELECT (id, occurred_at)` on `audit_events`. `USAGE, SELECT` on all sequences. All rights revoked on `user_sessions`, `oidc_login_states`. |
| `soc_indexer` | `SELECT, INSERT, UPDATE` on `stream_checkpoints`. `INSERT` and `SELECT (id, created_at)` on `pipeline_dead_letters`. Nothing else. |
| `soc_ai` | `SELECT` on `incidents`, `ai_investigations`, `ai_tool_calls`, `ai_evidence_references`. `UPDATE` on `ai_investigations`. `INSERT, DELETE` on `ai_tool_calls`, `ai_evidence_references`. `INSERT` and `SELECT (id, occurred_at)` on `audit_events`. |
| `soc_ai_reader` | `SELECT` only, on `incidents`, `incident_events`, `detection_results`, `detection_rules`, `detection_rule_versions`, `firewalls`, `firewall_metadata`, `sites`, `fortianalyzer_instances`. No write anywhere. |
| `soc_report` | `SELECT` on `reports`, `report_schedules`, `event_daily_stats`, `worker_heartbeats`, `incidents`, `incident_assignments`, `incident_decisions`, `sites`, `firewalls`, `detection_rules`, `detection_rule_versions`, `detection_results`, `ai_investigations`, `stream_checkpoints`, `pipeline_dead_letters`, `notification_records`. `SELECT (id, display_name, email)` on `users`. `INSERT, UPDATE` on `reports`, `event_daily_stats`, `worker_heartbeats`. `UPDATE (last_run_at)` on `report_schedules`. `INSERT` and `SELECT (id, occurred_at)` on `audit_events`. |
| `soc_health` | Column-level `SELECT` only: `audit_events (occurred_at, action, outcome)`, `ai_investigations (status, created_at, completed_at)`, `reports (status, completed_at)`, `notification_records (status, updated_at)`, `stream_checkpoints (arrival_at, shard_ended)`. `SELECT, INSERT, UPDATE` on `worker_heartbeats`. |

Points to review:

- `soc_worker` is granted table by table, like the other worker roles. It cannot read `users`, sessions, incident notes, configuration or the content of `audit_events` (only the `id` and `occurred_at` columns, which `INSERT ... RETURNING` needs). The script first revokes `SELECT` on all tables from `soc_worker`, so running it on an existing database removes any wider grant. VERIFIED: `workers/tests/test_detection_pipeline.py::test_worker_role_can_do_its_job_and_nothing_else`.
- `soc_api` and `soc_worker` have `USAGE, SELECT` on all sequences.
- `soc_api` has `DELETE` on every table except the ones revoked above.
- The audit trail is also protected by a trigger that rejects `UPDATE`, `DELETE` and `TRUNCATE` for everyone (stated in `roles.sql:18-20`; the trigger is in the migrations).

### 7.4 Credential broker

Files: `deployment/host/soc-credential-broker.sh`, `.service`, `.timer`. Status: NOT TESTED against AWS (stated in the script). NOT installed by the host bootstrap. `deployment/host/install-host.sh` installs the script and the two systemd units and enables the timer; it is run by hand on the host (file handling tested locally, NOT TESTED on a real host).

| Item | Value |
|---|---|
| Runs as | root, on the host, as a systemd oneshot service |
| Schedule | 30 seconds after boot, then every 15 minutes |
| Input | `/etc/soc/broker.conf`, one line per service: `<service> <role-arn> <numeric-gid>`. Written by `deployment/host/install-host.sh` from `terraform output -json function_role_arns`: one line for each of the nine function roles, with the GID taken from `docker-compose.yml`. |
| Action | `aws sts assume-role` with the instance role, session name `soc-<service>-<hostname>`, duration 3600 s |
| Output | `/run/soc/creds/<service>/credentials.json`, mode `0440`, owner `root:<gid>`; directory mode `0750` |
| On failure | The old file is kept. The script exits with an error. |
| Needs | AWS CLI v2 on the host (not installed by the bootstrap) and a network path to STS |

Each container mounts only its own directory, read-only, at `/run/creds` (`docker-compose.yml`):

| Container | Host directory | Container UID:GID |
|---|---|---|
| `kinesis-publisher` | `/run/soc/creds/kinesis-publisher` | 2002:2002 |
| `backend` | `/run/soc/creds/backend` | 2004:2004 |
| `db-migrate` | `/run/soc/creds/db-migrator` | 2004:2004 |
| `detection-worker` | `/run/soc/creds/detection-worker` | 2003:2003 |
| `opensearch-indexer` | `/run/soc/creds/opensearch-indexer` | 2010:2010 |
| `opensearch-setup` | `/run/soc/creds/opensearch-admin` | 2010:2010 |
| `ai-worker` | `/run/soc/creds/ai-worker` | 2005:2005 |
| `report-worker` | `/run/soc/creds/report-worker` | 2006:2006 |
| `health-worker` | `/run/soc/creds/health-worker` | 2007:2007 |

Points to review:

- `db-migrate` runs with the same UID and GID as `backend` (2004). `opensearch-setup` runs with the same UID and GID as `opensearch-indexer` (2010). If the broker file GIDs follow the container GIDs, the backend user can read the migrator credentials on the host, and the indexer user can read the admin credentials. Inside a container only one directory is mounted, so this matters only for a process that escapes to the host.
- Credentials last 60 minutes and are refreshed every 15 minutes. A container keeps working for up to about 45 minutes after the broker stops.
- The agent runtime does not use the broker. AgentCore supplies its role credentials.

---

## 8. Read-only discovery policy

File: `scripts/discovery/discovery-readonly-policy.json`. Used with `scripts/discovery/aws_readonly_discovery.sh`.

This is **not** a Terraform resource. It is a JSON document to be attached by an account administrator to whoever runs the discovery script. NOT APPLIED. The discovery has not been run, which is why many values in the other documents are UNVERIFIED.

One statement, `Allow`, resource `*`, no condition. All actions are list, describe or get:

| Area | Actions |
|---|---|
| Identity and account | `sts:GetCallerIdentity`, `iam:GetAccountSummary`, `iam:ListAccountAliases`, `organizations:DescribeOrganization` |
| Network | `ec2:Describe*`, `directconnect:Describe*`, `route53:ListHostedZones`, `route53:ListHostedZonesByVPC`, `route53resolver:ListResolverEndpoints`, `route53resolver:ListResolverRules`, `elasticloadbalancing:DescribeLoadBalancers`, `acm:ListCertificates` |
| Compute and storage | `ec2:GetEbsEncryptionByDefault`, `ec2:GetEbsDefaultKmsKeyId`, `ssm:GetParameter`, `ecr:DescribeRepositories`, `s3:ListAllMyBuckets`, `s3:GetAccountPublicAccessBlock`, `kms:ListAliases` |
| Data services | `kinesis:ListStreams`, `kinesis:DescribeLimits`, `firehose:ListDeliveryStreams`, `es:ListDomainNames`, `es:ListVersions`, `es:ListInstanceTypeDetails`, `rds:DescribeDBInstances`, `rds:DescribeDBSubnetGroups`, `rds:DescribeDBEngineVersions`, `rds:DescribeOrderableDBInstanceOptions` |
| Security baseline | `cloudtrail:DescribeTrails`, `cloudtrail:GetTrailStatus`, `guardduty:ListDetectors`, `securityhub:DescribeHub`, `config:DescribeConfigurationRecorders`, `config:DescribeConfigurationRecorderStatus` |
| AI | `bedrock:ListFoundationModels`, `bedrock:ListInferenceProfiles`, `bedrock-agentcore:ListAgentRuntimes` |
| Quotas, cost, tags | `servicequotas:ListServiceQuotas`, `servicequotas:GetServiceQuota`, `budgets:ViewBudget`, `tag:GetResources` |

Points to review:

- `ssm:GetParameter` on `*` can read any plain-text parameter in the account. The script reads one public parameter only (the Ubuntu AMI ID). The resource could be narrowed to that path.
- `ec2:Describe*` includes `DescribeInstanceAttribute`, which returns instance user data.
- The policy grants no write, no data read (no `s3:GetObject`, no `secretsmanager:*`, no `kms:Decrypt`) and no IAM change.

---

## 9. Not defined anywhere

| Item | Status |
|---|---|
| Role for the person or pipeline that runs `terraform apply` | NOT IMPLEMENTED. Required permissions are not written down in the code. |
| Role for operators (console, SSM session, break-glass database access) | NOT IMPLEMENTED |
| Role or user for pushing images to ECR | NOT IMPLEMENTED. No role has `ecr:PutImage`. |
| Permission boundaries, service control policies | NOT IMPLEMENTED |
| Access to the RDS master secret for any role | NOT IMPLEMENTED (manual, by an administrator) |
| Bedrock model access or model choice | NOT IMPLEMENTED. `ai_model_resource_arns` defaults to empty. |
