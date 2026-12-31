# 12 — Implementation Milestone Plan

Change-control rule for every milestone: code and Terraform are written and tested locally; **no `terraform apply`, no paid resource, no FAZ change, no push/merge without explicit approval**.

| M | Scope | Main outputs | Entry gate | Exit evidence |
|---|---|---|---|---|
| 0 | Discovery and design (this milestone) | Docs 01–12, read-only discovery script | — | Discovery script output reviewed; prerequisites in doc 10 answered; design approved |
| 1 | Foundation | Repo structure, Terraform modules (network integration, IAM, KMS, EC2, EBS, ECR), Docker baseline, remote-state bootstrap design | M0 approval + discovery output | `terraform fmt/validate` clean; `terraform plan` reviewed (plan only) |
| 2 | Collector | TLS/TCP syslog receiver, parser/normalizer, durable spool, Kinesis publisher, replay, health metrics | FAZ sample logs (sanitised) + forwarding settings confirmed | Unit + integration tests against LocalStack/moto and recorded FAZ samples; crash/restart and spool-full tests with measured loss |
| 3 | Data pipeline | Kinesis, Firehose, S3, OpenSearch (templates, ISM), Glue/Athena | M1 infra approved for apply | Event traced collector → Kinesis → S3 and → OpenSearch; Athena partition query bounded |
| 4 | Backend and database | FastAPI modules, Alembic migrations, OIDC, RBAC, audit, events/incidents APIs | IdP details | API tests per role; migration up/down |
| 5 | Detection engine | Rule framework, 14 rule categories as versioned YAML with test cases, correlation, incident creation, SNS alerting with dedup | Real field names validated from samples | Rule unit tests; replay of sample data produces expected detections only |
| 6 | AI investigation | AgentCore Runtime deployment, Strands agent, 8 read-only tools, schema-validated output, evidence validation, audit | Model choice approved (doc 05) | Investigations cite existing event IDs; injection test suite; timeout/failure handling |
| 7 | Frontend | 10 pages, design system, live stream, RBAC-aware UI | M4 APIs | E2E tests (Playwright) against real API; no hard-coded data |
| 8 | Reporting and monitoring | Report worker (PDF/CSV/XLSX), EventBridge schedules, CloudWatch dashboards/alarms, runbooks | M3–M5 | Reports from real data; alarm test firing |
| 9 | Hardening and testing | Security tests, load tests (1x/5x/10x), failure injection, backup/restore, cost validation | All above | Testing_Report.md with measured throughput, latency, loss |
| 10 | Deployment readiness | Final plan, images, deployment + rollback procedure, readiness checklist | M9 | Production_Readiness_Checklist.md with evidence per item |

Each milestone report contains: implementation summary, files created/modified, tests performed, results, known limitations, security findings, cost impact, next milestone.

## Dependencies that block milestones

| Blocker | Blocks | Owner |
|---|---|---|
| Read-only AWS discovery output | M1 Terraform (VPC/subnet/route reuse) | You |
| Sanitised FAZ-forwarded sample logs (traffic, event, UTM, VPN) | M2 parser, M5 rules | You |
| FAZ forwarding decision (TLS, format, port) | M2 listener | You + me |
| OIDC IdP details | M4 auth | You |
| Bedrock model/data-residency decision | M6 | You |
| Approval to apply Terraform | M3 onward in AWS | You |
