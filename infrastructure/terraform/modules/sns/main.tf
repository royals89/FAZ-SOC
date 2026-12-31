# SNS topics for SOC alerts. Encrypted with a customer managed key. No subscriptions are created unless
# endpoints are supplied: recipients are an operational decision, not something this code invents.

resource "aws_sns_topic" "this" {
  for_each          = var.topics
  name              = "${var.name_prefix}-${each.key}"
  display_name      = each.value.display_name
  kms_master_key_id = var.kms_key_arn
  tags              = var.tags
}

data "aws_iam_policy_document" "topic" {
  for_each = var.topics

  statement {
    sid       = "PublishersOnly"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.this[each.key].arn]
    principals {
      type        = "AWS"
      identifiers = var.publisher_role_arns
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
