# Data flow (as built)

**Status: NOTHING IS DEPLOYED.** This document follows one log event through the code in this
repository. Every hop was tested locally with synthetic events and emulated AWS services. No real
FortiAnalyzer, Kinesis, Firehose, S3, OpenSearch Service, RDS, SNS, SQS or Bedrock was used.

Status words: **VERIFIED** (named test, runs locally), **NOT APPLIED** (Terraform only),
**UNVERIFIED**, **NOT IMPLEMENTED**, **NOT TESTED**.

See also [Architecture.md](Architecture.md) and [AI_Agent_Design.md](AI_Agent_Design.md).

## 1. Overview

```mermaid
sequenceDiagram
  participant FAZ as FortiAnalyzer
  participant RX as collector (receiver)
  participant SP as spool (disk)
  participant PUB as kinesis-publisher
  participant KDS as Kinesis
  participant S3 as Firehose + S3 archive
  participant IDX as opensearch-indexer
  participant OS as OpenSearch
  participant DET as detection-worker
  participant DB as PostgreSQL
  participant SNS as SNS
  participant AI as ai-worker + agent

  FAZ->>RX: syslog message over TCP/TLS
  RX->>SP: envelope, write + fsync
  Note over RX,SP: the socket is not read again until fsync returns
  PUB->>SP: read window from checkpoint
  PUB->>KDS: PutRecords (NDJSON per device)
  KDS-->>PUB: per-record result
  PUB->>SP: move checkpoint when every record is confirmed
  KDS->>S3: Firehose, GZIP NDJSON, hourly prefix
  KDS->>IDX: GetRecords
  IDX->>OS: bulk index, _id = event_id
  IDX->>DB: shard checkpoint
  KDS->>DET: GetRecords
  DET->>DB: detection result, incident, event links, alert row, AI row (one transaction)
  DET->>DB: shard checkpoint
  DET->>SNS: alert (from the outbox)
  AI->>DB: read queued row, store validated result
```

## 2. Hop by hop

### Hop 1: FortiAnalyzer to the receiver

Code: `collector/soc_collector/receiver.py`, `framing.py`.

- **Data:** one syslog message as bytes. Framing is detected per frame: octet-counted or
  LF-terminated (RFC 6587). Which one FortiAnalyzer 7.6.9 uses is UNVERIFIED.
- **Accepted from:** addresses listed in `SOC_FAZ_SOURCES` only. Any other peer is closed and
  counted. A prefix of length 0 is refused at start-up (`config.py`).
- **Guarantee:** none at the protocol level. TCP syslog has no application acknowledgement. Bytes
  the kernel accepted but the receiver had not yet stored are lost if the process is killed. In the
  sandbox this was 500 synthetic events per SIGKILL (`docs/milestone-9/Performance_Test_Report.md`,
  section 4). Whether FortiAnalyzer re-sends after a reset is UNVERIFIED.
- **On failure:**

| Condition | Behaviour | Test |
|---|---|---|
| Connection reset in the middle of a message | The partial message is stored with `truncated: true` | `test_failure.py::test_link_loss_resets_connections_mid_message_then_traffic_resumes` |
| Message larger than `SOC_MAX_MESSAGE_BYTES` (default 262,144) | Written verbatim to `deadletter/oversize-*.bin` with a JSON sidecar | `test_integration.py::test_oversize_message_goes_to_deadletter_verbatim` |
| Bytes that are not valid UTF-8 | Kept in `raw_b64` | `test_integration.py::test_binary_and_malformed_input_is_preserved` |
| SIGTERM | Stops accepting, stores what it already read, closes the spool | `test_failure.py::test_graceful_shutdown_stores_everything_it_read` |

### Hop 2: receiver to spool

Code: `collector/soc_collector/envelope.py`, `spool.py`.

**The envelope** is one line of JSON. It is the unit stored in the spool, sent to Kinesis and
archived in S3.

```json
{"v":1,"event_id":"<26-char ULID>","recv_ts":"<UTC, milliseconds, Z>","faz_id":"<registered FortiAnalyzer id>",
 "peer_ip":"<source address>","devid":"<device serial, if found>","truncated":true,
 "raw_sha256":"<hex>","raw":"<exact received message>"}
```

