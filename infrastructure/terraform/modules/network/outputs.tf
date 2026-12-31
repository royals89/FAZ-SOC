output "vpc_id" {
  value = data.aws_vpc.this.id
}

output "vpc_cidr_block" {
  value = data.aws_vpc.this.cidr_block
}

output "private_subnets" {
  description = "Ordered list of { id, availability_zone } for the private subnets (existing first, then new sorted by key)."
  value       = local.private_subnets
}

output "host_security_group_id" {
  value = aws_security_group.host.id
}

output "endpoints_security_group_id" {
  value = aws_security_group.endpoints.id
}

output "collector_ingress_rules" {
  description = "Collector listener ingress rules, for policy tests."
  value       = values(aws_vpc_security_group_ingress_rule.collector_from_faz)
}

output "host_egress_rules" {
  description = "Host egress rules, for policy tests."
  value = [
    aws_vpc_security_group_egress_rule.https_vpc,
    aws_vpc_security_group_egress_rule.https_s3,
    aws_vpc_security_group_egress_rule.dns_udp,
    aws_vpc_security_group_egress_rule.dns_tcp,
  ]
}
