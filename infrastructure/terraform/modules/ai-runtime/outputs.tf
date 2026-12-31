output "role_arn" {
  value = aws_iam_role.agent.arn
}

output "security_group_id" {
  value = aws_security_group.agent.id
}

output "runtime_arn" {
  description = "null until a container image is supplied."
  value       = one(aws_bedrockagentcore_agent_runtime.this[*].agent_runtime_arn)
}

output "endpoint_name" {
  value = one(aws_bedrockagentcore_agent_runtime_endpoint.this[*].name)
}

output "runtime" {
  description = "Planned settings, for tests."
  value = one([for r in aws_bedrockagentcore_agent_runtime.this : {
    name         = r.agent_runtime_name
    network_mode = r.network_configuration[0].network_mode
    subnets      = r.network_configuration[0].network_mode_config[0].subnets
    protocol     = r.protocol_configuration[0].server_protocol
    image        = r.agent_runtime_artifact[0].container_configuration[0].container_uri
    environment  = r.environment_variables
  }])
}

output "egress_rules" {
  value = {
    db        = { to = aws_vpc_security_group_egress_rule.db.referenced_security_group_id, port = aws_vpc_security_group_egress_rule.db.from_port }
    https_vpc = { to = aws_vpc_security_group_egress_rule.https_vpc.cidr_ipv4, port = aws_vpc_security_group_egress_rule.https_vpc.from_port }
  }
}
