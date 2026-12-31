output "interface_endpoint_ids" {
  value = { for k, v in aws_vpc_endpoint.interface : k => v.id }
}

output "interface_endpoint_dns" {
  description = "First (regional) DNS name of each interface endpoint. Used as the service endpoint URL when private DNS is off."
  value       = { for k, v in aws_vpc_endpoint.interface : k => try(v.dns_entry[0].dns_name, null) }
}

output "s3_gateway_endpoint_id" {
  value = try(aws_vpc_endpoint.s3_gateway[0].id, null)
}

output "interface_endpoints" {
  description = "Full objects, for policy tests."
  value       = aws_vpc_endpoint.interface
}
