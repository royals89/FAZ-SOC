output "database_name" {
  value = aws_glue_catalog_database.this.name
}

output "raw_table_name" {
  value = aws_glue_catalog_table.raw_events.name
}

output "workgroup_name" {
  value = aws_athena_workgroup.this.name
}

output "raw_table" {
  description = "Full object, for policy tests."
  value       = aws_glue_catalog_table.raw_events
}

output "workgroup" {
  description = "Full object, for policy tests."
  value       = aws_athena_workgroup.this
}
