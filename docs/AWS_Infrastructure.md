# AWS Infrastructure Reference

> **Status: NOT APPLIED.** Nothing described here exists in AWS. The Terraform has only been checked with `terraform validate` and `terraform test` against a mocked provider (`infrastructure/terraform/environments/prod/tests/*.tftest.hcl`). No `plan` or `apply` has been run against an account.
> Every value below is read from the code. Values marked UNVERIFIED depend on something that has not been checked in the target account.

Status words used in this document:

| Word | Meaning |
|---|---|
| NOT APPLIED | Defined in Terraform, never created |
| UNVERIFIED | Depends on something not available (account, Region check, discovery output) |
| NOT IMPLEMENTED | Not in the code at all |

Source of truth:

- `infrastructure/terraform/bootstrap/main.tf` (state bucket, run once, local state)
- `infrastructure/terraform/environments/prod/main.tf`, `variables.tf`, `versions.tf`, `outputs.tf`
- `infrastructure/terraform/modules/*/main.tf`

Region is fixed to `ap-south-1` by a validation rule (`environments/prod/variables.tf:1-9`). Names use the prefix `soc-<environment>`; with the default `environment = "prod"` that is `soc-prod`. `<account>` below is the 12-digit account ID.

Provider: `hashicorp/aws ~> 6.75`, Terraform `>= 1.10.0, < 2.0.0` (`environments/prod/versions.tf`). All resources get the default tags `Project`, `Environment`, `Owner`, `CostCenter`, `DataClassification`, `ManagedBy`.

---

## 1. Open decisions: variables with no default

These must be set in `terraform.tfvars` before a plan is possible. There is no value for them anywhere in the code.

| Variable | File:line | What it is | Rule enforced by the code |
|---|---|---|---|
| `expected_account_id` | `environments/prod/variables.tf:11` | Account the configuration may run against | 12 digits; the provider refuses any other account |
| `owner` | `variables.tf:29` | Owner tag | none |
| `cost_center` | `variables.tf:34` | Cost-allocation tag | none |
| `vpc_id` | `variables.tf:45` | Existing VPC, routable from the FortiAnalyzer networks | must look like `vpc-...` |
| `faz_source_cidrs` | `variables.tf:70` | Map of FortiAnalyzer ID to forwarding source CIDR | at least one entry; each no wider than /24 |
| `collector_port` | `variables.tf:83` | TCP port of the collector listener | 1024-65535 |
| `state_bucket_name` (bootstrap) | `bootstrap/main.tf:26` | Name of the Terraform state bucket | none |
| `expected_account_id` (bootstrap) | `bootstrap/main.tf:22` | Same guard for the bootstrap | none |

These have a default, but the default leaves the platform incomplete. They are also open decisions.

| Variable | Default | Effect of the default |
|---|---|---|
| `existing_private_subnet_ids` / `new_private_subnets` | `[]` / `{}` | At least one must be set. The host needs one subnet. The database output requires two subnets (`outputs.tf:81-84`). |
| `ui_client_cidrs` | `[]` | No security group rule for the web interface. Nobody can reach port 443. |
| `interface_endpoint_services` | `[]` | No interface VPC endpoints are created. See section 6. |
| `s3_gateway_route_table_ids` | `[]` | No S3 gateway endpoint is created. |
| `endpoint_private_dns_enabled` | `false` | Standard AWS host names do not resolve to the endpoints. |
| `ai_runtime_image`, `ai_model_id`, `ai_model_resource_arns` | `null`, `null`, `[]` | The AgentCore runtime is not created. The agent role may invoke no model. |
| `alert_subscriptions`, `escalation_subscriptions`, `operations_subscriptions` | `[]` | Topics exist but nobody is notified. |
| `monthly_budget_limit_usd` | `null` | No budget is created. |
| `ami_id` | `null` | The current Canonical Ubuntu 24.04 AMI is read from a public SSM parameter at first apply. |
| `archive_delete_allowed_principal_arns` | `[]` | Nobody can delete raw archive objects by API call. |
| `db_engine_version` | `"17"` | UNVERIFIED for the Region (stated in the variable description). |
| `opensearch_engine_version` | `"OpenSearch_2.19"` | UNVERIFIED for the Region (stated in the variable description). |

