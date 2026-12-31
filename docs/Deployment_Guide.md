# Deployment Guide

**Status: NOT PERFORMED.** Nothing in this guide has been run against AWS. No AWS resource exists. Every step
that changes the AWS account, FortiAnalyzer or the network is marked **REQUIRES APPROVAL** and must not be run
without explicit sign-off. Steps that could only be checked locally say so.

Read `docs/Production_Readiness_Checklist.md` first. It lists the blockers that must be closed before step 1.

## 0. What you need before starting

| Item | Where it comes from | Status |
|---|---|---|
| Approval to create paid AWS resources and a budget amount | Project owner | OPEN |
| Read-only discovery output for the account | `make discovery` (`scripts/discovery/`), read-only policy `scripts/discovery/discovery-readonly-policy.json` | NOT PERFORMED |
| VPC ID, two private subnet IDs, route to the on-premises network | Network team | OPEN |
| FortiAnalyzer source addresses and the collector port | FortiAnalyzer administrator | OPEN |
| Addresses allowed to open the web interface (`ui_client_cidrs`) | Security team | OPEN |
| How the host reaches AWS service APIs (interface endpoint list, private DNS or not) | Network team, from discovery | OPEN |
| How the host reaches package sources (Ubuntu archive, Docker packages, AWS CLI) | Network team | OPEN |
| Identity provider (OIDC issuer, client ID, group names) and a network path to it | Identity team | OPEN |
| TLS certificate and key for the web interface and for the collector | PKI owner | OPEN |
| Alert, escalation and operations recipients | SOC lead | OPEN |
| A build machine with Docker and Trivy that can push to ECR | Platform team | OPEN |
| Terraform 1.10 or newer (below 2.0), AWS CLI v2 | Operator workstation | - |

## 1. Terraform state (one time) — REQUIRES APPROVAL

Creates the state bucket and lock. Defined in `infrastructure/terraform/bootstrap/main.tf`.

```bash
cd infrastructure/terraform/bootstrap
```

```bash
terraform init
```

```bash
terraform plan -out=bootstrap.tfplan
```

Review the plan. Apply only after approval:

```bash
terraform apply bootstrap.tfplan
```

## 2. Terraform plan for the platform

1. Create the two local input files. They are ignored by git and must stay local.

```bash
cd infrastructure/terraform/environments/prod
```

```bash
cp terraform.tfvars.example terraform.tfvars
```

```bash
cp backend.hcl.example backend.hcl
```

2. Fill them in. Six variables have no default: `expected_account_id`, `owner`, `cost_center`, `vpc_id`,
   `faz_source_cidrs`, `collector_port`. Leave the `ai_*` variables unset until a model is approved.
3. Run the pre-plan check. It makes no AWS call.

```bash
infrastructure/terraform/preplan-check.sh
```

It must end with `PRE-PLAN CHECK PASSED`. In the authoring session it fails, as expected, because the two input
files do not exist.

4. Generate the plan. This reads the account but changes nothing. **REQUIRES APPROVAL** (it needs credentials
   for the account).

```bash
make tf-plan
```

5. Review `foundation.tfplan` with the approvers. Check in particular: the resource count, that nothing existing
   is changed or destroyed, security group rules, and the monthly cost against `docs/Cost_Estimation.md`.

```bash
terraform show foundation.tfplan
```

6. Apply. **REQUIRES APPROVAL.** Creates paid resources.

```bash
terraform apply foundation.tfplan
```

7. Record the outputs. Later steps use them.

```bash
terraform output
```

```bash
terraform output -json function_role_arns > function_role_arns.json
```

## 3. Build, scan and publish the images

Run on the build machine, from a clean checkout of the commit being deployed. Script:
`deployment/images/build-images.sh`. **NOT RUN** in the authoring session (no Docker there).

1. Put the Amazon RDS certificate bundle at `ai/certs/global-bundle.pem` (see `ai/certs/README.md`). The script
   stops if it is missing.
2. Build and scan. Nothing is pushed.

```bash
deployment/images/build-images.sh --registry <account>.dkr.ecr.ap-south-1.amazonaws.com/soc-prod --scan
```

The scan stops the build on any HIGH or CRITICAL finding that has a fix. Do not bypass it; fix the finding or
record an accepted exception.

3. Log in to ECR and push. **REQUIRES APPROVAL.**

```bash
aws ecr get-login-password --region ap-south-1 | docker login --username AWS --password-stdin <account>.dkr.ecr.ap-south-1.amazonaws.com
```

```bash
deployment/images/build-images.sh --registry <account>.dkr.ecr.ap-south-1.amazonaws.com/soc-prod --scan --push
```

4. Keep `deployment/images/build-<tag>.txt`. It lists each image with its digest. The tag is the short commit ID.
   ECR tags are immutable: a tag can be pushed once.

The four Python images install third-party packages only from `<image>/requirements.lock` (exact versions with
SHA-256 hashes). Regenerate with `deployment/images/lock-dependencies.sh`.

## 4. Host bootstrap

Terraform starts the instance with `deployment/cloud-init/host-bootstrap.sh.tftpl`. It creates the service users,
mounts the data volumes, installs Docker and writes `/etc/docker/daemon.json`. **NOT TESTED on a real instance.**

1. Connect to the host (Session Manager) and check the bootstrap finished:

