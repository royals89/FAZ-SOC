# Performance test report — Milestone 9

**Scope of every number here:** SYNTHETIC FortiGate-format events, one 4-CPU / 15 GB sandbox, loopback network, in-memory stand-in for Kinesis, one local PostgreSQL and one local single-node OpenSearch. Nothing ran in AWS, on an r7i.2xlarge, over Direct Connect, or against a real FortiAnalyzer. These numbers show how the code behaves and where its limits are. They are **not** a production capacity statement: that needs the load test in AWS (Milestone 10, after approval).

Baseline: 60 GB/day of raw log = 0.69 MB/s. With 700-byte events that is about 990 events/s.

Raw results: [`data/perf_collector.json`](data/perf_collector.json), [`data/perf_outage_recovery.json`](data/perf_outage_recovery.json), [`data/perf_pipeline.json`](data/perf_pipeline.json).

## 1. Collector intake (`make collector-bench`)

20 s per level, 4 TCP connections, receiver → spool (fsync) → publisher → in-memory sink.

| Test | Events/s | Raw MB/s | × baseline | Receiver CPU (one core) | Receiver memory | Events lost |
|---|---:|---:|---:|---:|---:|---:|
| Average (1×) | 990 | 0.69 | 1 | 2.3% | ~30 MB | 0 |
| 5× | 4,952 | 3.47 | 5 | 10.9% | ~30 MB | 0 |
| 10× burst | 9,905 | 6.94 | 10 | 25.1% | ~30 MB | 0 |
| Maximum (unthrottled) | 35,685 | 25.02 | 36 | 89.3% | ~30 MB | 0 |
| Small events (327 bytes) | 53,037 | 17.34 | 25 | — | — | 0 |
| Large events (8,001 bytes) | 10,516 | 84.14 | 121 | — | — | 0 |

"Events lost" = events sent minus events published, counted in each 20-second run. Publish lag was 0.0 s at every level.

## 2. Outage and backlog recovery (`make perf-outage`)

The publisher's endpoint was made unreachable while senders kept sending. Then it was restored while ingestion continued at 1×, and the publisher was stopped and started once in the middle of the drain.

| Measure | Result |
|---|---|
| Events sent during the outage | 2,854,000 (2.0 GB raw) |
| Events stored by the receiver during the outage | 2,854,000 |
| Events published during the outage | 0 (132 failed attempts, retried with backoff) |
| Spool size for 2.0 GB raw | 2.83 GB = **1.41 bytes per raw byte** |
| Drain rate after recovery (no Kinesis limit) | 189 MB/s; backlog cleared in 14.6 s |
| Events sent in total (outage + live traffic during drain) | 2,868,500 |
| Unique event IDs published | 2,868,500 |
| Lost | **0 of 2,868,500** |
| Delivered twice | 0 (includes the publisher restart mid-drain) |
| Drain with the publisher's rate limit set to 6 MiB/s | 6.3 MiB/s measured |

## 3. Five-day spool recovery — EXTRAPOLATED, NOT MEASURED

A five-day backlog (300 GB raw) was not created. The drain is limited by the Kinesis write limit, not by the collector (section 2: 189 MB/s without a limit). Using the measured spool ratio and the provisioned limit of 1 MiB/s per shard, with live traffic continuing at 1×:

| Shards | Hours to clear a five-day backlog |
|---:|---:|
| 4 | 36.6 |
| 6 (Terraform default) | 22.2 |
| 8 | 15.9 |
| 10 | 12.4 |
| 16 | 7.4 |

Assumes payload spread evenly over shards. With few firewalls or one dominant firewall the partition key (device ID) concentrates writes on some shards and recovery is slower. **UNVERIFIED** until the real device mix is known.

**Sizing finding.** A five-day backlog needs about 424 GB of spool for 700-byte events. The volume is 500 GB with a 95% hard limit (475 GB usable): it fits with about 10% to spare. Each event takes roughly 290 bytes more in the spool than its raw size (envelope about 260 bytes, plus key and framing), so smaller events need more: at 330 bytes per event the ratio is about 1.9 and five days would need about 565 GB, which does **not** fit. The break-even is a mean event of about 500 bytes. `spool_volume_gb` must be re-checked against the real mean event size before go-live. The variable's description now says this.

