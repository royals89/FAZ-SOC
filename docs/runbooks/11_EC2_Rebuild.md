# 11 — EC2 rebuild

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Replace the shared host (`soc-prod-host` with default variables) when it is lost, damaged or suspected compromised, and bring every container back without losing the collector spool.

The host is one EC2 instance in one Availability Zone. It runs every container. It is a known single point of failure for this proof of concept.

Design facts (from `infrastructure/terraform/modules/ec2`, `modules/ebs` and `deployment/cloud-init/host-bootstrap.sh.tftpl`):

- The data volumes are separate from the instance: spool (`/var/lib/soc/spool`, 500 GB default) and application data (`/var/lib/soc/appdata`, 100 GB default). They survive an instance replacement.
- The volume attachment is never force-detached and stops the instance before detaching.
- The bootstrap finds each volume by its volume ID and formats it **only if it is blank**. A volume that already has a file system is mounted as it is.
- The root volume is deleted with the instance.
- The instance has termination protection (`disable_api_termination = true`).
- The AMI is taken from the Canonical Ubuntu 24.04 parameter at first apply and then ignored for changes.
- The private IP address is not fixed in Terraform. **A new instance may get a different private IP.**

This rebuild has never been performed. Not even the first build has.

## How you find out

- The host-status alarm (EC2 status check failed) or every alarm at once.
- No container metrics arrive. The interface is unreachable.
- Session Manager cannot open a session.
- A decision in [13 Security compromise](13_Security_Compromise.md) to rebuild.

Alarm names: `soc-prod-health-worker-silent`, `soc-prod-host-cpu-high`, `soc-prod-host-memory-high`, `soc-prod-host-root-disk-high`, `soc-prod-host-data-disk-high`, `soc-prod-api-unavailable`, `soc-prod-frontend-unavailable`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no EC2 status-check alarm (NOT IMPLEMENTED); a dead host shows as `soc-prod-health-worker-silent`.

## Impact

While the host is down:

- Lost: FortiAnalyzer cannot deliver. Its own buffering is UNVERIFIED (documented estimate 5 to 6 hours). Anything beyond that does not reach AWS unless it is sent again later.
- Lost with the root volume: everything under `/etc/soc` (environment files, `broker.conf`, TLS certificate and key, RDS certificate bundle, the OIDC client secret file), the Compose file, the credential broker installation, container logs. **No backup of these is defined in this repository.**
- Not lost: the spool (unpublished events), Kinesis, S3, OpenSearch, PostgreSQL, SNS, SQS. Firehose keeps archiving what is already in the stream.
- No detection, no alerts, no search interface, no AI until the containers are back.

## Diagnose

All AWS commands here are NOT TESTED against AWS.

Instance state and status checks:

```bash
aws ec2 describe-instance-status --instance-ids <host-instance-id> --include-all-instances
```

Data volumes (IDs from the Terraform output `data_volume_ids`):

```bash
aws ec2 describe-volumes --volume-ids <spool-volume-id> <appdata-volume-id>
```

Check each volume is `in-use` or `available` and note its Availability Zone.

If a session can still be opened:

```bash
aws ssm start-session --target <host-instance-id>
```

```bash
journalctl -b --no-pager -p err
```

```bash
df -h
```

```bash
docker compose ps
```

Decide:

| Finding | Action |
|---|---|
| Instance impaired, a stop and start may clear it | Ask the `<AWS account owner>` before stopping. A stop and start is an infrastructure action |
| Docker or one service broken, host healthy | Do not rebuild. Use the service runbook |
| Instance terminated, root volume damaged, or host compromised | Rebuild (below) |
| The Availability Zone is down | A rebuild in the same zone will not work until AWS recovers. The data volumes are bound to that zone. Moving them is not designed in this repository. See [03](03_AWS_Outage.md) |

## Fix

**Every step in this section that touches AWS REQUIRES APPROVAL from the AWS account owner.** Replacing the instance destroys the root volume. Read the rollback section first.

### 1. Before replacing

1. If the host is suspected compromised, preserve evidence first ([13](13_Security_Compromise.md)).
2. If the host still answers, stop the collector containers cleanly so in-flight data is written to the spool:

```bash
docker compose stop collector kinesis-publisher
```

3. If the host still answers, copy the contents of `/etc/soc` (without sharing them in tickets or chat) to a place approved by the `<AWS account owner>`. It contains a private key and may contain a client secret.
4. Tell the `<FortiAnalyzer administrator>` and the `<on-call SOC lead>` that ingestion is down.

### 2. Replace the instance with Terraform

1. Termination protection blocks the replacement. It is hard-coded in the `ec2` module. Removing it for the old instance is a manual, approved action:

```bash
aws ec2 modify-instance-attribute --instance-id <host-instance-id> --no-disable-api-termination
```

2. Create a plan that replaces only the instance. Run in `infrastructure/terraform/environments/prod`, after `terraform init -input=false -backend-config=backend.hcl`:

```bash
terraform plan -input=false -replace=module.host.aws_instance.this -out=foundation.tfplan
```

3. Review the plan with the `<AWS account owner>`. It must show: the instance replaced, the two volume attachments replaced, and **no change to the `aws_ebs_volume` resources**. If the plan wants to destroy or replace a data volume, stop.
4. Apply the reviewed plan file by hand. There is no `make` target for this on purpose.

```bash
terraform apply foundation.tfplan
```

5. Note the new outputs:

```bash
terraform output host_instance_id
```

```bash
terraform output host_private_ip
```

### 3. What the bootstrap does by itself

On first boot cloud-init runs the bootstrap. It writes its log to `/var/log/soc-bootstrap.log`. It:

