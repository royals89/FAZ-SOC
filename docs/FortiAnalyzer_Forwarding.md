# FortiAnalyzer log forwarding

**Status: nothing is deployed.** No FortiAnalyzer was accessed or changed in this project. No AWS resource exists (NOT APPLIED). Everything about FortiAnalyzer below comes from a documentation review, not from a real unit.

**Any FortiAnalyzer change needs explicit approval from its owner and a change window.** This document is input for that review. It is not an instruction to apply anything.

Detailed source: [`milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md`](milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md). Collector side: [`Collector_Configuration.md`](Collector_Configuration.md). Network path: [`Network_Firewall_Matrix.md`](Network_Firewall_Matrix.md).

## 1. Status words

The labels are the ones used in the source report.

| Label | Meaning |
|---|---|
| VERIFIED | Read in an official 7.6 document. The CLI reference used is for **7.6.7**; a 7.6.9 CLI reference was not found. The 7.6.9 release notes were read |
| PARTIAL | Seen only in another version (7.4.1) or in a search-result snippet |
| UNVERIFIED | Not found in an official source. Must be confirmed on a real 7.6.9 unit |

## 2. What the path looks like

FortiAnalyzer 7.6.9 forwards syslog over TCP, through Direct Connect, to one listener on the collector host. The collector writes each message to its disk spool before it reads more. A second container publishes the spool to Kinesis.

## 3. What the FortiAnalyzer administrator would configure

One `config system log-forward` entry per FortiAnalyzer. The options below are the ones the design uses. The full option table is in the source report, section 2.

| Requirement | Option | Status |
|---|---|---|
| Forward to a generic syslog receiver | `mode forwarding` + `fwd-server-type syslog` | VERIFIED (7.6.7) |
| TCP transport | `fwd-reliable enable` | VERIFIED (7.6.7) |
| TLS transport | `fwd-secure enable` (requires forwarding mode, `fwd-reliable enable`, server type `syslog` or `cef`) | VERIFIED (7.6.7) that the option exists |
| Destination address | `server-addr` | VERIFIED (7.6.7) |
| Destination port | `server-port` 1–65535, default 514 | VERIFIED (7.6.7) |
| Syslog format | `fwd-syslog-format` `fgt` or `rfc-5424`, default `fgt` | VERIFIED (7.6.7) that the option exists; which to use is open |
| Delay | `fwd-max-delay` `realtime`, `1min` or `5min`, default **5min** | VERIFIED (7.6.7). Whether it applies to syslog targets is UNVERIFIED |
| Multiple forwarders | `max-log-forward` 5–20 per FortiAnalyzer | VERIFIED (7.6.7) |
| Known issues in 7.6.9 for log forwarding | None listed in the release notes | VERIFIED (7.6.9 release notes) |
| Works in Analyzer and Collector mode | Feature table says Yes/Yes | PARTIAL (7.4.1) |

Options that change log content should stay **disabled**: field exclusion, masking, CVE enrichment and base64 decode. The archive's "original" is defined as the exact bytes the collector received.

### Candidate configuration — DRAFT, NOT TO BE APPLIED

Built only from options verified in the source report. Values in `<>` are placeholders. Applying it is a FortiAnalyzer change that needs explicit approval and a change window.

```
config system log-forward
    edit <id>
        set mode forwarding
        set fwd-server-type syslog
        set server-name "<name>"
        set server-addr "<collector-ip-or-fqdn>"
        set server-port <port>
        set fwd-reliable enable
        set fwd-secure enable
        set fwd-syslog-format <fgt|rfc-5424>
        set fwd-max-delay realtime
    next
end
```

Open choices in this draft: `fwd-syslog-format`, the port, and whether `fwd-secure` can be used at all (it depends on certificate trust, section 6).

Read-only checks on the FortiAnalyzer are listed in the source report, section 3 (VERIFIED in the 7.6.7 CLI reference). The same section names two diagnose options that must **not** be run because they reset statistics or restart the forwarding process.

## 4. What the collector expects

These facts are from the code and Terraform in this repository. They were tested locally with synthetic senders only (`make collector-test`). No FortiAnalyzer has connected to the collector.

| Topic | Collector behaviour | Source |
|---|---|---|
| Transport | TCP only. There is no UDP listener | `collector/soc_collector/receiver.py` |
| Port | `SOC_COLLECTOR_PORT`. **No default**: the receiver stops with `missing required setting SOC_COLLECTOR_PORT` | `config.py` |
| Framing | `SOC_FRAMING` = `auto` (default), `octet` or `lf`. `auto` detects octet-counted and LF-terminated messages per frame | `config.py`, `framing.py` |
| TLS | Enabled when both `SOC_TLS_CERT` and `SOC_TLS_KEY` are set. Minimum TLS 1.2 | `receiver.py` |
| Client certificates | Required only when `SOC_TLS_CLIENT_CA` is set | `receiver.py` |
| Plain TCP | Refused at start-up unless `SOC_ALLOW_PLAINTEXT=true`. Direct Connect is not encrypted by default | `receiver.py` |
| Source allow-list | `SOC_FAZ_SOURCES`: a JSON object of FortiAnalyzer identifier to source CIDR list, for example `{"faz-dc1": ["10.1.2.3/32"]}`. A connection from any other address is closed and counted. A zero-length prefix is refused | `config.py`, `receiver.py` |
| Message size | Up to `SOC_MAX_MESSAGE_BYTES` (default 262144). A larger message is kept whole in the spool `deadletter/` directory, not dropped | `receiver.py` |
| Connections | Up to `SOC_MAX_CONNECTIONS` (default 64) | `receiver.py` |
| Acknowledgement | None. Plain syslog over TCP has no application acknowledgement | [`milestone-9/Performance_Test_Report.md`](milestone-9/Performance_Test_Report.md) section 4 |

