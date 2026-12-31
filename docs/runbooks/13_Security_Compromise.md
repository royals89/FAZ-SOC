# 13 — Security compromise

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Respond when the SOC platform itself may be compromised:

- A. a user session or user account;
- B. the shared host or a container;
- C. a credential or secret;
- D. preserving evidence, in all three cases.

The `<security lead>` runs the response. This runbook says what the platform offers and what must not be done. It is not a full incident response plan.

## How you find out

- Audit trail entries that the named user did not make (page **Audit** in the interface, or `GET /api/v1/audit/events`).
- Repeated `auth.login` failures, or sign-ins from unexpected addresses, in the audit trail.
- A rule disabled, a role assigned or a user enabled without a known reason (`detection.rule.disable`, `user.role.assign`, `user.enable`).
- An alarm on unexpected access-denied errors or AWS API use, if the monitoring module defines one.
- Unknown processes, containers or files on the host; a container running an image tag nobody deployed.
- A report from a user, the `<identity provider owner>` or the `<AWS account owner>`.

Alarm names: `soc-prod-authentication-failures`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. No alarm watches access-denied errors or AWS API use (NOT IMPLEMENTED). CloudTrail and GuardDuty are not created by this repository; whether an organisation baseline exists is UNVERIFIED.

## Impact

What limits the damage, by design (nothing here has been tested in a deployed environment):

| Area | Control in the code or Terraform | Remaining risk |
|---|---|---|
| User sessions | Server-side sessions, revocable. Idle limit 30 minutes, absolute limit 8 hours (`SOC_SESSION_IDLE_MINUTES`, `SOC_SESSION_ABSOLUTE_HOURS`). CSRF token on state-changing requests | A stolen session works until revoked or expired, with that user's permissions |
| Containers | Non-root, all capabilities dropped, read-only root file system, no Docker socket, separate networks | One shared kernel. One host |
| AWS access from containers | Each container gets a short-lived session (one hour) for its own role only. Containers cannot reach instance metadata (hop limit 1). The receiver has no AWS permission at all | The host's instance role can assume every function role. Root on the host means every function role |
| Database | One database user per function, IAM token login, TLS forced. `soc_api` cannot change roles or permissions tables | The master user can do anything |
| Audit trail | `audit_events` rejects UPDATE, DELETE and TRUNCATE by trigger for every database role | A database owner or master user could remove the trigger |
| Raw archive | Bucket policy denies object deletion for everyone; versioning on | Account administrators can change the bucket policy. Object Lock is not configured |
| AI agent | Read-only tools, no write access to any SOC store | — |

## Diagnose

Keep a written timeline (UTC) from the first minute. Copy command output into the incident record, not into chat.

### A. User session or account

What the user did (permission `audit.read`). Filters that exist: `actor_user_id`, `action`, `resource_type`, `resource_id`, `outcome` (`success`, `denied`, `failure`), `occurred_from`, `occurred_to`, `before_id`, `limit` (at most 500):

```
GET /api/v1/audit/events?actor_user_id=<user id>&occurred_from=<utc-iso8601>
```

The user's ID, roles and state (permission `admin.users`):

```
GET /api/v1/admin/users?q=<part of email or name>
```

Live sessions, as the break-glass database user (see the README):

```sql
SELECT user_id, last_seen_at, idle_expires_at, absolute_expires_at, revoked_at
  FROM user_sessions WHERE user_id = '<user id>' ORDER BY last_seen_at DESC;
```

### B. Host or container

Collect before you stop anything.

```bash
docker compose ps --all
```

```bash
docker ps --all --no-trunc
```

```bash
docker compose logs --no-color --timestamps <service> > <service>.log
```

```bash
docker inspect <container> > <container>.inspect.json
```

```bash
ps auxww
```

```bash
ss -tulpn
```

```bash
journalctl --since "24 hours ago" --no-pager > journal.txt
```

Which role sessions the host is handing out, and to whom:

```bash
cat /etc/soc/broker.conf
```

```bash
ls -lR /run/soc/creds
```

Do not print the contents of `credentials.json` files.

### C. Credential

List what could have leaked. These are all the secrets in the design:

