# Offline plan-level tests for Milestone 8 (reports bucket, scheduler, worker roles, alarms, dashboard, budget gate). The AWS provider is mocked:
# no credentials are used and no AWS API is called. All identifiers below are synthetic test fixtures, not real resources.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "ap-south-1" }
  }
  mock_data "aws_vpc" {
    defaults = { cidr_block = "10.50.0.0/16" }
  }
  mock_data "aws_subnet" {
    defaults = { availability_zone = "ap-south-1a" }
  }
  mock_data "aws_prefix_list" {
    defaults = { id = "pl-0123456789abcdef0" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef0" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:ap-south-1:111122223333:repository/mock" }
  }
}

override_resource {
  target          = module.kms.aws_kms_key.this
  override_during = plan
  values = {
    arn = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
  }
}

override_resource {
  target          = module.network.aws_security_group.host
  override_during = plan
  values          = { id = "sg-0aaaaaaaaaaaaaaaa" }
}

override_resource {
  target          = module.rds.aws_security_group.db
  override_during = plan
  values          = { id = "sg-0bbbbbbbbbbbbbbbb" }
}

override_resource {
  target          = module.opensearch.aws_security_group.domain
  override_during = plan
  values          = { id = "sg-0cccccccccccccccc" }
}

variables {
  expected_account_id         = "111122223333"
  owner                       = "soc-test"
  cost_center                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  existing_private_subnet_ids = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  faz_source_cidrs            = { faz-a = "10.10.1.10/32" }
  collector_port              = 6514
  ui_client_cidrs             = ["10.20.0.0/16"]
}

override_resource {
  target          = module.rds.aws_db_instance.this
  override_during = plan
  values          = { resource_id = "db-TESTRESOURCEID0000000000000", address = "soc-test.invalid", db_name = "soc" }
}

override_resource {
  target          = module.ai_runtime.aws_security_group.agent
  override_during = plan
  values          = { id = "sg-0dddddddddddddddd" }
}

override_resource {
  target          = module.network.aws_security_group.endpoints
  override_during = plan
  values          = { id = "sg-0eeeeeeeeeeeeeeee" }
}

override_resource {
  target          = module.host.aws_instance.this
  override_during = plan
  values          = { id = "i-0123456789abcdef0" }
}

override_resource {
  target          = module.ops_sns.aws_sns_topic.this
  override_during = plan
  values          = { arn = "arn:aws:sns:ap-south-1:111122223333:soc-prod-operations" }
}

override_resource {
  target          = module.report_queue.aws_sqs_queue.this
  override_during = plan
  values          = { arn = "arn:aws:sqs:ap-south-1:111122223333:soc-prod-report-ticks" }
}

run "every_required_condition_has_an_alarm_that_notifies_operations" {
  command = plan

  assert {
    condition = length(setsubtract([
      "host-cpu-high", "host-memory-high", "host-root-disk-high", "host-data-disk-high", "collector-spool-warning",
      "collector-spool-critical", "collector-offline", "ingestion-stopped", "kinesis-write-throttled", "kinesis-read-throttled",
      "kinesis-consumer-lag", "archive-delivery-failed", "archive-delivery-delayed", "search-cluster-red", "search-storage-low",
      "db-cpu-high", "db-storage-low", "db-connections-high", "ai-queue-depth", "ai-investigation-failures", "api-unavailable",
      "frontend-unavailable", "authentication-failures", "health-worker-silent",
    ], keys(module.monitoring.alarms))) == 0
    error_message = "An alarm required by the monitoring specification is missing."
  }
  assert {
    condition     = alltrue([for a in values(module.monitoring.alarms) : a.actions == toset(["arn:aws:sns:ap-south-1:111122223333:soc-prod-operations"])])
    error_message = "Every alarm must notify the operations topic."
  }
  assert {
    condition     = alltrue([for k in ["collector-offline", "ingestion-stopped", "health-worker-silent"] : module.monitoring.alarms[k].missing == "breaching"])
    error_message = "For heartbeat and flow alarms, silence must count as failure."
  }
  assert {
    condition     = module.monitoring.alarms["kinesis-write-throttled"].missing == "notBreaching" && module.monitoring.alarms["archive-delivery-failed"].missing == "notBreaching"
    error_message = "Error counters with no data points must not alarm."
  }
  assert {
    condition     = module.monitoring.alarms["db-storage-low"].threshold == floor(var.db_allocated_storage_gb * 1073741824 * 0.15)
    error_message = "Database storage alarm must follow the allocated size."
  }
  assert {
    condition     = module.monitoring.alarms["collector-spool-warning"].threshold == 50 && module.monitoring.alarms["collector-spool-critical"].threshold == 80
    error_message = "Unexpected spool thresholds."
  }
  assert {
    condition     = module.monitoring.dashboard_name == "soc-prod-platform"
    error_message = "Unexpected dashboard name."
  }
}

run "thresholds_can_be_overridden" {
  command = plan
  variables {
    alarm_threshold_overrides = { cpu_percent = 92, spool_warning_percent = 40 }
  }
  assert {
    condition     = module.monitoring.alarms["host-cpu-high"].threshold == 92 && module.monitoring.alarms["db-cpu-high"].threshold == 92
    error_message = "CPU threshold override not applied."
  }
  assert {
    condition     = module.monitoring.alarms["collector-spool-warning"].threshold == 40
    error_message = "Spool threshold override not applied."
  }
}

