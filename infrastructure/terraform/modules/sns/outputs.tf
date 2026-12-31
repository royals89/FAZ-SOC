output "topic_arns" {
  value = { for k, t in aws_sns_topic.this : k => t.arn }
}

output "subscription_count" {
  value = length(aws_sns_topic_subscription.this)
}

output "topics" {
  description = "Topic resources, for policy tests."
  value       = aws_sns_topic.this
}
