# Milestone 5 — Detection engine and OpenSearch

**Status: code written and tested offline. Nothing deployed. No AWS resource created or changed. No FortiAnalyzer touched.**
Every rule is an UNVERIFIED hypothesis until run against real FortiAnalyzer 7.6.9 logs. OpenSearch code was tested against a stub and against a **real local OpenSearch 3.9.0 node** (official bundle, checksum verified); it was **not** tested against Amazon OpenSearch Service.

## 1. What was built

| Area | Delivered | Evidence |
|---|---|---|
| Detection engine | Deterministic, in-memory, event-time sliding windows; five rule types; no AI call anywhere in the path | Tested (synthetic events) |
| Rules | 16 YAML rules covering all 14 plan categories, each with metadata, version and its own firing / non-firing test cases; 2 shipped disabled (no indicator feed exists) | 40 rule test cases pass |
| Correlation | Per-rule correlation keys; repeated detections join the open incident with the same key; closed incidents are not reopened | Tested |
| Incident creation | Detection result, incident, event references, audit rows in one transaction; `observe` mode (default) records detections only | Tested on PostgreSQL 16 |
| Real-time alerting | Alert queue in PostgreSQL, SNS delivery with retry and back-off, per-incident de-duplication, storm cap with one summary notice, escalation of unowned high/critical incidents | Tested on emulated SNS |
| Stream consumer | Per-shard positions in PostgreSQL, at-least-once, single instance per consumer, restart replay to rebuild counters without re-reporting | Tested on emulated Kinesis |
| OpenSearch indexer | Daily indices, event ID as document ID, bounded bulk requests, overload retry, rejected documents to a dead-letter table | Tested on stub and real local node |
| OpenSearch set-up | Index template (selected fields only, unknown fields never mapped), 7-day delete policy, two access roles | Tested on stub and real local node |
| Event search API | `/api/v1/events/search` and `/events/{id}` backed by OpenSearch: mandatory time range, filters, cursor pagination; dashboard event counts | API tested on stub; the store behind it on the real local node |
| Terraform | `opensearch` module (VPC-only, KMS, node-to-node, TLS 1.2, fine-grained access control with IAM master, audit logs), `sns` module, three new IAM roles, backend role extended | fmt, validate, 34 plan tests (mocked provider) |
| Packaging | Workers image definition, three compose services, Makefile targets | **NOT BUILT** (no Docker daemon) |

Design choices worth knowing:

- **Two independent consumers** (detection, indexer). An OpenSearch outage cannot delay detection.
- **Rules match FortiOS message IDs**, not action strings, because the literal strings are unverified.
- **Observe first.** The worker starts in `observe` unless told otherwise, so unvalidated rules cannot create incidents or send alerts.
- **No recipients invented.** SNS topics are created without subscriptions; with no topic configured, alerts are recorded as `suppressed`.

## 2. Files

| Path | Content |
|---|---|
| `workers/soc_workers/normalize.py`, `stream.py`, `runtime.py`, `alerts.py` | Event normalization, Kinesis consumer, health/metrics, alert delivery and escalation |
| `workers/soc_workers/detection/` | `conditions`, `rules`, `engine`, `selftest`, `sink` (results/incidents/alert queue), `worker` |
| `workers/soc_workers/indexer/` | `mapping` (template, retention policy, roles), `worker`, `setup` |
| `workers/tests/` | 126 tests, 5 optional real-OpenSearch tests (`test_opensearch_real.py`), `perf_engine.py` |
| `scripts/dev/start-test-opensearch.sh` | Starts a throwaway local OpenSearch node for those 5 tests |
| `workers/pyproject.toml`, `Dockerfile`, `Dockerfile.dockerignore` | Packaging |
| `detection-rules/*.yaml`, `detection-rules/lists/*.txt` | 16 rules, 2 indicator lists (test entry only) |
| `backend/soc_backend/opensearch.py`, `eventstore.py` | SigV4 HTTP client, OpenSearch event store |
| `backend/soc_backend/{main,config,models}.py`, `api/{events,dashboard,system}.py` | Wiring, settings, new tables/columns |
| `backend/tests/fake_opensearch.py`, `test_events_opensearch.py` | Labelled stub and 8 tests |
| `database/migrations/versions/0002_stream_processing.py`, `database/roles.sql` | Checkpoint and dead-letter tables, alert queue columns, unique detection key; `soc_worker` role |
| `infrastructure/terraform/modules/opensearch/`, `modules/sns/` | New modules |
| `infrastructure/terraform/environments/prod/` | Wiring, variables, outputs, `tests/search.tftest.hcl` |
| `docker-compose.yml`, `Makefile`, `README.md` | Services `detection-worker`, `opensearch-indexer`, `opensearch-setup`; targets `rules-test`, `workers-test` |
| `docs/milestone-5/` | This report, `Detection_Rules.md`, `Detection_Operations.md` |
| `backend/.dockerignore` → `backend/Dockerfile.dockerignore` | Renamed: with the repository root as build context the old name was not being read |

