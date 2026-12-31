data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
}

# --- Instance role: host-level duties only -----------------------------------
data "aws_iam_policy_document" "instance_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "instance" {
  name               = "${var.name_prefix}-host"
  description        = "SOC shared host: SSM, image pull, host logs, and assuming per-function roles"
  assume_role_policy = data.aws_iam_policy_document.instance_trust.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "instance" {
  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid = "EcrPull"
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = var.ecr_repository_arns
  }

  statement {
    sid = "HostLogs"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
      "logs:DescribeLogStreams",
    ]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:${var.log_group_prefix}/*"]
  }

  dynamic "statement" {
    for_each = length(var.function_roles) > 0 ? [1] : []
    content {
      sid       = "AssumeFunctionRoles"
      actions   = ["sts:AssumeRole"]
      resources = [for k, r in aws_iam_role.function : r.arn]
    }
  }
}

resource "aws_iam_role_policy" "instance" {
  name   = "host-baseline"
  role   = aws_iam_role.instance.id
  policy = data.aws_iam_policy_document.instance.json
}

resource "aws_iam_instance_profile" "instance" {
  name = "${var.name_prefix}-host"
  role = aws_iam_role.instance.name
  tags = var.tags
}

# --- Per-function roles --------------------------------------------------------
data "aws_iam_policy_document" "function_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.instance.arn]
    }
  }
}

resource "aws_iam_role" "function" {
  for_each = var.function_roles

  name                 = "${var.name_prefix}-${each.key}"
  description          = each.value.description
  assume_role_policy   = data.aws_iam_policy_document.function_trust.json
  max_session_duration = var.max_session_duration
  tags                 = merge(var.tags, { Function = each.key })
}

resource "aws_iam_role_policy" "function" {
  for_each = var.function_roles

  name   = "least-privilege"
  role   = aws_iam_role.function[each.key].id
  policy = each.value.policy_json
}
