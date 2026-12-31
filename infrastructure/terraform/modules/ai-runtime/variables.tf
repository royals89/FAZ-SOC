variable "name_prefix" {
  type = string
}

variable "runtime_name" {
  description = "AgentCore runtime name. Letters, digits and underscores only, starting with a letter (service constraint)."
  type        = string
  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9_]{0,47}$", var.runtime_name))
    error_message = "runtime_name must match [a-zA-Z][a-zA-Z0-9_]{0,47}."
  }
}

variable "endpoint_name" {
  type    = string
  default = "live"
}

variable "container_uri" {
  description = "Agent image (ECR URI with tag or digest). null: no runtime is created."
  type        = string
  default     = null
}

variable "environment_variables" {
  description = "Non-secret configuration of the agent container. Never credentials."
  type        = map(string)
  default     = {}
}

variable "policy_json" {
  description = "Permissions of the agent beyond image pull and logs: model invocation and read-only evidence access."
  type        = string
}

variable "ecr_repository_arn" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "vpc_cidr_block" {
  type = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "db_security_group_id" {
  type = string
}

variable "opensearch_security_group_id" {
  type = string
}

variable "endpoints_security_group_id" {
  type = string
}

variable "idle_session_timeout_seconds" {
  description = "An idle session is stopped after this long. One investigation is one session."
  type        = number
  default     = 300
  validation {
    condition     = var.idle_session_timeout_seconds >= 60 && var.idle_session_timeout_seconds <= 1209600
    error_message = "idle_session_timeout_seconds must be between 60 and 1209600."
  }
}

variable "max_session_lifetime_seconds" {
  type    = number
  default = 1800
  validation {
    condition     = var.max_session_lifetime_seconds >= 60 && var.max_session_lifetime_seconds <= 1209600
    error_message = "max_session_lifetime_seconds must be between 60 and 1209600."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
