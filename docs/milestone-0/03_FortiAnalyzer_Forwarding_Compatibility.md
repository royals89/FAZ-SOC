# 03 — FortiAnalyzer Forwarding Compatibility Report

No FortiAnalyzer was accessed or changed. This report is documentation review only.

## Evidence basis

| Tag | Document | Used as |
|---|---|---|
| CLI767 | FortiAnalyzer **7.6.7** CLI Reference (PDF) | Closest available CLI reference — a 7.6.9 CLI Reference PDF was not found |
| RN769 | FortiAnalyzer **7.6.9** Release Notes, build 3793 (PDF) | Exact target version |
| FOS764 | FortiOS **7.6.4** Log Reference (PDF) | Log field/ID reference |
| AG741 | FortiAnalyzer **7.4.1** Administration Guide (PDF) | Older version — PARTIAL only |
| snip | Search-result snippets of docs.fortinet.com / community.fortinet.com pages | PARTIAL only — the pages could not be opened from the build session (host not on its network allowlist) |

Status key: **VERIFIED** = read in an official 7.6 document. **PARTIAL** = other version or snippet only. **UNVERIFIED** = not found in an official source; must be confirmed on a real 7.6.9 unit.

## 1. Summary verdict

| Requirement | Finding | Status |
|---|---|---|
| FAZ can forward to a generic syslog receiver | `mode forwarding` + `fwd-server-type syslog` | VERIFIED (7.6.7) |
| TCP transport | `fwd-reliable enable` | VERIFIED (7.6.7) |
| TLS transport | `fwd-secure enable` (requires forwarding mode, `fwd-reliable enable`, server type `syslog` or `cef`) | VERIFIED (7.6.7) that the option exists |
| TLS details (versions, which cert FAZ presents, how it trusts the collector cert, client-cert/mTLS) | Not documented under `log-forward` | **UNVERIFIED** |
| Configurable destination port | `server-port` 1–65535, default 514 | VERIFIED (7.6.7) |
| TCP framing (octet-counted vs LF-delimited) | Not stated in any official doc; a community tip conflicts with the CLI reference | **UNVERIFIED** |
| Exact forwarded line layout / header | No official sample found | **UNVERIFIED** |
| Byte-exact preservation of the FortiGate message | Not documented; assume FAZ re-serialises | **UNVERIFIED** |
| Buffering during outage | Disk cache exists; size figures conflict (15 GB CLI default vs 12 GB admin-guide text) | VERIFIED (cache option) / PARTIAL (behaviour) |
| Multiple independent forwarders | `max-log-forward` 5–20 per FAZ | VERIFIED (7.6.7) |
| 7.6.9 known issues on log forwarding | None listed | VERIFIED (RN769) |
| Works in Analyzer and Collector mode | Feature table says Yes/Yes | PARTIAL (7.4.1) |

**Conclusion:** syslog-over-TCP forwarding with optional TLS is supported by the documented CLI. Three items that directly shape the collector — framing, line layout and TLS trust model — are not documented and need a packet capture from one real 7.6.9 unit before Milestone 2 is finalised. The collector will be written to auto-detect both framings so this is not a design blocker.

## 2. `config system log-forward` options (CLI767 pp.124–131, VERIFIED for 7.6.7)

