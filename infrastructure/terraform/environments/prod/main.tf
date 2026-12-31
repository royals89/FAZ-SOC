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
    "soc-report", "soc-health", "soc-web", "soc-proxy", "soc-indexer",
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
    # Separate key: CloudWatch alarms must be able to use it, and they have no business with the data key.
    ops = {
      description        = "SOC operations alarm topic"
      service_principals = ["cloudwatch.amazonaws.com"]
    }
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

# Database logins use short-lived IAM tokens, one PostgreSQL role per function:
#   soc_api       run-time application role (data access only, see database/roles.sql)
#   soc_migrator  schema owner, used only while running migrations
#   soc_worker    detection worker: detections, incidents, checkpoints (no users, sessions or configuration)
#   soc_indexer   OpenSearch indexer: its checkpoints and dead letters only
data "aws_iam_policy_document" "db_connect" {
  for_each = {
    backend       = "soc_api", db-migrator = "soc_migrator", worker = "soc_worker", indexer = "soc_indexer",
    ai-worker     = "soc_ai", ai-agent = "soc_ai_reader",
    report-worker = "soc_report", health-worker = "soc_health",
  }

  statement {
    sid       = "ConnectAsOneDatabaseUser"
    actions   = ["rds-db:connect"]
    resources = ["arn:${local.partition}:rds-db:${var.aws_region}:${local.account_id}:dbuser:${module.rds.resource_id}/${each.value}"]
  }
}

# --- Milestone 5: stream workers, event search, alert topics ----------------------------------
locals {
  opensearch_domain_name = "${local.name_prefix}-events"
  opensearch_domain_arn  = "arn:${local.partition}:es:${var.aws_region}:${local.account_id}:domain/${local.opensearch_domain_name}"
  sns_topic_arns = {
    for k in ["alerts", "escalation"] : k => "arn:${local.partition}:sns:${var.aws_region}:${local.account_id}:${local.name_prefix}-${k}"
  }
}

data "aws_iam_policy_document" "stream_reader" {
  statement {
    sid = "ReadEventStream"
    actions = [
      "kinesis:GetRecords",
      "kinesis:GetShardIterator",
      "kinesis:ListShards",
      "kinesis:DescribeStreamSummary",
    ]
    resources = [local.kinesis_stream_arn]
  }

  statement {
    sid       = "DecryptStream"
    actions   = ["kms:Decrypt"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["kinesis.${var.aws_region}.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "detection_worker" {
  source_policy_documents = [
    data.aws_iam_policy_document.stream_reader.json,
    data.aws_iam_policy_document.db_connect["worker"].json,
  ]

  statement {
    sid       = "PublishAlerts"
    actions   = ["sns:Publish"]
    resources = values(local.sns_topic_arns)
  }

  statement {
    sid       = "EncryptAlerts"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sns.${var.aws_region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "DetectionMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/Detection"]
    }
  }
}

data "aws_iam_policy_document" "opensearch_indexer" {
  source_policy_documents = [
    data.aws_iam_policy_document.stream_reader.json,
    data.aws_iam_policy_document.db_connect["indexer"].json,
  ]

  statement {
    sid       = "BulkIndex"
    actions   = ["es:ESHttpPost"]
    resources = ["${local.opensearch_domain_arn}/_bulk"]
  }

  statement {
    sid       = "CheckIndexTemplate"
    actions   = ["es:ESHttpGet"]
    resources = ["${local.opensearch_domain_arn}/_index_template/soc-events"]
  }

  statement {
    sid       = "IndexerMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/Indexer"]
    }
  }
}

data "aws_iam_policy_document" "backend" {
  source_policy_documents = [data.aws_iam_policy_document.db_connect["backend"].json]

  statement {
    sid       = "SearchEvents"
    actions   = ["es:ESHttpPost"]
    resources = ["${local.opensearch_domain_arn}/soc-events-*/_search"]
  }

  statement {
    sid       = "DownloadReports"
    actions   = ["s3:GetObject"]
    resources = ["${local.reports_bucket_arn}/reports/*"]
  }

  statement {
    sid       = "DecryptReports"
    actions   = ["kms:Decrypt"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.aws_region}.amazonaws.com"]
    }
  }

  # CloudWatch has no resource-level permissions for reading metrics.
  statement {
    sid       = "ReadMetricsForHealthPage"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }
}

