variable "buckets" {
  description = "Buckets keyed by purpose."
  type = map(object({
    name                          = string
    kms_key_arn                   = optional(string) # null = SSE-S3 (access-log bucket only)
    versioning                    = optional(bool, false)
    expire_days                   = number
    noncurrent_expire_days        = optional(number, 7)
    ia_transition_days            = optional(number) # null = stay in S3 Standard
    deny_object_delete            = optional(bool, false)
    delete_allowed_principal_arns = optional(list(string), [])
  }))

  validation {
    condition     = alltrue([for b in values(var.buckets) : b.expire_days >= 1 && b.noncurrent_expire_days >= 1])
    error_message = "expire_days and noncurrent_expire_days must be at least 1."
  }
  validation {
    condition     = alltrue([for b in values(var.buckets) : b.ia_transition_days == null ? true : (b.ia_transition_days >= 30 && b.ia_transition_days < b.expire_days)])
    error_message = "ia_transition_days must be at least 30 (S3 Standard-IA minimum) and less than expire_days."
  }
}

variable "access_log_bucket_key" {
  description = "Key in var.buckets of the bucket that receives S3 server access logs from the others. Null disables access logging."
  type        = string
  default     = null
}

variable "tags" {
  type    = map(string)
  default = {}
}
