variable "database_name" {
  description = "Glue database name (lowercase letters, digits, underscore)."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9_]*$", var.database_name))
    error_message = "database_name must be lowercase letters, digits and underscores."
  }
}

variable "workgroup_name" {
  type = string
}

variable "raw_bucket_name" {
  type = string
}

variable "raw_prefix_root" {
  description = "Same value as the Firehose prefix_root."
  type        = string
}

variable "results_bucket_name" {
  type = string
}

variable "results_kms_key_arn" {
  type = string
}

variable "bytes_scanned_cutoff_per_query" {
  description = "Athena cancels any query that scans more than this many bytes. 10 GiB is about USD 0.05 per query at the Mumbai list price of USD 5/TB."
  type        = number
  default     = 10737418240
  validation {
    condition     = var.bytes_scanned_cutoff_per_query >= 10485760
    error_message = "bytes_scanned_cutoff_per_query must be at least 10 MB (Athena minimum)."
  }
}

variable "projection_first_year" {
  type    = number
  default = 2026
}

variable "projection_last_year" {
  type    = number
  default = 2035
}

variable "tags" {
  type    = map(string)
  default = {}
}
