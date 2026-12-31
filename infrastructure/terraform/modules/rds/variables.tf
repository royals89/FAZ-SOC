variable "name_prefix" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  description = "Private subnets for the DB subnet group. RDS needs subnets in at least two Availability Zones, also for a Single-AZ instance."
  type        = list(string)
}

variable "client_security_group_id" {
  description = "Security group of the SOC host. It is the only source allowed to connect to the database."
  type        = string
}

variable "kms_key_arn" {
  description = "Customer managed key for storage, Performance Insights and the managed master secret."
  type        = string
}

variable "engine_version" {
  description = "PostgreSQL version. A major version lets RDS choose the current minor. UNVERIFIED: confirm availability in the region before applying (aws rds describe-db-engine-versions)."
  type        = string
  default     = "17"
}

variable "parameter_group_family" {
  type    = string
  default = "postgres17"
}

variable "instance_class" {
  type    = string
  default = "db.m7g.large"
}

variable "allocated_storage_gb" {
  type    = number
  default = 100
  validation {
    condition     = var.allocated_storage_gb >= 20
    error_message = "allocated_storage_gb must be at least 20."
  }
}

variable "max_allocated_storage_gb" {
  description = "Storage autoscaling ceiling."
  type        = number
  default     = 200
}

variable "multi_az" {
  type    = bool
  default = true
}

variable "backup_retention_days" {
  type    = number
  default = 14
  validation {
    condition     = var.backup_retention_days >= 7 && var.backup_retention_days <= 35
    error_message = "backup_retention_days must be between 7 and 35."
  }
}

variable "database_name" {
  type    = string
  default = "soc"
}

variable "master_username" {
  description = "Break-glass administrator. Its password is generated and rotated by RDS in Secrets Manager; the application never uses it."
  type        = string
  default     = "soc_master"
}

variable "ca_cert_identifier" {
  description = "RDS certificate authority for the server certificate. UNVERIFIED: confirm the current CA name for the region before applying."
  type        = string
  default     = "rds-ca-rsa2048-g1"
}

variable "maintenance_window" {
  description = "Weekly maintenance window in UTC."
  type        = string
  default     = "sun:20:30-sun:21:30"
}

variable "backup_window" {
  description = "Daily backup window in UTC. Must not overlap the maintenance window."
  type        = string
  default     = "19:00-20:00"
}

variable "tags" {
  type    = map(string)
  default = {}
}

variable "enhanced_monitoring_interval" {
  description = "Seconds between RDS Enhanced Monitoring samples (OS metrics to CloudWatch Logs). 0 disables it."
  type        = number
  default     = 60

  validation {
    condition     = contains([0, 1, 5, 10, 15, 30, 60], var.enhanced_monitoring_interval)
    error_message = "Allowed values: 0, 1, 5, 10, 15, 30, 60."
  }
}

variable "restore_snapshot_identifier" {
  description = "Create the instance from this DB snapshot (identifier or ARN) instead of empty. null: new empty database."
  type        = string
  default     = null
}
