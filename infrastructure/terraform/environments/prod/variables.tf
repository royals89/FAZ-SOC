variable "aws_region" {
  description = "Deployment region. Fixed by the project brief."
  type        = string
  default     = "ap-south-1"
  validation {
    condition     = var.aws_region == "ap-south-1"
    error_message = "This project is approved for ap-south-1 (Mumbai) only."
  }
}

variable "expected_account_id" {
  description = "AWS account ID this configuration may be planned/applied against. Guards against running in the wrong account."
  type        = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "expected_account_id must be a 12-digit AWS account ID."
  }
}

variable "environment" {
  type    = string
  default = "prod"
  validation {
    condition     = contains(["prod", "nonprod"], var.environment)
    error_message = "environment must be prod or nonprod."
  }
}

variable "owner" {
  description = "Owning team, used in the Owner tag."
  type        = string
}

variable "cost_center" {
  description = "Cost-allocation tag value."
  type        = string
}

variable "data_classification" {
  type    = string
  default = "confidential"
}

# --- Network integration (values come from the read-only discovery output) ----
variable "vpc_id" {
  description = "Existing VPC routable from the FortiAnalyzer networks over the existing Direct Connect."
  type        = string
}

variable "existing_private_subnet_ids" {
  type    = list(string)
  default = []
}

variable "new_private_subnets" {
  type = map(object({
    cidr_block        = string
    availability_zone = string
    route_table_id    = string
  }))
  default = {}
}

variable "host_subnet_index" {
  description = "Index into the private subnet list (existing first, then new sorted by key) for the shared host."
  type        = number
  default     = 0
}

variable "faz_source_cidrs" {
  description = "FortiAnalyzer forwarding source addresses keyed by FAZ identifier, e.g. { faz-dc1 = \"10.x.x.x/32\" }."
  type        = map(string)
  validation {
    condition     = length(var.faz_source_cidrs) > 0
    error_message = "At least one FortiAnalyzer source is required."
  }
  validation {
    condition     = alltrue([for c in values(var.faz_source_cidrs) : can(cidrhost(c, 0)) && tonumber(split("/", c)[1]) >= 24])
    error_message = "Each FAZ source must be a valid CIDR no wider than /24. 0.0.0.0/0 is never allowed on the collector listener."
  }
}

variable "collector_port" {
  description = "Collector TCP listener port agreed with the FAZ owner."
  type        = number
  validation {
    condition     = var.collector_port >= 1024 && var.collector_port <= 65535
    error_message = "collector_port must be an unprivileged port (1024-65535) because the collector container runs as non-root."
  }
}

variable "ui_client_cidrs" {
  type    = list(string)
  default = []
  validation {
    condition     = !contains(var.ui_client_cidrs, "0.0.0.0/0")
    error_message = "The SOC UI must not be reachable from 0.0.0.0/0."
  }
}

# --- Compute -----------------------------------------------------------------
variable "instance_type" {
  description = "Shared host instance type. r7i.2xlarge is the starting candidate; per-AZ availability must be confirmed from discovery."
  type        = string
  default     = "r7i.2xlarge"
}

variable "ami_id" {
  description = "Pin a specific Ubuntu 24.04 AMI. Null resolves the current Canonical AMI at first apply."
  type        = string
  default     = null
}

variable "root_volume_gb" {
  type    = number
  default = 100
}

variable "spool_volume_gb" {
  description = "Collector spool. Measured with synthetic 700-byte events: the spool stores 1.41 bytes per raw byte (about 290 bytes of envelope and framing per event), so 5 days at 60 GB/day need about 424 GB of the 475 GB usable below the 95% hard limit. Events smaller than about 500 bytes on average need more than this volume: re-size once the real mean event size is known (docs/milestone-9/Performance_Test_Report.md)."
  type        = number
  default     = 500
  validation {
    condition     = var.spool_volume_gb >= 100
    error_message = "spool_volume_gb below 100 GB cannot hold even one day of logs with headroom."
  }
}

variable "appdata_volume_gb" {
  type    = number
  default = 100
}

# --- Naming of later-milestone resources referenced by IAM --------------------
variable "kinesis_stream_name" {
  type    = string
  default = "soc-fortigate-events-prod"
}

variable "ecr_repositories" {
  type    = set(string)
  default = ["frontend", "backend", "collector", "workers", "reverse-proxy", "ai-agent"]
}

# --- Milestone 3: streaming and archive ---------------------------------------
variable "kinesis_stream_mode" {
  type    = string
  default = "PROVISIONED"
}

variable "kinesis_shard_count" {
  description = "Sizing hypothesis (6) until real event sizes and rates are measured."
  type        = number
  default     = 6
}

variable "kinesis_retention_hours" {
  description = "Replay window of the stream. 168 h (7 days) is the costed default."
  type        = number
  default     = 168
}

