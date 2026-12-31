variable "name_prefix" {
  type = string
}

variable "vpc_id" {
  description = "Existing VPC that is (or will be made) routable from the FortiAnalyzer networks over the existing Direct Connect. This module never creates or changes a VPC, gateway, TGW attachment or route."
  type        = string
  validation {
    condition     = can(regex("^vpc-[0-9a-f]{8,17}$", var.vpc_id))
    error_message = "vpc_id must be an existing VPC ID (vpc-...)."
  }
}

variable "existing_private_subnet_ids" {
  description = "Existing private subnets to reuse. Leave empty when new_private_subnets is used."
  type        = list(string)
  default     = []
}

variable "new_private_subnets" {
  description = "Optional new private subnets inside the existing VPC. Each one is associated with an EXISTING route table; no routes are added or changed."
  type = map(object({
    cidr_block        = string
    availability_zone = string
    route_table_id    = string
  }))
  default = {}
}

variable "faz_source_cidrs" {
  description = "Forwarding source addresses of each FortiAnalyzer, keyed by a FAZ identifier. Host routes (/32) are expected."
  type        = map(string)
  validation {
    condition     = alltrue([for c in values(var.faz_source_cidrs) : can(cidrhost(c, 0)) && tonumber(split("/", c)[1]) >= 24])
    error_message = "Each FAZ source must be a valid CIDR no wider than /24. 0.0.0.0/0 is never allowed on the collector listener."
  }
}

variable "collector_port" {
  description = "TCP port of the collector syslog listener. No default: the FAZ forwarding port must be agreed with the FAZ owner."
  type        = number
  validation {
    condition     = var.collector_port >= 1024 && var.collector_port <= 65535
    error_message = "collector_port must be an unprivileged port (1024-65535) because the collector container runs as non-root."
  }
}

variable "ui_client_cidrs" {
  description = "Corporate CIDRs allowed to reach the SOC UI on HTTPS. Used until the internal ALB module replaces direct access."
  type        = list(string)
  default     = []
  validation {
    condition     = !contains(var.ui_client_cidrs, "0.0.0.0/0")
    error_message = "The SOC UI must not be reachable from 0.0.0.0/0."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
