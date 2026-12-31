# 01 — Current AWS Environment Inventory

**Status: NOT PERFORMED — prerequisite missing.**

The build session has no usable AWS credentials. A read-only probe (`sts:GetCallerIdentity`, ap-south-1) returned `InvalidClientTokenId`. No other AWS API call was made, and nothing was created, modified or deleted.

No inventory data is recorded here because none was observed. Nothing in this document is inferred.

## How to produce the inventory (read-only)

1. Create a role or permission set limited to [`scripts/discovery/discovery-readonly-policy.json`](../../scripts/discovery/discovery-readonly-policy.json) (or use the AWS managed `ViewOnlyAccess`/`ReadOnlyAccess`).
2. From a workstation or CloudShell with that role:

```bash
AWS_REGION=ap-south-1 ./scripts/discovery/aws_readonly_discovery.sh
```

3. Review `discovery-output/<timestamp>/_summary.tsv`. Each check is `OK` or `FAILED` (failures are kept in `.err` files, not hidden).
4. Share the output directory (it contains account IDs and CIDRs — internal use only; it is git-ignored).

The script refuses any AWS CLI verb that is not `describe-*`, `list-*` or `get-*`.

## What the script collects

| Area | Checks | Used for |
|---|---|---|
| Identity | Caller, account alias, organization | Confirm target account; SCP/organization constraints |
| Network | VPCs, subnets, route tables, NACLs, security groups, IGW/NAT, endpoints, peering, DHCP, prefix lists, flow logs, Route 53 private zones and resolver | Choose/reuse SOC VPC and private subnets; avoid CIDR overlap; see which endpoints already exist |
| Hybrid | Direct Connect connections, LAGs, VIFs, DX gateways and associations, VGWs, VPN, TGW, TGW attachments and route tables | Doc 02 — DX routing integration without changes |
| Compute | Instances, r7i/m7i offerings per AZ, EBS default encryption, Ubuntu 24.04 AMI | Instance type and AZ selection |
| Platform | KMS aliases, Kinesis streams and limits, Firehose, OpenSearch domains/versions, RDS instances/subnet groups/PostgreSQL versions, ECR, ALB, ACM, S3 buckets, account public-access block | Name collisions, reuse, quotas |
| Security baseline | CloudTrail, GuardDuty, Security Hub, Config | Avoid duplicating an existing organisation baseline |
| AI | Bedrock foundation models, inference profiles, AgentCore runtimes | Doc 05 — confirm what is actually enabled in this account |
| Quotas | Kinesis, Firehose, EC2, OpenSearch, RDS, Bedrock, VPC | Sizing limits |

## Inventory table (to be filled from script output)

| Item | Value | Source file |
|---|---|---|
| Account ID / alias | NOT COLLECTED | `identity.json` |
| Candidate SOC VPC | NOT COLLECTED | `vpcs.json` |
| Private subnets / AZs | NOT COLLECTED | `subnets.json` |
| Existing VPC endpoints | NOT COLLECTED | `vpc_endpoints.json` |
| r7i.2xlarge AZ availability in this account | NOT COLLECTED | `r7i_offerings.json` |
| CloudTrail / GuardDuty / Security Hub / Config present | NOT COLLECTED | section 6 files |
| Bedrock models enabled | NOT COLLECTED | `bedrock_foundation_models.json` |