| Field | Meaning |
|---|---|
| `v` | Envelope version, 1 |
| `event_id` | ULID: 48-bit millisecond time plus 80 random bits. Assigned once, here. Never changes on retry or replay |
| `recv_ts` | Time the collector received the message |
| `faz_id` | Name of the registered source whose address matched |
| `peer_ip` | Source address of the connection |
| `devid` | Present only when a `devid=` value is found in the bytes |
| `truncated` | Present (true) only when the message was cut off |
| `raw_sha256` | SHA-256 of the original bytes |
| `raw` / `raw_b64` | The message exactly as received. `raw_b64` replaces `raw` when the bytes are not valid UTF-8 |

The partition key is `devid`, or `faz_id` when there is no `devid`.

**Spool record:** `u32 length`, `u32 CRC-32`, then the payload (1-byte key length, key, envelope
line). Segments are files `seg-<20 digits>.wal` of 64 MiB by default.

- **Guarantee:** durable before the next read. `SpoolWriter.append` returns only after write and
  fsync. VERIFIED: `test_spool.py::test_append_returns_only_after_data_is_on_disk`.
- **Stored:** `/var/lib/soc/spool` on the spool volume (500 GB by default, NOT APPLIED). Kept until
  Kinesis confirms it. Published segments are deleted at the next checkpoint unless
  `SOC_SPOOL_RETAIN_PUBLISHED_BYTES` is set (default 0).
- **On failure:**

| Condition | Behaviour | Test |
|---|---|---|
| Spool reaches 95% of capacity or free space falls under 1 GiB | `append` blocks. The receiver stops reading. TCP flow control pushes back on the sender. Unpublished data is never deleted to make room | `test_spool.py::test_full_spool_blocks_append_and_resumes_without_loss` |
| Crash leaves a torn record at the end | Truncated at restart; those bytes were never acknowledged | `test_spool.py::test_torn_tail_is_truncated_on_restart_and_earlier_data_survives` |
| Corrupt sealed segment | Moved to `quarantine/` with a description and counted; never skipped silently | `test_spool.py::test_corrupt_sealed_segment_is_quarantined_not_skipped_silently` |
| Disk write error | Retried every second; the data is not acknowledged | code only (`spool.py`, `_run`) |

Utilization levels reported on the health endpoint: warning 60%, critical 75%, emergency 85%,
full 95%.

### Hop 3: spool to Kinesis

Code: `collector/soc_collector/publisher.py`.

- **Data:** envelopes grouped by partition key into Kinesis records. Each record is NDJSON: one
  envelope per line. Defaults: records up to 256 KiB, requests up to 500 records and 4 MiB.
- **Guarantee:** at-least-once. Every entry of every `PutRecords` response is checked; a 200
  response is not trusted. Failed records are retried with exponential backoff and full jitter
  (cap 30 s), without a retry limit. The checkpoint (`state/checkpoint.json`, written atomically)
  moves only when the whole window is confirmed.
- **Duplicates:** a crash between a successful put and the checkpoint re-sends the window. The
  duplicates carry the same `event_id`. VERIFIED:
  `test_publisher.py::test_crash_before_commit_resends_identical_events`.
- **On failure:**

| Condition | Behaviour | Test |
|---|---|---|
| Kinesis unreachable or throttling | Data stays in the spool. Status becomes `retrying`, then `blocked` after 8 attempts; retries continue | `test_publisher.py::test_status_becomes_blocked_and_checkpoint_does_not_move_while_failing` |
| Some records of a request fail | Only those are retried | `test_publisher.py::test_partial_failure_retries_only_failed_records` |
| One event larger than the 1 MiB record limit | Written to `deadletter/unpublishable-<date>.ndjson`, fsync'd, counted | `test_publisher.py::test_event_larger_than_kinesis_limit_is_dead_lettered_not_dropped` |

Operator tool for the spool (status, rewind, salvage, dead-letter export):
`python -m soc_collector.replay`.

### Hop 4: Kinesis to the S3 raw archive

Code: `infrastructure/terraform/modules/kinesis`, `firehose`, `s3`, `glue-athena`. All NOT APPLIED.