| Secret | Where it lives | Lifetime |
|---|---|---|
| Function-role sessions (one per service) | `/run/soc/creds/<service>/credentials.json` on the host (tmpfs), mounted read-only into one container. Written by `soc-credential-broker.sh` every 15 minutes | One hour (`SOC_BROKER_DURATION` default 3600) |
| Instance role credentials | Instance metadata, host only | Managed by EC2 |
| Database logins | IAM tokens generated per connection | Short-lived |
| Database master password | Secrets Manager, managed by RDS (Terraform output `database_master_secret_arn`) | Until rotated |
| OIDC client secret (only if the client is confidential) | File under `/etc/soc/secrets/backend`, named by `SOC_OIDC_CLIENT_SECRET_FILE` | Until replaced at the identity provider |
| TLS private key | `/etc/soc/tls/tls.key` | Until the certificate is replaced |
| User session cookies | Browser; only a hash is stored in `user_sessions` | 30 minutes idle, 8 hours at most |
| Terraform state | S3 state bucket (bootstrap) | — |

There are no long-lived AWS access keys in this design. If one is found anywhere, that is itself a finding.

Check the identity the host is using (NOT TESTED against AWS):

```bash
aws sts get-caller-identity
```

## Fix

### A. Compromised user session or account

There is no function to revoke one session of another user. Disabling the account revokes **all** of that user's sessions at once.

1. In the interface: **Admin** page, users list, **Disable**. Or through the API (permission `admin.users`; needs the `x-csrf-token` header with the value from `GET /api/v1/auth/me`):

```
PATCH /api/v1/admin/users/{user_id}
{"is_active": false}
```

   Effect: the account is set inactive, every open session of that user is revoked, and an audit entry `user.disable` records how many sessions were revoked. Further requests with an old cookie get `401`. A new sign-in is refused with `account_disabled`.

2. Limits built into the API: you cannot disable your own account (`409 self_lockout`) and you cannot disable the last active administrator (`409 last_admin`). If the compromised account is the acting or only administrator, use step 5.

3. Ask the `<identity provider owner>` to lock the account or reset its credentials at the identity provider. The platform does not store passwords. Roles mapped from identity provider groups are applied at sign-in, so the provider must be corrected too.

4. If the account must keep working with fewer rights, remove a role (permission `admin.users`):

```
DELETE /api/v1/admin/users/{user_id}/roles/{role_name}
```

   Check `SOC_BOOTSTRAP_ADMIN_SUBJECTS`: any subject listed there receives `soc_admin` at sign-in. Remove the compromised subject from it and recreate the backend.

5. Break-glass, only if the interface or API cannot be used. Run as the database master user. These statements bypass the application audit trail, so write them into the incident record. Decision of the `<security lead>`.

```sql
UPDATE user_sessions SET revoked_at = now() WHERE user_id = '<user id>' AND revoked_at IS NULL;
```

```sql
UPDATE users SET is_active = false WHERE id = '<user id>';
```

   To end every session of every user:

```sql
UPDATE user_sessions SET revoked_at = now() WHERE revoked_at IS NULL;
```

6. A user who thinks their own session was exposed can end it: sign out in the interface (`POST /api/v1/auth/logout`).

7. Review and undo what the account did: rules disabled, roles assigned, configuration changed, incidents closed, decisions approved. Use the audit query in Diagnose. Each correction is made through the interface so it is audited.

### B. Compromised host or container

1. Collect the evidence listed under Diagnose B and under section D first.

2. To contain one container, **stop** it. Stopping keeps its file system and logs.

```bash
docker compose stop <service>
```

   What stopping costs:

| Service stopped | Effect |
|---|---|
| `reverse-proxy`, `frontend`, `backend` | No interface. Ingestion and detection continue |
| `ai-worker` | No AI investigations. Nothing else |
| `opensearch-indexer` | Search goes stale. Detection continues |
| `detection-worker` | No detections, incidents or alerts |
| `kinesis-publisher` | Events wait in the spool |
| `collector` | FortiAnalyzer cannot deliver; its buffering is UNVERIFIED |

3. To cut the host's AWS access without touching AWS, stop the broker timer. Existing sessions still work for up to one hour; after that every container loses AWS access and the pipeline stops (the collector keeps spooling).

```bash
systemctl stop soc-credential-broker.timer
```

4. Isolating the host on the network means changing its security group. Stopping the instance, taking snapshots, and revoking role sessions are also changes in AWS. **Each REQUIRES APPROVAL from the AWS account owner.** No security group for isolation is defined in the Terraform.

