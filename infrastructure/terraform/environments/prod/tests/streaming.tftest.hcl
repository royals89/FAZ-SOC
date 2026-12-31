# Offline plan-level tests for Milestone 3 (streaming and archive). The AWS provider is mocked: no credentials are used
# and no AWS API is called. Run with:  terraform test
# All identifiers below are synthetic test fixtures, not real resources.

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
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:ap-south-1:111122223333:repository/mock" }
  }
}

# Make key ARNs known at plan time so encryption settings can be asserted.
override_resource {
  target          = module.kms.aws_kms_key.this
  override_during = plan
  values = {
    arn = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
  }
}

variables {
  expected_account_id         = "111122223333"
  owner                       = "soc-test"
  cost_center                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  existing_private_subnet_ids = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  faz_source_cidrs            = { faz-a = "10.10.1.10/32", faz-b = "10.10.2.10/32" }
  collector_port              = 6514
  ui_client_cidrs             = ["10.20.0.0/16"]
}

run "stream_is_encrypted_with_seven_day_replay" {
  command = plan

  assert {
    condition     = module.kinesis.stream.name == "soc-fortigate-events-prod"
    error_message = "Stream name must match the name in the publisher IAM policy."
  }
  assert {
    condition     = module.kinesis.stream.encryption_type == "KMS"
    error_message = "The event stream must be encrypted with a customer managed key."
  }
  assert {
    condition     = module.kinesis.stream.retention_period == 168
    error_message = "Default stream retention must be 7 days."
  }
  assert {
    condition     = module.kinesis.stream.shard_count == 6
    error_message = "Default shard count must be the costed value (6)."
  }
  assert {
    condition     = module.kinesis.stream.enforce_consumer_deletion == false
    error_message = "The stream must never be force-deleted with consumers attached."
  }
}

