output "alarm_names" {
  value = { for k, a in aws_cloudwatch_metric_alarm.this : k => a.alarm_name }
}

output "alarms" {
  description = "Alarm settings, for plan-level tests."
  value = { for k, a in aws_cloudwatch_metric_alarm.this : k => {
    namespace = a.namespace, metric = a.metric_name, threshold = a.threshold, missing = a.treat_missing_data
    actions   = a.alarm_actions
  } }
}

output "dashboard_name" {
  value = aws_cloudwatch_dashboard.this.dashboard_name
}
