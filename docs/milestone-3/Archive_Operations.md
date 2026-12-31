# Raw archive: verification and queries

**None of these commands has been run against AWS yet.** They become usable after the Milestone 3 Terraform is approved and applied.

## Trace test events end to end

1. From a host whose address is registered with the collector, send labelled synthetic test events and keep the manifest:

```bash
python -m soc_pipeline.testsend --host <collector-ip> --port <port> --count 1000 --manifest manifest.txt --tls --cafile ca.pem
```

2. Wait at least the Firehose buffering interval (default 300 s) plus one minute.

3. Check the archive for the window that covers the send time (UTC), with one hour of margin:

```bash
python -m soc_pipeline.verify --bucket soc-prod-raw-archive-<account> --start 2027-01-05T10:00Z --end 2027-01-05T12:00Z --expected-sha256 manifest.txt --json report.json
```

| Exit code | Meaning |
|---|---|
| 0 | All expected events found; no corrupt, malformed or error-prefix objects |
| 1 | A problem was found; see `problems` in the report |
| 2 | Bad arguments |

Duplicates are reported but do not fail the check: delivery is at-least-once and duplicates share an `event_id`.

Permissions needed: `s3:ListBucket`, `s3:GetObject` on the archive bucket and `kms:Decrypt` on the data key. Read-only.

## Athena

Always filter on the partition columns; the workgroup cancels any query that scans more than 10 GiB.

Events per FortiAnalyzer for one hour:

```sql
SELECT faz_id, count(*) AS events, count(DISTINCT event_id) AS unique_events
FROM soc_prod.raw_events
WHERE year = '2027' AND month = '01' AND day = '05' AND hour = '10'
GROUP BY faz_id;
```

Raw lines for one device in one hour:

```sql
SELECT recv_ts, raw
FROM soc_prod.raw_events
WHERE year = '2027' AND month = '01' AND day = '05' AND hour = '10'
  AND devid = '<serial>'
ORDER BY recv_ts
LIMIT 100;
```

Partition values are the time Firehose received the data (UTC), not the event time. For a time range, include one extra hour on each side and filter on `recv_ts`.

## Publisher endpoint settings (when endpoints have private DNS off)

In `/etc/soc/collector.env`, from `terraform output interface_endpoint_dns`:

```
SOC_KINESIS_ENDPOINT_URL=https://<kinesis-streams endpoint DNS name>
AWS_ENDPOINT_URL_CLOUDWATCH=https://<monitoring endpoint DNS name>
```

The host credential broker needs the STS endpoint the same way (`AWS_ENDPOINT_URL_STS` in its environment). Not tested.

## Rollback of the Terraform (after an approved apply)

The raw bucket is not force-destroyed and its policy denies object deletion, so `terraform destroy` cannot remove a bucket that holds data. Removing the archive is a deliberate manual action: add a break-glass principal to `archive_delete_allowed_principal_arns`, apply, empty the bucket, then destroy. The stream, delivery stream, table and workgroup can be destroyed and re-created without touching archived data.