data "aws_iam_policy_document" "opensearch_admin" {
  statement {
    sid       = "AdministerSearchDomainOverHttp"
    actions   = ["es:ESHttp*"]
    resources = ["${local.opensearch_domain_arn}/*"]
  }
}

# --- Milestone 8: reports and monitoring ------------------------------------------------------
locals {
  reports_bucket_name = "${local.name_prefix}-reports-${local.account_id}"
  reports_bucket_arn  = "arn:${local.partition}:s3:::${local.reports_bucket_name}"
  report_queue_name   = "report-ticks"
  report_queue_arn    = "arn:${local.partition}:sqs:${var.aws_region}:${local.account_id}:${local.name_prefix}-${local.report_queue_name}"
  firehose_name       = "${local.name_prefix}-raw-archive"
}

data "aws_iam_policy_document" "report_worker" {
  source_policy_documents = [data.aws_iam_policy_document.db_connect["report-worker"].json]

  statement {
    sid       = "StoreReports"
    actions   = ["s3:PutObject", "s3:GetObject"]
    resources = ["${local.reports_bucket_arn}/reports/*"]
  }

  statement {
    sid       = "EncryptReports"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.aws_region}.amazonaws.com", "sqs.${var.aws_region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "SchedulerTicks"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
    resources = [local.report_queue_arn]
  }

  # Aggregations only; the worker copies daily counts, never events.
  statement {
    sid       = "DailyEventStatistics"
    actions   = ["es:ESHttpPost"]
    resources = ["${local.opensearch_domain_arn}/soc-events-*/_search"]
  }

  statement {
    sid       = "ArchiveDeliveryFigures"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }

  statement {
    sid       = "ReportMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/Reports"]
    }
  }
}

data "aws_iam_policy_document" "health_worker" {
  source_policy_documents = [data.aws_iam_policy_document.db_connect["health-worker"].json]

  statement {
    sid       = "PlatformMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/Platform"]
    }
  }
}

# --- Milestone 6: AI investigation ------------------------------------------------------------
locals {
  ai_queue_name      = "ai-investigations"
  ai_queue_arns      = [for n in [local.ai_queue_name, "${local.ai_queue_name}-dlq"] : "arn:${local.partition}:sqs:${var.aws_region}:${local.account_id}:${local.name_prefix}-${n}"]
  ai_runtime_name    = "soc_${var.environment}_investigator"
  ai_runtime_arn_any = "arn:${local.partition}:bedrock-agentcore:${var.aws_region}:${local.account_id}:runtime/${local.ai_runtime_name}-*"
  # A message stays hidden for longer than one investigation can take (worker: timeout + 120 s).
  ai_queue_visibility_seconds = var.ai_invoke_timeout_seconds + 180
}

# The queue worker starts investigations and stores results. It cannot call a model, read events
# or read the archive: that is the agent runtime's role, below.
data "aws_iam_policy_document" "ai_worker" {
  source_policy_documents = [data.aws_iam_policy_document.db_connect["ai-worker"].json]

  statement {
    sid       = "InvestigationQueue"
    actions   = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility", "sqs:GetQueueAttributes"]
    resources = [local.ai_queue_arns[0]]
  }

  statement {
    sid       = "QueueEncryption"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["sqs.${var.aws_region}.amazonaws.com"]
    }
  }

  statement {
    sid       = "InvokeInvestigationAgent"
    actions   = ["bedrock-agentcore:InvokeAgentRuntime"]
    resources = [local.ai_runtime_arn_any]
  }

  statement {
    sid       = "AiMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SOC/AI"]
    }
  }
}

