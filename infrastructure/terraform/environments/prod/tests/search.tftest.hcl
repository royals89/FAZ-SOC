# Offline plan-level tests for Milestone 5 (event search, alert topics, worker roles). The AWS provider is mocked: no credentials are used
# and no AWS API is called. All identifiers below are synthetic test fixtures, not real resources.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "ap-south-1" }
  }
  mock_data "aws_vpc" {
    defaults = { cidr_block = "10.50.0.0/16" }
  }
  mock_data "aws_subnet" {
    defaults = { availability_zone = "ap-south-1a" }
  }
  mock_data "aws_prefix_list" {
    defaults = { id = "pl-0123456789abcdef0" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef0" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:ap-south-1:111122223333:repository/mock" }
  }
}

override_resource {
  target          = module.kms.aws_kms_key.this
  override_during = plan
  values = {
    arn = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
  }
}

override_resource {
  target          = module.network.aws_security_group.host
  override_during = plan
  values          = { id = "sg-0aaaaaaaaaaaaaaaa" }
}

override_resource {
  target          = module.rds.aws_security_group.db
  override_during = plan
  values          = { id = "sg-0bbbbbbbbbbbbbbbb" }
}

override_resource {
  target          = module.opensearch.aws_security_group.domain
  override_during = plan
  values          = { id = "sg-0cccccccccccccccc" }
}

variables {
  expected_account_id         = "111122223333"
  owner                       = "soc-test"
  cost_center                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  existing_private_subnet_ids = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  faz_source_cidrs            = { faz-a = "10.10.1.10/32" }
  collector_port              = 6514
  ui_client_cidrs             = ["10.20.0.0/16"]
}

run "search_domain_is_private_and_encrypted" {
  command = plan

  assert {
    condition     = length(module.opensearch.domain.vpc_options) == 1 && module.opensearch.domain.vpc_options[0].security_group_ids == toset(["sg-0cccccccccccccccc"])
    error_message = "The domain must be VPC-only and use only its own security group."
  }
  assert {
    condition     = module.opensearch.domain.encrypt_at_rest[0].enabled && module.opensearch.domain.encrypt_at_rest[0].kms_key_id == module.kms.key_arns["opensearch"]
    error_message = "Data at rest must be encrypted with the SOC OpenSearch key."
  }
  assert {
    condition     = module.opensearch.domain.node_to_node_encryption[0].enabled
    error_message = "Node-to-node encryption must be on."
  }
  assert {
    condition     = module.opensearch.domain.domain_endpoint_options[0].enforce_https && startswith(module.opensearch.domain.domain_endpoint_options[0].tls_security_policy, "Policy-Min-TLS-1-2")
    error_message = "HTTPS with at least TLS 1.2 must be enforced."
  }
  assert {
    condition     = module.opensearch.domain.domain_name == "soc-prod-events"
    error_message = "Unexpected domain name."
  }
}

run "fine_grained_access_control_with_an_iam_master" {
  command = plan

  assert {
    condition     = module.opensearch.domain.advanced_security_options[0].enabled
    error_message = "Fine-grained access control must be enabled."
  }
  assert {
    condition     = module.opensearch.domain.advanced_security_options[0].internal_user_database_enabled == false
    error_message = "No internal (password) users: IAM roles only."
  }
  assert {
    condition     = length(module.opensearch.domain.advanced_security_options[0].master_user_options[0].master_user_name == null ? [] : [1]) == 0
    error_message = "The master user must be an IAM role, not a user name and password."
  }
  assert {
    condition     = toset([for l in module.opensearch.domain.log_publishing_options : l.log_type]) == toset(["AUDIT_LOGS", "ES_APPLICATION_LOGS"])
    error_message = "Audit and application logs must be published."
  }
}

run "only_the_soc_host_reaches_the_domain" {
  command = plan

  assert {
    condition = (module.opensearch.ingress_rule.referenced_security_group_id == "sg-0aaaaaaaaaaaaaaaa" &&
      module.opensearch.ingress_rule.cidr_ipv4 == null && module.opensearch.ingress_rule.from_port == 443 &&
    module.opensearch.ingress_rule.to_port == 443)
    error_message = "Domain ingress must be HTTPS from the SOC host security group only."
  }
}

