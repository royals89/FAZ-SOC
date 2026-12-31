variable "name_prefix" {
  type = string
}

variable "function_roles" {
  description = "Per-function roles assumed from the instance role, keyed by function name (e.g. collector-publisher). Each container workload gets only its own role's permissions."
  type = map(object({
    description = string
    policy_json = string
  }))
  default = {}
}

variable "ecr_repository_arns" {
  type = list(string)
}

variable "log_group_prefix" {
  description = "CloudWatch Logs group name prefix the host may write to, e.g. /soc/prod"
  type        = string
}

variable "max_session_duration" {
  description = "Maximum session duration (seconds) of the function roles."
  type        = number
  default     = 3600
}

variable "tags" {
  type    = map(string)
  default = {}
}