| Option | Values | Documented default / note |
|---|---|---|
| `mode` | aggregation \| disable \| forwarding | disable |
| `server-name` | string | |
| `server-addr` | string | Remote server address |
| `server-port` | 1–65535 | 514 (forwarding mode) |
| `fwd-server-type` | cef \| elite-service \| fortianalyzer \| fwd-via-output-plugin \| syslog \| syslog-pack | fortianalyzer |
| `fwd-reliable` | enable \| disable | disable |
| `fwd-secure` | enable \| disable | disable |
| `fwd-syslog-format` | fgt \| rfc-5424 | fgt (syslog type only) |
| `fwd-syslog-transparent` | enable \| disable \| faz-enrich | enable — applies to logs FAZ itself received as syslog |
| `fwd-syslog-decode-b64` | enable \| disable | added 7.6.6 |
| `fwd-syslog-enrich-cve` | enable \| disable | disable; added 7.6.2 |
| `fwd-max-delay` | realtime \| 1min \| 5min | **5min** |
| `fwd-log-source-ip` | local_ip \| original_ip | local_ip |
| `fwd-facility` | syslog facilities | local7 |
| `fwd-archives` / `fwd-archive-types` | enable \| disable / list | enable / all |
| `fwd-compression` | enable \| disable | disable |
| `fwd-ha-bind-vip` | enable \| disable | enable |
| `log-filter-status`, `log-filter-logic`, `log-filter` | enable\|disable; and\|or; field/oper/value rows | disable; or |
| `log-field-exclusion-status`, `log-field-exclusion` | | disable (cef/syslog only) |
| `log-masking-status`, `log-masking-fields`, `log-masking-key`, `log-masking-custom` | | disable |
| `device-filter` | `action include`, `adom`, `device` | scoping per ADOM/device |
| `peer-cert-cn` | string | description blank in the document |
| `proxy-service`, `proxy-service-priority` | enable\|disable; 1–20 | enable; 10 |
| `sync-metadata` | sf-topology \| interface-role \| device \| endusr-avatar | |
| `agg-*` | aggregation only | not relevant |

Not shown in the 7.6.7 syntax: `server-ipv6`; any TLS version / local certificate / CA setting for log-forward.

Design consequences:

- `fwd-server-type syslog` is the target. `syslog-pack` is FAZ-to-FAZ; `cef` loses the native key=value layout.
- Exclusions, masking, CVE enrichment and b64-decode all change content. They should stay **disabled** so the archive holds what FAZ natively emits. The archive's "original" is defined as *the exact bytes the collector received*.
- `fwd-max-delay` defaults to 5min. Whether it applies to syslog targets is UNVERIFIED (the GUI text in 7.4.1 says sending frequency applies to the FortiAnalyzer type only). If it applies, `realtime` is needed for real-time detection.
- Entries are system-level, scoped by `device-filter`; status on/off is GUI-only (PARTIAL, 7.4.1).

## 3. Candidate forwarding configuration — DRAFT, NOT TO BE APPLIED

Built only from options verified above. Values in `<>` are placeholders. This is for review with the FAZ owner; applying it is a FortiAnalyzer change that needs your explicit approval and a change window.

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

Open choices: `fwd-syslog-format` (a community tip reports extra backslash escaping in `fgt` format since 7.2.6 — PARTIAL; decide from a capture of both), port, and whether `fwd-secure` can be used (depends on certificate trust, below).

Read-only checks on the FAZ (VERIFIED in CLI767):

```
get system log-forward
diagnose test application logfwd 3
diagnose test application logfwd 4
diagnose test application logfwd 5
```

(`3` = dump log-forward configurations, `4` = dump log-forwarding status, `5` = overall and converter stats. Do **not** run `98`/`99` — they reset stats / restart logfwd.)

## 4. Buffering and outage behaviour

| Fact | Status |
|---|---|
| `config system global` → `log-forward-cache-size`: "log forwarding disk cache size, in gigabytes (default = 15)" | VERIFIED (7.6.7) |
| "If the connection goes down, logs are buffered and automatically forwarded when the connection is restored. The buffer limit is 12GB." | PARTIAL (7.4.1 / 7.6.6 snippet) |
| When buffer space is exceeded, older logs are deleted in favour of new logs | PARTIAL |
| Buffer is shared by all forwarders; changing cache size drops cached content | PARTIAL |
| Retry interval, delivery guarantee, forwarding rate limit | UNVERIFIED — not documented |

**Impact:** at 60 GB/day a 12–15 GB FAZ buffer covers roughly 5–6 hours of *FAZ-to-collector* outage (less at peak). The 5-day recovery objective is therefore met only for outages **downstream of the collector** (collector up, AWS APIs unreachable), where the 500 GB spool applies. For a Direct Connect or collector outage longer than the FAZ buffer, logs are lost from the forwarding stream but remain in FAZ local storage; recovery would need a re-forward/export from FAZ. That recovery path is UNVERIFIED and is in the risk register (R03).

## 5. Release notes 7.6.9 (VERIFIED, RN769)

- No log-forwarding item in resolved or known issues; "No new issues have been identified in version 7.6.9."
- 7.6.5+ enforces certificate-based OFTP authentication for device→FAZ connections. This concerns FortiGates sending to FAZ, not syslog forwarding out.