5. Take a snapshot of the root and data volumes for forensics before any rebuild (**REQUIRES APPROVAL from the AWS account owner**; it creates billed resources). Volume IDs are in the Terraform output `data_volume_ids`:

```bash
aws ec2 create-snapshot --volume-id <volume-id> --description "<incident reference>"
```

6. If the host is believed compromised at root level: treat every secret in Diagnose C as leaked, do section C, then rebuild with [11 EC2 rebuild](11_EC2_Rebuild.md). Do not copy the old `/etc/soc` secrets onto the new host. Issue new ones.

7. The spool volume holds unpublished raw logs. Whether to re-attach it to the new host and publish its content is a decision of the `<security lead>`: the content cannot be checked for tampering before it was written (each envelope carries a hash of what the collector received, nothing earlier).

8. Container images come from ECR. Compare the running image with what was deployed:

```bash
docker compose images
```

### C. Leaked credentials

1. **Function-role session leaked.** It expires by itself within one hour. That is only enough if the attacker can no longer read `/run/soc/creds`. To cut it off sooner, AWS can invalidate all sessions of a role issued before a given time ("revoke active sessions" on the IAM role). That is an IAM change: **REQUIRES APPROVAL from the AWS account owner.** It is not defined in this repository and NOT TESTED. Afterwards issue fresh sessions:

```bash
systemctl start soc-credential-broker.service
```

```bash
journalctl -u soc-credential-broker.service --since "10 minutes ago"
```

2. **Instance role exposed** (someone had a shell on the host): every function role is exposed. Same revocation for every role, then rebuild the host ([11](11_EC2_Rebuild.md)). **REQUIRES APPROVAL from the AWS account owner.**

3. **Database master password exposed.** Rotate the RDS-managed secret. **REQUIRES APPROVAL from the AWS account owner.** NOT TESTED against AWS.

```bash
aws secretsmanager rotate-secret --secret-id <database-master-secret-arn>
```

   The applications do not use this password, so they are not affected. Then check the database for changes made as `soc_master` (RDS logs connections and disconnections to CloudWatch).

4. **OIDC client secret exposed.** The `<identity provider owner>` issues a new secret and revokes the old one. Replace the file under `/etc/soc/secrets/backend` and recreate the backend:

```bash
docker compose up -d backend
```

5. **TLS private key exposed.** Obtain a new certificate and key (the certificate source is an open decision in this project), replace `/etc/soc/tls/tls.crt` and `/etc/soc/tls/tls.key`, and recreate the services that mount them:

```bash
docker compose up -d reverse-proxy collector
```

   If the collector certificate changes, FortiAnalyzer must trust the new one. FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: log forwarding over TLS to the collector works with the new certificate.

6. **Session cookie exposed.** Section A.

7. **A long-lived AWS access key is found.** The design has none. Report it to the `<AWS account owner>` to deactivate. Do not use it to "check whether it works".

8. **Terraform state exposed.** It holds resource identifiers. The database master password is not in it (RDS manages it). Report to the `<AWS account owner>`.

Rotating KMS keys does not undo a credential leak and is not a response step here. Never schedule a KMS key for deletion as a response: it would make the archive, the database and the spool unreadable.

### D. Evidence preservation

Do this in parallel with containment, and before any rebuild or restore.

| Evidence | Where | How long it lasts | Protection |
|---|---|---|---|
| Application audit trail | PostgreSQL table `audit_events` | Not expired by the application | Append-only by trigger |
| Raw firewall logs | S3 raw archive bucket | 90 days, then removed by the lifecycle rule. Overwritten versions kept 7 days | Deletion denied by bucket policy; versioned |
| S3 access log | Access-log bucket (`soc-prod-s3-access-logs-<account-id>`) | 90 days (`var.access_log_retention_days`) | — |
| Database connections and slow statements | CloudWatch Logs, RDS `postgresql` log export | Per log group retention | — |
| OpenSearch audit and application logs | CloudWatch log groups `/soc/<environment>/opensearch/audit` and `/application` | Per log group retention | — |
| Firehose delivery log | `/aws/kinesisfirehose/<delivery-stream-name>` | Per log group retention | — |
| AI tool calls | PostgreSQL table `ai_tool_calls` | Not expired | — |
| Container logs | Docker `json-file` on the host root volume, 5 files of 50 MB per container | Rotates quickly under load. Lost when the container is removed or the host is rebuilt | None |
| Host journal, bootstrap log | Host root volume (`/var/log/soc-bootstrap.log`) | Lost on rebuild | None |
| AWS API activity | CloudTrail, if the organisation has it | UNVERIFIED | UNVERIFIED |

