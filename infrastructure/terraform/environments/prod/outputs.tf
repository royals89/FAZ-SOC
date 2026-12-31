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
