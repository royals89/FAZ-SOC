variable "name_prefix" {
  type = string
}

variable "name" {
  description = "Queue name after the prefix, e.g. ai-investigations."
  type        = string
}

variable "kms_key_arn" {
  type = string
}

variable "visibility_timeout_seconds" {
  description = "Must be longer than the longest time one message is worked on."
  type        = number
  validation {
    condition     = var.visibility_timeout_seconds >= 30 && var.visibility_timeout_seconds <= 43200
    error_message = "visibility_timeout_seconds must be between 30 and 43200."
  }
}

variable "message_retention_seconds" {
  type    = number
  default = 345600 # 4 days
}

variable "max_receive_count" {
  description = "Deliveries before a message moves to the dead-letter queue."
  type        = number
  default     = 5
  validation {
    condition     = var.max_receive_count >= 1 && var.max_receive_count <= 1000
    error_message = "max_receive_count must be between 1 and 1000."
  }
}

variable "backlog_age_alarm_seconds" {
  type    = number
  default = 1800
}

variable "alarm_topic_arns" {
  description = "SNS topics notified by the two alarms. Empty: the alarms exist but notify nobody."
  type        = list(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