- **Data:** the same NDJSON, GZIP-compressed, under
  `raw/source=fortianalyzer/year=YYYY/month=MM/day=DD/hour=HH/`. The hour is the Firehose arrival
  time in UTC, not `recv_ts`.
- **Stored for:** stream 168 hours; archive 90 days (lifecycle expiration; Terraform refuses a
  value below 90). The bucket is versioned, noncurrent versions expire after 7 days, and object
  deletion through the API is denied by bucket policy except for listed break-glass principals.
- **Guarantee:** at-least-once (Firehose). Failed deliveries go to an error prefix.
- **Queryable through:** Glue table `raw_events` with partition projection, and an Athena
  workgroup with a 10 GiB scan limit per query.
- **Checked by:** `pipeline/soc_pipeline/verify.py` counts unique event IDs in a time window,
  recomputes `raw_sha256`, and reports duplicates, malformed lines and Firehose error objects.
  VERIFIED with emulated S3: `pipeline/tests/test_end_to_end.py::test_known_events_are_traced_from_socket_to_archive`
  and `pipeline/tests/test_archive.py`. Real Firehose delivery: NOT TESTED.
- **Replay from the archive to the stream:** `pipeline/soc_pipeline/replay.py`. VERIFIED with
  emulated services: `pipeline/tests/test_replay.py`.

### Hop 5: Kinesis to the consumers

Code: `workers/soc_workers/stream.py`. Used by both consumers.

- Polling `GetRecords` per shard, at most one call every 0.25 s per shard. A child shard is read
  only after its parents are finished.
- **Checkpoint:** table `stream_checkpoints`, one row per (consumer, stream, shard). Saved after
  the handler returns. If the handler raises, the checkpoint does not move and the batch is read
  again. Delivery is therefore at-least-once and handlers must be idempotent.
- **One instance per consumer name:** enforced by a PostgreSQL advisory lock. A second instance
  refuses to start.
- **Start position without a checkpoint:** `TRIM_HORIZON` (oldest record).
- **Stream re-created under the same name:** the consumer stops with an error instead of guessing
  a position.
- VERIFIED: `workers/tests/test_stream.py` (for example
  `test_handler_failure_does_not_advance_the_checkpoint`,
  `test_restart_continues_after_the_checkpoint_without_duplicates_or_gaps`,
  `test_only_one_instance_per_consumer_name`).

**The normalized event** is built in memory by `workers/soc_workers/normalize.py` (`to_event`),
using the parser in `collector/soc_collector/parser.py`. It is not stored anywhere as such.

| Field | Source |
|---|---|
| `event_id`, `recv_ts`, `faz_id`, `truncated` | envelope |
| `parse_ok` | true when at least one `key=value` pair was found. False for `raw_b64` envelopes, which are not parsed |
| `ts`, `ts_source` | Event time from `eventtime`, or from `date` + `time` + `tz`, when it lies between 24 hours before and 5 minutes after `recv_ts`. Otherwise `recv_ts`, with `ts_source` = `received` or `received_clock_skew` |
| `device_id`, `device_name`, `vdom`, `log_id`, `event_type`, `event_subtype`, `severity`, `action`, `user`, `application`, `service`, `src_interface`, `dst_interface`, `log_description`, `message` | `devid`, `devname`, `vd`, `logid`, `type`, `subtype`, `level`, `action`, `user`, `app`, `service`, `srcintf`, `dstintf`, `logdesc`, `msg` |
| `src_port`, `dst_port`, `protocol`, `policy_id`, `bytes_sent`, `bytes_received`, `session_id`, `duration` | integers, only when the value is all digits |
| `src_ip`, `dst_ip` | only when the value is a valid address |
| `vpn.*` | tunnel fields, for VPN events |
| `threat.*` | attack, virus, URL and score fields, for UTM events |
| `message_id` | last six digits of a 10-digit `log_id` |
| `actor_ip` | VPN remote address, else `remip`, else `src_ip` |
| `syslog_header`, `syslog_priority` | whatever precedes the first `key=value` pair |
| `extra` | every field not mapped above. Nothing is discarded |

