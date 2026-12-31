# Milestone 2 — Collector: report

Date: 2026-12-31 · Branch: `claude/milestone-2-collector`

**Nothing was deployed. No AWS resource was created. No FortiAnalyzer was touched. All tests ran in a development container with SYNTHETIC log lines and a simulated Kinesis.**

## 1. Implementation summary

| Component | File | What it does |
|---|---|---|
| Receiver | `collector/soc_collector/receiver.py` | TCP/TLS listener. Accepts only registered FortiAnalyzer source addresses. Stores each message in the spool and waits for the disk sync before reading more from that connection. |
| Framing | `framing.py` | Splits the TCP stream into messages: octet-counted or newline-terminated (RFC 6587), detected per message. |
| Envelope | `envelope.py` | Wraps the unmodified raw line with `event_id` (ULID), receive time, FAZ id, peer IP, device id and SHA-256. |
| Spool | `spool.py` | Disk write-ahead log on the dedicated volume: checksummed records, segment files, group `fsync`, crash recovery, quarantine of corrupt segments, 60/75/85 % levels, hard limit. |
| Publisher | `publisher.py` | Separate process. Reads the spool, groups events per firewall, calls Kinesis `PutRecords`, checks every record in the response, retries only failed records with jittered backoff, moves the checkpoint only after full confirmation. |
| Credentials | `awsauth.py`, `deployment/host/soc-credential-broker.*` | Publisher reads short-lived role credentials from a file refreshed by a host timer (containers cannot reach instance metadata). |
| Replay tool | `replay.py` | `status`, `rewind`, `salvage`, `deadletter-export`. |
| Parser | `parser.py` | FortiGate key=value parser and normalized schema. Used for the partition key now; full use starts in Milestone 3. |
| Packaging | `collector/Dockerfile`, `docker-compose.yml` | One image, two containers (`collector`, `kinesis-publisher`), non-root, read-only root filesystem, separate networks. |

Design rules from the plan and how they are met:

| Rule | Status | Evidence |
|---|---|---|
| Never acknowledge before durable spool write | Met at application level | Receiver awaits `fsync` before the next socket read; `test_append_returns_only_after_data_is_on_disk` |
| No silent drops | Met in tests | Oversize, unpublishable and corrupt data go to `deadletter/` or `quarantine/` with counters; see section 4 |
| Publisher checks each PutRecords record | Met | `test_partial_failure_retries_only_failed_records`, `test_success_response_is_not_trusted_without_per_record_check` |
| Receiver has no AWS permissions | Met by design | No credentials mounted, `ingest` network only; publisher role is Kinesis + one CloudWatch namespace (Milestone 1 Terraform) |
| No direct S3 write from the collector | Met | No S3 code or permission in the collector |
| Stable firewall identity as partition key | Met | `devid`, else FAZ id; moto test confirms one shard per device |
| Zero-loss claim | **NOT CLAIMED** | See sections 4 and 5 |

## 2. Files created / modified

Created: `collector/` (package, `pyproject.toml`, `Dockerfile`, `.dockerignore`, `tests/`, `tests/perf/bench.py`), `deployment/host/soc-credential-broker.{sh,service,timer}`, `docs/milestone-2/`.

Modified: `deployment/compose/base.yml` → moved to `docker-compose.yml` (repo root, per plan) with the two collector services; `deployment/cloud-init/host-bootstrap.sh.tftpl` (group `soc-spool`, gid 2100; spool mount `2770`); `infrastructure/terraform/environments/prod/main.tf` (mount group/mode); `README.md`.

## 3. Tests performed and results

Command: `cd collector && python -m pytest -q tests` → **78 passed, 0 failed, 0 skipped** (Python 3.13, boto3 1.45.11, moto 5.2.7).