---

## 2. Bootstrap (Terraform state)

File: `infrastructure/terraform/bootstrap/main.tf`. Uses local state on purpose. Run once before the main configuration.

| Resource | Name | Key settings |
|---|---|---|
| `aws_kms_key.state` + alias | `alias/soc-terraform-state` | Rotation on. 30-day deletion window. |
| `aws_s3_bucket.state` | `<set in terraform.tfvars>` | `prevent_destroy`. Versioning on. SSE-KMS with the state key, bucket key on. Block Public Access (all four). ACLs off (`BucketOwnerEnforced`). |
| Bucket policy | | Denies any request without TLS. |
| Lifecycle | | Old state versions expire after 90 days. Incomplete uploads abort after 7 days. |

State locking: there is **no DynamoDB lock table**. Locking uses the S3 lock file (`use_lockfile = true` in `environments/prod/backend.hcl.example`). The state key is `faz-soc/prod/foundation.tfstate`.

---

## 3. Compute

### EC2 host — module `modules/ec2`, called as `module.host` (`environments/prod/main.tf:542-572`)

One instance runs the collector and all application containers. It is a single point of failure (tagged `Criticality = poc-single-point-of-failure`).

| Setting | Value | Source |
|---|---|---|
| Name | `soc-prod-host` | `main.tf:545` |
| Instance type | `r7i.2xlarge` (per-AZ availability UNVERIFIED) | `variables.tf:102` |
| AMI | Ubuntu 24.04 amd64 from SSM parameter, or `ami_id`. Later AMI changes are ignored. | `modules/ec2/main.tf:1-7,46` |
| Public IP | None | `modules/ec2/main.tf:20` |
| Instance metadata | IMDSv2 required, hop limit 1 (containers cannot reach it) | `modules/ec2/main.tf:26-31` |
| Detailed monitoring | On | `modules/ec2/main.tf:21` |
| Termination protection | On | `modules/ec2/main.tf:23` |
| Root volume | gp3, 100 GB, encrypted with the `ebs` key | `variables.tf:114` |
| Subnet | `private_subnets[host_subnet_index]`, default index 0 | `main.tf:40` |
| Security group | `soc-prod-host` | section 6 |
| Instance profile | `soc-prod-host` | see `docs/IAM_Permissions.md` |
| User data | `deployment/cloud-init/host-bootstrap.sh.tftpl` | NOT TESTED on a real instance (stated in the file) |

The bootstrap script creates ten service users (UID 2001-2010), mounts the data volumes, installs Docker from `download.docker.com`, and writes `/etc/soc/host.env`. It does **not** install the AWS CLI, the credential broker, or the application. The compose file, the credential broker and `/etc/soc/broker.conf` are installed afterwards by `deployment/host/install-host.sh`, which is run by hand on the host and needs the AWS CLI to be there already.

### EBS data volumes — module `modules/ebs`

| Volume | Size | Mount point | Settings |
|---|---|---|---|
| `soc-prod-spool` | 500 GB (`spool_volume_gb`) | `/var/lib/soc/spool` | gp3, 3000 IOPS, 125 MB/s, encrypted with the `ebs` key, final snapshot on delete |
| `soc-prod-appdata` | 100 GB (`appdata_volume_gb`) | `/var/lib/soc/appdata` | same |

Volumes are separate from the instance so the host can be rebuilt. Attachments never force-detach (`modules/ec2/main.tf:55-64`).

### ECR — module `modules/ecr`

Six repositories: `soc-prod/frontend`, `soc-prod/backend`, `soc-prod/collector`, `soc-prod/workers`, `soc-prod/reverse-proxy`, `soc-prod/ai-agent` (`variables.tf:140-143`, `modules/ecr/main.tf:4`). These are the image names `docker-compose.yml` pulls. A test keeps the two lists the same (`hardening/tests/test_container_policy.py::test_every_image_compose_pulls_is_built_and_has_a_registry_repository`).

| Setting | Value |
|---|---|
| Tag mutability | Immutable |
| Scan on push | On |
| Encryption | KMS, `ecr` key |
| Lifecycle | Untagged images expire after 7 days. Only the 20 newest images are kept. |