Field names follow the FortiOS log reference cited in `parser.py`. The line layout that
FortiAnalyzer 7.6.9 actually forwards is UNVERIFIED. VERIFIED on synthetic lines:
`workers/tests/test_normalize.py`, `collector/tests/test_parser.py`.

A line that is not a valid envelope becomes a row in `pipeline_dead_letters` (shard, sequence
number, reason; never the log text) and is counted. At most 100 rows are written per batch; the
rest are counted and logged.

### Hop 6: indexer to OpenSearch

Code: `workers/soc_workers/indexer/worker.py`, `mapping.py`, `setup.py`.

- **Data:** one document per event in a daily index `soc-events-YYYY.MM.DD` (UTC day of `ts`).
  The document ID is the `event_id`.
- **Mapping** (`mapping.py`, `dynamic: false`, so unknown fields never create mappings):

| Kind | Fields |
|---|---|
| keyword | `event_id`, `ts_source`, `faz_id`, `device_id`, `device_name`, `vdom`, `log_id`, `event_type`, `event_subtype`, `severity`, `action`, `user`, `application`, `service`, `src_interface`, `dst_interface`, `log_description` |
| date | `@timestamp` (from `ts`), `recv_ts` |
| ip | `src_ip`, `dst_ip`, `actor_ip`, `vpn.remote_ip`, `vpn.local_ip` |
| integer / long | `message_id`, `src_port`, `dst_port`, `protocol`, `policy_id`, `session_id`, `duration`, `bytes_sent`, `bytes_received`, `threat.threat_score` |
| boolean | `parse_ok`, `truncated` |
| text | `message` |
| object | `vpn` (8 fields), `threat` (14 fields; `threat.url` up to 2,048 characters; `threat.reference` stored only) |
| stored, not indexed | `extra` (whole object), `raw` (the original line, when `SOC_INDEX_STORE_RAW` is true, the default) |

  Index settings: 3 shards, 1 replica, 10 s refresh, `best_compression`.
- **Guarantee:** at-least-once with idempotent writes. A replay overwrites the same document.
  VERIFIED: `workers/tests/test_indexer.py::test_events_are_indexed_by_event_id_and_replays_do_not_duplicate`.
- **Stored for:** 7 days. An Index State Management policy deletes each daily index 7 days after
  its creation.
- **On failure:**

| Condition | Behaviour |
|---|---|
| Index template missing | The indexer refuses to start |
| Item answered 429, 502, 503 or 504 | Retried up to 4 times with backoff. If still rejected, the batch fails and is read again |
| Item rejected for another reason | One dead-letter row with the event ID and reason. The event stays in the archive |
| Cluster unreachable | The batch fails; the checkpoint does not move. Detection is not affected |

Tested against a local OpenSearch node (`workers/tests/test_opensearch_real.py`). Amazon
OpenSearch Service, including the security role mapping: NOT TESTED.

### Hop 7: detection

Code: `workers/soc_workers/detection/` (`engine.py`, `rules.py`, `conditions.py`, `sink.py`,
`worker.py`). Rules: 16 YAML files in `detection-rules/`, 14 enabled by default.

- **Engine:** in memory, no I/O, no clock. Time is the event's `ts`. Rule types: `single`,
  `threshold`, `distinct`, `sum`, `sequence`. State per rule is bounded (100,000 keys by default,
  least recently used evicted and counted). The longest window a rule may use is 3,600 s.
- **Detection result:** stored in `detection_results` with a unique `dedup_key`
  (`<rule id>|<hash of the group values>|<last event ID>`). A replayed detection hits the unique
  key and is recorded as a duplicate. VERIFIED:
  `test_detection_pipeline.py::test_replayed_detection_is_not_recorded_twice`.
- **Restart:** the worker re-reads one hour of the stream to rebuild window state. Detections
  completed by already-processed records are discarded. VERIFIED:
  `test_detection_pipeline.py::test_restart_mid_window_still_detects_and_never_reports_twice`.
- **Modes:** `observe` (default) records detections only. `enforce` also creates incidents and
  alerts.
