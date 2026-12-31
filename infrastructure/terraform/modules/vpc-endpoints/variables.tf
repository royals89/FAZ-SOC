variable "name_prefix" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  description = "Subnets that get an endpoint network interface (one per Availability Zone, billed per interface-hour)."
  type        = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "interface_services" {
  description = "Service short names, e.g. kinesis-streams, sts, logs, monitoring. Leave out any service that already has an endpoint in this VPC."
  type        = set(string)
  default     = []
}

variable "private_dns_enabled" {
  description = "If true, the standard AWS hostnames resolve to these endpoints for the whole VPC. Fails if another endpoint for the same service already has private DNS."
  type        = bool
  default     = false
}

variable "s3_gateway_route_table_ids" {
  description = "Route tables that get an S3 gateway endpoint route. Empty = no gateway endpoint."
  type        = list(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
