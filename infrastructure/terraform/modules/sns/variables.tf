variable "name_prefix" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "publisher_role_arns" {
  description = "IAM roles allowed to publish."
  type        = list(string)
  default     = []
}

variable "publisher_service_principals" {
  description = "AWS service principals allowed to publish for this account, e.g. cloudwatch.amazonaws.com for alarms."
  type        = list(string)
  default     = []
}

variable "topics" {
  description = "Topics keyed by short name. Subscriptions are optional; email and SMS endpoints must confirm or be valid before delivery works."
  type = map(object({
    display_name = string
    subscriptions = optional(list(object({
      protocol = string
      endpoint = string
    })), [])
  }))
  validation {
    condition = alltrue(flatten([for t in values(var.topics) : [
      for s in t.subscriptions : contains(["email", "email-json", "sms", "https", "sqs", "lambda"], s.protocol)
    ]]))
    error_message = "Subscription protocol must be one of email, email-json, sms, https, sqs, lambda."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
