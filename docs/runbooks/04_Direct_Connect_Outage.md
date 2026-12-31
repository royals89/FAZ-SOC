# 04 — Direct Connect outage

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Handle a loss of the network path between FortiAnalyzer and the collector. The path uses the existing Direct Connect.

**This runbook never changes Direct Connect, routing, gateways or on-premises firewalls.** This project does not own them. The Direct Connect and routing report (`docs/milestone-0/02_Direct_Connect_Routing_Report.md`) was NOT PERFORMED, so the connection type, any backup path and the routing are unknown to this project.

## How you find out

- The per-FortiAnalyzer silence alarm, for every FortiAnalyzer at the same time.
- The collector-silent alarm, while the collector and publisher containers are healthy.
- Analysts cannot open the interface from the corporate network (the interface is reached over the same private path).
- The `<network team>` announces an outage.

Alarm names: `soc-prod-collector-offline`, `soc-prod-ingestion-stopped`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values. There is no per-FortiAnalyzer silence alarm (NOT IMPLEMENTED) and no alarm on the Direct Connect itself: this repository does not manage or monitor Direct Connect.

## Impact

- The collector receives nothing. It has no way to pull logs. It only waits for FortiAnalyzer to connect.
- Whether FortiAnalyzer buffers forwarded logs during the outage, how much, and whether it re-sends them afterwards is **UNVERIFIED**. Project documents note a forwarding disk cache of about 12 to 15 GB, estimated at 5 to 6 hours at 60 GB per day. That estimate has never been checked on a real unit.
- If the outage is longer than that buffer, forwarded logs for the excess period do not reach AWS. They may still exist in FortiAnalyzer local storage. A procedure to re-send them is UNVERIFIED.
- No detection and no alerts for new activity during the outage.
- Not lost: everything already in the spool, Kinesis, S3, OpenSearch and PostgreSQL. The publisher and workers keep processing what they already have.
- Analysts on the corporate network probably cannot reach the interface. Alerts through SNS do not depend on Direct Connect.

## Diagnose

1. Confirm the platform itself is healthy:

```bash
docker compose ps collector kinesis-publisher
```

2. Receiver metrics:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

A network outage looks like this:

- `active_connections` is 0.
- For every FortiAnalyzer: `connections` is 0 and `last_disconnect_ts` is close to the start of the silence.
- `received_events_per_sec` is 0.
- `spool.blocked` is false and `spool.level` is `ok` (so the collector is not refusing data).

3. Receiver log around the time of the drop:

```bash
docker compose logs --since 2h collector
```

Look for `connection closed: <faz id> (<ip>)` and `connection error from <ip>`.

4. Read-only view of Direct Connect, only if your credentials allow it (NOT TESTED against AWS; the same calls are used by `scripts/discovery/aws_readonly_discovery.sh`):

```bash
aws directconnect describe-connections
```

```bash
aws directconnect describe-virtual-interfaces
```

Do not run any other `aws directconnect` command.

5. If only one FortiAnalyzer is silent and others send, it is probably not Direct Connect. Ask the `<FortiAnalyzer administrator>`.

6. If connections are attempted but rejected (`rejected_connections_total` rising, log line `rejected connection from unregistered source <ip>`), the path works but the source address changed. That is a configuration question, not an outage. Changing `SOC_FAZ_SOURCES` also needs the matching security group rule (`var.faz_source_cidrs`), which **REQUIRES APPROVAL from the AWS account owner**.

## Fix

There is nothing to fix on the platform.

1. Call the `<network team>`. Give them: the time the connections dropped (UTC), the collector address (Terraform output `host_private_ip`), the collector port (`SOC_COLLECTOR_PORT`), and the FortiAnalyzer source addresses.
2. The `<network team>` contacts the `<Direct Connect provider>` if needed.
3. Tell the `<FortiAnalyzer administrator>` and the `<on-call SOC lead>`.
4. Leave `collector` and `kinesis-publisher` running. Do not restart them. Do not change the listener port, TLS settings or `SOC_FAZ_SOURCES`.
5. Record the start time. Keep checking every 30 minutes whether a FortiAnalyzer has reconnected.

## Verify

After the network team reports recovery:

1. Receiver metrics show `connections` of at least 1 and a fresh `last_connect_ts` for each FortiAnalyzer, and `received_events_per_sec` above zero.
2. If a FortiAnalyzer does not reconnect by itself: FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: log forwarding to the collector is connected again and any buffered logs are being sent.
3. A backlog may arrive faster than normal. Watch `spool.level` and the publisher's `queue_depth_bytes` until they settle.
4. Check for a gap. Wait at least the Firehose buffering interval (default 300 seconds), then count events per FortiAnalyzer for each hour from one hour before the outage to one hour after recovery:

```sql
SELECT faz_id, count(*) AS events, count(DISTINCT event_id) AS unique_events
FROM soc_prod.raw_events
WHERE year = '<yyyy>' AND month = '<mm>' AND day = '<dd>' AND hour = '<hh>'
GROUP BY faz_id;
```

Partitions are by arrival time. Logs buffered by FortiAnalyzer and sent late land in the hours after recovery, not in the outage hours. To see the gap in event time, read `recv_ts` and the raw message for one device:

```sql
SELECT recv_ts, raw
FROM soc_prod.raw_events
WHERE year = '<yyyy>' AND month = '<mm>' AND day = '<dd>' AND hour = '<hh>'
  AND devid = '<serial>'
ORDER BY recv_ts
LIMIT 100;
```

5. If the totals after recovery do not make up for the outage period, logs were not re-sent. Report the window to the `<on-call SOC lead>`. FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: logs for the missing window are sent to the collector again, if FortiAnalyzer still holds them.

The detection worker counts late events on their own event time only when that time is within 24 hours before receipt. Older re-sent logs are archived and indexed but may not trigger rules.

## Rollback / if it does not work

Nothing was changed on the platform. If FortiAnalyzer reconnects but data is rejected or malformed, go to [01 Collector failure](01_Collector_Failure.md).

## Escalate to

- `<network team>` — owner of the outage. They contact the `<Direct Connect provider>`.
- `<FortiAnalyzer administrator>` — buffering and re-sending.
- `<on-call SOC lead>` — loss of detection coverage and any confirmed gap.
- `<AWS account owner>` — only if AWS-side Direct Connect resources show a fault and an AWS Support case is needed.