variable "kinesis_shard_level_metrics" {
  description = "Enhanced per-shard metrics, billed per metric. Off by default."
  type        = set(string)
  default     = []
}

variable "raw_archive_retention_days" {
  description = "Days raw archive objects are kept. The project brief sets 90."
  type        = number
  default     = 90
  validation {
    condition     = var.raw_archive_retention_days >= 90
    error_message = "The raw archive must be kept for at least 90 days (project brief)."
  }
}

variable "raw_archive_ia_transition_days" {
  description = "Move raw objects to S3 Standard-IA after this many days (30 or more). Null keeps them in S3 Standard."
  type        = number
  default     = null
}

variable "archive_delete_allowed_principal_arns" {
  description = "Break-glass principals allowed to delete raw archive objects by API. Empty = nobody; only lifecycle expiration removes objects."
  type        = list(string)
  default     = []
}

variable "access_log_retention_days" {
  type    = number
  default = 90
}

variable "firehose_buffering_size_mb" {
  type    = number
  default = 128
}

variable "firehose_buffering_interval_seconds" {
  type    = number
  default = 300
}

variable "athena_bytes_scanned_cutoff_per_query" {
  type    = number
  default = 10737418240
}

variable "interface_endpoint_services" {
  description = "Interface endpoints to create. Empty by default: which endpoints already exist in the VPC is unknown until the read-only discovery has been run."
  type        = set(string)
  default     = []
}

variable "endpoint_private_dns_enabled" {
  description = "Changes AWS service name resolution for the whole VPC. Needs explicit approval."
  type        = bool
  default     = false
}

variable "s3_gateway_route_table_ids" {
  description = "Adds S3 gateway routes to these existing route tables. Needs explicit approval."
  type        = list(string)
  default     = []
}

# --- Milestone 4: application database ---------------------------------------
variable "db_engine_version" {
  description = "PostgreSQL version for RDS. UNVERIFIED for the region until checked with describe-db-engine-versions."
  type        = string
  default     = "17"
}

variable "db_instance_class" {
  type    = string
  default = "db.m7g.large"
}

variable "db_allocated_storage_gb" {
  type    = number
  default = 100
}

variable "db_multi_az" {
  description = "Multi-AZ standby. Roughly doubles the instance cost; turn off only for a proof of concept."
  type        = bool
  default     = true
}

variable "db_backup_retention_days" {
  type    = number
  default = 14
  validation {
    condition     = var.db_backup_retention_days >= 7 && var.db_backup_retention_days <= 35
    error_message = "db_backup_retention_days must be between 7 and 35."
  }
}

# --- Milestone 5 -----------------------------------------------------------------------------
variable "opensearch_engine_version" {
  description = "UNVERIFIED default. Confirm with `aws opensearch list-versions --region ap-south-1` before planning."
  type        = string
  default     = "OpenSearch_2.19"
  validation {
    condition     = can(regex("^OpenSearch_[0-9]+\\.[0-9]+$", var.opensearch_engine_version))
    error_message = "opensearch_engine_version must look like OpenSearch_<major>.<minor>."
  }
}

# Sizing below is the Milestone 0 planning hypothesis (7 days of 50-60 GB/day, one replica). It is NOT a measured
# size: the plan requires recalculating after indexing representative FortiAnalyzer logs.
variable "opensearch_data_instance_type" {
  type    = string
  default = "r7g.xlarge.search"
}

variable "opensearch_data_instance_count" {
  type    = number
  default = 3
}

variable "opensearch_master_instance_type" {
  type    = string
  default = "m7g.large.search"
}

variable "opensearch_master_instance_count" {
  type    = number
  default = 3
}

variable "opensearch_volume_size_gb" {
  description = "gp3 volume per data node."
  type        = number
  default     = 400
}

variable "opensearch_create_service_linked_role" {
  description = "Create AWSServiceRoleForAmazonOpenSearchService. Leave false if the account already has it."
  type        = bool
  default     = false
}

variable "alert_subscriptions" {
  description = "Who receives high and critical alerts, e.g. [{ protocol = \"email\", endpoint = \"...\" }]. Empty: the topic exists but nobody is notified."
  type = list(object({
    protocol = string
    endpoint = string
  }))
  default = []
  validation {
    condition     = alltrue([for s in var.alert_subscriptions : contains(["email", "email-json", "sms", "https", "sqs", "lambda"], s.protocol)])
    error_message = "Subscription protocol must be one of email, email-json, sms, https, sqs, lambda."
  }
}

variable "escalation_subscriptions" {
  description = "Who receives escalations for incidents nobody picked up."
  type = list(object({
    protocol = string
    endpoint = string
  }))
  default = []
}

