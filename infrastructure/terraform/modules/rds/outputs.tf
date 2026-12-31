output "address" {
  value = aws_db_instance.this.address
}

output "port" {
  value = aws_db_instance.this.port
}

output "database_name" {
  value = aws_db_instance.this.db_name
}

output "resource_id" {
  description = "DbiResourceId, used in rds-db:connect policies."
  value       = aws_db_instance.this.resource_id
}

output "master_user_secret_arn" {
  description = "Secrets Manager secret holding the break-glass master password (managed by RDS)."
  value       = try(aws_db_instance.this.master_user_secret[0].secret_arn, null)
}

output "security_group_id" {
  value = aws_security_group.db.id
}

output "instance" {
  description = "Full instance object, for policy tests."
  value       = aws_db_instance.this
  sensitive   = true
}

output "ingress_rules" {
  value = [aws_vpc_security_group_ingress_rule.from_host]
}

output "parameters" {
  value = { for p in aws_db_parameter_group.this.parameter : p.name => p.value }
}
