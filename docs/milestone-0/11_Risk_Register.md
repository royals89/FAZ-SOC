# 11 — Risk Register

Likelihood / impact: L, M, H. Status is Open for all (project start).

| ID | Risk | L | I | Mitigation | Owner |
|---|---|---|---|---|---|
| R01 | Single shared EC2 is a single point of failure for ingestion and UI | M | H | Documented POC limitation; spool on a separate EBS volume; rebuild runbook; Terraform modules already separable; FAZ buffer covers short outages | Project |
| R02 | FAZ forwarding framing / line format / TLS behaviour differs from documentation | M | H | Auto-detecting receiver; capture from a real 7.6.9 unit before finalising Milestone 2 (P5, P6) | Project + FAZ owner |
| R03 | Outage between FAZ and collector longer than the FAZ buffer (~5–6 h at 60 GB/day) loses forwarded logs | M | H | Alarm on "no events from FAZ x for N minutes"; consider raising `log-forward-cache-size` (FAZ change, needs approval); define a re-forward/export procedure from FAZ local storage — feasibility UNVERIFIED | FAZ owner |
| R04 | Logs cross Direct Connect unencrypted if FAZ TLS cannot be used | M | H | TLS first; MACsec or IPsec over DX as fallback; decision P7 | Security |
| R05 | Actual event size / peak rate differs from the 700-byte, 3× peak hypotheses; shards or OpenSearch undersized | M | M | Shard count, node size and storage are variables; load tests at 1×/5×/10× before sizing is fixed | Project |
| R06 | OpenSearch cost or performance exceeds estimate | M | M | Selective field mapping; measure bytes/event; consider OR-class instances after testing | Project |
| R07 | AgentCore Runtime / Strands details differ from what was seen in search summaries (endpoint availability in Mumbai, Terraform resource version, ARM64) | M | M | Start Milestone 6 with a minimal runtime deployment; keep the agent container runnable outside AgentCore so the worker can fall back to direct Bedrock invocation | Project |
| R08 | Chosen model is only reachable through cross-region inference that leaves India | M | H | Prefer the India profile; confirm with `list-inference-profiles`; compliance decision P11 | Security |
| R09 | Prompt injection through log content distorts AI findings | M | M | Read-only tools, untrusted-data delimiting, schema validation, evidence re-verification, mandatory analyst review (doc 07 T09–T11) | Project |
| R10 | Detection thresholds produce alert storms or miss events before tuning on real data | H | M | Rules ship with test cases; thresholds configurable; dedup and suppression; false-positive feedback loop; initial run in observe-only mode | SOC lead |
| R11 | Custom collector cannot sustain 10× burst in Python | L | H | Load test early in Milestone 2; replace the receive hot path if needed; spool/publisher unchanged | Project |
| R12 | Routing change needed on shared TGW/DX gateway is delayed or refused | M | H | Prefer deploying into an already-routable VPC (doc 02 option A) | Network team |
| R13 | Duplicate events from at-least-once delivery inflate counts | H | L | Stable `event_id` assigned at receipt; idempotent OpenSearch document IDs; dedupe in Athena views | Project |
| R14 | Firehose partitions by arrival time, not event time; replayed data lands in later partitions | H | L | Queries filter on partition and event time; documented in Data_Flow | Project |
| R15 | Cost overrun from AI volume or unbounded Athena scans | M | M | SQS concurrency gate, daily cap, workgroup scan limit, budget alerts (after approval) | Project |
| R16 | One instance role serves all containers on the shared host | M | M | Per-function roles via AssumeRole, IMDS hop limit 1; resolved fully only when hosts are split | Security |
| R17 | Documentation facts marked PARTIAL/UNVERIFIED turn out wrong | M | M | Every such item is labelled; discovery script and Milestone-start spikes verify before dependence | Project |
| R18 | PII (usernames, internal IPs, URLs) in logs sent to a model provider | M | M | In-region/India inference; minimum-necessary excerpts in tool results; decision on FAZ log masking (P16) | Security |
| R19 | FAZ `fwd-max-delay` default of 5 minutes delays detection | M | M | Set `realtime` if it applies to syslog targets — to be verified (doc 03 §7 item 5) | FAZ owner |
| R20 | Existing organisation SCPs or baseline (CloudTrail, Config) conflict with project Terraform | M | M | Discovery checks baseline; those modules are optional and default to "reuse" | Project |
