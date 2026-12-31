# FAZ-SOC production environment — Milestone 1 foundation.
#
# CHANGE CONTROL: `terraform plan` only. Do not run `terraform apply` without
# explicit approval. Every resource here is new; existing networking is read
# through data sources and never modified.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  name_prefix = "soc-${var.environment}"
  account_id  = data.aws_caller_identity.current.account_id
  partition   = data.aws_partition.current.partition

  kinesis_stream_arn = "arn:${local.partition}:kinesis:${var.aws_region}:${local.account_id}:stream/${var.kinesis_stream_name}"

  # One unprivileged Linux user per container workload (UIDs 2001.. in this order).
  service_users = [
    "soc-collector", "soc-publisher", "soc-detect", "soc-api", "soc-ai",
    "soc-report", "soc-health", "soc-web", "soc-proxy",
  ]

  data_volumes = {
    spool = {
      size_gb     = var.spool_volume_gb
      mount_point = "/var/lib/soc/spool"
      owner       = "soc-collector"
      group       = "soc-spool"
      mode        = "2770"
    }
    appdata = {
      size_gb     = var.appdata_volume_gb
      mount_point = "/var/lib/soc/appdata"
      owner       = "root"
      group       = "root"
      mode        = "0750"
    }
  }

  host_subnet = module.network.private_subnets[var.host_subnet_index]
}

module "network" {
  source = "../../modules/network"

  name_prefix                 = local.name_prefix
  vpc_id                      = var.vpc_id
  existing_private_subnet_ids = var.existing_private_subnet_ids
  new_private_subnets         = var.new_private_subnets
  faz_source_cidrs            = var.faz_source_cidrs
  collector_port              = var.collector_port
  ui_client_cidrs             = var.ui_client_cidrs
}

module "kms" {
  source = "../../modules/kms"

  name_prefix = local.name_prefix
  keys = {
    data       = { description = "SOC data plane: Kinesis, S3, SQS, SNS" }
    ebs        = { description = "SOC EBS volumes (root, spool, application data)" }
    rds        = { description = "SOC RDS PostgreSQL" }
    opensearch = { description = "SOC OpenSearch domain" }
    secrets    = { description = "SOC Secrets Manager secrets" }
    ecr        = { description = "SOC container images" }
    logs = {
      description        = "SOC CloudWatch Logs"
      service_principals = ["logs.${var.aws_region}.amazonaws.com"]
    }
  }
}

module "ecr" {
  source = "../../modules/ecr"

  name_prefix  = local.name_prefix
  repositories = var.ecr_repositories
  kms_key_arn  = module.kms.key_arns["ecr"]
}

# Least-privilege policy for the Kinesis publisher. The collector receiver gets
# no AWS permissions at all, and neither has any S3 access: archive writes
# belong to the Firehose delivery role (Milestone 3).
data "aws_iam_policy_document" "collector_publisher" {
  statement {
    sid = "PublishToEventStream"
    actions = [
      "kinesis:PutRecords",
      "kinesis:PutRecord",
      "kinesis:DescribeStreamSummary",
      "kinesis:ListShards",
    ]
    resources = [local.kinesis_stream_arn]
  }

  statement {
    sid       = "EncryptForStream"
    actions   = ["kms:GenerateDataKey"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["kinesis.${var.aws_region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "CollectorMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/Collector"]
    }
  }
}

module "iam" {
  source = "../../modules/iam"

  name_prefix         = local.name_prefix
  ecr_repository_arns = values(module.ecr.repository_arns)
  log_group_prefix    = "/soc/${var.environment}"

  function_roles = {
    collector-publisher = {
      description = "Kinesis publisher: PutRecords to the SOC event stream only"
      policy_json = data.aws_iam_policy_document.collector_publisher.json
    }
  }
}

module "ebs" {
  source = "../../modules/ebs"

  name_prefix       = local.name_prefix
  availability_zone = local.host_subnet.availability_zone
  kms_key_arn       = module.kms.key_arns["ebs"]
  volumes = { for k, v in local.data_volumes : k => {
    size_gb     = v.size_gb
    mount_point = v.mount_point
  } }
}

module "host" {
  source = "../../modules/ec2"

  name                  = "${local.name_prefix}-host"
  instance_type         = var.instance_type
  ami_id                = var.ami_id
  subnet_id             = local.host_subnet.id
  security_group_ids    = [module.network.host_security_group_id]
  instance_profile_name = module.iam.instance_profile_name
  ebs_kms_key_arn       = module.kms.key_arns["ebs"]
  root_volume_gb        = var.root_volume_gb
  data_volume_ids       = module.ebs.volume_ids

  user_data = templatefile("${path.module}/../../../../deployment/cloud-init/host-bootstrap.sh.tftpl", {
    environment        = var.environment
    region             = var.aws_region
    collector_port     = var.collector_port
    service_users      = join(" ", local.service_users)
    docker_daemon_json = trimspace(file("${path.module}/../../../../deployment/docker/daemon.json"))
    mounts = { for k, v in local.data_volumes : k => {
      volume_id   = module.ebs.volume_ids[k]
      mount_point = v.mount_point
      owner       = v.owner
      group       = v.group
      mode        = v.mode
    } }
  })

  # Single shared host = single point of failure (POC). See docs/milestone-0/06_Architecture.md.
  tags = { Role = "collector+application", Criticality = "poc-single-point-of-failure" }
}
