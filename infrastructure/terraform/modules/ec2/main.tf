data "aws_ssm_parameter" "ubuntu_2404" {
  count = var.ami_id == null ? 1 : 0
  name  = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

locals {
  ami_id = var.ami_id != null ? var.ami_id : nonsensitive(data.aws_ssm_parameter.ubuntu_2404[0].value)
  # Stable device names; on Nitro instances the OS sees NVMe devices, so the
  # bootstrap locates volumes by volume ID, not by these names.
  device_names = ["/dev/sdf", "/dev/sdg", "/dev/sdh", "/dev/sdi"]
  volume_keys  = sort(keys(var.data_volume_ids))
}

resource "aws_instance" "this" {
  ami                         = local.ami_id
  instance_type               = var.instance_type
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = var.security_group_ids
  iam_instance_profile        = var.instance_profile_name
  associate_public_ip_address = false
  monitoring                  = true
  ebs_optimized               = true
  disable_api_termination     = true
  user_data                   = var.user_data

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1          # containers on bridge networks cannot reach instance credentials
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    kms_key_id            = var.ebs_kms_key_arn
    delete_on_termination = true
    tags                  = merge(var.tags, { Name = "${var.name}-root" })
  }

  tags = merge(var.tags, { Name = var.name })

  lifecycle {
    # A newer AMI in the SSM parameter must not silently replace the host.
    ignore_changes = [ami]

    precondition {
      condition     = length(var.data_volume_ids) <= length(local.device_names)
      error_message = "At most ${length(local.device_names)} data volumes are supported."
    }
  }
}

resource "aws_volume_attachment" "data" {
  for_each = { for i, k in local.volume_keys : k => local.device_names[i] }

  device_name = each.value
  volume_id   = var.data_volume_ids[each.key]
  instance_id = aws_instance.this.id
  # Never force-detach a volume holding unsent spool data.
  force_detach                   = false
  stop_instance_before_detaching = true
}
