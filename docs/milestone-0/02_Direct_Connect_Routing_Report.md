# 02 — Existing Direct Connect and Routing Integration Report

**Status: NOT PERFORMED — depends on the read-only discovery output (doc 01).** No Direct Connect, Transit Gateway or route data has been observed. Nothing below is a statement about your environment.

## Fixed constraints (from the project brief)

- The existing Direct Connect is reused. No new DX connection, DX gateway, VIF or Transit Gateway is created by this project.
- No change to existing routing without explicit approval. Terraform will reference existing networking through data sources / input variables only.

## Questions the discovery output must answer

| # | Question | Discovery file | Why it matters |
|---|---|---|---|
| 1 | DX connection type: dedicated or hosted, speed, location, state | `dx_connections.json`, `dx_lags.json` | MACsec is only possible on dedicated connections; bandwidth headroom for ~0.7 MB/s average / ~7 MB/s burst |
| 2 | VIF type (private / transit), BGP state, VLAN | `dx_virtual_interfaces.json` | Determines whether the SOC VPC attaches via VGW, DX gateway or TGW |
| 3 | DX gateway associations and allowed prefixes | `dx_gateways.json`, `dx_gateway_associations.json` | Whether the SOC VPC CIDR is (or can be) advertised on-prem. Adding a prefix is a **change requiring approval** |
| 4 | Transit Gateway present? Attachments and route tables | `transit_gateways.json`, `tgw_attachments.json`, `tgw_route_tables.json` | A new VPC attachment and route propagation would be a **change requiring approval** |
| 5 | Is there an existing VPC already routable from the FAZ networks? | `vpcs.json`, `route_tables.json` | Preferred option: place the collector in subnets that are already reachable — zero routing change |
| 6 | Site-to-site VPN as DX backup? | `vpn_connections.json` | Failover path behaviour for the DX-outage runbook |
| 7 | On-prem DNS ↔ Route 53 resolver | `r53_resolver_endpoints.json`, `r53_resolver_rules.json` | Whether FAZ can target a DNS name or must use an IP |

## Integration options (to be chosen after discovery)

| Option | Routing change needed | Pros | Cons |
|---|---|---|---|
| A. Deploy into an existing DX-routable VPC, new private subnets | Possibly none (subnet inherits VPC routes) | Fastest, lowest risk | Shares a VPC with other workloads; tighter SG/NACL design needed |
| B. New SOC VPC attached to the existing TGW / DX gateway | TGW attachment + route propagation + on-prem prefix advertisement | Clean isolation | Touches shared routing — needs network-team approval and a change window |
| C. New SOC VPC peered to an existing DX-routable VPC | Not viable for on-prem reachability | — | VPC peering is non-transitive: on-prem traffic arriving over DX cannot transit a peering connection |

Recommendation is deferred until the discovery output exists. Option C is listed only to rule it out.

## Encryption over Direct Connect

Direct Connect is not assumed to be encrypted. See doc 04 (item 11) for the verified AWS statement and options, and doc 03 for what FortiAnalyzer supports. Decision is tracked in doc 10.

## Information needed from the network team (not obtainable from AWS APIs)

- FAZ source IP(s) used for log forwarding, per instance.
- On-prem firewall rules between the FAZ segment and the AWS prefix.
- Whether the on-prem side requires a specific destination port.
- MTU on the DX path (affects large syslog frames only if fragmentation is blocked).
