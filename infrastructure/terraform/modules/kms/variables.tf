variable "name_prefix" {
  type = string
}

variable "keys" {
  description = "Customer managed keys to create, keyed by purpose. service_principals are AWS services allowed to use the key directly (e.g. logs.<region>.amazonaws.com for CloudWatch Logs)."
  type = map(object({
    description        = string
    service_principals = optional(list(string), [])
  }))
}

variable "deletion_window_in_days" {
  type    = number
  default = 30
  validation {
    condition     = var.deletion_window_in_days >= 7 && var.deletion_window_in_days <= 30
    error_message = "deletion_window_in_days must be between 7 and 30."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