## 3. Tests performed and results

All data is synthetic. Environment: one container, Python 3.13, PostgreSQL 16.16 (real, local), Kinesis/SNS emulated by moto, OpenSearch as a stub and as a real local 3.9.0 single node, Terraform 1.17.3 with a mocked AWS provider.

| Suite | Result |
|---|---|
| Workers (`make workers-test`) | **126 passed, 0 failed** (the 5 real-OpenSearch tests are skipped unless a local node is configured) |
| Real OpenSearch 3.9.0, security plugin off (`SOC_TEST_OPENSEARCH_URL`) | **4 passed** |
| Real OpenSearch 3.9.0, security plugin on (`SOC_TEST_OPENSEARCH_SECURE_URL`) | **1 passed** |
| Rule self-tests (`make rules-test`) | **16 rules, 40 cases, 0 failures** |
| Backend (`make backend-test`) | **129 passed, 0 failed** (121 before + 8) |
| Collector | 78 passed (unchanged) |
| Pipeline | 14 passed (unchanged) |
| Terraform `fmt -check`, `validate` | pass |
| Terraform `test` | **34 passed, 0 failed** (25 before + 9) |
| Migration drift (`alembic check`) | no drift; up/down/up round trip passes |
| Compose file | parses as YAML; **not run** through `docker compose config` |

What the worker tests cover:

| Area | Cases |
|---|---|
| Engine | sliding window boundaries, suppression then re-fire, out-of-order events, late events counted, identical results on replay, key and entry caps with counters, sweep, disable clears state, 3,000 benign events produce no detection |
| Rule loading | 32 invalid definitions rejected, one bad file fails the whole load, YAML cannot execute code, hash ignores tests/enabled |
| Stream | every line once, restart without gap or duplicate, handler failure does not advance, crash re-delivery, independent consumers, replay marked as warm-up, single-instance lock, expired iterator and throttling, parent-before-child shards (stub), re-created stream detected |
| Incidents | observe vs enforce, evidence and event references, unknown firewall, replay not recorded twice, join open incident, new incident after close, link cap, rollback on failure |
| Alerts | sent once, below-minimum not alerted, no topic → suppressed, storm cap, retry/back-off/abandon, escalation once, no escalation when owned or triaged |
| Process level | both worker `main()` entry points started for real: stream → incident → SNS, default observe mode, broken rule stops start-up, missing setting named, indexer refuses to run without its template |
| Database role | `soc_worker` can do its job; 10 statements outside it are denied |

What the real-node tests showed (no product code change was needed):

- The index template and the 7-day ISM policy are accepted; applying them twice works; a new daily index is picked up by the policy automatically.
- Bulk indexing by event ID: a replayed batch leaves 51 documents, not 102. Malformed addresses and oversized numbers do not reject the document.
- Unknown keys never create mappings; the raw message and unmapped keys are stored but cannot be searched.
- Search: time range, filters, text match, cursor pagination across 5 pages without gap or duplicate; query syntax typed into the text box is treated as plain text.
- Access roles (security plugin on, two local test users carrying the role ARNs as backend roles): the indexer role can check its template and index into `soc-events-*` but cannot search, delete, write elsewhere or change policies; the reader role can search and read but cannot index, delete, change templates or policies, or read the security index.