run "operations_topic_is_separate_and_only_cloudwatch_publishes" {
  command = plan

  assert {
    condition     = module.kms.key_arns["ops"] != "" && contains(keys(module.kms.key_arns), "ops")
    error_message = "The operations topic needs its own key."
  }
  assert {
    condition = length([for s in module.ops_sns.policy_statements["operations"] : s if s.sid == "ServicePublishers"
    && s.principals == toset(["cloudwatch.amazonaws.com"]) && s.source_account == "111122223333"]) == 1
    error_message = "Only CloudWatch, for this account, may publish alarms."
  }
  assert {
    condition     = length([for s in module.ops_sns.policy_statements["operations"] : s if s.sid == "PublishersOnly"]) == 0
    error_message = "No role should publish to the operations topic."
  }
  assert {
    condition     = module.ops_sns.subscription_count == 0
    error_message = "No recipient may be invented: subscriptions come only from variables."
  }
}

run "reports_bucket_is_private_encrypted_versioned_and_expires" {
  command = plan

  assert {
    condition     = local.reports_bucket_name == "soc-prod-reports-111122223333"
    error_message = "Unexpected reports bucket name."
  }
  assert {
    condition     = one(module.s3.encryption["reports"].rule).apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
    error_message = "Reports must be KMS-encrypted."
  }
  assert {
    condition     = module.s3.versioning["reports"].versioning_configuration[0].status == "Enabled"
    error_message = "Reports bucket must be versioned."
  }
  assert {
    condition     = module.s3.lifecycle["reports"].rule[0].expiration[0].days == 365
    error_message = "Reports must expire after the configured retention."
  }
  assert {
    condition = (module.s3.public_access_blocks["reports"].block_public_acls && module.s3.public_access_blocks["reports"].block_public_policy
    && module.s3.public_access_blocks["reports"].ignore_public_acls && module.s3.public_access_blocks["reports"].restrict_public_buckets)
    error_message = "Reports bucket must block all public access."
  }
}

run "report_and_health_roles_are_least_privilege" {
  command = plan

  assert {
    condition = alltrue([for s in data.aws_iam_policy_document.report_worker.statement : alltrue([for a in s.actions :
    contains(["rds-db:connect", "s3:PutObject", "s3:GetObject", "kms:GenerateDataKey", "kms:Decrypt", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "es:ESHttpPost", "cloudwatch:GetMetricData", "cloudwatch:PutMetricData"], a)])])
    error_message = "The report worker role holds an unexpected permission."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.report_worker.statement : s.resources if s.sid == "StoreReports"][0] == toset(["arn:aws:s3:::soc-prod-reports-111122223333/reports/*"])
    error_message = "The report worker may write only under reports/ in the reports bucket."
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.report_worker.statement : s if anytrue([for a in s.actions : contains(["s3:DeleteObject", "s3:ListBucket", "kinesis:GetRecords", "sns:Publish"], a)])]) == 0
    error_message = "The report worker must not delete reports, list buckets, read the stream or publish alerts."
  }
  assert {
    condition = (data.aws_iam_policy_document.db_connect["report-worker"].statement[0].resources == toset(["arn:aws:rds-db:ap-south-1:111122223333:dbuser:db-TESTRESOURCEID0000000000000/soc_report"])
    && data.aws_iam_policy_document.db_connect["health-worker"].statement[0].resources == toset(["arn:aws:rds-db:ap-south-1:111122223333:dbuser:db-TESTRESOURCEID0000000000000/soc_health"]))
    error_message = "The report and health workers each connect to PostgreSQL as their own user only."
  }
  assert {
    condition = alltrue([for s in data.aws_iam_policy_document.health_worker.statement : alltrue([for a in s.actions :
    contains(["rds-db:connect", "cloudwatch:PutMetricData"], a)])])
    error_message = "The health worker role holds an unexpected permission."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.health_worker.statement : s.condition if s.sid == "PlatformMetrics"][0] != null
    error_message = "Metric publishing must be limited to one namespace."
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.backend.statement : s if s.sid == "DownloadReports" && s.actions == toset(["s3:GetObject"])]) == 1
    error_message = "The backend may only read report files."
  }
  assert {
    condition     = contains(keys(module.iam.function_role_arns), "report-worker") && contains(keys(module.iam.function_role_arns), "health-worker")
    error_message = "Worker roles missing."
  }
}

run "scheduler_ticks_one_queue_every_five_minutes" {
  command = plan

  assert {
    condition     = module.report_scheduler.schedule_expression == "rate(5 minutes)" && module.report_scheduler.schedule_name == "soc-prod-report-tick"
    error_message = "Unexpected schedule."
  }
  assert {
    condition     = module.report_queue.queue.name == "soc-prod-report-ticks" && module.report_queue.queue.kms_key == module.kms.key_arns["data"]
    error_message = "Tick queue must be encrypted with the data key."
  }
}

run "no_budget_is_created_without_an_approved_amount" {
  command = plan

  assert {
    condition     = length(aws_budgets_budget.monthly) == 0
    error_message = "A billing resource must not be created by default."
  }
}

run "budget_is_created_only_when_a_limit_is_set" {
  command = plan
  variables {
    monthly_budget_limit_usd   = 1000 # synthetic test value, not an estimate or an approved budget
    budget_notification_emails = ["ops@example.invalid"]
  }
  assert {
    condition     = length(aws_budgets_budget.monthly) == 1 && aws_budgets_budget.monthly[0].limit_amount == "1000" && length(aws_budgets_budget.monthly[0].notification) == 3
    error_message = "Budget not created as configured."
  }
}