## 6. FortiOS log fields for parsing and detection (VERIFIED, FOS764 — FortiOS 7.6.4)

Log ID = 2-digit type + 2-digit subtype + 6-digit message ID.

| Detection area | Message ID(s) | Key fields |
|---|---|---|
| Forward traffic | 13 | `srcip dstip srcport dstport proto action policyid service app srcintf dstintf sentbyte rcvdbyte user sessionid duration srccountry dstcountry vd devid eventtime tz` |
| Admin login success / failure / disabled | 32001 / 32002 / 32021 | `action user ui method srcip dstip status reason msg logdesc` |
| Config change | 44544, 44545, 44546, 44547, 32102 | `cfgpath cfgobj cfgattr cfgtid user ui action msg` |
| SSL VPN tunnel up / down / login fail | 39424 / 39425 / 39426 | `action user group reason remip srccountry tunnelid tunneltype msg` |
| IPsec phase 1 / phase 2 errors, status change | 37121, 37124 / 37125 / 37138 | `remip locip vpntunnel user xauthuser status result` |
| User authentication success / failure | 43008 / 43009 | |
| IPS signature / anomaly | 16384 / 18432 | `attack attackid severity ref action srcip dstip srcport dstport proto service policyid profile direction crscore crlevel` |
| Antivirus | 8192, 8193, 8194 | `virus virusid viruscat dtype filename filehash url ref profile action` |

Notes:
- Literal action strings such as `ssl-login-fail` or `tunnel-up` do **not** appear in the 7.6.4 reference — UNVERIFIED. Rules will key on `logid`/message ID, not action strings, until checked against real logs.
- `devname` is not a field in the FortiOS reference; if it appears in forwarded lines it is added by FAZ (UNVERIFIED).
- The firewalls' actual FortiOS versions are unknown; field sets vary by version.

## 7. Items to close on a real 7.6.9 unit

| # | Item | How |
|---|---|---|
| 1 | TCP framing with `fwd-reliable` | Packet capture on a test receiver |
| 2 | Line layout and header for `fgt` vs `rfc-5424` | Same capture |
| 3 | TLS: negotiated versions, cert FAZ presents, how the collector CA is trusted, whether mTLS is possible | Test forwarder with `fwd-secure` + capture |
| 4 | Effective buffer size and behaviour | `get system global`, `diagnose test application logfwd 4` during a controlled outage |
| 5 | Whether `fwd-max-delay` affects syslog targets | Measure latency at `5min` vs `realtime` |
| 6 | Actual `action`/`logdesc` values for VPN, admin and UTM events | Sanitised sample logs |
| 7 | 7.6.9 CLI Reference and Admin Guide re-check | Read docs.fortinet.com directly |

## Sources

- FortiAnalyzer 7.6.7 CLI Reference — https://fortinetweb.s3.amazonaws.com/docs.fortinet.com/v2/attachments/af50a789-5dfe-11f1-a33a-02356ffb40d9/FortiAnalyzer_7.6.7_CLI_Reference.pdf
- FortiAnalyzer 7.6.9 Release Notes — https://fortinetweb.s3.amazonaws.com/docs.fortinet.com/v2/attachments/9b431568-e847-11f1-831c-8acd96f18539/fortianalyzer-v7.6.9-release-notes.pdf
- FortiOS 7.6.4 Log Reference — https://fortinetweb.s3.amazonaws.com/docs.fortinet.com/v2/attachments/3ac31ccf-6656-11f0-a9d0-d2b0d2e22f7d/FortiOS_7.6.4_Log_Reference.pdf
- FortiAnalyzer 7.4.1 Administration Guide (PARTIAL) — https://fortinetweb.s3.amazonaws.com/docs.fortinet.com/v2/attachments/ef4bde1e-412e-11ee-8e6d-fa163e15d75b/FortiAnalyzer-7.4.1-Administration_Guide.pdf
- Snippet-only pages (not opened): docs.fortinet.com FortiAnalyzer 7.6.x "Configuring log forwarding", "Log forwarding buffer", "log-forward" CLI page; Fortinet community technical tips on secure log forwarding and RFC 6587 framing.