Synthetic index size, for orientation only: 200,000 identical-shaped traffic events took about 125 bytes per document on disk with the raw message stored and 98 without (one shard, no replica, after merge), indexed at roughly 8,000–9,000 documents/s from one process to one local node. **Synthetic events compress far better than real logs; this is not a sizing input.**

**Defects found by these tests and fixed before commit**

1. A detection could be lost if the database failed while storing it (the engine had already marked the key as fired, so the retry found nothing). Detections are now held until stored and re-delivered lines are not counted twice.
2. The single-instance lock was not released on shutdown (connection returned to the pool).
3. Escalation count returned −1.

**Throughput (planning number, this container only):** decode + normalize + all 16 rules ran at about **14,100 events/s** in one process (200,000 synthetic events, 4 vCPU Xeon 2.3 GHz, no I/O). The Milestone 0 assumptions are ~1,000 events/s average and 10,000 events/s burst; the margin over burst is small and the event mix is synthetic. Not a capacity claim.

### Not tested

| Item | Status |
|---|---|
| Real FortiAnalyzer logs: fields, message IDs, thresholds, false-positive rate | **NOT TESTED** |
| Amazon OpenSearch Service specifically: SigV4 requests, IAM role mapping, service-specific limits, engine version offered in ap-south-1 | **NOT TESTED** (a self-managed 3.9.0 node was used; the Terraform default engine version is 2.19 and was not run) |
| ISM policy actually deleting an index after 7 days | **NOT TESTED** (policy accepted and attached; deletion not waited for) |
| Index size per real event, shard count, cluster size | **NOT TESTED** (needs representative logs) |
| Real Kinesis, SNS, RDS, IAM policies, SigV4 against the service | **NOT TESTED** |
| Real shard split/merge | **NOT TESTED** (stub models the documented behaviour) |
| `terraform plan` / `apply` | **NOT PERFORMED** |
| Image build, `docker compose up` | **NOT PERFORMED** |
| Load test with database and network in the path; multi-hour soak | **NOT PERFORMED** |

## 4. Requirement status (plan Part 7 and Part 5.4)

| Requirement | Status |
|---|---|
| Separate deterministic engine, independent of AI | Implemented, tested offline |
| Configurable rules framework with the 13 listed rule attributes | Implemented |
| 14 initial categories | Implemented as hypotheses — **UNVERIFIED** on real logs; listed-destination and C2 rules disabled (no data source) |
| Detection result fields (rule ID, event references, evidence, timestamp, firewall, site, severity, confidence, correlation ID) | Implemented, tested |
| "Validate fields and thresholds against actual FortiAnalyzer logs" | **NOT PERFORMED** — needs sample logs |
| Baseline / behavioural anomaly detection | **NOT IMPLEMENTED** (volume rule only) |
| Alert de-duplication, suppression windows, escalation | Implemented, tested on emulated SNS |
| Email / SMS / webhook delivery | SNS topic only; subscriptions are yours to supply. Direct webhook sender **NOT IMPLEMENTED** |
| OpenSearch VPC-only, KMS, node-to-node, fine-grained access, restricted IAM | Terraform written, plan-tested with mocks — **UNVERIFIED** in AWS |
| 7-day search, index templates, lifecycle policy, shards/replicas | Implemented; accepted by a real local OpenSearch 3.9.0 — **UNVERIFIED** on the AWS service |
| Search pagination and time-range filtering | Implemented, tested on stub and real local node |
| "Calculate the actual cluster size after representative testing" | **NOT PERFORMED** — defaults are the Milestone 0 hypothesis |
| SQS AI queue, dead-letter queues, EventBridge | Not in this milestone (6 and 8) |
| Normalized events to S3 | **NOT IMPLEMENTED** (raw archive only) |

## 5. Known limitations

