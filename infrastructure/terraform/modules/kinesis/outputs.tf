output "stream_arn" {
  value = aws_kinesis_stream.this.arn
}

output "stream_name" {
  value = aws_kinesis_stream.this.name
}

output "stream" {
  description = "Full stream object, for policy tests."
  value       = aws_kinesis_stream.this
}
