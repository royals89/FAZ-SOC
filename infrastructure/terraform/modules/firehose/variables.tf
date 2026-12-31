variable "name" {
  description = "Delivery stream name."
  type        = string
}

variable "kinesis_stream_arn" {
  type = string
}

variable "stream_kms_key_arn" {
  description = "Key that encrypts the source Kinesis stream."
  type        = string
}

variable "bucket_arn" {
  type = string
}

variable "bucket_kms_key_arn" {
  description = "Key that encrypts objects in the archive bucket."
  type        = string
}

variable "logs_kms_key_arn" {
  type = string
}

variable "prefix_root" {
  description = "Object key prefix before the time partitions. Must end with '/'."
  type        = string
  default     = "raw/source=fortianalyzer/"
  validation {
    condition     = endswith(var.prefix_root, "/") && !startswith(var.prefix_root, "/")
    error_message = "prefix_root must end with '/' and must not start with '/'."
  }
}

variable "error_prefix_root" {
  description = "Object key prefix for records Firehose could not deliver. Must end with '/'."
  type        = string
  default     = "errors/raw/"
  validation {
    condition     = endswith(var.error_prefix_root, "/") && !startswith(var.error_prefix_root, "/")
    error_message = "error_prefix_root must end with '/' and must not start with '/'."
  }
}

variable "buffering_size_mb" {
  description = "Firehose writes an object when this much data is buffered (uncompressed) or the interval elapses, whichever is first."
  type        = number
  default     = 128
  validation {
    condition     = var.buffering_size_mb >= 1 && var.buffering_size_mb <= 128
    error_message = "buffering_size_mb must be between 1 and 128."
  }
}

variable "buffering_interval_seconds" {
  description = "Upper bound on how long data waits before it is written to S3. Also the normal archive delay."
  type        = number
  default     = 300
  validation {
    condition     = var.buffering_interval_seconds >= 60 && var.buffering_interval_seconds <= 900
    error_message = "buffering_interval_seconds must be between 60 and 900."
  }
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "tags" {
  type    = map(string)
  default = {}
}
