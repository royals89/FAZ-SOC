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

output "policy_statements" {
  description = "Who may publish to each topic, for policy tests."
  value = { for k, d in data.aws_iam_policy_document.topic : k => [for s in d.statement : {
    sid            = s.sid
    principals     = toset(flatten([for p in s.principals : p.identifiers]))
    source_account = try(one(flatten([for c in s.condition : c.values if c.variable == "aws:SourceAccount"])), null)
  }] }
}
