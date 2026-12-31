# 08 — Resource Inventory (planned)

Status: **PLANNED — none of these exist.** Nothing is created before explicit approval. Naming pattern: `soc-<component>-<env>`; standard tags `Project=faz-soc`, `Environment`, `Owner`, `CostCenter`, `ManagedBy=terraform`, `DataClassification`.

| # | Terraform module | Resources | New / reuse | Paid |
|---|---|---|---|---|
| 1 | network | Data sources for existing VPC/TGW/DX routing; new private subnets, route tables, security groups | Reuse VPC and routing if discovery allows; new subnets/SGs | No |
| 2 | vpc-endpoints | S3 gateway endpoint; interface endpoints: kinesis-streams, sqs, sns, secretsmanager, kms, logs, monitoring, ecr.api, ecr.dkr, ssm, ssmmessages, ec2messages, sts, bedrock-agentcore, athena, glue, events | Reuse existing endpoints where present | Yes |
| 3 | kms | Customer managed keys: data (S3/Kinesis/SQS/SNS), ebs, rds, opensearch, logs, secrets | New | Yes |
| 4 | iam | Instance role + per-function roles (collector-publish, detection, api, ai-worker, report, health), Firehose delivery role, AgentCore execution role, EventBridge Scheduler role | New | No |
| 5 | ec2 | 1× r7i.2xlarge, Ubuntu 24.04, IMDSv2 required, no public IP, SSM managed | New | Yes |
| 6 | ebs | Root 100 GB, spool 500 GB, application data 100 GB — gp3, encrypted | New | Yes |
| 7 | ecr | Repositories: frontend, backend, collector, worker, reverse-proxy, ai-agent; scan on push; immutable tags | New | Yes (small) |
| 8 | kinesis | Stream `soc-fortigate-events-prod`, KMS encryption, shard count and retention as variables | New | Yes |
| 9 | firehose | Delivery stream, Kinesis source → S3, GZIP, error prefix, CloudWatch logging | New | Yes |
| 10 | s3 | Buckets: raw archive, normalized, reports, Athena results, access logs, Terraform state. All: SSE-KMS, Block Public Access, bucket-owner-enforced, TLS-only policy, lifecycle | New | Yes |
| 11 | opensearch | VPC domain, 3 data nodes + 3 dedicated masters (expected case), encryption at rest + node-to-node, fine-grained access control, index template + ISM policy applied by a bootstrap job | New | Yes |
| 12 | rds | PostgreSQL 17, private subnet group, encrypted, Multi-AZ (expected case), managed master secret | New | Yes |
| 13 | sqs | AI investigation queue + DLQ; report job queue + DLQ | New | Yes (small) |
| 14 | sns | Topics: soc-alerts-critical, soc-alerts-high, soc-ops-health | New | Yes (small) |
| 15 | eventbridge | Scheduler schedules for daily/weekly/monthly reports | New | Yes (small) |
| 16 | alb | Internal ALB, HTTPS listener, target group to the reverse proxy | New; certificate from ACM / enterprise PKI | Yes |
| 17 | glue-athena | Glue database and tables with partition projection; Athena workgroup with per-query scan limit and encrypted results | New | Usage |
| 18 | cloudwatch | Log groups, dashboards, alarms, metric filters | New | Yes |
| 19 | cloudtrail | Trail + S3 data events for the archive bucket | **Reuse if an organisation trail exists** | Usage |
| 20 | guardduty | Detector | **Reuse if enabled** | Usage |
| 21 | securityhub | Hub + standards | **Reuse if enabled** | Usage |
| 22 | config | Recorder + rules | **Reuse if enabled** | Usage |
| 23 | agentcore | Agent runtime + endpoint (VPC mode), execution role, ECR image | New | Usage |
| 24 | secrets | Secrets Manager: RDS credentials, OIDC client secret, OpenSearch internal user (if used), collector TLS key | New | Yes (small) |

## S3 versioning decision (documented as required)

| Bucket | Versioning | Reason |
|---|---|---|
| Raw archive | **Enabled**, noncurrent versions expire after 7 days | Objects are write-once; versioning protects against overwrite/delete at negligible cost. Current versions expire at 90 days. Object Lock (compliance mode) is an option if regulation requires immutability — it cannot be removed once set, so it needs an explicit decision |
| Normalized, reports | Enabled | Same |
| Athena results | Disabled, 30-day expiry | Reproducible |
| Terraform state | Enabled | Required for state recovery |

## Not created by this project

Direct Connect connections, DX gateways, virtual interfaces, Transit Gateways, on-prem routes, FortiAnalyzer configuration, billing resources.