```bash
tail -n 50 /var/log/soc-bootstrap.log
```

Expected last line: `== soc host bootstrap done <time>`. If the Docker step failed, the host has no route to the
package sources. That is an open network decision; do not work around it without approval.

2. Install AWS CLI v2 on the host. The bootstrap does not install it. The package source is an open decision.
3. Copy the repository checkout (same commit as the images) and `function_role_arns.json` to the host.
4. Install the compose file, the credential broker and `/etc/soc/broker.conf`:

```bash
sudo deployment/host/install-host.sh --roles function_role_arns.json
```

Expected: nine broker entries and one `credentials.json` per service under `/run/soc/creds/`.

## 5. Settings and secrets on the host

| File | Content | Owner and mode |
|---|---|---|
| `/opt/soc/.env` | Settings from `deployment/compose/soc.env.example`. No secrets. | root, `0640` |
| `/etc/soc/tls/tls.crt`, `/etc/soc/tls/tls.key` | Web interface certificate and key | key readable by UID 2009 only |
| collector certificate and key under `/etc/soc/tls` | Named by `SOC_TLS_CERT` and `SOC_TLS_KEY` as `/tls/<file>` (the directory is mounted at `/tls` in the collector) | readable by UID 2001 |
| `/etc/soc/rds/global-bundle.pem` | Amazon RDS certificate bundle | root, `0644` |
| `/etc/soc/secrets/backend/<file>` | OIDC client secret, only if the client has one | readable by UID 2004 only |

Known weakness: the collector and the reverse proxy both mount `/etc/soc/tls`. Use separate key files with
separate owners. `/etc/soc` has no backup (`docs/Backup_Recovery.md`).

## 6. Database

The backend image contains the migrations. The role script is `database/roles.sql`. **NOT TESTED on Amazon RDS.**
The commands below need the `psql` client on the host or on an approved administration machine.

1. Create the roles as the master user. The password is in the secret named by
   `terraform output database_master_secret_arn`. Do not copy it into a file.

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -v ON_ERROR_STOP=1 -v db=soc -f database/roles.sql
```

2. Allow IAM logins for every service role:

```bash
psql "host=$SOC_DB_HOST dbname=soc user=soc_master sslmode=verify-full sslrootcert=/etc/soc/rds/global-bundle.pem" -c "GRANT rds_iam TO soc_api, soc_worker, soc_indexer, soc_migrator, soc_ai, soc_ai_reader, soc_report, soc_health;"
```

3. Run the migrations (schema revision `0005`):

```bash
cd /opt/soc
```

```bash
docker compose --profile migrate run --rm db-migrate
```

4. Run the role script from step 1 again. It applies grants to the tables the migration created.

## 7. OpenSearch set-up (one time)

Creates the index template, the retention policy and the two access roles.

```bash
docker compose --profile setup run --rm opensearch-setup
```

## 8. Start the services

Start in this order, from `/opt/soc`. Detection starts in `observe` mode (`SOC_DETECTION_MODE`): detections are
recorded, no incident is created and no alert is sent.

```bash
docker compose up -d collector kinesis-publisher
```

```bash
docker compose up -d backend detection-worker opensearch-indexer health-worker
```

```bash
docker compose up -d frontend reverse-proxy
```

Reports, after `SOC_REPORTS_ENABLED=true` and the bucket and queue settings are in place:

```bash
docker compose --profile reports up -d report-worker
```

AI investigation, only after a model is approved, `ai_runtime_image` is applied and `SOC_AI_ENABLED=true`:

```bash
docker compose --profile ai up -d ai-worker
```

## 9. FortiAnalyzer — REQUIRES APPROVAL

Performed by the FortiAnalyzer administrator. See `docs/FortiAnalyzer_Forwarding.md`. The draft configuration
there has never been applied. Start with one FortiAnalyzer and one low-volume source if the administrator can
limit forwarding; whether that is possible is UNVERIFIED.

## 10. Verification

Do not report the deployment as successful until every row has evidence.

| Check | Command or place | Expected |
|---|---|---|
| Containers | `docker compose ps` | every started service `healthy` |
| Collector receives | `docker compose exec collector python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"` | received counters increase |
| Publisher delivers | same command in `kinesis-publisher` with port `9102` | published counters increase, spool pending near zero |
| Archive | `python -m soc_pipeline.verify` (`docs/milestone-3/Archive_Operations.md`) | objects under the raw prefix, counts match |
| Search | Web interface, Events page | recent events are found |
| Detection | Web interface, Detections page | detections recorded (observe mode) |
| API | `curl -sk https://<UI host>/api/v1/health` | `200` |
| Login | Web interface | sign-in through the identity provider works; roles match groups |
| Alarms | CloudWatch | all alarms `OK`; `docs/Monitoring_Runbook.md` |
| Alert delivery | Send one test message to each SNS topic | recipients confirm receipt |
| Data loss | Compare FortiAnalyzer forwarded count with collector received count for one hour | difference explained; do not claim zero loss without this |

Only after one week in `observe` mode with reviewed detections: set `SOC_DETECTION_MODE=enforce` and restart the
detection worker. **REQUIRES APPROVAL.**

## 11. If a step fails

Stop. Do not continue to the next step. Use `docs/Rollback_Plan.md` and `docs/Troubleshooting.md`.
