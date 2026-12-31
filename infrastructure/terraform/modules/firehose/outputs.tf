output "delivery_stream_arn" {
  value = aws_kinesis_firehose_delivery_stream.this.arn
}

output "delivery_stream_name" {
  value = aws_kinesis_firehose_delivery_stream.this.name
}

output "role_arn" {
  value = aws_iam_role.this.arn
}

output "log_group_name" {
  value = aws_cloudwatch_log_group.this.name
}

output "prefix" {
  value = local.prefix
}

output "error_prefix" {
  value = local.error_prefix
}

output "delivery_stream" {
  description = "Full object, for policy tests."
  value       = aws_kinesis_firehose_delivery_stream.this
}