- creates the service users (UIDs 2001 to 2010) and the `soc-spool` group (2100);
- mounts the two data volumes without formatting them, because they already have a file system;
- installs Docker Engine and the Compose plugin from Docker's package repository;
- writes `/etc/docker/daemon.json`;
- creates `/opt/soc`, `/opt/soc/bin`, `/etc/soc`, `/etc/soc/tls`;
- writes `/etc/soc/host.env` with `SOC_ENVIRONMENT`, `AWS_REGION` and `SOC_COLLECTOR_PORT` only.

Known gap: the private subnet may have no route to Docker's and Ubuntu's package sources. That decision is still open. If they are unreachable the bootstrap fails at the Docker step and says so in its log.

```bash
tail -n 50 /var/log/soc-bootstrap.log
```

### 4. What you must restore by hand

None of this is automated in the repository.

1. Check the spool is mounted and still holds its data:

```bash
df -h /var/lib/soc/spool
```

```bash
ls /var/lib/soc/spool
```

2. Install AWS CLI v2 on the host. The credential broker needs it. The bootstrap does not install it.
3. Install the credential broker: copy `deployment/host/soc-credential-broker.sh` to `/opt/soc/bin/` (mode `0750`, root) and `soc-credential-broker.service` and `soc-credential-broker.timer` to `/etc/systemd/system/`.
4. Recreate `/etc/soc/broker.conf`. One line per service: `<service> <role ARN> <numeric gid>`. Role ARNs come from the Terraform output `function_role_arns`. The group IDs match the container users in `docker-compose.yml`:

| Service | Role key | GID |
|---|---|---|
| `kinesis-publisher` | `collector-publisher` | 2002 |
| `backend` | `backend` | 2004 |
| `db-migrator` | `db-migrator` | 2004 |
| `detection-worker` | `detection-worker` | 2003 |
| `opensearch-indexer` | `opensearch-indexer` | 2010 |
| `opensearch-admin` | `opensearch-admin` | 2010 |
| `ai-worker` (only if AI is used) | `ai-worker` | 2005 |

5. Enable the broker:

```bash
systemctl daemon-reload
```

```bash
systemctl enable --now soc-credential-broker.timer
```

```bash
ls -l /run/soc/creds/kinesis-publisher/credentials.json
```

Expected: the file exists with mode `0440 root:2002`.

6. Restore the rest of `/etc/soc`: the remaining settings in `/etc/soc/host.env`, `/etc/soc/collector.env`, `/etc/soc/tls/tls.crt` and `/etc/soc/tls/tls.key` (readable by UID 2009 only), `/etc/soc/rds/global-bundle.pem`, and the OIDC client secret file under `/etc/soc/secrets/backend` if the client is confidential. The required variables are listed at the top of `docker-compose.yml` and in the milestone configuration documents.
7. If `host_private_ip` changed: set `SOC_UI_BIND_IP` to the new address. The interface DNS name must point to it (owner of that DNS record is not defined in this repository).
8. Place `docker-compose.yml` in `<compose-dir>`.

### 5. Start the services

Start in this order. The publisher drains whatever was left in the spool.

```bash
docker compose up -d collector kinesis-publisher
```

```bash
docker compose up -d backend detection-worker opensearch-indexer
```

```bash
docker compose up -d frontend reverse-proxy
```

Only if AI was in use:

```bash
docker compose --profile ai up -d ai-worker
```

The database and OpenSearch were not touched. Do not run the migration or set-up jobs unless a check says the schema or template is missing.

### 6. FortiAnalyzer

If the collector address changed: FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: log forwarding points at the new collector address (Terraform output `host_private_ip`) and port, is connected, and any buffered logs are sent.

If the collector certificate changed, FortiAnalyzer must trust the new one. How FortiAnalyzer trusts the collector certificate is UNVERIFIED.

## Verify

```bash
docker compose ps
```

All services `healthy`.

- Spool status shows the old pending segments being published:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

- Receiver metrics: each FortiAnalyzer has `connections` of at least 1.
- Publisher metrics: `delivery_status` is `ok`.
- Workers: `lag_ms` falling to near zero. They continue from the positions in PostgreSQL.
- Interface:

```bash
curl -sS https://<ui host name>/api/v1/health
```

- Gap check for the outage window: Athena query in [04](04_Direct_Connect_Outage.md).

## Rollback / if it does not work

- Once the old instance is replaced, its root volume is gone. There is no rollback to the old instance. That is why step 1 copies `/etc/soc` first.
- **Never format, re-create or force-detach the spool volume.** If the new host does not mount it, stop and escalate. Unpublished events exist only there.
- If the plan shows any change to a data volume, do not apply.
- If the new host fails its bootstrap, fix the cause (usually package sources) and run the bootstrap again; it is written to be safe to re-run. The script is the instance user data.
- If the rebuild cannot be completed quickly, the data stores are intact. Analysts have no interface, and FortiAnalyzer logs for the outage depend on FortiAnalyzer buffering (UNVERIFIED).
- Data volumes are destroyed only by an explicit Terraform destroy, which leaves final snapshots. Never part of this runbook.

## Escalate to

- `<AWS account owner>` — approval for every AWS step; AWS Support.
- `<platform engineer>` — Terraform, bootstrap, restoring configuration.
- `<FortiAnalyzer administrator>` — forwarding target and buffered logs.
- `<network team>` — if the new address is not reachable from FortiAnalyzer or from the analysts' network. Do not ask for, or make, Direct Connect changes from this runbook.
- `<identity provider owner>` — if sign-in fails after the rebuild.
- `<on-call SOC lead>` — outage start, expected duration, confirmed gap.
