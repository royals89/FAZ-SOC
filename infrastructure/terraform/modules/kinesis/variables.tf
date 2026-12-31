variable "stream_name" {
  type = string
}

variable "kms_key_arn" {
  description = "Customer managed key for server-side encryption of the stream."
  type        = string
}

variable "stream_mode" {
  description = "PROVISIONED (fixed shard cost, the costed default) or ON_DEMAND (per-GB pricing)."
  type        = string
  default     = "PROVISIONED"
  validation {
    condition     = contains(["PROVISIONED", "ON_DEMAND"], var.stream_mode)
    error_message = "stream_mode must be PROVISIONED or ON_DEMAND."
  }
}

variable "shard_count" {
  description = "Shards in PROVISIONED mode. Each shard accepts 1 MB/s or 1,000 records/s. 6 is a sizing hypothesis for 60 GB/day with burst headroom, not a measured value."
  type        = number
  default     = 6
  validation {
    condition     = var.shard_count >= 1 && var.shard_count <= 64
    error_message = "shard_count must be between 1 and 64."
  }
}

variable "retention_hours" {
  description = "How long records stay readable. This is the replay window for a failed consumer or Firehose outage."
  type        = number
  default     = 168
  validation {
    condition     = var.retention_hours >= 24 && var.retention_hours <= 8760
    error_message = "retention_hours must be between 24 and 8760."
  }
}

variable "shard_level_metrics" {
  description = "Enhanced per-shard CloudWatch metrics (billed per metric). Empty disables them; stream-level metrics are always available."
  type        = set(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
