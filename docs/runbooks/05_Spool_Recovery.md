# 05 — Spool recovery

Status: written from the code and Terraform in this repository. NOT TESTED against a deployed environment.

## Purpose

Recover when the collector spool is filling, is full, or holds data that was not published: quarantined segments and dead-lettered events.

The spool is the directory `/var/lib/soc/spool` on the host (a separate encrypted EBS volume, 500 GB by default, `var.spool_volume_gb`). Inside the containers it is `/spool`.

| Path | Content |
|---|---|
| `seg-<n>.wal` | Event segments |
| `state/checkpoint.json` | Publisher position |
| `quarantine/seg-<n>.wal` + `.json` | Segments that failed their checksum, with a description |
| `deadletter/oversize-*.bin` + `.json` | Messages above `SOC_MAX_MESSAGE_BYTES`, kept verbatim |
| `deadletter/unpublishable-<date>.ndjson` | Events too large for one Kinesis record |

## How you find out

- The spool-utilisation alarm. The code defines levels at 60 % (`warning`), 75 % (`critical`), 85 % (`emergency`) and `full` at the hard limit (95 % by default, or less than 1 GiB free).
- The dead-letter alarm (`DeadLettered` above zero).
- The collector container turns unhealthy with status `spool full: intake blocked` or `spool write errors`.
- Publisher metric `quarantined_segments_total` above zero.

Alarm names: `soc-prod-collector-spool-warning`, `soc-prod-collector-spool-critical`, `soc-prod-collector-dead-letters`. Names assume `environment = "prod"` (prefix `soc-<environment>-`); alarms are defined in `infrastructure/terraform/modules/monitoring` and notify the operations topic. They exist only after Terraform is applied (NOT APPLIED). Thresholds are starting values.

## Impact

| Condition | Lost | Not lost |
|---|---|---|
| Spool filling | Nothing yet | Everything received is on disk |
| Spool full | The receiver stops reading. FortiAnalyzer is back-pressured over TCP. Whether FortiAnalyzer buffers during that time is UNVERIFIED | Everything in the spool. Unpublished data is never deleted to make room |
| Quarantined segment | The corrupt record itself cannot be recovered | Records before the corrupt point were already published. Intact records after it can be salvaged |
| Dead-lettered event | It is not in Kinesis, S3, OpenSearch or detection | The original is kept on disk in `deadletter/` |
| Torn tail after a crash | Bytes that were never confirmed as stored are cut off at restart (log line `truncating torn tail of ...`) | Everything that was synced |

## Diagnose

Spool status:

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

If the publisher container is not running, use a one-off container:

```bash
docker compose run --rm kinesis-publisher soc_collector.replay status
```

Read:

- `spool.level`, `spool.utilization`, `spool.pending_bytes`, `spool.retained_bytes`, `spool.free_bytes`.
- `checkpoint` — the publisher position.
- `segments` — each with `state` `published` or `pending`.
- `quarantine` and `deadletter` — file lists.

Disk:

```bash
df -h /var/lib/soc/spool
```

Why is it filling? Publisher metrics:

```bash
docker compose exec kinesis-publisher python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9102/metrics').read().decode())"
```

- `delivery_status` not `ok`, `last_error` set: the publisher cannot deliver. Go to [01](01_Collector_Failure.md) or [03](03_AWS_Outage.md).
- `rate_limited_seconds_total` rising: a client-side rate limit is set (`SOC_PUBLISH_RATE_BYTES_PER_SEC`, `SOC_PUBLISH_RATE_RECORDS_PER_SEC`).
- `throttled_records_total` rising: Kinesis is throttling.

Receiver side:

```bash
docker compose exec collector python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/metrics').read().decode())"
```

Read `spool.blocked`, `spool.blocked_seconds_total`, `spool.write_errors_total`, `spool.recovered_truncated_bytes`.

Quarantine details (the sidecar file gives `seq`, `corrupt_at_offset`, `reason`):

```bash
cat /var/lib/soc/spool/quarantine/seg-<n>.wal.json
```

## Fix

### A. Spool filling or full