## 4. Crash exposure (collector killed with SIGKILL mid-stream)

| Condition | Events sent but not stored |
|---|---:|
| 1×, default socket buffer | 500 (one sender batch) |
| 1×, 64 KiB receive buffer | 500 |
| 10× | 500 |

Plain TCP syslog has no acknowledgement: bytes the kernel accepted but the receiver had not yet written are lost when the process dies. The loss equals what the test sender wrote in one call. Whether FortiAnalyzer re-sends after a reset is **UNVERIFIED** (no device was available). After restart the spool was intact with no gap and no duplicate.

## 5. Detection engine (`python workers/tests/perf_engine.py 300000`)

| Measure | Result |
|---|---|
| Throughput, decode + normalize + all 16 rules, one process | 8,951 events/s (4.7 MB/s of envelopes) |
| × baseline | about 9 |
| State kept | 1,610 keys after 300,000 events |

One process is below the 10× burst rate (9,905 events/s). During a 10× burst the detection worker falls behind and catches up afterwards; events wait in Kinesis (168 h retention). Detection delay during a sustained burst is expected. Running one detection worker per shard is **NOT IMPLEMENTED**.

## 6. Search indexer (`make perf-pipeline`)

| Measure | Result |
|---|---|
| Events indexed | 200,000 of 200,000 (0 rejected), all found by a count query |
| Throughput, one process, one local node | 6,155 events/s (3.2 MB/s of envelopes), 120 bulk requests |
| × baseline | about 6 |

Same note as section 5: at 10× the indexer lags and catches up. A managed 3-node domain will behave differently; **NOT TESTED**.

## 7. API latency

60 sequential requests per endpoint through the application (in-process client: no proxy, TLS or network). Database: 5,000 incidents. Search: 200,000 events.

| Endpoint | p50 ms | p95 ms | max ms |
|---|---:|---:|---:|
| Dashboard summary | 45.7 | 54.6 | 77.7 |
| Incident list (50 of 5,000) | 86.3 | 100.8 | 107.1 |
| Incident list, filtered | 79.4 | 96.2 | 101.1 |
| Incident search | 89.8 | 105.6 | 110.6 |
| Event search, 4 days, newest 100 | 44.7 | 199.9 | 311.0 |
| Event search by source IP | 23.8 | 29.3 | 32.8 |
| Event search by firewall | 39.5 | 47.2 | 52.5 |
| Audit trail | 16.7 | 21.4 | 24.0 |
| Health details | 23.0 | 27.6 | 29.1 |

Concurrent users were **NOT TESTED**.

## 8. Reports

Weekly SOC report with 5,000 incidents and 5 days of event statistics: PDF 0.90 s (78 KB), XLSX 0.34 s (89 KB), CSV 0.07 s (147 KB). Daily statistics for 5 days: 0.12 s.

## 9. Plan items and status

| Plan item (PART 18) | Status | Evidence |
|---|---|---|
| Average traffic | VERIFIED (sandbox) | section 1 |
| 5× traffic | VERIFIED (sandbox) | section 1 |
| 10× burst | VERIFIED for the collector (sandbox); detection and indexer lag at 10× | sections 1, 5, 6 |
| Large events | VERIFIED (sandbox) | section 1 |
| Small events | VERIFIED (sandbox) | section 1 |
| Five-day spool recovery | **NOT TESTED** — extrapolated from a 2 GB backlog | section 3 |
| Replay after outage | VERIFIED (sandbox) for spool replay; archive replay tool tested with emulated S3 and Kinesis | section 2, `pipeline/tests/test_replay.py` |
| Same tests in AWS on the target instance | **NOT PERFORMED** | needs approval and deployment |
| Data loss | 0 measured in the runs above; 500 events per collector crash; no claim beyond these runs | sections 1, 2, 4 |
