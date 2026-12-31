output "bucket_arns" {
  value = { for k, v in aws_s3_bucket.this : k => v.arn }
}

output "bucket_names" {
  value = { for k, v in aws_s3_bucket.this : k => v.id }
}

# Full objects, for policy tests.
output "public_access_blocks" {
  value = aws_s3_bucket_public_access_block.this
}

output "encryption" {
  value = aws_s3_bucket_server_side_encryption_configuration.this
}

output "versioning" {
  value = aws_s3_bucket_versioning.this
}

output "lifecycle" {
  value = aws_s3_bucket_lifecycle_configuration.this
}

output "ownership" {
  value = aws_s3_bucket_ownership_controls.this
}