- **Database outage:** the store raises, the checkpoint does not move, found detections wait in
  memory and are stored on retry. VERIFIED:
  `test_detection_pipeline.py::test_database_outage_stops_progress_and_recovers_without_loss`.

Event references kept with a detection hold `event_id`, time, device and a small summary (type,
action, addresses, port, user, log ID, service, attack or virus name). The raw log is not copied
into PostgreSQL.

### Hop 8: incident

Code: `detection/sink.py`, `record()`. One database transaction per detection.

1. Insert the detection result (or stop if it is a duplicate).
2. Find an open incident (status `new`, `triaged`, `investigating` or `contained`) with the same
   correlation key. If found, the detection joins it. A closed incident is never reopened; a new
   one is created.
3. For a new incident: write the audit entry, the alert outbox row and, if configured, the AI
   investigation row.
4. Link the events (`incident_events`, unique per incident and event, at most 500 per incident;
   each detection carries its newest 50 references).

If any step fails, the whole transaction rolls back. VERIFIED:
`test_detection_pipeline.py::test_failure_while_recording_leaves_no_partial_incident`.

Stored in PostgreSQL. No retention job for incidents, detections, audit entries or dead letters
exists in the code: NOT IMPLEMENTED. RDS backups: 14 days by default (NOT APPLIED).

### Hop 9: alert

Code: `detection/sink.py` (`_queue_alert`), `workers/soc_workers/alerts.py`.

- **Outbox:** one `notification_records` row per new incident at or above
  `SOC_ALERT_MIN_SEVERITY` (default `high`), unique per (channel, `incident_created|<incident id>`).
  A detection that joins an existing incident does not alert again.
- **Delivery:** a background loop publishes pending rows to SNS every 5 s. Up to 8 attempts with
  backoff (60 s doubling, capped at one hour), then status `failed` and a counted metric.
- **Guarantee:** at-least-once. If SNS accepts a message and the database commit then fails, the
  message is sent again.
- **Storm cap:** above `SOC_ALERT_MAX_PER_10MIN` (default 30) individual alerts are recorded as
  `suppressed` and one summary notification per 10-minute window is queued.
- **No topic configured:** the row is recorded as `suppressed`; nothing is sent.
- **Escalation:** a `high` or `critical` incident still `new` and unassigned after 60 or 15
  minutes gets one message on the escalation topic.
- The payload holds the incident reference, severity, title, rule, correlation values, devices,
  counts, times and a link. It holds no raw log.
- VERIFIED with a stub SNS client: `test_detection_pipeline.py::test_high_severity_incident_is_alerted_once`,
  `::test_alert_storm_is_capped_with_one_summary`,
  `::test_delivery_failures_are_retried_with_backoff_then_abandoned`. Real SNS: NOT TESTED.

### Hop 10: AI investigation

Details in [AI_Agent_Design.md](AI_Agent_Design.md).

- **Trigger:** a row in `ai_investigations` with status `queued`, written by the detection worker
  (automatic, off by default) or by the API (analyst request). At most one queued or running
  investigation per incident (partial unique index).
- **Queue:** the ai-worker sends `{investigation_id, incident_id}` to SQS, then consumes it. The
  message is deleted only after the outcome is stored. At-least-once; the row status makes it
  idempotent. VERIFIED: `ai/tests/test_worker.py::test_duplicate_delivery_does_not_run_or_store_twice`.
- **Data the agent sees:** incident and detection records from PostgreSQL, events from OpenSearch
  without `raw` and `extra`, and archive rows through Athena. Strings are cleaned and cut to 512
  characters before the model sees them.
- **Stored:** the validated result in `ai_investigations.output`, tool calls in `ai_tool_calls`,
  citations in `ai_evidence_references`. The incident itself is not changed.
- **On failure:** retried once for retryable errors, then stored as `failed` or `timed_out`.
  Unreadable messages go to the dead-letter queue after 5 receives (NOT APPLIED).

### Hop 11: report

Code: `workers/soc_workers/reports/`, `backend/soc_backend/api/records.py` (reports section).

- **Trigger:** an analyst request through the API (a `reports` row with status `queued`), or a
  schedule. A scheduler tick arrives on SQS every 5 minutes; without a queue the worker uses its
  own 5-minute timer. One report per schedule occurrence, enforced by a unique index.
