# VPC endpoints for the private SOC host.
#
# CHANGE CONTROL
# - Nothing is created unless listed in the variables (defaults are empty).
# - private_dns_enabled defaults to FALSE: turning it on changes how EVERY
#   workload in the VPC resolves that AWS service, which is a change to existing
#   production networking and needs its own approval.
# - A gateway endpoint adds routes to the listed route tables. That also changes
#   existing networking; route_table_ids defaults to empty.

data "aws_region" "current" {}

resource "aws_vpc_endpoint" "interface" {
  for_each = var.interface_services

  vpc_id              = var.vpc_id
  service_name        = "com.amazonaws.${data.aws_region.current.region}.${each.value}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = var.subnet_ids
  security_group_ids  = var.security_group_ids
  private_dns_enabled = var.private_dns_enabled

  tags = merge(var.tags, { Name = "${var.name_prefix}-${each.value}" })
}

resource "aws_vpc_endpoint" "s3_gateway" {
  count = length(var.s3_gateway_route_table_ids) > 0 ? 1 : 0

  vpc_id            = var.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = var.s3_gateway_route_table_ids

  tags = merge(var.tags, { Name = "${var.name_prefix}-s3" })
}
