#!/usr/bin/env bash
# FAZ-SOC Milestone 0 — READ-ONLY AWS discovery.
#
# Every call below is a Describe*/List*/Get* API. The script creates, modifies and
# deletes NOTHING in AWS. It writes JSON files to a local output directory only.
#
# Usage:   ./aws_readonly_discovery.sh [output-dir]
# Needs:   AWS CLI v2, credentials for a role limited to discovery-readonly-policy.json
#          (or the AWS managed ReadOnlyAccess / ViewOnlyAccess policy).
# Output:  contains account IDs, CIDRs and resource names — treat as INTERNAL,
#          do not commit it (discovery-output/ is git-ignored).
set -uo pipefail

REGION="${AWS_REGION:-ap-south-1}"
OUT="${1:-discovery-output/$(date -u +%Y%m%dT%H%M%SZ)}"
mkdir -p "$OUT"
export AWS_PAGER=""
SUMMARY="$OUT/_summary.tsv"
printf 'check\tstatus\tfile\n' > "$SUMMARY"

# Guard: refuse to run any verb that is not read-only.
run() {
  local name="$1"; shift
  case "$2" in
    describe-*|list-*|get-*) ;;
    *) echo "REFUSED non-read-only call: $*" >&2; printf '%s\tREFUSED\t-\n' "$name" >> "$SUMMARY"; return 1 ;;
  esac
  if aws "$@" --region "$REGION" --output json > "$OUT/$name.json" 2> "$OUT/$name.err"; then
    rm -f "$OUT/$name.err"; printf '%s\tOK\t%s.json\n' "$name" "$name" >> "$SUMMARY"
  else
    # Failures are recorded, never hidden (AccessDenied, service not enabled, etc.).
    printf '%s\tFAILED\t%s.err\n' "$name" "$name" >> "$SUMMARY"
  fi
}

echo "Read-only discovery in $REGION -> $OUT"

# --- 1. Identity / account -------------------------------------------------
run identity                 sts get-caller-identity
run account_aliases          iam list-account-aliases
run organization             organizations describe-organization
run availability_zones       ec2 describe-availability-zones

# --- 2. Network ------------------------------------------------------------
run vpcs                     ec2 describe-vpcs
run subnets                  ec2 describe-subnets
run route_tables             ec2 describe-route-tables
run network_acls             ec2 describe-network-acls
run security_groups          ec2 describe-security-groups
run internet_gateways        ec2 describe-internet-gateways
run nat_gateways             ec2 describe-nat-gateways
run vpc_endpoints            ec2 describe-vpc-endpoints
run vpc_endpoint_services    ec2 describe-vpc-endpoint-services --query 'ServiceNames'
run vpc_peering              ec2 describe-vpc-peering-connections
run dhcp_options             ec2 describe-dhcp-options
run prefix_lists             ec2 describe-managed-prefix-lists
run flow_logs                ec2 describe-flow-logs
run r53_private_zones        route53 list-hosted-zones
run r53_resolver_endpoints   route53resolver list-resolver-endpoints
run r53_resolver_rules       route53resolver list-resolver-rules

# --- 3. Direct Connect / hybrid routing (existing — must be reused) --------
run dx_connections           directconnect describe-connections
run dx_lags                  directconnect describe-lags
run dx_virtual_interfaces    directconnect describe-virtual-interfaces
run dx_gateways              directconnect describe-direct-connect-gateways
run dx_gateway_associations  directconnect describe-direct-connect-gateway-associations
run dx_virtual_gateways      directconnect describe-virtual-gateways
run vpn_gateways             ec2 describe-vpn-gateways
run vpn_connections          ec2 describe-vpn-connections
run customer_gateways        ec2 describe-customer-gateways
run transit_gateways         ec2 describe-transit-gateways
run tgw_attachments          ec2 describe-transit-gateway-attachments
run tgw_route_tables         ec2 describe-transit-gateway-route-tables

# --- 4. Compute capacity checks -------------------------------------------
run ec2_instances            ec2 describe-instances
run r7i_offerings            ec2 describe-instance-type-offerings --location-type availability-zone \
                               --filters Name=instance-type,Values=r7i.2xlarge,r7i.4xlarge,m7i.2xlarge
run ebs_encryption_default   ec2 get-ebs-encryption-by-default
run ebs_default_kms_key      ec2 get-ebs-default-kms-key-id
run ubuntu_2404_ami          ssm get-parameter \
                               --name /aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id

# --- 5. Existing data / platform services (name collisions, reuse) --------
run kms_aliases              kms list-aliases
run kinesis_streams          kinesis list-streams
run kinesis_limits           kinesis describe-limits
run firehose_streams         firehose list-delivery-streams
run opensearch_domains       opensearch list-domain-names
run opensearch_versions      opensearch list-versions
run rds_instances            rds describe-db-instances
run rds_subnet_groups        rds describe-db-subnet-groups
run rds_pg_versions          rds describe-db-engine-versions --engine postgres \
                               --query 'DBEngineVersions[].EngineVersion'
for cls in db.m7g.large db.m8g.large db.t4g.medium; do
  run "rds_orderable_${cls//./_}" rds describe-orderable-db-instance-options --engine postgres --db-instance-class "$cls" \
      --query 'OrderableDBInstanceOptions[].{v:EngineVersion,az:AvailabilityZones[].Name,multiAz:MultiAZCapable,storage:StorageType}'
done
run opensearch_instance_types opensearch list-instance-type-details --engine-version OpenSearch_2.19 \
                               --query 'InstanceTypeDetails[].InstanceType'
run ecr_repositories         ecr describe-repositories
run load_balancers           elbv2 describe-load-balancers
run acm_certificates         acm list-certificates
run s3_buckets               s3api list-buckets
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)"
[ -n "$ACCOUNT_ID" ] && run s3_account_public_access_block s3control get-public-access-block --account-id "$ACCOUNT_ID"

# --- 6. Security baseline services ----------------------------------------
run cloudtrail_trails        cloudtrail describe-trails
run guardduty_detectors      guardduty list-detectors
run securityhub_hub          securityhub describe-hub
run config_recorders         configservice describe-configuration-recorders
run config_recorder_status   configservice describe-configuration-recorder-status

# --- 7. Bedrock / AgentCore availability in this region --------------------
run bedrock_foundation_models  bedrock list-foundation-models
run bedrock_inference_profiles bedrock list-inference-profiles
run agentcore_runtimes         bedrock-agentcore-control list-agent-runtimes

# --- 8. Service quotas relevant to sizing ----------------------------------
for svc in kinesis firehose ec2 es rds bedrock vpc; do
  run "quotas_$svc" service-quotas list-service-quotas --service-code "$svc"
done

echo
column -t -s $'\t' "$SUMMARY"
echo
echo "Done. Review $OUT, then share it (or the _summary.tsv plus selected files) for the Milestone 0 inventory."
