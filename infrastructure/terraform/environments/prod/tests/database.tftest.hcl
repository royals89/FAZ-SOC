# Offline plan-level tests for Milestone 4 (application database). The AWS provider is mocked: no credentials are used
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

run "database_is_private_and_encrypted" {
  command = plan

  assert {
    condition     = module.rds.instance.publicly_accessible == false
    error_message = "The database must not be publicly accessible."
  }
  assert {
    condition     = module.rds.instance.storage_encrypted && module.rds.instance.kms_key_id == module.kms.key_arns["rds"]
    error_message = "Storage must be encrypted with the SOC RDS key."
  }
  assert {
    condition     = module.rds.instance.performance_insights_kms_key_id == module.kms.key_arns["rds"]
    error_message = "Performance Insights must use the SOC RDS key."
  }
  assert {
    condition     = module.rds.instance.engine == "postgres" && module.rds.instance.db_name == "soc"
    error_message = "Unexpected engine or database name."
  }
}

run "no_static_database_passwords" {
  command = plan

  assert {
    condition     = module.rds.instance.manage_master_user_password == true && module.rds.instance.password == null
    error_message = "The master password must be managed by RDS, never set in Terraform."
  }
  assert {
    condition     = module.rds.instance.master_user_secret_kms_key_id == module.kms.key_arns["rds"]
    error_message = "The managed master secret must use a customer managed key."
  }
  assert {
    condition     = module.rds.instance.iam_database_authentication_enabled == true
    error_message = "IAM database authentication must be enabled."
  }
}

run "only_the_soc_host_can_connect" {
  command = plan

  assert {
    condition     = length(module.rds.ingress_rules) == 1
    error_message = "Exactly one ingress rule is expected."
  }
  assert {
    condition = alltrue([for r in module.rds.ingress_rules :
    r.referenced_security_group_id == "sg-0aaaaaaaaaaaaaaaa" && r.cidr_ipv4 == null && r.from_port == 5432 && r.to_port == 5432])
    error_message = "Database ingress must be PostgreSQL from the SOC host security group only, with no CIDR source."
  }
  assert {
    condition     = module.rds.instance.vpc_security_group_ids == toset(["sg-0bbbbbbbbbbbbbbbb"])
    error_message = "The instance must use only the database security group."
  }
}

run "tls_is_forced_and_connections_are_logged" {
  command = plan

  assert {
    condition     = module.rds.parameters["rds.force_ssl"] == "1"
    error_message = "rds.force_ssl must be on."
  }
  assert {
    condition     = module.rds.parameters["log_connections"] == "1"
    error_message = "Connection logging must be on."
  }
  assert {
    condition     = contains(module.rds.instance.enabled_cloudwatch_logs_exports, "postgresql")
    error_message = "PostgreSQL logs must be exported to CloudWatch Logs."
  }
}

run "protected_against_loss" {
  command = plan

  assert {
    condition     = module.rds.instance.deletion_protection == true && module.rds.instance.skip_final_snapshot == false
    error_message = "Deletion protection and a final snapshot are required."
  }
  assert {
    condition     = module.rds.instance.backup_retention_period >= 7
    error_message = "Automated backups must be kept at least 7 days."
  }
  assert {
    condition     = module.rds.instance.multi_az == true
    error_message = "Multi-AZ is the default."
  }
  assert {
    condition     = var.db_restore_snapshot_identifier == null
    error_message = "A normal deployment must not be created from a snapshot."
  }
  assert {
    condition     = module.rds.instance.monitoring_interval == 60
    error_message = "Enhanced Monitoring is on by default."
  }
  assert {
    condition     = module.rds.instance.allow_major_version_upgrade == false && module.rds.instance.apply_immediately == false
    error_message = "No unplanned major upgrades or immediate changes."
  }
}

run "database_roles_have_separate_iam_roles" {
  command = plan

  assert {
    condition     = toset(keys(module.iam.function_role_arns)) == toset(["collector-publisher", "backend", "db-migrator", "detection-worker", "opensearch-indexer", "opensearch-admin", "ai-worker", "report-worker", "health-worker"])
    error_message = "Unexpected set of function roles: every new role needs a deliberate change here."
  }
}

run "rejects_a_single_subnet" {
  command = plan
  variables {
    existing_private_subnet_ids = ["subnet-0123456789abcdef0"]
  }
  expect_failures = [output.database_address]
}

run "rejects_short_backup_retention" {
  command = plan
  variables {
    db_backup_retention_days = 1
  }
  expect_failures = [var.db_backup_retention_days]
}
