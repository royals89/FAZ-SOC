output "instance_role_arn" {
  value = aws_iam_role.instance.arn
}

output "instance_role_name" {
  value = aws_iam_role.instance.name
}

output "instance_profile_name" {
  value = aws_iam_instance_profile.instance.name
}

output "function_role_arns" {
  description = "Map of function name to role ARN."
  value       = { for k, r in aws_iam_role.function : k => r.arn }
}
