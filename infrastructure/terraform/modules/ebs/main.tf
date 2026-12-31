# Data volumes live outside the instance lifecycle so the host can be rebuilt
# (EC2 rebuild runbook) without losing the collector spool.
resource "aws_ebs_volume" "this" {
  for_each = var.volumes

  availability_zone = var.availability_zone
  type              = "gp3"
  size              = each.value.size_gb
  iops              = each.value.iops
  throughput        = each.value.throughput
  encrypted         = true
  kms_key_id        = var.kms_key_arn
  final_snapshot    = true

  tags = merge(var.tags, {
    Name       = "${var.name_prefix}-${each.key}"
    Purpose    = each.key
    MountPoint = each.value.mount_point
  })
}