---

## 4. Encryption keys — module `modules/kms`

Eight customer managed keys (`environments/prod/main.tf:55-76`). All have rotation on and a 30-day deletion window. Aliases are `alias/soc-prod-<name>`.

| Key | Used by (in this Terraform) |
|---|---|
| `data` | Kinesis stream, raw / Athena-results / reports buckets, Firehose S3 writes, SQS queues, `alerts` and `escalation` topics, Athena results |
| `ebs` | Root volume and both data volumes |
| `rds` | Database storage, Performance Insights, the RDS-managed master secret |
| `opensearch` | OpenSearch encryption at rest |
| `ecr` | Container image repositories |
| `ops` | `operations` SNS topic. The key policy also lets `cloudwatch.amazonaws.com` use it. |
| `logs` | CloudWatch log groups (Firehose, OpenSearch). The key policy also lets `logs.ap-south-1.amazonaws.com` use it. |
| `secrets` | **Not referenced by any resource.** The key is created but unused. |

Key policy: full control is delegated to IAM in the same account (`modules/kms/main.tf:9-17`). Who may use each key is then decided by the role policies.

---

## 5. Data plane

### Kinesis Data Streams — module `modules/kinesis`

| Setting | Value |
|---|---|
| Name | `soc-fortigate-events-prod` (`kinesis_stream_name`) |
| Mode | `PROVISIONED`, 6 shards (a sizing hypothesis, not measured) |
| Retention | 168 hours |
| Encryption | KMS, `data` key |
| Shard-level metrics | Off |

### Firehose — module `modules/firehose`

| Setting | Value |
|---|---|
| Name | `soc-prod-raw-archive` |
| Source | The Kinesis stream above |
| Destination | Raw archive bucket, `extended_s3` |
| Prefix | `raw/source=fortianalyzer/year=YYYY/month=MM/day=dd/hour=HH/` (UTC) |
| Error prefix | `errors/raw/<error type>/year=.../` |
| Buffering | 128 MB or 300 seconds |
| Format | GZIP, file extension `.ndjson.gz`. No transformation, no Lambda. |
| Encryption | KMS, `data` key |
| Logs | Log group `/aws/kinesisfirehose/soc-prod-raw-archive`, 30 days, `logs` key, stream `S3Delivery` |
| Role | `soc-prod-raw-archive-delivery` |

### S3 — module `modules/s3`

All four buckets: Block Public Access (all four settings), ACLs off, TLS-only bucket policy, `force_destroy = false`, incomplete uploads abort after 7 days.

| Bucket | Name | Encryption | Versioning | Current objects expire | Old versions expire | Other |
|---|---|---|---|---|---|---|
| Raw archive | `soc-prod-raw-archive-<account>` | SSE-KMS `data` | On | 90 days (`raw_archive_retention_days`, minimum 90) | 7 days | Bucket policy denies `DeleteObject` and `DeleteObjectVersion` for everyone. No Standard-IA transition by default. |
| Athena results | `soc-prod-athena-results-<account>` | SSE-KMS `data` | Off | 30 days | 7 days | |
| Reports | `soc-prod-reports-<account>` | SSE-KMS `data` | On | 365 days (`report_retention_days`) | 30 days | |
| Access logs | `soc-prod-s3-access-logs-<account>` | SSE-S3 (AES256) | Off | 90 days (`access_log_retention_days`) | 7 days | Receives server access logs of the other three under `s3-access/<bucket key>/`. |

Not configured: Object Lock, replication, a "normalized" bucket.

### Glue and Athena — module `modules/glue-athena`

| Resource | Name | Key settings |
|---|---|---|
| Glue database | `soc_prod` | |
| Glue table | `raw_events` | External table over the raw prefix. JSON SerDe, gzip. Partition projection on year/month/day/hour, years 2026-2035. No crawler. A malformed line fails the query. |
| Athena workgroup | `soc-prod` | Configuration enforced. Scan limit 10 GiB per query (`athena_bytes_scanned_cutoff_per_query`). Results in `s3://soc-prod-athena-results-<account>/athena/`, SSE-KMS `data`. |

### RDS PostgreSQL — module `modules/rds`