The source address the collector sees must be the FortiAnalyzer's own forwarding address. If a device on the path translates addresses, the allow-list must hold the translated address. Whether that happens is UNVERIFIED.

### Terraform inputs

Both are required and have **no default** (`infrastructure/terraform/environments/prod/variables.tf`). `terraform plan` fails without them.

| Variable | Meaning | Rule enforced |
|---|---|---|
| `faz_source_cidrs` | Map of FortiAnalyzer identifier to source CIDR. One security group ingress rule is created per entry | At least one entry. Each no wider than /24 |
| `collector_port` | Listener port agreed with the FortiAnalyzer owner | 1024–65535, because the container runs as non-root |

The same values must be set on the host in `SOC_FAZ_SOURCES` and `SOC_COLLECTOR_PORT`. The address is checked twice: by the security group, then by the receiver. Note that the two formats differ: Terraform takes one CIDR string per identifier, the collector takes JSON.

`server-port` on FortiAnalyzer defaults to 514. Terraform rejects any port below 1024. So the default cannot be used, and a port must be agreed.

## 5. Outage behaviour

| Fact | Status |
|---|---|
| `config system global` → `log-forward-cache-size`: "log forwarding disk cache size, in gigabytes (default = 15)" | VERIFIED (7.6.7) |
| "If the connection goes down, logs are buffered and automatically forwarded when the connection is restored. The buffer limit is 12GB." | PARTIAL (7.4.1 / 7.6.6 snippet) |
| When buffer space is exceeded, older logs are deleted in favour of new logs | PARTIAL |
| Buffer is shared by all forwarders; changing cache size drops cached content | PARTIAL |
| Retry interval, delivery guarantee, forwarding rate limit | UNVERIFIED — not documented |

What this means:

- At 60 GB/day, a 12–15 GB buffer covers roughly 5–6 hours of outage between FortiAnalyzer and the collector. Less at peak.
- The collector spool protects only against outages **after** the collector: collector up, AWS unreachable.
- If Direct Connect or the collector is down for longer than the FortiAnalyzer buffer, logs are lost from the forwarding stream. They remain in FortiAnalyzer local storage. Recovering them would need a re-forward or export from FortiAnalyzer. That path is UNVERIFIED (risk register item R03, [`milestone-0/11_Risk_Register.md`](milestone-0/11_Risk_Register.md)).
- When the collector process was killed in a local test, 500 events (one sender write) were sent but not stored. Whether FortiAnalyzer re-sends after a connection reset is UNVERIFIED.

Runbooks: [04 Direct Connect outage](runbooks/04_Direct_Connect_Outage.md), [01 Collector failure](runbooks/01_Collector_Failure.md).

## 6. Open items

Nothing below can be closed without a real 7.6.9 unit or a decision from the owner.

| # | Open item | Why it matters | How to close |
|---|---|---|---|
| 1 | Sample 7.6.9 logs | Line layout, header, real field values and mean event size are UNVERIFIED. Parsing, detection rules, spool size and cost depend on them | Sanitised sample logs; packet capture on a test receiver for `fgt` and `rfc-5424` |
| 2 | TCP framing with `fwd-reliable` | UNVERIFIED. The collector auto-detects both framings, so this is not a blocker | Same capture |
| 3 | TLS trust | UNVERIFIED: negotiated versions, which certificate FortiAnalyzer presents, how it trusts the collector certificate, whether client certificates are possible. The source of the collector certificate is also undecided | Test forwarder with `fwd-secure` + capture |
| 4 | Buffering behaviour during an outage | Effective size (12 GB or 15 GB) and behaviour are PARTIAL / UNVERIFIED | Controlled outage on a test forwarder; method in the source report, section 7 item 4 |
| 5 | Whether `fwd-max-delay` affects syslog targets | Decides whether detection is near real time | Measure latency at `5min` and `realtime` |
| 6 | Source IP addresses | `faz_source_cidrs` and `SOC_FAZ_SOURCES` have no value | FortiAnalyzer and network owners |
| 7 | Port | `collector_port` and `SOC_COLLECTOR_PORT` have no value | Agree with the FortiAnalyzer owner; 1024–65535 |
| 8 | Byte-exact preservation of the FortiGate message | UNVERIFIED; assume FortiAnalyzer re-serialises | Compare a FortiGate log with its forwarded copy |
| 9 | 7.6.9 CLI reference and administration guide | The option table is VERIFIED for 7.6.7 only | Re-check against the 7.6.9 documents |

## 7. What has and has not been done

| Item | Status |
|---|---|
| FortiAnalyzer configuration change | NOT PERFORMED. None was made |
| Review of vendor documents | Done; sources listed at the end of the source report |
| Collector receiver tested with a real FortiAnalyzer | NOT PERFORMED |
| Collector receiver tested with synthetic senders | VERIFIED locally (`make collector-test`, `make collector-bench`) |
| Security group rule for the listener | NOT APPLIED |
