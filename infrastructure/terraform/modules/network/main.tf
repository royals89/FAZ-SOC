# Network INTEGRATION module.
# Reads an existing VPC and adds only: optional private subnets (associated with
# existing route tables) and security groups. It does not create or modify VPCs,
# internet/NAT gateways, Transit Gateway attachments, Direct Connect or routes.

data "aws_vpc" "this" {
  id = var.vpc_id
}

data "aws_subnet" "existing" {
  for_each = toset(var.existing_private_subnet_ids)
  id       = each.value
}

data "aws_prefix_list" "s3" {
  name = "com.amazonaws.${data.aws_region.current.region}.s3"
}

data "aws_region" "current" {}

resource "aws_subnet" "private" {
  for_each = var.new_private_subnets

  vpc_id                  = data.aws_vpc.this.id
  cidr_block              = each.value.cidr_block
  availability_zone       = each.value.availability_zone
  map_public_ip_on_launch = false

  tags = merge(var.tags, { Name = "${var.name_prefix}-private-${each.key}", Tier = "private" })
}

resource "aws_route_table_association" "private" {
  for_each = var.new_private_subnets

  subnet_id      = aws_subnet.private[each.key].id
  route_table_id = each.value.route_table_id
}

locals {
  # Ordered list so callers can pick a subnet by index even when IDs are not yet known.
  private_subnets = concat(
    [for id in var.existing_private_subnet_ids : {
      id                = id
      availability_zone = data.aws_subnet.existing[id].availability_zone
    }],
    [for k in sort(keys(var.new_private_subnets)) : {
      id                = aws_subnet.private[k].id
      availability_zone = var.new_private_subnets[k].availability_zone
    }],
  )
}

# --- Security group for the shared SOC host (collector + application) --------
resource "aws_security_group" "host" {
  name        = "${var.name_prefix}-host"
  description = "SOC shared host: collector listener from FortiAnalyzer, UI from corporate ranges"
  vpc_id      = data.aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-host" })

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "collector_from_faz" {
  for_each = var.faz_source_cidrs

  security_group_id = aws_security_group.host.id
  description       = "Syslog from FortiAnalyzer ${each.key}"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = var.collector_port
  to_port           = var.collector_port
  tags              = merge(var.tags, { Name = "${var.name_prefix}-faz-${each.key}" })
}

resource "aws_vpc_security_group_ingress_rule" "ui_https" {
  for_each = toset(var.ui_client_cidrs)

  security_group_id = aws_security_group.host.id
  description       = "SOC UI HTTPS from corporate range"
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# Egress: HTTPS inside the VPC (interface endpoints, later OpenSearch/ALB) and
# to S3 through the gateway endpoint prefix list. No 0.0.0.0/0 egress.
resource "aws_vpc_security_group_egress_rule" "https_vpc" {
  security_group_id = aws_security_group.host.id
  description       = "HTTPS to VPC endpoints and VPC-internal services"
  cidr_ipv4         = data.aws_vpc.this.cidr_block
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "https_s3" {
  security_group_id = aws_security_group.host.id
  description       = "HTTPS to S3 via gateway endpoint"
  prefix_list_id    = data.aws_prefix_list.s3.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "dns_udp" {
  security_group_id = aws_security_group.host.id
  description       = "DNS to the VPC resolver"
  cidr_ipv4         = data.aws_vpc.this.cidr_block
  ip_protocol       = "udp"
  from_port         = 53
  to_port           = 53
}

resource "aws_vpc_security_group_egress_rule" "dns_tcp" {
  security_group_id = aws_security_group.host.id
  description       = "DNS (TCP) to the VPC resolver"
  cidr_ipv4         = data.aws_vpc.this.cidr_block
  ip_protocol       = "tcp"
  from_port         = 53
  to_port           = 53
}

# --- Security group for interface VPC endpoints (endpoints added in a later module)
resource "aws_security_group" "endpoints" {
  name        = "${var.name_prefix}-vpce"
  description = "Interface VPC endpoints: HTTPS from the SOC host only"
  vpc_id      = data.aws_vpc.this.id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-vpce" })
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_from_host" {
  security_group_id            = aws_security_group.endpoints.id
  description                  = "HTTPS from SOC host"
  referenced_security_group_id = aws_security_group.host.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}
