output "host_instance_id" {
  value = module.host.instance_id
}

output "host_private_ip" {
  description = "Collector listener address for the FortiAnalyzer log-forward entries."
  value       = module.host.private_ip
}

output "host_ami_id" {
  value = module.host.ami_id
}

output "host_security_group_id" {
  value = module.network.host_security_group_id
}

output "endpoints_security_group_id" {
  value = module.network.endpoints_security_group_id
}

output "private_subnets" {
  value = module.network.private_subnets
}

output "kms_key_arns" {
  value = module.kms.key_arns
}

output "ecr_repository_urls" {
  value = module.ecr.repository_urls
}

output "instance_role_arn" {
  value = module.iam.instance_role_arn
}

output "function_role_arns" {
  value = module.iam.function_role_arns
}

output "data_volume_ids" {
  value = module.ebs.volume_ids
}

# --- Milestone 3 ---------------------------------------------------------------
output "kinesis_stream_arn" {
  value = module.kinesis.stream_arn
}

output "firehose_delivery_stream_name" {
  value = module.firehose.delivery_stream_name
}

output "bucket_names" {
  value = module.s3.bucket_names
}

output "raw_archive_prefix" {
  value = module.firehose.prefix
}

output "athena_workgroup" {
  value = module.glue_athena.workgroup_name
}

output "glue_database" {
  value = module.glue_athena.database_name
}

output "interface_endpoint_dns" {
  description = "Use as SOC_KINESIS_ENDPOINT_URL (https://<name>) for the publisher when private DNS is off."
  value       = module.vpc_endpoints.interface_endpoint_dns
}

# --- Milestone 4 ---------------------------------------------------------------
output "database_address" {
  description = "SOC_DB_HOST for the backend."
  value       = module.rds.address

  precondition {
    condition     = length(module.network.private_subnets) >= 2
    error_message = "The database needs at least two private subnets (in different Availability Zones)."
  }
}

output "database_master_secret_arn" {
  description = "Break-glass master credentials (Secrets Manager, managed by RDS). Needed once to create the database roles."
  value       = module.rds.master_user_secret_arn
}

output "opensearch_endpoint" {
  description = "Set SOC_OPENSEARCH_ENDPOINT to https://<this value>."
  value       = module.opensearch.endpoint
}

output "opensearch_zone_count" {
  value = module.opensearch.zone_count
}

output "alert_topic_arns" {
  description = "SOC_ALERT_TOPIC_ARN (alerts) and SOC_ALERT_ESCALATION_TOPIC_ARN (escalation)."
  value       = module.sns.topic_arns
}

# --- Milestone 6 ---------------------------------------------------------------
output "ai_queue_url" {
  description = "SOC_AI_QUEUE_URL for the AI worker."
  value       = module.ai_queue.queue_url
}

output "ai_agent_role_arn" {
  description = "Execution role of the agent runtime. Add it to SOC_READER_ROLE_ARN (comma separated, after the backend role) when applying the OpenSearch access roles."
  value       = module.ai_runtime.role_arn
}

output "ai_runtime_arn" {
  description = "SOC_AI_RUNTIME_ARN for the AI worker. null until ai_runtime_image is set."
  value       = module.ai_runtime.runtime_arn
}

output "ai_runtime_endpoint_name" {
  description = "SOC_AI_RUNTIME_QUALIFIER for the AI worker."
  value       = module.ai_runtime.endpoint_name
}

# --- Milestone 8 ---------------------------------------------------------------
output "operations_topic_arn" {
  description = "Receives every CloudWatch alarm of the platform."
  value       = module.ops_sns.topic_arns["operations"]
}

output "report_bucket" {
  description = "SOC_REPORT_BUCKET for the report worker and the backend."
  value       = module.s3.bucket_names["reports"]
}

output "report_queue_url" {
  description = "SOC_REPORT_QUEUE_URL for the report worker."
  value       = module.report_queue.queue_url
}

output "alarm_names" {
  value = module.monitoring.alarm_names
}

output "dashboard_name" {
  value = module.monitoring.dashboard_name
}

output "monitored_resources_json" {
  description = "SOC_MONITORED_RESOURCES for the backend (Health page metrics)."
  value = jsonencode({
    kinesis_stream    = var.kinesis_stream_name
    firehose_stream   = local.firehose_name
    ai_queue          = "${local.name_prefix}-${local.ai_queue_name}"
    report_queue      = "${local.name_prefix}-${local.report_queue_name}"
    ec2_instance_id   = module.host.instance_id
    rds_instance_id   = "${local.name_prefix}-db"
    opensearch_domain = local.opensearch_domain_name
    aws_account_id    = local.account_id
  })
}
