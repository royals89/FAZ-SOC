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