run "all_buckets_are_private_encrypted_and_acl_free" {
  command = plan

  assert {
    condition = alltrue([for b in values(module.s3.public_access_blocks) :
    b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets])
    error_message = "Every bucket must have all four Block Public Access settings on."
  }
  assert {
    condition     = alltrue([for o in values(module.s3.ownership) : o.rule[0].object_ownership == "BucketOwnerEnforced"])
    error_message = "ACLs must be disabled on every bucket."
  }
  assert {
    condition     = length(module.s3.public_access_blocks) == 3 && length(module.s3.encryption) == 3
    error_message = "Expected exactly three buckets, each with default encryption."
  }
  assert {
    condition     = one(module.s3.encryption["raw"].rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "The raw archive must use SSE-KMS."
  }
  assert {
    condition     = one(module.s3.encryption["athena_results"].rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "Athena results must use SSE-KMS."
  }
}

run "raw_archive_is_versioned_and_kept_90_days" {
  command = plan

  assert {
    condition     = module.s3.versioning["raw"].versioning_configuration[0].status == "Enabled"
    error_message = "Raw archive versioning must be enabled."
  }
  assert {
    condition     = module.s3.lifecycle["raw"].rule[0].expiration[0].days == 90
    error_message = "Raw archive objects must expire at 90 days."
  }
  assert {
    condition     = module.s3.lifecycle["raw"].rule[0].noncurrent_version_expiration[0].noncurrent_days == 7
    error_message = "Noncurrent versions must expire after 7 days."
  }
  assert {
    condition     = length(module.s3.lifecycle["raw"].rule[0].transition) == 0
    error_message = "No storage-class transition by default."
  }
  assert {
    condition     = module.s3.lifecycle["athena_results"].rule[0].expiration[0].days == 30
    error_message = "Athena results must expire at 30 days."
  }
}

run "firehose_writes_gzip_ndjson_to_hourly_utc_partitions" {
  command = plan

  assert {
    condition     = module.firehose.delivery_stream.destination == "extended_s3"
    error_message = "Firehose destination must be S3."
  }
  assert {
    condition     = module.firehose.delivery_stream.extended_s3_configuration[0].compression_format == "GZIP"
    error_message = "Archive objects must be GZIP."
  }
  assert {
    condition     = module.firehose.prefix == "raw/source=fortianalyzer/year=!{timestamp:yyyy}/month=!{timestamp:MM}/day=!{timestamp:dd}/hour=!{timestamp:HH}/"
    error_message = "Archive prefix must be the documented hourly layout."
  }
  assert {
    condition     = startswith(module.firehose.error_prefix, "errors/raw/!{firehose:error-output-type}/")
    error_message = "Undeliverable records must go to the error prefix."
  }
  assert {
    condition     = module.firehose.delivery_stream.extended_s3_configuration[0].custom_time_zone == "UTC"
    error_message = "Partitions must be in UTC."
  }
  assert {
    condition     = module.firehose.delivery_stream.extended_s3_configuration[0].cloudwatch_logging_options[0].enabled == true
    error_message = "Firehose delivery errors must be logged."
  }
  assert {
    condition     = module.firehose.delivery_stream.extended_s3_configuration[0].buffering_interval == 300
    error_message = "Default buffering interval must be 300 seconds."
  }
}

run "athena_table_matches_archive_layout_and_queries_are_bounded" {
  command = plan

  assert {
    condition     = module.glue_athena.raw_table.parameters["projection.enabled"] == "true"
    error_message = "Partition projection must be enabled."
  }
  assert {
    condition     = module.glue_athena.raw_table.parameters["storage.location.template"] == "s3://soc-prod-raw-archive-111122223333/raw/source=fortianalyzer/year=$${year}/month=$${month}/day=$${day}/hour=$${hour}/"
    error_message = "The table location template must match the Firehose prefix."
  }
  assert {
    condition     = [for k in module.glue_athena.raw_table.partition_keys : k.name] == ["year", "month", "day", "hour"]
    error_message = "Partition keys must be year, month, day, hour."
  }
  assert {
    condition     = contains([for c in module.glue_athena.raw_table.storage_descriptor[0].columns : c.name], "event_id") && contains([for c in module.glue_athena.raw_table.storage_descriptor[0].columns : c.name], "raw")
    error_message = "The table must expose event_id and raw."
  }
  assert {
    condition     = module.glue_athena.workgroup.configuration[0].enforce_workgroup_configuration == true
    error_message = "Workgroup settings must be enforced."
  }
  assert {
    condition     = module.glue_athena.workgroup.configuration[0].bytes_scanned_cutoff_per_query == 10737418240
    error_message = "Default per-query scan limit must be 10 GiB."
  }
  assert {
    condition     = module.glue_athena.workgroup.configuration[0].result_configuration[0].encryption_configuration[0].encryption_option == "SSE_KMS"
    error_message = "Query results must be encrypted with KMS."
  }
}

run "no_vpc_endpoints_are_created_by_default" {
  command = plan

  assert {
    condition     = length(module.vpc_endpoints.interface_endpoints) == 0
    error_message = "Interface endpoints must be opt-in."
  }
  assert {
    condition     = module.vpc_endpoints.s3_gateway_endpoint_id == null
    error_message = "The S3 gateway endpoint (route-table change) must be opt-in."
  }
}

run "requested_endpoints_do_not_take_over_vpc_dns" {
  command = plan

  variables {
    interface_endpoint_services = ["kinesis-streams", "sts"]
  }

  assert {
    condition     = length(module.vpc_endpoints.interface_endpoints) == 2
    error_message = "Expected two interface endpoints."
  }
  assert {
    condition     = alltrue([for e in values(module.vpc_endpoints.interface_endpoints) : e.private_dns_enabled == false])
    error_message = "Private DNS must stay off unless explicitly approved."
  }
  assert {
    condition     = module.vpc_endpoints.interface_endpoints["kinesis-streams"].service_name == "com.amazonaws.ap-south-1.kinesis-streams"
    error_message = "Unexpected endpoint service name."
  }
}

run "rejects_archive_retention_below_90_days" {
  command = plan

  variables {
    raw_archive_retention_days = 30
  }

  expect_failures = [var.raw_archive_retention_days]
}