Steps:

1. Export the relevant audit entries. Page backwards with `before_id` from the `next_before_id` value of each response:

```
GET /api/v1/audit/events?occurred_from=<utc-iso8601>&occurred_to=<utc-iso8601>&limit=500
```

2. Save container logs and `docker inspect` output (Diagnose B) to a place outside the host, approved by the `<security lead>`.
3. If evidence in the archive must outlive 90 days, it has to be copied elsewhere before the lifecycle rule removes it. Where to, and the copy itself, **REQUIRES APPROVAL from the AWS account owner.**
4. A database snapshot for evidence creates a billed resource: **REQUIRES APPROVAL from the AWS account owner.** NOT TESTED against AWS.

```bash
aws rds create-db-snapshot --db-instance-identifier <db-instance-identifier> --db-snapshot-identifier <snapshot-name>
```

5. Record hashes of every file you export, and who holds it.

## What NOT to do

- Do not run `docker compose down`, `docker compose rm` or `docker system prune`. They delete container file systems and logs. Use `docker compose stop`.
- Do not rebuild, reboot or terminate the host before evidence is collected and the `<security lead>` agrees.
- Do not delete, format or re-create the spool volume or any EBS volume.
- Do not delete objects from the archive bucket, and do not add a principal to `archive_delete_allowed_principal_arns`.
- Do not try to update or delete rows in `audit_events`, and do not drop its trigger.
- Do not restore the database to an earlier time to "undo" an attacker's changes before the current state is preserved. A restore discards the evidence written after the restore point.
- Do not change IAM policies, security groups, KMS keys or bucket policies without approval, even to contain. Say what you need and get the approval.
- Do not schedule any KMS key for deletion.
- Do not change Direct Connect, routing or FortiAnalyzer settings.
- Do not print, paste or send credential files, the TLS key, the OIDC secret or session cookies.
- Do not test a found credential.
- Do not disable detection rules or switch to `observe` mode to quieten things during a security incident.
- Do not sign in to the platform with the suspected account "to look around".
- Do not assume the AI investigation output is trustworthy during a compromise of the platform. It reads the same stores.

## Verify

- The disabled user appears as **Disabled** in the Admin page, and the audit trail has a `user.disable` entry with the number of sessions revoked.
- No live session remains for that user:

```sql
SELECT count(*) FROM user_sessions
 WHERE user_id = '<user id>' AND revoked_at IS NULL AND idle_expires_at > now() AND absolute_expires_at > now();
```

- After credential work: each `/run/soc/creds/<service>/credentials.json` has a new modification time and every container is healthy.

```bash
ls -lR /run/soc/creds
```

```bash
docker compose ps
```

- After a rebuild: the checks in [11](11_EC2_Rebuild.md).
- The audit trail shows no further actions by the compromised identity after the containment time.
- The `<security lead>` confirms the evidence list in section D is complete.

## Rollback / if it does not work

- A disabled user is enabled again the same way (`{"is_active": true}`), which is audited as `user.enable`. Revoked sessions cannot be restored; the user signs in again.
- Stopped containers are started again with `docker compose start <service>`.
- A stopped broker timer is started again with:

```bash
systemctl start soc-credential-broker.timer
```

- Revoked role sessions and rotated secrets cannot be un-revoked. Services recover by getting new sessions from the broker.
- If containment through the application fails (API down, no administrator available), use the break-glass SQL in section A, then stop `reverse-proxy` to close the interface completely:

```bash
docker compose stop reverse-proxy
```

## Escalate to

- `<security lead>` — owns the incident from the first suspicion.
- `<AWS account owner>` — every AWS change; AWS Support; any found access key.
- `<identity provider owner>` — account lock, credential reset, client secret.
- `<platform engineer>` — host, containers, broker, rebuild.
- `<on-call SOC lead>` — effect on monitoring coverage, review of what the compromised account changed.
- `<FortiAnalyzer administrator>` — only if the collector certificate or address changes.
