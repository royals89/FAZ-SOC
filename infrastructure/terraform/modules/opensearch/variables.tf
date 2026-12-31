variable "name_prefix" {
  type = string
}

variable "domain_name" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,27}$", var.domain_name))
    error_message = "domain_name must be 3-28 characters: lowercase letters, digits and hyphens, starting with a letter."
  }
}

variable "engine_version" {
  description = "e.g. OpenSearch_2.19. Confirm what the region offers with `aws opensearch list-versions`."
  type        = string
  validation {
    condition     = can(regex("^OpenSearch_[0-9]+\\.[0-9]+$", var.engine_version))
    error_message = "engine_version must look like OpenSearch_<major>.<minor>."
  }
}

variable "vpc_id" {
  type = string
}

variable "subnets" {
  description = "Private subnets as { id, availability_zone }. One subnet per zone is used, at most three zones."
  type = list(object({
    id                = string
    availability_zone = string
  }))
  validation {
    condition     = length(var.subnets) > 0
    error_message = "At least one private subnet is required."
  }
}

variable "client_security_group_id" {
  description = "Security group of the SOC host; the only allowed client."
  type        = string
}

variable "kms_key_arn" {
  type = string
}

variable "logs_kms_key_arn" {
  type = string
}

variable "log_group_prefix" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 90
}

variable "master_role_arn" {
  description = "IAM role that administers the domain (fine-grained access control master user)."
  type        = string
}

variable "client_role_arns" {
  description = "IAM roles allowed to send requests (indexer, backend). Their rights inside the domain come from role mappings."
  type        = list(string)
}

variable "data_instance_type" {
  type = string
}

variable "data_instance_count" {
  type = number
  validation {
    condition     = var.data_instance_count >= 1
    error_message = "data_instance_count must be at least 1."
  }
}

variable "dedicated_master_type" {
  type = string
}

variable "dedicated_master_count" {
  description = "0 (none) or 3."
  type        = number
  validation {
    condition     = contains([0, 3], var.dedicated_master_count)
    error_message = "dedicated_master_count must be 0 or 3."
  }
}

variable "volume_size_gb" {
  description = "gp3 volume per data node."
  type        = number
}

variable "volume_iops" {
  type    = number
  default = 3000
}

variable "volume_throughput" {
  type    = number
  default = 125
}

variable "tls_security_policy" {
  description = "Minimum TLS 1.2. Confirm the newest policy name the service offers before applying."
  type        = string
  default     = "Policy-Min-TLS-1-2-2019-07"
  validation {
    condition     = startswith(var.tls_security_policy, "Policy-Min-TLS-1-2")
    error_message = "TLS policy must require at least TLS 1.2."
  }
}

variable "create_service_linked_role" {
  type    = bool
  default = false
}

variable "tags" {
  type    = map(string)
  default = {}
}
