output "volume_ids" {
  description = "Map of purpose to volume ID."
  value       = { for k, v in aws_ebs_volume.this : k => v.id }
}

output "mounts" {
  description = "Map of purpose to { volume_id, mount_point } for the host bootstrap."
  value = { for k, v in aws_ebs_volume.this : k => {
    volume_id   = v.id
    mount_point = var.volumes[k].mount_point
  } }
}

output "volumes" {
  description = "Full volume objects, for policy tests."
  value       = aws_ebs_volume.this
}
