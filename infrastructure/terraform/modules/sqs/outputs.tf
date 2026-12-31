output "queue_url" {
  value = aws_sqs_queue.this.url
}

output "queue_arn" {
  value = aws_sqs_queue.this.arn
}

output "dlq_arn" {
  value = aws_sqs_queue.dlq.arn
}

output "queue" {
  description = "Planned settings, for tests."
  value = {
    name               = aws_sqs_queue.this.name
    dlq_name           = aws_sqs_queue.dlq.name
    visibility_timeout = aws_sqs_queue.this.visibility_timeout_seconds
    kms_key            = aws_sqs_queue.this.kms_master_key_id
    dlq_kms_key        = aws_sqs_queue.dlq.kms_master_key_id
    max_message_size   = aws_sqs_queue.this.max_message_size
    dlq_retention      = aws_sqs_queue.dlq.message_retention_seconds
  }
}

output "alarms" {
  value = [aws_cloudwatch_metric_alarm.dlq_not_empty.alarm_name, aws_cloudwatch_metric_alarm.backlog_age.alarm_name]
}
