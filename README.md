# FAZ-SOC — FortiAnalyzer AI SOC Platform

Centralized SOC platform for FortiAnalyzer 7.6.9 logs on AWS (ap-south-1): durable log collection, raw archive, detection, AI-assisted investigation (Amazon Bedrock AgentCore) and a SOC dashboard.

## Current status: Milestone 0 (discovery and design) — awaiting approval

No AWS resources have been created. No FortiAnalyzer has been touched. Nothing here is deployed.

| # | Deliverable | Status |
|---|---|---|
| 01 | [AWS environment inventory](docs/milestone-0/01_AWS_Environment_Inventory.md) | **NOT PERFORMED** — no AWS access; script provided |
| 02 | [Direct Connect and routing report](docs/milestone-0/02_Direct_Connect_Routing_Report.md) | **NOT PERFORMED** — depends on 01 |
| 03 | [FortiAnalyzer forwarding compatibility](docs/milestone-0/03_FortiAnalyzer_Forwarding_Compatibility.md) | Done from official PDFs (7.6.7 CLI ref, 7.6.9 release notes); 7 items need a real unit |
| 04 | [AWS service availability](docs/milestone-0/04_AWS_Service_Availability.md) | Done; region presence from price files, limits PARTIAL |
| 05 | [Bedrock AgentCore and models](docs/milestone-0/05_Bedrock_AgentCore_Model_Availability.md) | Done; needs account confirmation |
| 06 | [Architecture](docs/milestone-0/06_Architecture.md) | Design |
| 07 | [Security threat model](docs/milestone-0/07_Security_Threat_Model.md) | Design |
| 08 | [Resource inventory (planned)](docs/milestone-0/08_Resource_Inventory.md) | Design |
| 09 | [Cost estimate](docs/milestone-0/09_Cost_Estimate.md) | Done from Mumbai list prices (Dec 2026) |
| 10 | [Missing prerequisites](docs/milestone-0/10_Missing_Prerequisites.md) | 16 items |
| 11 | [Risk register](docs/milestone-0/11_Risk_Register.md) | 20 risks |
| 12 | [Milestone plan](docs/milestone-0/12_Implementation_Milestone_Plan.md) | Done |

## Read-only AWS discovery

```bash
AWS_REGION=ap-south-1 ./scripts/discovery/aws_readonly_discovery.sh
```

Uses only `describe-*`, `list-*` and `get-*` calls and refuses anything else. Minimum IAM policy: [`scripts/discovery/discovery-readonly-policy.json`](scripts/discovery/discovery-readonly-policy.json). Output goes to `discovery-output/` (git-ignored — it contains account IDs and CIDRs).

## Evidence labels used in the documents

- **VERIFIED** — read in an official document for the stated version.
- **PRICED-IN-MUMBAI** — a SKU exists in the ap-south-1 AWS price file.
- **PARTIAL** — official source for another version, or seen only as a search summary.
- **UNVERIFIED** — not confirmed; must not be relied on.
- **NOT PERFORMED / NOT IMPLEMENTED** — not done.

## Change control

No `terraform apply`, paid resource, FortiAnalyzer change, push or merge without explicit approval.
