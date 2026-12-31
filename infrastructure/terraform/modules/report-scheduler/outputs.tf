output "schedule_name" {
  value = aws_scheduler_schedule.tick.name
}

output "schedule_expression" {
  value = aws_scheduler_schedule.tick.schedule_expression
}

output "role_arn" {
  value = aws_iam_role.this.arn
}
