# 10 — Missing Prerequisites

Per change control: a missing prerequisite is reported, not worked around.

## Blocking (needed before Milestone 1 can produce a real Terraform plan)

| # | Prerequisite | Why | How to provide |
|---|---|---|---|
| P1 | **Read-only AWS access / discovery output** | Docs 01 and 02 are NOT PERFORMED. The build session's credentials are invalid (`InvalidClientTokenId`) | Run `scripts/discovery/aws_readonly_discovery.sh` with the supplied read-only policy and share the output |
| P2 | Target AWS account ID and confirmation it is the SOC account | Avoid planning against the wrong account | With P1 |
| P3 | Network decision: existing VPC to reuse or new SOC VPC; CIDR allocation | Doc 02 options A/B | After P1, with the network team |
| P4 | FAZ inventory: count, hostnames, forwarding source IPs, mode (Analyzer/Collector), ADOMs | Security groups, source validation, `fortianalyzer_instances` table | From the FAZ owner |

## Blocking for Milestone 2 (collector)

| # | Prerequisite | Why |
|---|---|---|
| P5 | Sanitised sample of FAZ-forwarded logs (traffic, event, UTM, VPN; a few thousand lines), or a packet capture from a test forwarder | Framing, line layout, field names, average event size — all UNVERIFIED (doc 03 §7) |
| P6 | Approval for one **test** log-forward entry on a FAZ pointing at a lab receiver | Needed to produce P5. This is a FAZ change — requires your explicit approval |
| P7 | TLS decision: can FAZ trust a certificate from your enterprise CA; is mTLS possible | Collector listener design; DX is not encrypted by default |
| P8 | FortiOS versions on the firewalls | Field sets vary by version |

## Blocking for later milestones

| # | Prerequisite | Milestone |
|---|---|---|
| P9 | OIDC identity provider details (issuer URL, client registration, group/role claims) | 4 |
| P10 | Site list and firewall-to-site mapping (source of truth) | 4–5 |
| P11 | Data-residency decision for AI inference (India-only profile vs global) and Bedrock model access enabled in the account | 6 |
| P12 | Notification destinations (email lists / webhook endpoints) and escalation policy | 5, 8 |
| P13 | DNS name and certificate for the SOC UI | 7 |
| P14 | Approved monthly budget and cost-allocation tag values | 8 |
| P15 | Whether CloudTrail / GuardDuty / Security Hub / Config are already managed centrally | 1 (answered by P1) |
| P16 | Compliance requirements: immutability (Object Lock), log masking of user identities, retention beyond 90 days | 3 |

## Tooling gaps in the build session (for transparency)

| Gap | Effect | Workaround used |
|---|---|---|
| No valid AWS credentials | No account discovery | Script supplied for you to run |
| docs.fortinet.com, docs.aws.amazon.com, aws.amazon.com, docs.fluentbit.io not reachable | Official HTML pages could not be opened | Fortinet PDFs read from Fortinet's document bucket; AWS facts limited to price files and search summaries, all labelled |
| Terraform not installed | No `fmt`/`validate` yet | Not needed in Milestone 0; installable from releases.hashicorp.com in Milestone 1 |