- Detection state is in memory in one process. After a restart it is rebuilt by re-reading one hour of the stream; rules cannot use windows longer than one hour.
- One instance per consumer. Scaling detection beyond one process needs partition-aware state — not built.
- Rules that correlate by user or source address across firewalls rely on all shards being read by the same process (true today).
- An outage longer than the stream retention loses unread events for detection (they remain in S3; replay from S3 is not built).
- Event time from the firewall is trusted only with a time zone and within −24 h / +5 min of receipt; otherwise receive time is used.
- Firewalls seen in logs are not auto-registered; incidents for unknown serials have no firewall or site link.
- Incident severity is the rule's severity; it does not rise when more detections join.
- `text` search covers the `message` field only. The raw message is stored but not searchable.
- IAM resource-level paths for OpenSearch HTTP requests (`.../_bulk`, `.../soc-events-*/_search`) are **UNVERIFIED**; if AWS does not match them as written, requests fail closed with 403 and the policy needs adjusting.
- OpenSearch engine version default (`OpenSearch_2.19`), TLS policy name and the service-linked-role prerequisite are **UNVERIFIED**. The access roles were checked on OpenSearch 3.9.0 only; if the domain runs 2.19, re-run the real-node tests against a 2.19 node (`SOC_TEST_OPENSEARCH_VERSION`).

## 6. Security findings

| Finding | Handling |
|---|---|
| Rule files could be an injection path | Fixed operator set, no regex/script, safe YAML loader, strict schema, tests for both |
| Workers need database access | Separate `soc_worker` role: no access to users, sessions, role assignments, configuration; cannot delete incidents or alter audit history (tested) |
| Alert content leaves the platform via SNS | Alerts carry incident reference, rule, correlation values and a link — no raw logs; topics KMS-encrypted, publish restricted to the detection role, TLS enforced |
| Search text could be used as query syntax | Sent as a plain match value; tested with query-syntax input |
| Pagination cursor is client-supplied | Validated shape and types; bad cursor → 422 |
| OpenSearch errors could leak internals | API returns a generic 503; detail goes to the server log |
| Dead-letter table could accumulate log content | Stores IDs and reasons only, error text capped, rows per batch capped (all still counted) |
| OpenSearch administrator role | Separate `opensearch-admin` role used only by the one-shot set-up job. **Open point:** any process on the host that can use the instance role can assume it; same trust model as the other function roles since Milestone 1 |
| Stored raw message in the index | On by default for analyst use; can be turned off (`SOC_INDEX_STORE_RAW=false`). Access is limited to the reader role |
| Indicator lists | Contain a documentation address only; no real indicators were fabricated |

No secrets or credentials are in the repository.

## 7. Cost impact

No resource was created; cost so far is zero. When applied, using the Milestone 0 Mumbai list-price figures:

| Item | Monthly |
|---|---|
| OpenSearch, default sizing (3 × `r7g.xlarge.search`, 3 × `m7g.large.search` masters, 3 × 400 GB gp3) | ≈ USD 925 expected (range 357 – 1,637 in the Milestone 0 estimate) |
| SNS topics, CloudWatch custom metrics and OpenSearch logs | small; **not priced** in this session |
| Two extra Kinesis consumers (shared throughput, no enhanced fan-out) | read requests only; **not re-priced** |

OpenSearch remains the largest single line and its size is a hypothesis. A smaller proof-of-concept domain is a variable change. No budget is assumed approved.

## 8. Open items for you

| Item | Why it matters |
|---|---|
| Sample FortiAnalyzer 7.6.9 logs (sanitized) | Validates every rule and the index mapping; nothing can leave UNVERIFIED without them |
| Alert and escalation recipients | No subscription exists until you supply endpoints |
| OpenSearch size for the proof of concept | Default follows the Milestone 0 hypothesis (≈ USD 925/month) |
| Output of `aws opensearch list-versions --region ap-south-1` and whether the OpenSearch service-linked role exists | Sets `opensearch_engine_version` and `opensearch_create_service_linked_role` |
| Indicator source for the two disabled rules, if wanted | They stay disabled otherwise |
| Earlier open items (discovery output, FAZ addresses, identity provider, subnets in two zones) | Unchanged |

## 9. Next milestone

Milestone 6 — AI investigation: Bedrock AgentCore Runtime with a Strands agent and eight read-only tools, an SQS queue from high-severity incidents, evidence references and stored tool calls. It starts only on your instruction.
