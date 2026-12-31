# SNS topics for SOC alerts. Encrypted with a customer managed key. No subscriptions are created unless
# endpoints are supplied: recipients are an operational decision, not something this code invents.

data "aws_caller_identity" "current" {}

resource "aws_sns_topic" "this" {
  for_each          = var.topics
  name              = "${var.name_prefix}-${each.key}"
  display_name      = each.value.display_name
  kms_master_key_id = var.kms_key_arn
  tags              = var.tags
}

data "aws_iam_policy_document" "topic" {
  for_each = var.topics

  dynamic "statement" {
    for_each = length(var.publisher_role_arns) > 0 ? [1] : []
    content {
      sid       = "PublishersOnly"
      actions   = ["sns:Publish"]
      resources = [aws_sns_topic.this[each.key].arn]
      principals {
        type        = "AWS"
        identifiers = var.publisher_role_arns
      }
    }
  }

  # AWS services (CloudWatch alarms) publishing on behalf of this account only.
  dynamic "statement" {
    for_each = length(var.publisher_service_principals) > 0 ? [1] : []
    content {
      sid       = "ServicePublishers"
      actions   = ["sns:Publish"]
      resources = [aws_sns_topic.this[each.key].arn]
      principals {
        type        = "Service"
        identifiers = var.publisher_service_principals
      }
      condition {
        test     = "StringEquals"
        variable = "aws:SourceAccount"
        values   = [data.aws_caller_identity.current.account_id]
      }
    }
  }

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.this[each.key].arn]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_sns_topic_policy" "this" {
  for_each = var.topics
  arn      = aws_sns_topic.this[each.key].arn
  policy   = data.aws_iam_policy_document.topic[each.key].json
}

locals {
  subscriptions = merge([for topic, t in var.topics : {
    for i, s in t.subscriptions : "${topic}-${i}" => merge(s, { topic = topic })
  }]...)
}

resource "aws_sns_topic_subscription" "this" {
  for_each  = local.subscriptions
  topic_arn = aws_sns_topic.this[each.value.topic].arn
  protocol  = each.value.protocol
  endpoint  = each.value.endpoint
}
