# 06 — Architecture (Milestone 0 design)

Status: **DESIGN — nothing deployed.** Sizing values are hypotheses to be replaced by measurements.

## 1. Logical architecture

```mermaid
flowchart LR
  subgraph ONPREM["On-premises"]
    FGT["FortiGate firewalls"] --> FAZ1["FortiAnalyzer 7.6.9 #1"]
    FGT --> FAZ2["FortiAnalyzer 7.6.9 #n"]
  end

  FAZ1 -- "syslog over TCP+TLS\n(existing Direct Connect)" --> RX
  FAZ2 -- "syslog over TCP+TLS" --> RX

  subgraph VPC["AWS ap-south-1 — SOC VPC, private subnets"]
    subgraph EC2["Shared EC2 (POC, single point of failure) — Docker Compose"]
      RX["collector\n(receiver + parser)"] --> SPOOL[("spool\n500 GB encrypted EBS")]
      SPOOL --> PUB["kinesis-publisher"]
      PROXY["reverse-proxy"] --> FE["frontend (React)"]
      PROXY --> API["backend (FastAPI)"]
      DET["detection-worker"]
      AIW["ai-worker"]
      REP["report-worker"]
      HM["health-worker"]
    end
    ALB["Internal ALB"] --> PROXY
    OS[("OpenSearch\nVPC domain, 7 days")]
    RDS[("RDS PostgreSQL\nmetadata")]
    VPCE["VPC endpoints"]
  end

  PUB -- "PutRecords" --> KDS["Kinesis Data Streams\nsoc-fortigate-events-prod"]
  KDS --> FH["Firehose"] --> S3RAW[("S3 raw archive\n90 days, SSE-KMS")]
  KDS --> DET
  DET -- "bulk index" --> OS
  DET -- "normalized NDJSON" --> S3NORM[("S3 normalized")]
  DET -- "detections, incidents" --> RDS
  DET -- "alerts" --> SNS["SNS"]
  API --> RDS
  API --> OS
  API --> ATH["Athena + Glue"] --> S3RAW
  API -- "investigation request" --> SQS["SQS (+ DLQ)"] --> AIW
  AIW -- "InvokeAgentRuntime" --> AC["Bedrock AgentCore Runtime\nStrands SOC agent"]
  AC -- "model inference" --> BR["Bedrock model\n(configurable)"]
  AC -- "read-only tool API" --> API
  EB["EventBridge Scheduler"] --> REP --> S3REP[("S3 reports")]
  HM --> CW["CloudWatch metrics + alarms"] --> SNS
  USERS["SOC analysts\n(corporate network, OIDC SSO)"] -- "HTTPS over DX" --> ALB
```

## 2. Data flow

| Step | From → To | What happens | Guarantee |
|---|---|---|---|
| 1 | FAZ → collector | TCP (TLS if usable) syslog; framing auto-detected (octet-counted or LF) | Peer IP must match a registered FAZ; bytes are read only as fast as they are fsync'd |
| 2 | collector → spool | Each message wrapped in an envelope and appended to a segmented write-ahead log | Durable before more is read from the socket |
| 3 | spool → Kinesis | Publisher batches by firewall ID, `PutRecords`, checks every per-record result, retries failed records with exponential backoff + jitter; advances the spool checkpoint only for confirmed records | At-least-once; duplicates possible, consumers dedupe on `event_id` |
| 4 | Kinesis → Firehose → S3 | GZIP NDJSON objects under `raw/source=fortianalyzer/year=/month=/day=/hour=/` | Firehose retry + error prefix; delivery alarms |
| 5 | Kinesis → detection-worker | Normalize, index selected fields to OpenSearch, write normalized NDJSON to S3, evaluate rules, create/correlate incidents in RDS | Checkpointed per shard; idempotent writes |
| 6 | incident → SQS → ai-worker → AgentCore | Agent calls read-only tools, returns schema-validated JSON; cited event IDs are re-verified | Independent of detection; failures go to DLQ and are visible |
| 7 | UI → API | All dashboard data from FastAPI; live feed over SSE | RBAC enforced server-side |

### Event envelope (one line of NDJSON)

```json
{"v":1,"event_id":"<ULID>","recv_ts":"<UTC RFC 3339>","faz_id":"<registered FAZ id>","peer_ip":"<source IP>","devid":"<from log if present>","raw_sha256":"<hex>","raw":"<exact received message>"}
```