| Setting | Value |
|---|---|
| Identifier | `soc-prod-db` |
| Engine | PostgreSQL `17` (UNVERIFIED for the Region), parameter family `postgres17` |
| Class | `db.m7g.large` |
| Storage | gp3, 100 GB, autoscaling up to 200 GB, encrypted with the `rds` key |
| Multi-AZ | On (`db_multi_az`) |
| Public access | Off |
| Database / master user | `soc` / `soc_master` |
| Master password | Generated and stored by RDS in Secrets Manager, encrypted with the `rds` key. Not in Terraform variables or state. |
| IAM database authentication | On |
| Parameters | `rds.force_ssl = 1`, `log_connections = 1`, `log_disconnections = 1`, `log_min_duration_statement = 2000` |
| Backups | 14 days (`db_backup_retention_days`, 7-35). Window `19:00-20:00`. |
| Maintenance | `sun:20:30-sun:21:30`. Minor upgrades automatic, major upgrades blocked. |
| Deletion | Deletion protection on. Final snapshot `soc-prod-db-final`. |
| Monitoring | Performance Insights 7 days (`rds` key). Enhanced Monitoring every 60 s with role `soc-prod-rds-monitoring`. |
| Log export | `postgresql`, `upgrade` to CloudWatch Logs. Terraform does not create these log groups, so their retention and encryption are not set by this code. |
| CA | `rds-ca-rsa2048-g1` |
| Subnet group / security group | `soc-prod-db` / `soc-prod-db` |
| Restore | `db_restore_snapshot_identifier` creates the instance from a snapshot. Default `null`. |

The PostgreSQL roles and grants are not created by Terraform. They come from `database/roles.sql`, run by hand. See `docs/IAM_Permissions.md`.

### OpenSearch — module `modules/opensearch`

| Setting | Value |
|---|---|
| Domain | `soc-prod-events` |
| Version | `OpenSearch_2.19` (UNVERIFIED for the Region) |
| Data nodes | 3 x `r7g.xlarge.search`, gp3 400 GB each, 3000 IOPS, 125 MB/s (sizing hypothesis, not measured) |
| Dedicated masters | 3 x `m7g.large.search` |
| Placement | VPC only. One subnet per Availability Zone, at most three. Zone awareness on when more than one zone. |
| Encryption | At rest with the `opensearch` key. Node-to-node on. HTTPS enforced, `Policy-Min-TLS-1-2-2019-07`. |
| Access control | Fine-grained access control on. Internal user database off. Master user is the IAM role `soc-prod-opensearch-admin`. |
| Domain access policy | Only five named IAM roles may send requests. See `docs/IAM_Permissions.md`. |
| Logs | Audit and application logs to `/soc/prod/opensearch/audit` and `/soc/prod/opensearch/application`, 90 days, `logs` key |
| Software updates | Automatic updates off |
| Service-linked role | Created only if `opensearch_create_service_linked_role = true` (default `false`). Whether the account already has it is UNVERIFIED. |

Index template, 7-day retention policy and the in-domain access roles are not Terraform resources. They are applied by the `opensearch-setup` container (service `opensearch-setup` in `docker-compose.yml`).

---

## 6. Network — modules `modules/network`, `modules/vpc-endpoints`

The VPC is **read, not created** (`modules/network/main.tf:1-8`). The code creates no VPC, internet gateway, NAT gateway, Transit Gateway attachment, Direct Connect resource or route.

| Resource | Created when | Notes |
|---|---|---|
| Private subnets | Only for entries in `new_private_subnets` | Each is associated with an **existing** route table. No public IP on launch. |
| Security group `soc-prod-host` | Always | Rules in `docs/Network_Firewall_Matrix.md` |
| Security group `soc-prod-vpce` | Always | For interface endpoints |
| Security group `soc-prod-db` | Always | `modules/rds/main.tf:13` |
| Security group `soc-prod-opensearch` | Always | `modules/opensearch/main.tf:27` |
| Security group `soc-prod-ai-agent` | Always | `modules/ai-runtime/main.tf:94` |
| Interface VPC endpoints | One per entry in `interface_endpoint_services`. **Default: none.** | In all private subnets, with the `soc-prod-vpce` group |
| S3 gateway endpoint | Only when `s3_gateway_route_table_ids` is not empty. **Default: none.** | Adds routes to existing route tables. Needs its own approval (stated in the module). |

