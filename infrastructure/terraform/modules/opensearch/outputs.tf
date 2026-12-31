output "endpoint" {
  description = "VPC endpoint host name of the domain (no scheme)."
  value       = aws_opensearch_domain.this.endpoint
}

output "domain_arn" {
  value = local.domain_arn
}

output "security_group_id" {
  value = aws_security_group.domain.id
}

output "subnet_ids" {
  value = local.subnet_ids
}

output "zone_count" {
  value = length(local.azs)
}

output "domain" {
  description = "Full domain resource, for policy tests."
  value       = aws_opensearch_domain.this
  sensitive   = true
}

output "ingress_rule" {
  description = "Domain ingress rule, for policy tests."
  value       = aws_vpc_security_group_ingress_rule.from_host
}