- `raw` is the exact message as received. If the bytes are not valid UTF-8, `raw_b64` is used instead so nothing is altered.
- **Decision for approval:** the archive stores this envelope rather than the bare line. Reason: the bare line carries no stable event ID, receiving FAZ or integrity hash, which evidence citation and deduplication need. The original message is recoverable byte-for-byte from `raw`/`raw_b64`.
- Partition key: `devid` (firewall serial) when present, else `faz_id`. `event_id` is assigned once at receipt, so retries and replays produce identical IDs.

## 3. Capacity hypotheses

| Quantity | Value | Basis |
|---|---|---|
| Average ingest | 0.69 MB/s | 60 GB / 86,400 s |
| Average event size | ~700 bytes | **UNVERIFIED** — needs FAZ samples |
| Average events/s | ~1,000 | derived |
| Diurnal peak (3×) | ~2.1 MB/s, ~3,000 events/s | assumption |
| 10× burst | ~6.9 MB/s, ~10,000 events/s | test target |
| Kinesis shards | 6 (range 4–10) | Events are aggregated into records, so the 1 MB/s per-shard byte limit governs: 2.1 MB/s × 1.15 overhead × 2 skew headroom ≈ 5 → 6. Ten shards cover a sustained 10× burst only with even key distribution; otherwise the spool absorbs it |
| Kinesis retention | 7 days | replay window; adjustable |
| Spool | 500 GB | 5 days × 60 GB × 1.15 = 345 GB ≈ 70% of usable — between the 60% warning and 75% critical thresholds. Spool segment compression would improve this (to be measured) |
| OpenSearch | 3 data nodes, ~1,200 GB total | 420 GB (7 d) × ~1.0 index ratio × 2 (one replica) ÷ 0.75 fill; index ratio is a hypothesis |

**FAZ-side limit:** the 5-day objective applies to outages downstream of the collector. If the collector or Direct Connect is down, the FAZ forwarding buffer (12–15 GB, ≈ 5–6 hours) is the only buffer (doc 03 §4).

## 4. Shared-host layout (POC)

| Compose service | Linux user | Network(s) | CPU / memory priority |
|---|---|---|---|
| collector | `soc-collector` | ingest | Highest — reserved CPU and memory |
| kinesis-publisher | `soc-publisher` | ingest, aws-egress | High |
| detection-worker | `soc-detect` | aws-egress, data | Medium |
| backend | `soc-api` | app, data, aws-egress | Medium |
| ai-worker | `soc-ai` | aws-egress, data | Low |
| report-worker | `soc-report` | aws-egress, data | Low |
| health-worker | `soc-health` | all (read-only probes) | Low |
| frontend | `soc-web` | app | Low |
| reverse-proxy | `soc-proxy` | edge, app | Low |

All containers: non-root, `cap_drop: ALL`, read-only root filesystem where possible, no Docker socket, pinned image digests, health checks, restart policies, log rotation.

**Single point of failure:** one EC2 instance in one AZ hosts collection and the application. Loss of the instance stops ingestion (FAZ buffers for hours, not days) and the UI. Recovery is EC2 rebuild from Terraform + reattach of the spool volume.

**Separation path:** every service reads its endpoints from environment configuration and talks to others only through AWS services or HTTP. Terraform has separate `collector` and `application` compute modules that are instantiated on the same instance for the POC and on different instances later — no application change.

## 5. Key design decisions

| Decision | Choice | Reason |
|---|---|---|
| Collector | Purpose-built receiver + write-ahead spool + separate publisher | Fluent Bit evaluated first; rejected on documented drop/partition-key behaviour (doc 04 §4) |
| OpenSearch indexing | Custom consumer in the detection worker, not Firehose/OSIS | Controls field selection and idempotent document IDs; one read of the stream serves indexing and detection |
| AI tooling | Tools call the SOC API's internal read-only endpoints | One place for authorization, pagination, audit; the agent holds no data-store credentials |
| Detection vs AI | Fully decoupled through SQS | Detection never waits for Bedrock |
| Network exposure | Internal ALB only; no public IPs; administration via SSM Session Manager | Requirement |
| PostgreSQL version | 17 | PG 18 class support unverified (doc 04 §6) |
| Model | Configurable; default Sonnet 5 via India profile pending confirmation | Data residency (doc 05) |

## 6. Open architecture questions

Tracked in doc 10: VPC placement option (doc 02), TLS trust model with FAZ, IdP, whether analysts reach the ALB over DX only, existing security baseline.
