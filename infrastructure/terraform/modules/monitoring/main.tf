# CloudWatch alarms and one dashboard for the SOC platform.
#
# Every alarm sends its ALARM and OK transitions to the operations topic(s). An alarm notifies once
# per state change, so a lasting outage is one message and one recovery message, not a stream.
#
# Missing data is chosen per alarm:
#   breaching     for heartbeats and flow metrics: silence IS the failure (collector, health worker, ingestion)
#   notBreaching  for error counters: no data points means no errors
#   missing       for utilisation gauges: the heartbeat alarm already covers a silent source

locals {
  ec2      = { InstanceId = var.resources.ec2_instance_id }
  kinesis  = { StreamName = var.resources.kinesis_stream }
  firehose = { DeliveryStreamName = var.resources.firehose_stream }
  rds      = { DBInstanceIdentifier = var.resources.rds_instance_id }
  search   = { DomainName = var.resources.opensearch_domain, ClientId = var.resources.aws_account_id }
  ai_queue = { QueueName = var.resources.ai_queue }
  t        = var.thresholds

  alarms = {
    # --- host ---
    host-cpu-high = {
      description = "EC2 host CPU has been high for 15 minutes. Runbook: docs/runbooks/11_EC2_Rebuild.md (check load first)."
      namespace   = "AWS/EC2", metric = "CPUUtilization", dimensions = local.ec2, statistic = "Average"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.cpu_percent, periods = 3, missing = "missing"
    }
    host-memory-high = {
      description = "EC2 host memory use is high."
      namespace   = var.namespaces.platform, metric = "HostMemoryUsedPercent", statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.memory_percent, periods = 3, missing = "missing"
    }
    host-root-disk-high = {
      description = "EBS root volume is filling up."
      namespace   = var.namespaces.platform, metric = "RootDiskUsedPercent", statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.disk_percent, periods = 2, missing = "missing"
    }
    host-data-disk-high = {
      description = "EBS application data volume is filling up."
      namespace   = var.namespaces.platform, metric = "DataDiskUsedPercent", statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.disk_percent, periods = 2, missing = "missing"
    }
    health-worker-silent = {
      description = "The health worker has stopped reporting: host and application gauges are blind. Runbook: docs/runbooks/01_Collector_Failure.md (host checks)."
      namespace   = var.namespaces.platform, metric = "HealthWorkerHeartbeat", statistic = "Sum"
      comparison  = "LessThanThreshold", threshold = 1, periods = 3, missing = "breaching"
    }

    # --- collector and ingestion ---
    collector-offline = {
      description = "The collector has not published to Kinesis (or has stopped reporting). Runbook: docs/runbooks/01_Collector_Failure.md."
      namespace   = var.namespaces.collector, metric = "SecondsSinceLastPublish", statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = local.t.collector_silent_seconds, periods = 2, missing = "breaching"
    }
    collector-spool-warning = {
      description = "The collector spool is filling: logs are arriving faster than they reach Kinesis. Runbook: docs/runbooks/05_Spool_Recovery.md."
      namespace   = var.namespaces.collector, metric = "SpoolUtilization", statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.spool_warning_percent, periods = 2, missing = "missing"
    }
    collector-spool-critical = {
      description = "The collector spool is nearly full: log loss is close. Runbook: docs/runbooks/05_Spool_Recovery.md."
      namespace   = var.namespaces.collector, metric = "SpoolUtilization", statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.spool_critical_percent, periods = 1, missing = "missing"
    }
    collector-dead-letters = {
      description = "The collector set records aside that Kinesis would not accept."
      namespace   = var.namespaces.collector, metric = "DeadLettered", statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = 0, periods = 1, missing = "notBreaching"
    }
    ingestion-stopped = {
      description = "No records have reached the Kinesis stream. Runbook: docs/runbooks/02_Log_Ingestion_Interruption.md."
      namespace   = "AWS/Kinesis", metric = "IncomingRecords", dimensions = local.kinesis, statistic = "Sum"
      comparison  = "LessThanOrEqualToThreshold", threshold = 0, periods = ceil(local.t.ingestion_stopped_minutes / 5), missing = "breaching"
    }

    # --- Kinesis ---
    kinesis-write-throttled = {
      description = "Kinesis is rejecting writes (stream capacity). Runbook: docs/runbooks/06_Kinesis_Replay.md."
      namespace   = "AWS/Kinesis", metric = "WriteProvisionedThroughputExceeded", dimensions = local.kinesis, statistic = "Sum"
      comparison  = "GreaterThanThreshold", threshold = 0, periods = 3, missing = "notBreaching"
    }
    kinesis-read-throttled = {
      description = "Kinesis is throttling the stream readers."
      namespace   = "AWS/Kinesis", metric = "ReadProvisionedThroughputExceeded", dimensions = local.kinesis, statistic = "Sum"
      comparison  = "GreaterThanThreshold", threshold = 0, periods = 3, missing = "notBreaching"
    }
    kinesis-consumer-lag = {
      description = "A stream reader is far behind the newest record. Runbook: docs/runbooks/06_Kinesis_Replay.md."
      namespace   = "AWS/Kinesis", metric = "GetRecords.IteratorAgeMilliseconds", dimensions = local.kinesis, statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = local.t.consumer_lag_ms, periods = 3, missing = "notBreaching"
    }
    worker-lag = {
      description = "A stream worker has unprocessed records older than the limit (as recorded in its checkpoints)."
      namespace   = var.namespaces.platform, metric = "StreamOldestRecordSeconds", statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = local.t.worker_lag_seconds, periods = 3, missing = "notBreaching"
    }

    # --- S3 archive ---
    archive-delivery-failed = {
      description = "Firehose failed to deliver to the S3 archive. Runbook: docs/runbooks/07_S3_Delivery_Failure.md."
      namespace   = "AWS/Firehose", metric = "DeliveryToS3.Success", dimensions = local.firehose, statistic = "Minimum"
      comparison  = "LessThanThreshold", threshold = 1, periods = 2, missing = "notBreaching"
    }
    archive-delivery-delayed = {
      description = "The oldest record Firehose has not yet written to S3 is too old. Runbook: docs/runbooks/07_S3_Delivery_Failure.md."
      namespace   = "AWS/Firehose", metric = "DeliveryToS3.DataFreshness", dimensions = local.firehose, statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = local.t.archive_delay_seconds, periods = 2, missing = "notBreaching"
    }

    # --- OpenSearch ---
    search-cluster-red = {
      description = "OpenSearch cluster status is red: at least one primary shard is unavailable. Runbook: docs/runbooks/08_OpenSearch_Recovery.md."
      namespace   = "AWS/ES", metric = "ClusterStatus.red", dimensions = local.search, statistic = "Maximum", period = 60
      comparison  = "GreaterThanOrEqualToThreshold", threshold = 1, periods = 2, missing = "notBreaching"
    }
    search-cluster-yellow = {
      description = "OpenSearch cluster status has stayed yellow: replicas are not all allocated."
      namespace   = "AWS/ES", metric = "ClusterStatus.yellow", dimensions = local.search, statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = 1, periods = ceil(local.t.opensearch_yellow_minutes / 5), missing = "notBreaching"
    }
    search-storage-low = {
      description = "OpenSearch free storage on the fullest node is low. Runbook: docs/runbooks/08_OpenSearch_Recovery.md."
      namespace   = "AWS/ES", metric = "FreeStorageSpace", dimensions = local.search, statistic = "Minimum"
      comparison  = "LessThanThreshold", threshold = local.t.opensearch_free_storage_mb, periods = 2, missing = "missing"
    }
    search-writes-blocked = {
      description = "OpenSearch is refusing writes. Runbook: docs/runbooks/08_OpenSearch_Recovery.md."
      namespace   = "AWS/ES", metric = "ClusterIndexWritesBlocked", dimensions = local.search, statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = 1, periods = 1, missing = "notBreaching"
    }

    # --- RDS ---
    db-cpu-high = {
      description = "RDS CPU has been high for 15 minutes. Runbook: docs/runbooks/10_RDS_Recovery.md."
      namespace   = "AWS/RDS", metric = "CPUUtilization", dimensions = local.rds, statistic = "Average"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.cpu_percent, periods = 3, missing = "missing"
    }
    db-storage-low = {
      description = "RDS free storage is low. Runbook: docs/runbooks/10_RDS_Recovery.md."
      namespace   = "AWS/RDS", metric = "FreeStorageSpace", dimensions = local.rds, statistic = "Minimum"
      comparison  = "LessThanThreshold", threshold = local.t.rds_free_storage_bytes, periods = 2, missing = "missing"
    }
    db-connections-high = {
      description = "RDS connection count is high."
      namespace   = "AWS/RDS", metric = "DatabaseConnections", dimensions = local.rds, statistic = "Maximum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.rds_connections, periods = 3, missing = "missing"
    }

    # --- queues and AI ---
    ai-queue-depth = {
      description = "Many AI investigation requests are waiting. Runbook: docs/runbooks/09_AI_Service_Failure.md."
      namespace   = "AWS/SQS", metric = "ApproximateNumberOfMessagesVisible", dimensions = local.ai_queue, statistic = "Maximum"
      comparison  = "GreaterThanThreshold", threshold = local.t.ai_queue_depth, periods = 3, missing = "notBreaching"
    }
    ai-investigation-failures = {
      description = "AI investigations are failing or timing out. Runbook: docs/runbooks/09_AI_Service_Failure.md."
      namespace   = var.namespaces.platform, metric = "AiInvestigationFailures", statistic = "Sum", period = 900
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.ai_failures_15m, periods = 1, missing = "notBreaching"
    }

    # --- application ---
    api-unavailable = {
      description = "The API health endpoint is not answering."
      namespace   = var.namespaces.platform, metric = "ApiAvailable", statistic = "Minimum", period = 60
      comparison  = "LessThanThreshold", threshold = 1, periods = 3, missing = "missing"
    }
    frontend-unavailable = {
      description = "The web interface is not answering."
      namespace   = var.namespaces.platform, metric = "FrontendAvailable", statistic = "Minimum", period = 60
      comparison  = "LessThanThreshold", threshold = 1, periods = 3, missing = "missing"
    }
    authentication-failures = {
      description = "Unusual number of failed sign-ins and denied requests. Runbook: docs/runbooks/13_Security_Compromise.md."
      namespace   = var.namespaces.platform, metric = "AuthenticationFailures", statistic = "Sum"
      comparison  = "GreaterThanOrEqualToThreshold", threshold = local.t.auth_failures_5m, periods = 1, missing = "notBreaching"
    }
    alert-delivery-abandoned = {
      description = "An incident alert could not be delivered after all retries. Runbook: docs/runbooks/12_Incident_Escalation.md."
      namespace   = var.namespaces.platform, metric = "AlertsAbandoned", statistic = "Sum"
      comparison  = "GreaterThanThreshold", threshold = 0, periods = 1, missing = "notBreaching"
    }
    report-failures = {
      description = "A report could not be produced after all retries."
      namespace   = var.namespaces.platform, metric = "ReportFailures", statistic = "Sum"
      comparison  = "GreaterThanThreshold", threshold = 0, periods = 1, missing = "notBreaching"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "this" {
  for_each = local.alarms

  alarm_name          = "${var.name_prefix}-${each.key}"
  alarm_description   = each.value.description
  namespace           = each.value.namespace
  metric_name         = each.value.metric
  dimensions          = lookup(each.value, "dimensions", null)
  statistic           = each.value.statistic
  period              = lookup(each.value, "period", 300)
  evaluation_periods  = each.value.periods
  datapoints_to_alarm = each.value.periods
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  treat_missing_data  = each.value.missing
  alarm_actions       = var.alarm_topic_arns
  ok_actions          = var.alarm_topic_arns
  tags                = var.tags
}

locals {
  # [namespace, metric, dimension name, dimension value, ..., { options }] as the dashboard body expects.
  w = {
    collector = var.namespaces.collector
    platform  = var.namespaces.platform
  }
  widgets = [
    { title = "Collector: events published", stat = "Sum", metrics = [[local.w.collector, "PublishedEvents"]] },
    { title = "Collector: spool used (%)", stat = "Maximum", metrics = [[local.w.collector, "SpoolUtilization"]] },
    { title = "Collector: seconds since last publish", stat = "Maximum", metrics = [[local.w.collector, "SecondsSinceLastPublish"]] },
    { title = "Collector: failed and retried records", stat = "Sum", metrics = [[local.w.collector, "FailedRecords"], [local.w.collector, "Retries"]] },
    { title = "Kinesis: incoming records", stat = "Sum", metrics = [["AWS/Kinesis", "IncomingRecords", "StreamName", var.resources.kinesis_stream]] },
    { title = "Kinesis: throttled writes and reads", stat = "Sum", metrics = [
      ["AWS/Kinesis", "WriteProvisionedThroughputExceeded", "StreamName", var.resources.kinesis_stream],
    ["AWS/Kinesis", "ReadProvisionedThroughputExceeded", "StreamName", var.resources.kinesis_stream]] },
    { title = "Kinesis: consumer lag (ms)", stat = "Maximum", metrics = [["AWS/Kinesis", "GetRecords.IteratorAgeMilliseconds", "StreamName", var.resources.kinesis_stream]] },
    { title = "Firehose: records delivered to S3", stat = "Sum", metrics = [["AWS/Firehose", "DeliveryToS3.Records", "DeliveryStreamName", var.resources.firehose_stream]] },
    { title = "Firehose: delivery success (1 = all delivered)", stat = "Minimum", metrics = [["AWS/Firehose", "DeliveryToS3.Success", "DeliveryStreamName", var.resources.firehose_stream]] },
    { title = "Firehose: oldest undelivered record (s)", stat = "Maximum", metrics = [["AWS/Firehose", "DeliveryToS3.DataFreshness", "DeliveryStreamName", var.resources.firehose_stream]] },
    { title = "OpenSearch: cluster status (red, yellow)", stat = "Maximum", metrics = [
      ["AWS/ES", "ClusterStatus.red", "DomainName", var.resources.opensearch_domain, "ClientId", var.resources.aws_account_id],
    ["AWS/ES", "ClusterStatus.yellow", "DomainName", var.resources.opensearch_domain, "ClientId", var.resources.aws_account_id]] },
    { title = "OpenSearch: free storage, fullest node (MB)", stat = "Minimum", metrics = [["AWS/ES", "FreeStorageSpace", "DomainName", var.resources.opensearch_domain, "ClientId", var.resources.aws_account_id]] },
    { title = "RDS: CPU (%)", stat = "Average", metrics = [["AWS/RDS", "CPUUtilization", "DBInstanceIdentifier", var.resources.rds_instance_id]] },
    { title = "RDS: free storage (bytes)", stat = "Minimum", metrics = [["AWS/RDS", "FreeStorageSpace", "DBInstanceIdentifier", var.resources.rds_instance_id]] },
    { title = "RDS: connections", stat = "Maximum", metrics = [["AWS/RDS", "DatabaseConnections", "DBInstanceIdentifier", var.resources.rds_instance_id]] },
    { title = "Host: CPU (%)", stat = "Average", metrics = [["AWS/EC2", "CPUUtilization", "InstanceId", var.resources.ec2_instance_id]] },
    { title = "Host: memory used (%)", stat = "Maximum", metrics = [[local.w.platform, "HostMemoryUsedPercent"]] },
    { title = "Host: volumes used (%)", stat = "Maximum", metrics = [[local.w.platform, "RootDiskUsedPercent"], [local.w.platform, "DataDiskUsedPercent"]] },
    { title = "AI queue: messages waiting", stat = "Maximum", metrics = [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", var.resources.ai_queue]] },
    { title = "AI queue: oldest message (s)", stat = "Maximum", metrics = [["AWS/SQS", "ApproximateAgeOfOldestMessage", "QueueName", var.resources.ai_queue]] },
    { title = "AI investigations failed", stat = "Sum", metrics = [[local.w.platform, "AiInvestigationFailures"]] },
    { title = "API and web interface reachable (1 = yes)", stat = "Minimum", metrics = [[local.w.platform, "ApiAvailable"], [local.w.platform, "FrontendAvailable"]] },
    { title = "Sign-in failures and denied requests", stat = "Sum", metrics = [[local.w.platform, "AuthenticationFailures"]] },
    { title = "Reports failed, alerts abandoned", stat = "Sum", metrics = [[local.w.platform, "ReportFailures"], [local.w.platform, "AlertsAbandoned"]] },
  ]
}

resource "aws_cloudwatch_dashboard" "this" {
  dashboard_name = "${var.name_prefix}-platform"
  dashboard_body = jsonencode({
    widgets = concat(
      [{
        type       = "alarm", x = 0, y = 0, width = 24, height = 4
        properties = { title = "Alarms", alarms = [for k in sort(keys(local.alarms)) : aws_cloudwatch_metric_alarm.this[k].arn] }
      }],
      [for i, w in local.widgets : {
        type = "metric", x = (i % 3) * 8, y = 4 + floor(i / 3) * 6, width = 8, height = 6
        properties = {
          title  = w.title, region = var.aws_region, view = "timeSeries", stacked = false
          period = 300, stat = w.stat, metrics = w.metrics
          yAxis  = { left = { min = 0 } }
        }
      }]
    )
  })
}
