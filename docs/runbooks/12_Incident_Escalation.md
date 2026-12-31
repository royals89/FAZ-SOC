# 12 — Incident escalation

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Describe how the platform sends alerts and escalations by itself, how to check that it did, what to do when it did not, and who people escalate to.

This runbook has two parts:

- **Automatic escalation** — implemented in `workers/soc_workers/detection/sink.py` and `workers/soc_workers/alerts.py`, run inside the `detection-worker` container.
- **Human escalation** — a chain of placeholders the owner must fill in. No names, contact details or response times are defined in this repository.

## What the platform does by itself

### 1. When an alert is created

| Condition | Result |
|---|---|
| `SOC_DETECTION_MODE=observe` (the default) | Detections are recorded. No incident, no alert, nobody is notified |
| `SOC_DETECTION_MODE=enforce`, detection matches an open incident with the same correlation key (status `new`, `triaged`, `investigating` or `contained`) | The detection joins that incident. No new alert |
| `enforce`, no matching open incident | A new incident is created. One alert is queued in the same database transaction if the incident severity is at or above `SOC_ALERT_MIN_SEVERITY` (default `high`) |

Severity order: `informational`, `low`, `medium`, `high`, `critical`. Incident severity is the rule's severity. It does not rise when more detections join.

Alert event types: `critical_alert` for critical, `high_alert` for high, `incident_created` for anything lower (only sent if the minimum severity is lowered).

There is one alert per incident and channel (key `incident_created|<incident id>`). A retry or a replay never sends twice.

### 2. Where alerts go

| Setting | Topic (default names) | Empty value means |
|---|---|---|
| `SOC_ALERT_TOPIC_ARN` | `soc-prod-alerts` | The alert is recorded with status `suppressed` and the note `no alert topic configured`. Nothing is sent |
| `SOC_ALERT_ESCALATION_TOPIC_ARN` | `soc-prod-escalation` | No escalation happens at all |

Both ARNs are in the Terraform output `alert_topic_arns`. **The topics have no subscriptions by default.** Recipients are the Terraform variables `alert_subscriptions` and `escalation_subscriptions` (protocols allowed: `email`, `email-json`, `sms`, `https`, `sqs`, `lambda`). Until they are set, alerts are published and nobody receives them.

Message: subject `[SOC][<SEVERITY>] <incident reference> <rule name>`. The body is JSON: incident reference, severity, title, rule ID, category, confidence, correlation values, firewalls, event count, first and last event time, and a link `<SOC_PUBLIC_BASE_URL>/incidents/<id>`. It carries no raw logs. Message attributes: `event_type`, `severity`.

### 3. Delivery and retries

- The worker sends pending alerts every 5 seconds, up to 20 per pass, oldest first.
- A failed send is retried after 30 × 2^attempts seconds, capped at one hour.
- After 8 failed attempts the alert is marked `failed` and is not tried again. The log says `alert <key> abandoned after 8 attempts`.
- A delivery problem never stops detection.

### 4. Storm suppression

- Limit: `SOC_ALERT_MAX_PER_10MIN` (default 30).
- When a new alert would be queued, the worker counts SNS notifications created in the last 10 minutes with status `pending` or `sent` (storm notices excluded; escalations are included in the count).
- If the count has reached the limit, the new alert is recorded as `suppressed` with the note `alert storm: more than 30 alerts in 10 minutes`. It is never sent later.
- One notice per 10-minute window is sent to the alert topic: subject `[SOC] Alert storm: individual alerts are being suppressed`.
- **Incidents are still created.** Only the individual alert is suppressed. The full list is in the interface.

### 5. Automatic escalation

Checked every 60 seconds. Runs only if `SOC_ALERT_ESCALATION_TOPIC_ARN` is set.

An incident is escalated when all of these are true:

| Condition | Value |
|---|---|
| Severity | `critical` or `high` |
| Status | still `new` |
| Assignment | no current assignee |
| Age | older than `SOC_ESCALATE_CRITICAL_MINUTES` (default 15) for critical, `SOC_ESCALATE_HIGH_MINUTES` (default 60) for high |
| Not escalated before | one escalation per incident, ever (key `escalation|<incident id>`) |