- **Input:** PostgreSQL records (incidents, detections, AI investigations, checkpoints) and daily
  event counts copied from OpenSearch into `event_daily_stats` before the 7-day indices expire. The
  worker copies counts, never events.
- **Output:** PDF, CSV or XLSX in the reports bucket under `reports/`, with a checksum stored in
  the row. Kept 365 days by default (NOT APPLIED).
- **On failure:** up to 3 attempts, then `failed` with an audit entry. A report that cannot be
  built never yields an empty or partial file. Missing statistics are stated as missing, not shown
  as zero.
- VERIFIED locally: `workers/tests/test_reports.py` (for example
  `test_queued_report_is_generated_stored_checksummed_and_audited`,
  `test_missing_statistics_are_stated_not_reported_as_zero`,
  `test_two_workers_never_produce_the_same_scheduled_report`).

## 3. Guarantees in one table

| Hop | Guarantee | Duplicate handling | Position kept in |
|---|---|---|---|
| FortiAnalyzer to receiver | best effort (TCP) | none needed | none |
| Receiver to spool | durable before next read | none needed | spool segments |
| Spool to Kinesis | at-least-once | same `event_id` on every resend | `state/checkpoint.json` |
| Kinesis to S3 | at-least-once (Firehose), NOT TESTED | verifier counts unique `event_id` | Firehose |
| Kinesis to OpenSearch | at-least-once | document `_id` = `event_id` | `stream_checkpoints` (consumer `indexer`) |
| Kinesis to detection | at-least-once | unique `dedup_key`; unique (incident, event) | `stream_checkpoints` (consumer `detection`) |
| Incident to SNS | at-least-once | unique (channel, dedup key) in the outbox | `notification_records.status` |
| Incident to AI | at-least-once | row status; one active investigation per incident | `ai_investigations.status`, SQS |
| Schedule to report | one per occurrence | unique index | `reports.status` |

There is no exactly-once hop. Each consumer tolerates duplicates by a key derived from `event_id`.

## 4. Where data is stored and for how long

| Store | Content | Retention | Status |
|---|---|---|---|
| Spool volume | envelopes not yet confirmed by Kinesis | until confirmed | NOT APPLIED |
| Spool `deadletter/`, `quarantine/` | oversize or unpublishable messages, corrupt segments | until an operator acts | VERIFIED locally |
| Kinesis stream | NDJSON envelopes | 168 hours | NOT APPLIED |
| S3 raw archive | GZIP NDJSON envelopes | 90 days | NOT APPLIED |
| OpenSearch | normalized documents, optionally `raw` | 7 days after index creation | NOT APPLIED; policy VERIFIED on a local node |
| PostgreSQL | detections, incidents, event references, notifications, AI results, audit trail, checkpoints, daily counts | no expiry implemented | NOT APPLIED |
| S3 reports | generated report files | 365 days | NOT APPLIED |
| S3 Athena results | query output | 30 days | NOT APPLIED |
| SQS `ai-investigations` | two identifiers per message | 4 days; dead-letter queue 14 days | NOT APPLIED |
| Container logs | JSON lines, `json-file` driver | 5 files of 50 MB per container | NOT TESTED |

## 5. Known gaps in the flow

- Loss on a hard collector crash is bounded by what the kernel had accepted but the receiver had
  not stored. It is not zero.
- The archive is partitioned by Firehose arrival time. The agent's archive tool selects partitions
  from the requested `recv_ts` range plus one hour (`ai/soc_ai/archive.py`, `partition_predicate`).
  Events published late, for example after a long spool backlog, land in later partitions and
  would not be found by that tool. NOT TESTED against real data.
- Detection uses the event's own time when it is plausible. An event older than a rule's current
  window is counted as late and cannot contribute (`engine.py`, `late_events`).
- During a sustained 10x burst one detection process and one indexer process fall behind and
  catch up later; events wait in Kinesis (sandbox measurement, `docs/milestone-9/Performance_Test_Report.md`).
- No normalized copy is written to S3. Re-normalizing old events means reading the raw archive.
