variable "name_prefix" {
  type = string
}

variable "queue_arn" {
  type = string
}

variable "queue_kms_key_arn" {
  type = string
}

variable "interval_minutes" {
  type    = number
  default = 5
  validation {
    condition     = var.interval_minutes >= 2 && var.interval_minutes <= 60
    error_message = "interval_minutes must be between 2 and 60."
  }
}

variable "enabled" {
  type    = bool
  default = true
}

variable "tags" {
  type    = map(string)
  default = {}
}