---

## 7. Messaging and scheduling

### SNS — module `modules/sns` (called twice)

| Topic | Key | Who may publish | Subscriptions |
|---|---|---|---|
| `soc-prod-alerts` | `data` | Role `soc-prod-detection-worker` | `alert_subscriptions` (default none) |
| `soc-prod-escalation` | `data` | Role `soc-prod-detection-worker` | `escalation_subscriptions` (default none) |
| `soc-prod-operations` | `ops` | `cloudwatch.amazonaws.com`, same account only | `operations_subscriptions` (default none) |

All topic policies deny publishing without TLS.

### SQS — module `modules/sqs` (called twice)

| Queue | Visibility timeout | Retention | Dead-letter queue |
|---|---|---|---|
| `soc-prod-ai-investigations` | 480 s (`ai_invoke_timeout_seconds` 300 + 180) | 4 days | `soc-prod-ai-investigations-dlq`, after 5 receives, kept 14 days |
| `soc-prod-report-ticks` | 120 s | 1 hour | `soc-prod-report-ticks-dlq`, after 5 receives, kept 14 days |

All queues: KMS `data` key, long polling 20 s, maximum message size 4096 bytes, queue policy denies requests without TLS.

### EventBridge Scheduler — module `modules/report-scheduler`

One schedule, `soc-prod-report-tick`, `rate(5 minutes)`, enabled by default. It sends `{"type":"report-tick"}` to the report queue using the role `soc-prod-report-scheduler`. There are no per-report schedules in AWS.

---

## 8. AI runtime — module `modules/ai-runtime`

| Resource | Created when | Key settings |
|---|---|---|
| Role `soc-prod-ai-agent` | Always | See `docs/IAM_Permissions.md` |
| Security group `soc-prod-ai-agent` | Always | No inbound rules |
| AgentCore runtime `soc_prod_investigator` | Only when `ai_runtime_image` is set | Container from the `ai-agent` repository. VPC network mode, all private subnets. Protocol HTTP. Idle timeout 300 s, maximum session lifetime 1800 s. |
| AgentCore runtime endpoint `live` | Only when `ai_runtime_image` is set | Invoked by the AI worker |

The module states it is NOT TESTED against AWS (`modules/ai-runtime/main.tf:7-10`). The trust policy and the permissions AgentCore itself needs are UNVERIFIED. No model is chosen in the code.

---

## 9. Monitoring and cost

### CloudWatch — module `modules/monitoring`, plus alarms in `modules/sqs`

- 30 alarms named `soc-prod-<key>` (`modules/monitoring/main.tf:20-186`). All send ALARM and OK to the `operations` topic.
- 4 queue alarms: `-dlq-not-empty` and `-backlog-age` for each of the two queues.
- One dashboard, `soc-prod-platform`.
- Custom metric namespaces expected from the containers: `SOC/Collector`, `SOC/Platform`. Other namespaces written by containers (`SOC/Detection`, `SOC/Indexer`, `SOC/AI`, `SOC/Reports`) have no alarms.

Default thresholds (`modules/monitoring/variables.tf:40-61`, `environments/prod/main.tf:848-852`):

| Threshold | Default |
|---|---|
| CPU (host, database) | 85 % |
| Host memory | 90 % |
| Host disks | 85 % |
| Spool warning / critical | 50 % / 80 % |
| Collector silent | 600 s |
| Ingestion stopped | 15 minutes |
| Kinesis consumer lag | 900 000 ms |
| Worker lag | 900 s |
| Archive delivery delay | 1800 s |
| Database free storage | below 15 % of allocated (about 15 GB at 100 GB) |
| Database connections | 150 |
| OpenSearch free storage | below 20 % of one node volume (about 80 GB at 400 GB) |
| OpenSearch yellow | 30 minutes |
| AI queue depth | 100 messages |
| AI failures | 3 in 15 minutes |
| Sign-in failures | 50 in 5 minutes |