Result: one message on the escalation topic. Subject `[SOC][ESCALATION][<SEVERITY>] <incident reference> not picked up`. Reason in the body: `not assigned or triaged within <N> minutes`.

Things to know:

- There is one escalation level only. Nothing escalates a second time.
- Escalations are not held back by the storm limit and do not depend on `SOC_ALERT_MIN_SEVERITY`.
- Manually created incidents are escalated by the same rule.
- Up to 100 incidents per severity are escalated per pass.
- An escalation stops being due as soon as someone assigns the incident (`POST /api/v1/incidents/{incident_id}/assign`) or moves it out of `new` (`PATCH /api/v1/incidents/{incident_id}`).

### 6. Related, but not escalation

New incidents can also get an AI investigation queued automatically (`SOC_AI_AUTO_SEVERITIES`, empty by default). That does not notify anyone and never delays an alert.

## How you find out

That escalation is not working:

- The alert-failure alarm (alerts abandoned or failing).
- The alert-suppressed alarm, or an "alert storm" message on the alert topic.
- An analyst sees a high or critical incident in the interface that nobody was told about.
- The detection worker is unhealthy. Alerts and escalations are sent by that container; if it is down, nothing is sent.

Alarm names: `soc-prod-alert-delivery-abandoned`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no alarm on suppressed alerts (NOT IMPLEMENTED); suppression is visible in the `alerts_suppressed` counter. The detection worker publishes these counters to CloudWatch in namespace `SOC/Detection`: `alerts_queued`, `alerts_suppressed`, `alerts_sent`, `alerts_failed_attempts`, `alerts_abandoned`, `incidents_created`, `incidents_joined`, `escalations_queued`, `ai_notifications_queued`.

## Impact

- Lost: an alert in status `failed` or `suppressed` is never sent by the platform. Someone must look at the incident in the interface.
- Not lost: the incident itself, its events and its audit trail. They are in PostgreSQL whether or not an alert went out.
- If the database is down, no alerts or escalations are sent, because the alert queue is a database table. See [10](10_RDS_Recovery.md).

## Diagnose

Worker state and settings in effect:

```bash
docker compose ps detection-worker
```

```bash
docker compose exec detection-worker python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9103/metrics').read().decode())"
```

Read `mode`, `incidents_created`, `alerts_queued`, `alerts_suppressed`, `alerts_sent`, `alerts_failed_attempts`, `alerts_abandoned`, `escalations_queued`.

Alert log lines:

```bash
docker compose logs --since 1h detection-worker
```

Alert records by state:

```sql
SELECT status, event_type, count(*) FROM notification_records GROUP BY 1, 2;
```

Alerts that were not delivered, with the reason:

```sql
SELECT created_at, event_type, status, attempts, error, subject FROM notification_records
 WHERE status IN ('failed', 'suppressed') ORDER BY created_at DESC LIMIT 50;
```

Incidents that are due for escalation right now (same conditions as the code, critical shown):

```sql
SELECT i.reference, i.severity, i.created_at FROM incidents i
 WHERE i.severity = 'critical' AND i.status = 'new' AND i.created_at <= now() - interval '15 minutes'
   AND NOT EXISTS (SELECT 1 FROM incident_assignments a WHERE a.incident_id = i.id AND a.unassigned_at IS NULL)
 ORDER BY i.created_at;
```

Who is subscribed (NOT TESTED against AWS):

```bash
aws sns list-subscriptions-by-topic --topic-arn <alert-topic-arn>
```

```bash
aws sns list-subscriptions-by-topic --topic-arn <escalation-topic-arn>
```

### What the findings mean

| Finding | Cause |
|---|---|
| `mode` is `observe` | No incidents or alerts are created by design |
| Status `suppressed`, error `no alert topic configured` | `SOC_ALERT_TOPIC_ARN` is empty |
| Status `suppressed`, error starts `alert storm` | Storm limit reached |
| Status `failed`, `error` holds an SNS error | Publish failed 8 times: permissions, KMS, endpoint or a service event |
| Status `sent`, nobody received it | No subscription, or an unconfirmed subscription, on the topic |
| No `escalation` rows at all | `SOC_ALERT_ESCALATION_TOPIC_ARN` is empty, or every incident was picked up in time |

## Fix

1. Worker down: restart it. Pending alerts are sent after the restart.