1. Fix the reason the publisher is not delivering. This is the only real fix. The spool drains by itself once publishing works, and the receiver resumes by itself when space is free.
2. Do not delete `seg-*.wal` files. Pending segments are the only copy of those events.
3. Published segments that were kept for replay (`SOC_SPOOL_RETAIN_PUBLISHED_BYTES` above zero) are removed by the receiver itself under space pressure. No manual step is needed.
4. If a client-side rate limit is slowing the drain, raising it is a configuration change in `/etc/soc/collector.env` followed by recreating the publisher. Agree it with `<platform engineer>` first; it must stay within the stream's capacity.

```bash
docker compose up -d kinesis-publisher
```

5. Making the volume larger is a Terraform change (`var.spool_volume_gb`) and needs a file system resize on the host. **REQUIRES APPROVAL from the AWS account owner.** The resize procedure is not defined in this repository.

### B. Quarantined segment

1. Dry run. Shows how many records can be recovered. Changes nothing:

```bash
docker compose run --rm kinesis-publisher soc_collector.replay salvage /spool/quarantine/seg-<n>.wal
```

2. To publish the recovered records, stop the publisher first. The tool takes the publisher lock and refuses while the publisher runs.

```bash
docker compose stop kinesis-publisher
```

```bash
docker compose run --rm kinesis-publisher soc_collector.replay salvage /spool/quarantine/seg-<n>.wal --publish
```

```bash
docker compose start kinesis-publisher
```

While the publisher is stopped, events keep arriving and wait in the spool.

3. Keep the quarantined file and its `.json` file. Do not delete them until `<platform engineer>` has looked at the cause. A corrupt segment may mean a disk problem.

### C. Dead-lettered events

1. Export the events that were too large for a Kinesis record. Output is one envelope per line on standard output:

```bash
docker compose run --rm kinesis-publisher soc_collector.replay deadletter-export > deadletter-export.ndjson
```

2. There is no tool in this repository that publishes dead-lettered events. They stay outside the pipeline. Give the export to `<on-call SOC lead>` if the content matters for an investigation. The export contains raw log data: handle it as confidential.
3. `deadletter/oversize-*.bin` files are raw messages larger than `SOC_MAX_MESSAGE_BYTES` (default 262144). They are kept verbatim. No tool processes them.

### D. Re-publish segments that were already published

Only possible for segments still on disk, which requires `SOC_SPOOL_RETAIN_PUBLISHED_BYTES` above zero (default 0: nothing is kept). See `segments` in the status output.

```bash
docker compose stop kinesis-publisher
```

```bash
docker compose run --rm kinesis-publisher soc_collector.replay rewind --seq <N>
```

```bash
docker compose start kinesis-publisher
```

Re-published events keep their original `event_id`. The archive will contain duplicates with the same `event_id`; the index overwrites by ID. If the segment is not on disk the tool exits with code 2 and says so.

## Verify

```bash
docker compose exec kinesis-publisher python -m soc_collector.replay status
```

- `spool.level` is `ok` and `spool.pending_bytes` is falling or near zero.
- Receiver health reports `ok`:

```bash
docker compose ps collector
```

- Receiver metric `spool.blocked` is false.
- After a salvage with `--publish`, the tool printed `published <n> events`.

## Rollback / if it does not work

- `salvage` without `--publish` and `status` change nothing.
- `rewind` moves the checkpoint back. The effect is duplicates downstream, which share an `event_id`. It cannot lose data. There is no command to move the checkpoint forward; do not edit `state/checkpoint.json` by hand.
- **Never delete or move files under `/var/lib/soc/spool` by hand.** Deleting a pending segment destroys the only copy of those events. If it is ever decided to do so, it is a destructive step: **REQUIRES APPROVAL from the AWS account owner** and the `<on-call SOC lead>`, and there is no rollback.
- If the volume itself is damaged, stop both collector containers and go to [11 EC2 rebuild](11_EC2_Rebuild.md). Do not format the volume.

## Escalate to

- `<platform engineer>` for any quarantine, write error or unexplained growth.
- `<on-call SOC lead>` when the level reaches `critical`, and for any dead-lettered or unrecoverable data.
- `<FortiAnalyzer administrator>` when intake is blocked. FortiAnalyzer-side step — performed by the FortiAnalyzer administrator; exact procedure UNVERIFIED in this project (see docs/milestone-0). Outcome needed: confirmation whether logs were buffered while the collector was not accepting, and that they are sent once it accepts again.
- `<AWS account owner>` for any volume change.