Log groups created by Terraform: the Firehose group (30 days) and the two OpenSearch groups (90 days). **No log group is created for host or container logs.** Containers log to local `json-file` (`deployment/docker/daemon.json`, block `x-hardened` in `docker-compose.yml`).

### Budget

`aws_budgets_budget.monthly` (`environments/prod/main.tf:856-883`) is created only when `monthly_budget_limit_usd` is set. Default: not created.

---

## 10. IAM roles (summary)

Fourteen roles are defined (the agent runtime role is always created). Details are in `docs/IAM_Permissions.md`.

| Role | Module |
|---|---|
| `soc-prod-host` (+ instance profile) | `modules/iam` |
| `soc-prod-collector-publisher`, `-backend`, `-detection-worker`, `-opensearch-indexer`, `-opensearch-admin`, `-db-migrator`, `-ai-worker`, `-report-worker`, `-health-worker` | `modules/iam` (policies in `environments/prod/main.tf`) |
| `soc-prod-ai-agent` | `modules/ai-runtime` |
| `soc-prod-raw-archive-delivery` | `modules/firehose` |
| `soc-prod-report-scheduler` | `modules/report-scheduler` |
| `soc-prod-rds-monitoring` | `modules/rds` |

---

## 11. Deliberately not created

Checked by listing every `resource` type under `infrastructure/terraform`. None of the following appears.

| Not created | Status | Note |
|---|---|---|
| CloudTrail trail | NOT IMPLEMENTED | Whether an organisation trail covers the account is UNVERIFIED |
| GuardDuty detector | NOT IMPLEMENTED | Same |
| Security Hub | NOT IMPLEMENTED | Same |
| AWS Config recorder or rules | NOT IMPLEMENTED | Same |
| VPC, internet gateway, NAT gateway, routes, route tables | NOT IMPLEMENTED | The existing VPC and route tables are reused. The host security group has no `0.0.0.0/0` egress. |
| Direct Connect, Transit Gateway, VPN resources | NOT IMPLEMENTED | Existing connectivity is assumed. UNVERIFIED. |
| Load balancer (ALB/NLB), target groups | NOT IMPLEMENTED | Clients reach the reverse proxy on the host directly |
| ACM certificate, Route 53 zone or record | NOT IMPLEMENTED | The TLS certificate source is an open decision (`reverse-proxy/nginx.conf:5-6`) |
| WAF | NOT IMPLEMENTED | |
| Secrets Manager secrets | NOT IMPLEMENTED | Only the RDS-managed master secret exists. The `secrets` KMS key is unused. |
| DynamoDB state lock table | NOT IMPLEMENTED | S3 lock file is used |
| VPC flow logs | NOT IMPLEMENTED | |
| Lambda functions | NOT IMPLEMENTED | |
| AWS Backup plan, EBS snapshot schedule (DLM) | NOT IMPLEMENTED | RDS automated backups only |
| Log groups, metric filters or agents for host and container logs | NOT IMPLEMENTED | |
| Bedrock model access, guardrail, invocation logging | NOT IMPLEMENTED | A guardrail ARN can be passed in; none is created |
| S3 Object Lock, cross-Region replication | NOT IMPLEMENTED | |
| Interface VPC endpoints, S3 gateway endpoint | NOT APPLIED and **empty by default** | Module exists; lists default to empty |
| Cost budget | NOT APPLIED and **off by default** | |

---

## 12. Things a reviewer should know before the first plan

1. **AWS API reachability is not provided by default.** The host and agent security groups allow HTTPS only to the VPC CIDR and the S3 prefix list. With `interface_endpoint_services = []` and no S3 gateway endpoint, nothing in this Terraform gives the host a path to Kinesis, STS, ECR, SSM, SNS, SQS, CloudWatch or Bedrock. Endpoints that already exist in the VPC may cover this. UNVERIFIED until the read-only discovery has been run.
2. **Host bootstrap needs outbound access the security group does not allow.** `deployment/cloud-init/host-bootstrap.sh.tftpl:57-73` downloads Docker from `download.docker.com` and the Ubuntu archive. The script says a proxy, NAT or mirror is needed. None is defined here.
3. Sizes for Kinesis shards, the spool volume and OpenSearch are planning hypotheses. The variable descriptions say they must be recalculated from real FortiAnalyzer logs.