| Suite | Tests | Covers |
|---|---|---|
| `test_framing.py`, `test_parser.py`, `test_envelope.py` | 33 | Framing modes, split reads, oversize, parser fields, envelope round trip |
| `test_spool.py` | 12 | Order, durability, rotation, torn-tail recovery, restart from checkpoint, corrupt segment quarantine, full-spool blocking, levels, retention, single-writer locks |
| `test_publisher.py` | 13 | Partial failure, missing sequence number, wrong result count, throttling, network errors, access denied, blocked status, crash before commit, size limits, dead letter, backoff, rate limit, metrics |
| `test_integration.py` | 10 | Real TCP → receiver → spool → publisher: both framings, unregistered source rejected, binary input, oversize, TLS, mutual TLS, health/metrics, real boto3 client against moto Kinesis (4 shards) |
| `test_failure.py` | 6 | AWS outage, record throttling, spool full, `kill -9`, graceful stop, duplicates |
| `test_awsauth_replay.py` | 4 | Credential file refresh, rewind/replay, lock refusal, salvage |

Also re-run after the Terraform/bootstrap edits: `terraform fmt -check` PASS, `terraform validate` PASS, `terraform test` 9/9 PASS, rendered bootstrap `bash -n` PASS, `docker-compose.yml` YAML parse PASS, broker script `bash -n` PASS.

## 4. Failure tests — measured results

All with synthetic traffic on one machine over loopback.

| Scenario | Result | Loss measured |
|---|---|---|
| Kinesis unreachable (50 consecutive failed calls), then back | Intake continued; all 5,000 events delivered after recovery | 0 lost, 0 duplicates |
| Per-record throttling | All 4,000 events delivered; only failed records resent | 0 lost, 0 duplicates |
| Spool at hard limit, publisher stopped | Receiver stopped reading; sender blocked by TCP; resumed by itself when space was freed | 0 of 40,000 lost; utilisation never above the limit |
| `kill -9` of receiver, sender at maximum speed | Spool readable after restart; stored data is a gap-free prefix; post-restart 2,000/2,000 stored | **12,803 of 80,250 sent events not stored (15.95 %)** in one run, 14.16 % in another |
| `kill -9` of receiver, sender paced at 1x and 10x baseline | Same recovery | **500 events not stored** in each run (one sender batch, about 0.5 s at 1x) |
| `SIGTERM` (graceful) under maximum load | Exited in under 10 s with code 0; everything read from the socket was stored | 11,391 of 57,650 sent events were still unread in the socket when it closed |
| Ambiguous Kinesis reply (forces a resend) | Duplicates delivered | Duplicates carry the same `event_id` and collapse exactly |
| Corrupt sealed segment | Moved to `quarantine/` with a sidecar file, logged as error, publishing continued | The corrupt record itself is not recoverable; `replay salvage` recovers intact records after it |

**Reading of the crash numbers:** syslog over TCP has no application acknowledgement. Bytes the sender's operating system has handed to TCP but the collector has not yet written and synced are lost if the collector process or host dies. The size of that window depends on the send rate and socket buffers. Whether FortiAnalyzer re-sends such data after a reconnect is **UNVERIFIED** and must be tested with a real unit. `SOC_SOCKET_RCVBUF` reduces the collector-side buffer; the paced tests showed no difference with it on loopback, so its benefit is **UNVERIFIED**.

## 5. Performance — measured, synthetic

`python collector/tests/perf/bench.py --seconds 10` on a 4-vCPU, 15 GB container; 4 sender connections on the same machine; publisher sink in memory (no network to Kinesis). Raw output: `data/benchmark_synthetic_2026-12-31.json`.

| Level | Target | Achieved | Events sent / published | Lost | Receiver CPU (1 core = 100 %) | Receiver memory |
|---|---|---|---|---|---|---|
| 1x baseline (60 GB/day) | 0.69 MB/s | 0.69 MB/s, 989 ev/s | 10,000 / 10,000 | 0 | 2.4 % | 27 MB |
| 5x | 3.47 MB/s | 3.47 MB/s, 4,952 ev/s | 50,000 / 50,000 | 0 | 11.1 % | 28 MB |
| 10x burst | 6.94 MB/s | 6.94 MB/s, 9,904 ev/s | 100,000 / 100,000 | 0 | 23.0 % | 27 MB |
| Maximum, 700-byte events | — | 32.3 MB/s, 46,135 ev/s (46x) | 496,000 / 496,000 | 0 | 91 % | 29 MB |
| Maximum, 327-byte events | — | 18.2 MB/s, 55,578 ev/s | 622,000 / 622,000 | 0 | 95 % | 36 MB |
| Maximum, 8 KB events | — | 99.5 MB/s, 12,438 ev/s | 127,500 / 127,500 | 0 | 74 % | 31 MB |