```bash
docker compose restart detection-worker
```

2. Topic not configured: set `SOC_ALERT_TOPIC_ARN` and `SOC_ALERT_ESCALATION_TOPIC_ARN` in the host environment from the Terraform output `alert_topic_arns`, then recreate the worker.

```bash
docker compose up -d detection-worker
```

3. No subscribers: adding recipients is a Terraform change (`alert_subscriptions`, `escalation_subscriptions`). **REQUIRES APPROVAL from the AWS account owner.** Who the recipients are is the decision of the `<on-call SOC lead>`.

4. Publish fails with a permission or key error: an IAM, KMS or topic policy change. **REQUIRES APPROVAL from the AWS account owner.**

5. Alerts in `failed` or `suppressed`: the platform will not send them. Give the list from the query above to the `<on-call SOC lead>`, who assigns the incidents in the interface. Do not edit `notification_records` by hand to force a resend; no procedure for that exists in this repository.

6. Alert storm:
   1. Treat the storm notice as a page. Open the incident list in the interface.
   2. Find the rule that produces the volume:

```sql
SELECT r.rule_key, count(*) FROM detection_results d
  JOIN detection_rule_versions v ON v.id = d.rule_version_id
  JOIN detection_rules r ON r.id = v.rule_id
 WHERE d.created_at > now() - interval '1 hour' GROUP BY 1 ORDER BY 2 DESC;
```

   3. If it is a false-positive storm, an administrator can disable the rule in the interface (threat detection page) or with `PATCH /api/v1/detections/rules/{rule_id}`. It takes effect within 30 seconds and is written to the audit trail. This is the `<on-call SOC lead>`'s decision: a disabled rule detects nothing.
   4. If it is real, do not raise `SOC_ALERT_MAX_PER_10MIN` during the event. Escalate to people (below).

7. To change the thresholds (`SOC_ALERT_MIN_SEVERITY`, `SOC_ALERT_MAX_PER_10MIN`, `SOC_ESCALATE_CRITICAL_MINUTES`, `SOC_ESCALATE_HIGH_MINUTES`): change the host environment and recreate the worker.

## Verify

- `alerts_sent` rises when a new high or critical incident is created.
- New rows in `notification_records` reach status `sent` with a `provider_message_id`:

```sql
SELECT created_at, event_type, status, sent_at, provider_message_id FROM notification_records
 ORDER BY created_at DESC LIMIT 10;
```

- A subscriber confirms they received the message. This is the only proof that a person was reached.
- For escalation: an unassigned critical incident older than 15 minutes has a row with `event_type = 'escalation'`.

## Rollback / if it does not work

- Restoring an environment value and recreating the worker undoes any threshold change.
- Going back to `SOC_DETECTION_MODE=observe` stops all new incidents and alerts. Existing incidents stay. Use it only on the `<on-call SOC lead>`'s decision.
- Re-enable a disabled rule the same way it was disabled.
- If SNS cannot be made to work, the fallback is people watching the incident list in the interface. Say so explicitly to the `<on-call SOC lead>`.

## Human escalation

The owner must fill in who these are and how to reach them. Nothing here is defined in the repository.

| Situation | First | Then |
|---|---|---|
| High or critical incident not picked up after the automatic escalation | `<on-call SOC lead>` | `<security lead>` |
| Alert storm that is real activity | `<on-call SOC lead>` | `<security lead>` |
| Alerts or escalations not being delivered | `<platform engineer>` | `<AWS account owner>` |
| Ingestion down, so detection is blind | `<on-call SOC lead>` and `<platform engineer>` | `<FortiAnalyzer administrator>`, `<network team>` |
| Suspected compromise of the platform itself | `<security lead>` | `<AWS account owner>` — see [13](13_Security_Compromise.md) |
| Any change to AWS infrastructure | `<AWS account owner>` | — |

Response-time targets are not defined in this repository. The only time limits that exist are the two automatic escalation delays above.

## Escalate to

- `<on-call SOC lead>` — undelivered alerts, storms, thresholds, rule changes.
- `<platform engineer>` — worker and delivery failures.
- `<AWS account owner>` — subscriptions, IAM, KMS, topic changes.
- `<security lead>` — real high-severity activity that is not being handled.
