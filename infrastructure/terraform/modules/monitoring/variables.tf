variable "name_prefix" {
  type = string
}

variable "aws_region" {
  type = string
}

variable "alarm_topic_arns" {
  description = "SNS topics that receive alarm and recovery notifications. Empty: alarms change state but notify nobody."
  type        = list(string)
  default     = []
}

variable "resources" {
  description = "Names of the resources to watch."
  type = object({
    ec2_instance_id   = string
    kinesis_stream    = string
    firehose_stream   = string
    rds_instance_id   = string
    opensearch_domain = string
    aws_account_id    = string
    ai_queue          = string
  })
}

variable "namespaces" {
  description = "Custom metric namespaces the containers publish to."
  type = object({
    collector = string
    platform  = string
  })
  default = {
    collector = "SOC/Collector"
    platform  = "SOC/Platform"
  }
}

variable "thresholds" {
  description = "Alarm thresholds. Starting values, to be tuned against the measured baseline after go-live."
  type = object({
    cpu_percent                = optional(number, 85)
    memory_percent             = optional(number, 90)
    disk_percent               = optional(number, 85)
    spool_warning_percent      = optional(number, 50)
    spool_critical_percent     = optional(number, 80)
    collector_silent_seconds   = optional(number, 600)
    consumer_lag_ms            = optional(number, 900000)
    archive_delay_seconds      = optional(number, 1800)
    ai_queue_depth             = optional(number, 100)
    ai_failures_15m            = optional(number, 3)
    auth_failures_5m           = optional(number, 50)
    worker_lag_seconds         = optional(number, 900)
    rds_connections            = optional(number, 150)
    rds_free_storage_bytes     = number
    opensearch_free_storage_mb = number
    opensearch_yellow_minutes  = optional(number, 30)
    ingestion_stopped_minutes  = optional(number, 15)
  })
}

variable "tags" {
  type    = map(string)
  default = {}
}