What this does and does not show:

- It shows the receiver and spool code are not the bottleneck at 10x the expected volume on this machine.
- It does **not** measure: real FortiAnalyzer traffic, TLS overhead, EBS gp3 sync latency (the test disk is not EBS), real Kinesis latency and shard limits, or the r7i.2xlarge host. These are **NOT TESTED**.
- The receiver uses one CPU core. The ceiling on this machine is about 46,000 events/s.

## 6. Known limitations

| # | Item | Status |
|---|---|---|
| 1 | Real FortiAnalyzer log format, framing and TLS behaviour | **UNVERIFIED** — all fixtures are synthetic; framing is auto-detected to cover both documented options |
| 2 | Loss on collector crash or abrupt host failure | Measured above; not zero |
| 3 | Container image | **NOT BUILT** (no Docker daemon); base image not pinned by digest |
| 4 | `docker compose config` / `up` | **NOT TESTED** |
| 5 | Credential broker script against real AWS | **NOT TESTED**; the host bootstrap does not install it yet (manual step in the configuration guide) |
| 6 | Real Kinesis (limits, throttling, KMS) | **NOT TESTED** — moto and an in-memory fake only |
| 7 | CloudWatch metric publishing loop | Written, **NOT TESTED** |
| 8 | Ordering across devices | Per-device order is kept within a publish window; a retried record can arrive after a later one for the same device. Consumers must sort by `recv_ts`/`event_id` |
| 9 | Normalized parser | Tested against synthetic lines only |
| 10 | Published segments kept for replay | Off by default (`SOC_SPOOL_RETAIN_PUBLISHED_BYTES=0`); S3 raw archive (Milestone 3) is the replay source of record |
| 11 | One receiver process, one publisher process | No horizontal scaling in the POC |

## 7. Security findings

| # | Finding | Severity | Handling |
|---|---|---|---|
| 1 | Plain TCP exposes logs on the path and allows source-IP spoofing inside the network | High if used | Receiver refuses to start without TLS unless `SOC_ALLOW_PLAINTEXT=true`; default is `false`. TLS decision still open (prerequisite P-list, Milestone 0) |
| 2 | Source check is IP-based | Medium | Security group + receiver allow-list; mutual TLS supported and tested. Whether FortiAnalyzer can present a client certificate is **UNVERIFIED** |
| 3 | Spool holds raw logs on disk | Medium | Encrypted EBS volume (Milestone 1), directory mode `2770`, files `0660`, two dedicated users |
| 4 | Publisher credential file on host tmpfs | Medium | Short-lived (1 h) role session, readable by one group, mounted read-only into one container; role limited to one stream and one metric namespace |
| 5 | Unbounded input | Low | Message cap 256 KiB (larger kept in dead-letter, not dropped), connection cap 64, backpressure at spool limit |
| 6 | Base image not pinned | Medium | Pin by digest and scan in ECR before first deployment |
| 7 | No secrets in the repository | — | Checked: test certificates are generated at test time in a temporary directory |

## 8. Cost impact

None now (nothing deployed). No change to the Milestone 0 estimate: the collector runs on the already-planned shared host and spool volume. The benchmark gives no reason to resize the host for the collector. CloudWatch custom metrics from the publisher, when enabled, add roughly 15 metrics (priced per metric-month; see the Milestone 0 price file).

## 9. Open items needed from you

1. FortiAnalyzer count, source IPs, chosen port.
2. Sanitised sample of forwarded logs, or approval to run a test forwarder — needed to close limitation 1.
3. TLS decision (certificate source; whether FortiAnalyzer will present a client certificate).
4. Output of the read-only discovery script (still outstanding from Milestone 0).

## 10. Next milestone

Milestone 3 — Streaming and archive: Terraform for Kinesis stream, Firehose, S3 raw bucket (90-day lifecycle), Glue/Athena tables, plus the consumer that verifies end-to-end counts. Written and validated offline only; no apply without your approval.
