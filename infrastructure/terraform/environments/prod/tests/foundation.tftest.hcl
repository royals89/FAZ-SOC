# Offline plan-level tests. The AWS provider is mocked: no credentials are used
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

run "host_is_private_and_imdsv2_only" {
  command = plan

  assert {
    condition     = module.host.instance.associate_public_ip_address == false
    error_message = "The SOC host must not get a public IP."
  }
  assert {
    condition     = module.host.instance.metadata_options[0].http_tokens == "required"
    error_message = "IMDSv2 must be required."
  }
  assert {
    condition     = module.host.instance.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "IMDS hop limit must be 1."
  }
  assert {
    condition     = module.host.instance.root_block_device[0].encrypted == true
    error_message = "Root volume must be encrypted."
  }
  assert {
    condition     = module.host.instance.instance_type == "r7i.2xlarge"
    error_message = "Default instance type should be the r7i.2xlarge candidate."
  }
}

run "collector_listener_only_from_registered_faz" {
  command = plan

  assert {
    condition     = toset([for r in module.network.collector_ingress_rules : r.cidr_ipv4]) == toset(["10.10.1.10/32", "10.10.2.10/32"])
    error_message = "Collector ingress must be exactly the registered FAZ sources."
  }
  assert {
    condition     = alltrue([for r in module.network.collector_ingress_rules : r.from_port == 6514 && r.to_port == 6514 && r.ip_protocol == "tcp"])
    error_message = "Collector ingress must be the single agreed TCP port."
  }
  assert {
    condition     = alltrue([for r in module.network.host_egress_rules : r.cidr_ipv4 != "0.0.0.0/0"])
    error_message = "The host must have no 0.0.0.0/0 egress."
  }
}

run "data_volumes_encrypted_and_sized" {
  command = plan

  assert {
    condition     = alltrue([for v in module.ebs.volumes : v.encrypted])
    error_message = "All data volumes must be encrypted."
  }
  assert {
    condition     = module.ebs.volumes["spool"].size == 500
    error_message = "Spool volume should default to 500 GB."
  }
  assert {
    condition     = alltrue([for v in module.ebs.volumes : v.type == "gp3"])
    error_message = "Data volumes must be gp3."
  }
}

run "kms_rotation_and_ecr_hardening" {
  command = plan

  assert {
    condition     = alltrue([for k in module.kms.keys : k.enable_key_rotation])
    error_message = "Every KMS key must have rotation enabled."
  }
  assert {
    condition     = alltrue([for r in module.ecr.repositories : r.image_tag_mutability == "IMMUTABLE" && r.image_scanning_configuration[0].scan_on_push])
    error_message = "ECR repositories must be immutable with scan on push."
  }
}

run "rejects_open_collector_source" {
  command = plan
  variables {
    faz_source_cidrs = { any = "0.0.0.0/0" }
  }
  expect_failures = [var.faz_source_cidrs]
}

run "rejects_open_ui" {
  command = plan
  variables {
    ui_client_cidrs = ["0.0.0.0/0"]
  }
  expect_failures = [var.ui_client_cidrs]
}

run "rejects_other_region" {
  command = plan
  variables {
    aws_region = "us-east-1"
  }
  expect_failures = [var.aws_region]
}

run "rejects_privileged_collector_port" {
  command = plan
  variables {
    collector_port = 514
  }
  expect_failures = [var.collector_port]
}

run "rejects_empty_faz_list" {
  command = plan
  variables {
    faz_source_cidrs = {}
  }
  expect_failures = [var.faz_source_cidrs]
}