# Everything the agent can do in AWS. Read-only evidence access plus model invocation; no write to
# any SOC data store, no SNS, no SQS, no Kinesis, no IAM, no EC2, no SSM.
data "aws_iam_policy_document" "ai_agent" {
  source_policy_documents = [data.aws_iam_policy_document.db_connect["ai-agent"].json]

  dynamic "statement" {
    for_each = length(var.ai_model_resource_arns) > 0 ? [1] : []
    content {
      sid       = "InvokeApprovedModelsOnly"
      actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
      resources = var.ai_model_resource_arns
    }
  }

  dynamic "statement" {
    for_each = var.ai_guardrail_arn == null ? [] : [1]
    content {
      sid       = "ApplyGuardrail"
      actions   = ["bedrock:ApplyGuardrail"]
      resources = [var.ai_guardrail_arn]
    }
  }

  statement {
    sid       = "SearchEvents"
    actions   = ["es:ESHttpPost"]
    resources = ["${local.opensearch_domain_arn}/soc-events-*/_search"]
  }

  statement {
    sid       = "ArchiveQueries"
    actions   = ["athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:StopQueryExecution"]
    resources = ["arn:${local.partition}:athena:${var.aws_region}:${local.account_id}:workgroup/${local.name_prefix}"]
  }

  statement {
    sid     = "ArchiveCatalog"
    actions = ["glue:GetDatabase", "glue:GetTable", "glue:GetPartitions"]
    resources = [
      "arn:${local.partition}:glue:${var.aws_region}:${local.account_id}:catalog",
      "arn:${local.partition}:glue:${var.aws_region}:${local.account_id}:database/soc_${var.environment}",
      "arn:${local.partition}:glue:${var.aws_region}:${local.account_id}:table/soc_${var.environment}/raw_events",
    ]
  }

  statement {
    sid       = "ReadRawArchive"
    actions   = ["s3:GetObject"]
    resources = ["arn:${local.partition}:s3:::${local.bucket_names.raw}/${local.raw_prefix_root}*"]
  }

  statement {
    sid       = "ListArchiveBuckets"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = ["arn:${local.partition}:s3:::${local.bucket_names.raw}", "arn:${local.partition}:s3:::${local.bucket_names.athena_results}"]
  }

  statement {
    sid       = "AthenaResults"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"]
    resources = ["arn:${local.partition}:s3:::${local.bucket_names.athena_results}/*"]
  }

  statement {
    sid       = "ArchiveEncryption"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [module.kms.key_arns["data"]]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.aws_region}.amazonaws.com"]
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
    backend = {
      description = "Backend API: PostgreSQL as soc_api, search requests to the event indices"
      policy_json = data.aws_iam_policy_document.backend.json
    }
    detection-worker = {
      description = "Detection engine: read the event stream, PostgreSQL as soc_worker, publish alerts"
      policy_json = data.aws_iam_policy_document.detection_worker.json
    }
    opensearch-indexer = {
      description = "Indexer: read the event stream, bulk-index into OpenSearch, PostgreSQL as soc_indexer"
      policy_json = data.aws_iam_policy_document.opensearch_indexer.json
    }
    opensearch-admin = {
      description = "OpenSearch set-up only: index template, lifecycle policy, access roles"
      policy_json = data.aws_iam_policy_document.opensearch_admin.json
    }
    db-migrator = {
      description = "Schema migrations: connect to PostgreSQL as soc_migrator only"
      policy_json = data.aws_iam_policy_document.db_connect["db-migrator"].json
    }
    ai-worker = {
      description = "AI queue worker: investigation queue, invoke the agent runtime, PostgreSQL as soc_ai"
      policy_json = data.aws_iam_policy_document.ai_worker.json
    }
    report-worker = {
      description = "Report worker: write report files, read scheduler ticks, daily event counts, PostgreSQL as soc_report"
      policy_json = data.aws_iam_policy_document.report_worker.json
    }
    health-worker = {
      description = "Health worker: publish platform gauges to one CloudWatch namespace, PostgreSQL as soc_health"
      policy_json = data.aws_iam_policy_document.health_worker.json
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

# =============================================================================
# Milestone 3 — streaming and archive
#   collector publisher -> Kinesis stream -> Firehose -> S3 raw archive (90 days)
#   Glue table + Athena workgroup for bounded queries over the archive
# =============================================================================

locals {
  raw_prefix_root = "raw/source=fortianalyzer/"

  bucket_names = {
    raw            = "${local.name_prefix}-raw-archive-${local.account_id}"
    athena_results = "${local.name_prefix}-athena-results-${local.account_id}"
    access_logs    = "${local.name_prefix}-s3-access-logs-${local.account_id}"
  }
}

module "kinesis" {
  source = "../../modules/kinesis"

  stream_name         = var.kinesis_stream_name
  kms_key_arn         = module.kms.key_arns["data"]
  stream_mode         = var.kinesis_stream_mode
  shard_count         = var.kinesis_shard_count
  retention_hours     = var.kinesis_retention_hours
  shard_level_metrics = var.kinesis_shard_level_metrics
}

module "s3" {
  source = "../../modules/s3"

  access_log_bucket_key = "access_logs"

  buckets = {
    raw = {
      name                          = local.bucket_names.raw
      kms_key_arn                   = module.kms.key_arns["data"]
      versioning                    = true
      expire_days                   = var.raw_archive_retention_days
      noncurrent_expire_days        = 7
      ia_transition_days            = var.raw_archive_ia_transition_days
      deny_object_delete            = true
      delete_allowed_principal_arns = var.archive_delete_allowed_principal_arns
    }
    athena_results = {
      name        = local.bucket_names.athena_results
      kms_key_arn = module.kms.key_arns["data"]
      expire_days = 30
    }
    # Generated reports. Versioned; kept for var.report_retention_days.
    reports = {
      name                   = local.reports_bucket_name
      kms_key_arn            = module.kms.key_arns["data"]
      versioning             = true
      expire_days            = var.report_retention_days
      noncurrent_expire_days = 30
    }
    # SSE-S3: written by the S3 log delivery service. Contains request metadata, not log content.
    access_logs = {
      name        = local.bucket_names.access_logs
      expire_days = var.access_log_retention_days
    }
  }
}

module "firehose" {
  source = "../../modules/firehose"

  name                       = local.firehose_name
  kinesis_stream_arn         = module.kinesis.stream_arn
  stream_kms_key_arn         = module.kms.key_arns["data"]
  bucket_arn                 = module.s3.bucket_arns["raw"]
  bucket_kms_key_arn         = module.kms.key_arns["data"]
  logs_kms_key_arn           = module.kms.key_arns["logs"]
  prefix_root                = local.raw_prefix_root
  buffering_size_mb          = var.firehose_buffering_size_mb
  buffering_interval_seconds = var.firehose_buffering_interval_seconds
}

module "glue_athena" {
  source = "../../modules/glue-athena"

  database_name  = "soc_${var.environment}"
  workgroup_name = local.name_prefix
  # Names (not module.s3 outputs) so the table location is known at plan time and can be tested.
  raw_bucket_name                = local.bucket_names.raw
  raw_prefix_root                = local.raw_prefix_root
  results_bucket_name            = local.bucket_names.athena_results
  results_kms_key_arn            = module.kms.key_arns["data"]
  bytes_scanned_cutoff_per_query = var.athena_bytes_scanned_cutoff_per_query

  depends_on = [module.s3]
}

# Creates nothing by default. See the change-control notes in the module and
# docs/milestone-3/Milestone_3_Report.md before setting any of these variables.
module "vpc_endpoints" {
  source = "../../modules/vpc-endpoints"

  name_prefix                = local.name_prefix
  vpc_id                     = var.vpc_id
  subnet_ids                 = [for s in module.network.private_subnets : s.id]
  security_group_ids         = [module.network.endpoints_security_group_id]
  interface_services         = var.interface_endpoint_services
  private_dns_enabled        = var.endpoint_private_dns_enabled
  s3_gateway_route_table_ids = var.s3_gateway_route_table_ids
}

# --- Milestone 4: application database -------------------------------------------------------
module "rds" {
  source = "../../modules/rds"

  name_prefix              = local.name_prefix
  vpc_id                   = module.network.vpc_id
  subnet_ids               = module.network.private_subnets[*].id
  client_security_group_id = module.network.host_security_group_id
  kms_key_arn              = module.kms.key_arns["rds"]

  engine_version        = var.db_engine_version
  instance_class        = var.db_instance_class
  allocated_storage_gb  = var.db_allocated_storage_gb
  multi_az              = var.db_multi_az
  backup_retention_days = var.db_backup_retention_days

  restore_snapshot_identifier  = var.db_restore_snapshot_identifier
  enhanced_monitoring_interval = var.db_enhanced_monitoring_interval
}

# --- Milestone 5: event search and alert topics ----------------------------------------------
module "opensearch" {
  source = "../../modules/opensearch"

  name_prefix              = local.name_prefix
  domain_name              = local.opensearch_domain_name
  engine_version           = var.opensearch_engine_version
  vpc_id                   = module.network.vpc_id
  subnets                  = module.network.private_subnets
  client_security_group_id = module.network.host_security_group_id
  kms_key_arn              = module.kms.key_arns["opensearch"]
  logs_kms_key_arn         = module.kms.key_arns["logs"]
  log_group_prefix         = "/soc/${var.environment}"

  master_role_arn = module.iam.function_role_arns["opensearch-admin"]
  client_role_arns = [
    module.iam.function_role_arns["opensearch-indexer"],
    module.iam.function_role_arns["backend"],
    module.iam.function_role_arns["report-worker"],
    module.ai_runtime.role_arn,
  ]

  data_instance_type         = var.opensearch_data_instance_type
  data_instance_count        = var.opensearch_data_instance_count
  dedicated_master_type      = var.opensearch_master_instance_type
  dedicated_master_count     = var.opensearch_master_instance_count
  volume_size_gb             = var.opensearch_volume_size_gb
  create_service_linked_role = var.opensearch_create_service_linked_role
}

module "sns" {
  source = "../../modules/sns"

  name_prefix         = local.name_prefix
  kms_key_arn         = module.kms.key_arns["data"]
  publisher_role_arns = [module.iam.function_role_arns["detection-worker"]]

  topics = {
    alerts     = { display_name = "SOC alerts", subscriptions = var.alert_subscriptions }
    escalation = { display_name = "SOC escalation", subscriptions = var.escalation_subscriptions }
  }
}

# --- Milestone 6: AI investigation queue and agent runtime ------------------------------------
module "ai_queue" {
  source = "../../modules/sqs"

  name_prefix                = local.name_prefix
  name                       = local.ai_queue_name
  kms_key_arn                = module.kms.key_arns["data"]
  visibility_timeout_seconds = local.ai_queue_visibility_seconds
  max_receive_count          = 5
  alarm_topic_arns           = concat(var.ai_alarm_topic_arns, [module.ops_sns.topic_arns["operations"]])
}

# The execution role and security group are always created (no running cost). The runtime itself
# is created only when var.ai_runtime_image is set, after the model has been chosen and approved.
module "ai_runtime" {
  source = "../../modules/ai-runtime"

  name_prefix        = local.name_prefix
  runtime_name       = local.ai_runtime_name
  container_uri      = var.ai_runtime_image
  policy_json        = data.aws_iam_policy_document.ai_agent.json
  ecr_repository_arn = module.ecr.repository_arns["ai-agent"]

  vpc_id                       = module.network.vpc_id
  vpc_cidr_block               = module.network.vpc_cidr_block
  subnet_ids                   = module.network.private_subnets[*].id
  db_security_group_id         = module.rds.security_group_id
  opensearch_security_group_id = module.opensearch.security_group_id
  endpoints_security_group_id  = module.network.endpoints_security_group_id

  environment_variables = merge({
    AWS_REGION              = var.aws_region
    SOC_AI_MODEL_ID         = var.ai_model_id == null ? "" : var.ai_model_id
    SOC_AI_MODEL_REGION     = coalesce(var.ai_model_region, var.aws_region)
    SOC_AI_TIMEOUT_SECONDS  = tostring(var.ai_invoke_timeout_seconds - 30)
    SOC_DB_HOST             = module.rds.address
    SOC_DB_NAME             = module.rds.database_name
    SOC_DB_USER             = "soc_ai_reader"
    SOC_DB_AUTH             = "iam"
    SOC_OPENSEARCH_ENDPOINT = "https://${module.opensearch.endpoint}"
    SOC_OPENSEARCH_AUTH     = "sigv4"
    SOC_ATHENA_DATABASE     = module.glue_athena.database_name
    SOC_ATHENA_WORKGROUP    = module.glue_athena.workgroup_name
    }, var.ai_guardrail_id == null ? {} : {
    SOC_AI_GUARDRAIL_ID      = var.ai_guardrail_id
    SOC_AI_GUARDRAIL_VERSION = var.ai_guardrail_version
  }, var.ai_runtime_extra_environment)
}

# --- Milestone 8: reports and monitoring ------------------------------------------------------
# Operational alarms go to their own topic: the people who fix a full disk are not necessarily the
# analysts who receive incident alerts.
module "ops_sns" {
  source = "../../modules/sns"

  name_prefix                  = local.name_prefix
  kms_key_arn                  = module.kms.key_arns["ops"]
  publisher_service_principals = ["cloudwatch.amazonaws.com"]

  topics = {
    operations = { display_name = "SOC platform operations", subscriptions = var.operations_subscriptions }
  }
}

module "report_queue" {
  source = "../../modules/sqs"

  name_prefix                = local.name_prefix
  name                       = local.report_queue_name
  kms_key_arn                = module.kms.key_arns["data"]
  visibility_timeout_seconds = 120
  message_retention_seconds  = 3600 # a tick older than an hour has been superseded many times
  max_receive_count          = 5
  backlog_age_alarm_seconds  = 1200
  alarm_topic_arns           = [module.ops_sns.topic_arns["operations"]]
}

module "report_scheduler" {
  source = "../../modules/report-scheduler"

  name_prefix       = local.name_prefix
  queue_arn         = module.report_queue.queue_arn
  queue_kms_key_arn = module.kms.key_arns["data"]
  interval_minutes  = var.report_tick_minutes
  enabled           = var.report_scheduler_enabled
}

module "monitoring" {
  source = "../../modules/monitoring"

  name_prefix      = local.name_prefix
  aws_region       = var.aws_region
  alarm_topic_arns = [module.ops_sns.topic_arns["operations"]]

  resources = {
    ec2_instance_id   = module.host.instance_id
    kinesis_stream    = var.kinesis_stream_name
    firehose_stream   = local.firehose_name
    rds_instance_id   = "${local.name_prefix}-db"
    opensearch_domain = local.opensearch_domain_name
    aws_account_id    = local.account_id
    ai_queue          = "${local.name_prefix}-${local.ai_queue_name}"
  }

  thresholds = merge({
    # Alarm when less than 15 % of the allocated database storage, or 20 % of one search node's volume, is free.
    rds_free_storage_bytes     = floor(var.db_allocated_storage_gb * 1073741824 * 0.15)
    opensearch_free_storage_mb = floor(var.opensearch_volume_size_gb * 1024 * 0.20)
  }, var.alarm_threshold_overrides)
}

# A cost budget is a billing resource: it is created only when a limit has been approved and set.
resource "aws_budgets_budget" "monthly" {
  count = var.monthly_budget_limit_usd == null ? 0 : 1

  name         = "${local.name_prefix}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "cost_filter" {
    for_each = var.budget_cost_filter_tag == null ? [] : [var.budget_cost_filter_tag]
    content {
      name   = "TagKeyValue"
      values = ["user:${cost_filter.value.key}$${cost_filter.value.value}"]
    }
  }

  dynamic "notification" {
    for_each = length(var.budget_notification_emails) > 0 ? [[80, "ACTUAL"], [100, "ACTUAL"], [100, "FORECASTED"]] : []
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value[0]
      threshold_type             = "PERCENTAGE"
      notification_type          = notification.value[1]
      subscriber_email_addresses = var.budget_notification_emails
    }
  }
}