# --- Milestone 6: AI investigation ---------------------------------------------
# No model is chosen here. Discover what is available in the Region first:
#   aws bedrock list-inference-profiles --region ap-south-1
#   aws bedrock list-foundation-models  --region ap-south-1 --by-output-modality TEXT
# then evaluate (docs/milestone-6/Model_Selection.md) and set the three ai_model_* variables.
variable "ai_runtime_image" {
  description = "Agent image in the ai-agent repository (URI with tag or digest). null: the AgentCore runtime is not created."
  type        = string
  default     = null
  validation {
    condition     = var.ai_runtime_image == null || (var.ai_model_id != null && length(var.ai_model_resource_arns) > 0)
    error_message = "ai_runtime_image is set, so ai_model_id and ai_model_resource_arns must be set too: the agent cannot run without an approved model."
  }
}

variable "ai_model_id" {
  description = "Bedrock model or inference profile ID the agent calls. No default on purpose."
  type        = string
  default     = null
}

variable "ai_model_region" {
  description = "Region of the Bedrock endpoint. null: the deployment Region."
  type        = string
  default     = null
}

variable "ai_model_resource_arns" {
  description = "Exactly the Bedrock resources the agent may invoke: the inference profile ARN and the foundation-model ARN in every Region that profile routes to. Empty: the agent may invoke no model."
  type        = list(string)
  default     = []
  validation {
    condition     = alltrue([for a in var.ai_model_resource_arns : can(regex("^arn:[^:]+:bedrock:[a-z0-9-]*:[0-9]*:(foundation-model|inference-profile|application-inference-profile)/[^*]+$", a))])
    error_message = "Each entry must be a full Bedrock foundation-model or inference-profile ARN without wildcards in the model name."
  }
}

variable "ai_guardrail_arn" {
  description = "Optional Bedrock guardrail the agent applies (ARN, for the IAM policy)."
  type        = string
  default     = null
}

variable "ai_guardrail_id" {
  type    = string
  default = null
}

variable "ai_guardrail_version" {
  type    = string
  default = null
}

variable "ai_invoke_timeout_seconds" {
  description = "Longest time the worker waits for one investigation. Also set SOC_AI_INVOKE_TIMEOUT_SECONDS for the worker to this value."
  type        = number
  default     = 300
  validation {
    condition     = var.ai_invoke_timeout_seconds >= 60 && var.ai_invoke_timeout_seconds <= 840
    error_message = "ai_invoke_timeout_seconds must be between 60 and 840."
  }
}

variable "ai_runtime_extra_environment" {
  description = "Further non-secret settings of the agent container, e.g. SOC_AI_MAX_TURNS. Never credentials."
  type        = map(string)
  default     = {}
}

variable "ai_alarm_topic_arns" {
  description = "SNS topics notified when the AI queue backs up or its dead-letter queue is not empty."
  type        = list(string)
  default     = []
}

# --- Milestone 8: reports and monitoring ---------------------------------------
variable "operations_subscriptions" {
  description = "Who receives platform alarms (collector offline, ingestion stopped, disk, database, search). Empty: alarms change state but nobody is notified."
  type = list(object({
    protocol = string
    endpoint = string
  }))
  default = []
}

variable "report_retention_days" {
  description = "How long generated report files are kept in S3. A retention decision for the report owner; not specified in the requirements."
  type        = number
  default     = 365
  validation {
    condition     = var.report_retention_days >= 30
    error_message = "report_retention_days must be at least 30."
  }
}

variable "report_tick_minutes" {
  description = "How often EventBridge Scheduler wakes the report worker. A scheduled report starts at most this many minutes late."
  type        = number
  default     = 5
}

variable "report_scheduler_enabled" {
  description = "false: the schedule exists but does not fire (scheduled reports stop; on-demand reports still work)."
  type        = bool
  default     = true
}

variable "alarm_threshold_overrides" {
  description = "Alarm thresholds to change from the defaults in modules/monitoring, e.g. { cpu_percent = 90 }."
  type        = map(number)
  default     = {}
}

variable "monthly_budget_limit_usd" {
  description = "Monthly cost budget in US dollars. null (default): NO budget is created. Set only after the amount has been approved."
  type        = number
  default     = null
}

variable "budget_cost_filter_tag" {
  description = "Limit the budget to resources with this cost allocation tag (the tag must be activated in Billing). null: the budget covers the whole account."
  type = object({
    key   = string
    value = string
  })
  default = null
}

variable "budget_notification_emails" {
  description = "Addresses told at 80 % and 100 % of the budget (actual) and 100 % (forecast)."
  type        = list(string)
  default     = []
}

variable "db_restore_snapshot_identifier" {
  description = "Disaster recovery only: create the database from this snapshot. Leave null in normal operation. See docs/milestone-9/Backup_and_Restore.md."
  type        = string
  default     = null
}

variable "db_enhanced_monitoring_interval" {
  description = "Seconds between RDS Enhanced Monitoring samples. 0 disables it."
  type        = number
  default     = 60
}
