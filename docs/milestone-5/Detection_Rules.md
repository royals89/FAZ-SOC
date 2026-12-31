# Detection rules

Rules are YAML files in `detection-rules/`, one rule per file. They are data, not code: the engine supports a fixed set of rule types and comparison operators, and a rule file cannot run anything. A rule change is a reviewed commit and a new workers image; the image build fails if any rule's own test cases fail.

**Status of every rule: detection hypothesis, UNVERIFIED.** No real FortiAnalyzer 7.6.9 output was available. Rules match on FortiOS message IDs from the FortiOS 7.6.4 Log Reference (see `docs/milestone-0/03_FortiAnalyzer_Research.md` §6), not on action strings, because the literal strings were not verified. Thresholds are starting values, not tuned values. All test events in the rule files are **synthetic**.

## Rules shipped

| Rule ID | Category | Type | Fires when | Correlated by | Severity | Enabled |
|---|---|---|---|---|---|---|
| `admin.login_failures` | admin_login | threshold | 5 events in 300 s | device_id, actor_ip | medium | yes |
| `admin.login_from_public_address` | admin_login | single | any matching event | device_id, user, src_ip | high | yes |
| `blocked.repeated_destination` | blocked_destination | threshold | 20 events in 600 s | src_ip, dst_ip | low | yes |
| `c2.listed_indicator_repeated` | command_and_control | threshold | 3 events in 3600 s | src_ip, dst_ip | critical | **no** |
| `config.change` | config_change | single | any matching event | device_id, user | low | yes |
| `traffic.high_volume_denied` | denied_traffic_volume | threshold | 1000 events in 300 s | src_ip | medium | yes |
| `auth.failures_across_firewalls` | distributed_login_failures | distinct | 3 different `device_id` in 600 s | actor_ip | high | yes |
| `inbound.denied_admin_ports` | inbound_attempts | threshold | 20 events in 300 s | src_ip | medium | yes |
| `ips.high_severity_signature` | ips | single | any matching event | device_id, threat.attack, src_ip | high | yes |
| `admin.login_success_after_failures` | login_after_failures | sequence | 3 matching events, then the follow-up event, within 600 s | device_id, user | high | yes |
| `vpn.login_success_after_failures` | login_after_failures | sequence | 5 matching events, then the follow-up event, within 600 s | user | high | yes |
| `malware.antivirus_detection` | malware | single | any matching event | device_id, threat.virus | high | yes |
| `scan.port_scan` | port_scan | distinct | 30 different `dst_port` in 60 s | src_ip, dst_ip | medium | yes |
| `outbound.listed_destination` | suspicious_outbound | single | any matching event | src_ip, dst_ip | high | **no** |
| `traffic.large_outbound_transfer` | traffic_anomaly | sum | `bytes_sent` total ≥ 5,000,000,000 in 3600 s | src_ip | medium | yes |
| `vpn.sslvpn_login_failures` | vpn_authentication | threshold | 10 events in 300 s | actor_ip | medium | yes |

The 14 categories in the plan each have at least one rule. Two rules are shipped **disabled** because they need a data source this project does not have:

- `outbound.listed_destination` and `c2.listed_indicator_repeated` match destinations against `detection-rules/lists/suspicious_destinations.txt` and `c2_indicators.txt`. Those lists contain only one documentation address (192.0.2.66, RFC 5737) used by the rules' own tests. **No threat-intelligence feed is included and none was invented.** Supply reviewed indicators and enable the rules deliberately.

"Unexpected traffic patterns" is covered only by a volume rule (`traffic.large_outbound_transfer`). Baseline or behavioural anomaly detection is **NOT IMPLEMENTED**.

## File format

```yaml
id: vpn.sslvpn_login_failures        # lowercase, dotted; never reuse an ID for a different rule
name: Repeated SSL VPN login failures
description: ...
category: vpn_authentication         # one of the 14 categories
severity: medium                     # info | low | medium | high | critical
confidence: medium                   # low | medium | high
type: threshold                      # single | threshold | distinct | sum | sequence
match:                               # all / any / none groups of field comparisons
  all:
  - { field: message_id, op: eq, value: 39426 }
group_by: [actor_ip]                 # correlation keys: one counter per distinct combination
threshold: 10
window_seconds: 300                  # sliding window on event time, at most 3600
suppress_seconds: 900                # quiet period for the same key after firing
enabled: true                        # initial state only; afterwards the database switch decides
version: 1
author: SOC engineering
created: '2026-12-31'
modified: '2026-12-31'
validation: what was and was not checked against real logs
tests:                               # at least one case that fires and one that does not
- name: 10 failures in the window
  events: [{ at: 0, every: 20, count: 10, raw: 'logid="0101039426" ...' }]
  expect_detections: 1
```

| Type | Meaning | Extra keys |
|---|---|---|
| `single` | every matching event is a detection (then suppressed per key) | — |
| `threshold` | `threshold` matching events in the window | `threshold` |
| `distinct` | `threshold` different values of one field in the window | `distinct_field` |
| `sum` | a numeric field adds up to `threshold` in the window | `sum_field` |
| `sequence` | `threshold` events matching `match`, followed by one event matching `then` | `then` |

Operators: `eq`, `ne`, `in`, `not_in`, `exists`, `missing`, `contains`, `startswith` (both case-insensitive), `gte`, `lte`, `cidr`, `not_cidr` (value is a network, a list of networks, or `private`), `in_list`, `not_in_list` (value is a file name in `detection-rules/lists/` without `.txt`). There is no regular-expression or script operator.

Fields are the normalized event fields (`device_id`, `event_type`, `event_subtype`, `action`, `user`, `src_ip`, `dst_ip`, `dst_port`, `bytes_sent`, `vpn.remote_ip`, `threat.attack`, `threat.severity`, ...) plus:

| Field | Meaning |
|---|---|
| `message_id` | last six digits of the 10-digit FortiOS log ID, as a number |
| `actor_ip` | VPN remote address if present, else the source address |
| `extra.<name>` | any key the parser did not map to a normalized field |

An event that lacks one of a rule's `group_by` fields is not counted for that rule (counter `engine_missing_group_field`).

## What a detection contains

Rule ID and version, references to the contributing events (IDs, up to 50, with a short summary each — never the raw log), evidence (rule type, window, threshold, observed count or distinct values or sum), detection time, affected firewall(s), site (if the firewall is registered in the inventory), severity, confidence, and the correlation key that ties repeated detections to one incident.

## Changing a rule

1. Edit the file; raise `version` and `modified`; add or adjust test cases.
2. Run the rule tests:

```bash
make rules-test
```

3. Review, merge, build and deploy the workers image. On start the worker records the new definition as a new rule version in the database (audit action `detection.rule.version`).

Switching a rule on or off does not need a deployment: the `enabled` flag in the database is read every 30 seconds. The `enabled` value in the file is only used the first time a rule is registered.

## Validating against real logs (required before `enforce`)

For each rule, with real FortiAnalyzer output: confirm the message IDs appear as expected, confirm the fields used in `match` and `group_by` are present, run in `observe` mode for an agreed period, review `detection_results`, adjust thresholds, and update the rule's `validation` text with what was checked. Until then every rule stays labelled UNVERIFIED.