run "roles_get_only_what_their_function_needs" {
  command = plan

  assert {
    condition     = [for s in data.aws_iam_policy_document.backend.statement : s.resources if s.sid == "SearchEvents"][0] == toset(["arn:aws:es:ap-south-1:111122223333:domain/soc-prod-events/soc-events-*/_search"])
    error_message = "The backend may only send search requests to the event indices."
  }
  assert {
    condition     = alltrue([for s in data.aws_iam_policy_document.backend.statement : !contains(s.actions, "es:ESHttpPut") && !contains(s.actions, "es:ESHttpDelete") && !contains(s.actions, "es:ESHttp*")])
    error_message = "The backend must not be able to write or delete in OpenSearch."
  }
  assert {
    condition     = toset(flatten([for s in data.aws_iam_policy_document.opensearch_indexer.statement : s.resources if startswith(s.sid, "Bulk") || startswith(s.sid, "Check")])) == toset(["arn:aws:es:ap-south-1:111122223333:domain/soc-prod-events/_bulk", "arn:aws:es:ap-south-1:111122223333:domain/soc-prod-events/_index_template/soc-events"])
    error_message = "The indexer may only bulk-index and read its index template."
  }
  assert {
    condition     = toset(flatten([for s in data.aws_iam_policy_document.stream_reader.statement : s.actions])) == toset(["kinesis:GetRecords", "kinesis:GetShardIterator", "kinesis:ListShards", "kinesis:DescribeStreamSummary", "kms:Decrypt"])
    error_message = "Stream workers read the stream; they must not be able to write to it."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.detection_worker.statement : s.resources if s.sid == "PublishAlerts"][0] == toset(["arn:aws:sns:ap-south-1:111122223333:soc-prod-alerts", "arn:aws:sns:ap-south-1:111122223333:soc-prod-escalation"])
    error_message = "The detection worker may publish to the two SOC topics only."
  }
  assert {
    condition     = keys(data.aws_iam_policy_document.db_connect) == ["ai-agent", "ai-worker", "backend", "db-migrator", "health-worker", "indexer", "report-worker", "worker"] && data.aws_iam_policy_document.db_connect["worker"].statement[0].actions == toset(["rds-db:connect"])
    error_message = "One database user per function; the indexer connects as soc_indexer only."
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.detection_worker.statement : s if length([for a in s.actions : a if startswith(a, "es:") || startswith(a, "s3:") || startswith(a, "bedrock:")]) > 0]) == 0
    error_message = "Detection must not depend on OpenSearch, S3 or Bedrock."
  }
}

run "alert_topics_are_encrypted_and_have_no_invented_recipients" {
  command = plan

  assert {
    condition     = toset(keys(module.sns.topics)) == toset(["alerts", "escalation"])
    error_message = "Expected the alerts and escalation topics."
  }
  assert {
    condition     = alltrue([for t in values(module.sns.topics) : t.kms_master_key_id == module.kms.key_arns["data"]])
    error_message = "Topics must be encrypted with the SOC data key."
  }
  assert {
    condition     = module.sns.subscription_count == 0
    error_message = "No subscriptions unless recipients are supplied."
  }
}

run "recipients_are_created_only_when_supplied" {
  command = plan

  variables {
    alert_subscriptions = [{ protocol = "email", endpoint = "soc-oncall@example.invalid" }]
  }

  assert {
    condition     = module.sns.subscription_count == 1
    error_message = "One subscription expected."
  }
}

run "rejects_an_unsupported_subscription_protocol" {
  command = plan

  variables {
    alert_subscriptions = [{ protocol = "pager", endpoint = "x" }]
  }

  expect_failures = [var.alert_subscriptions]
}

run "rejects_a_malformed_engine_version" {
  command = plan

  variables {
    opensearch_engine_version = "Elasticsearch_7.10"
  }

  expect_failures = [var.opensearch_engine_version]
}

run "three_zones_use_one_subnet_each" {
  command = plan

  module {
    source = "../../modules/opensearch"
  }

  variables {
    name_prefix              = "soc-test"
    domain_name              = "soc-test-events"
    engine_version           = "OpenSearch_2.19"
    vpc_id                   = "vpc-0123456789abcdef0"
    client_security_group_id = "sg-0aaaaaaaaaaaaaaaa"
    kms_key_arn              = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
    logs_kms_key_arn         = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
    log_group_prefix         = "/soc/test"
    master_role_arn          = "arn:aws:iam::111122223333:role/admin"
    client_role_arns         = ["arn:aws:iam::111122223333:role/indexer"]
    data_instance_type       = "r7g.xlarge.search"
    data_instance_count      = 3
    dedicated_master_type    = "m7g.large.search"
    dedicated_master_count   = 3
    volume_size_gb           = 400
    subnets = [
      { id = "subnet-a1", availability_zone = "ap-south-1a" },
      { id = "subnet-a2", availability_zone = "ap-south-1a" },
      { id = "subnet-b1", availability_zone = "ap-south-1b" },
      { id = "subnet-c1", availability_zone = "ap-south-1c" },
    ]
  }

  assert {
    condition     = output.subnet_ids == ["subnet-a1", "subnet-b1", "subnet-c1"] && output.zone_count == 3
    error_message = "One subnet per zone expected."
  }
  assert {
    condition     = aws_opensearch_domain.this.cluster_config[0].zone_awareness_enabled && aws_opensearch_domain.this.cluster_config[0].zone_awareness_config[0].availability_zone_count == 3
    error_message = "Zone awareness across three zones expected."
  }
  assert {
    condition     = aws_opensearch_domain.this.cluster_config[0].dedicated_master_count == 3 && aws_opensearch_domain.this.ebs_options[0].volume_type == "gp3"
    error_message = "Dedicated masters and gp3 storage expected."
  }
}
