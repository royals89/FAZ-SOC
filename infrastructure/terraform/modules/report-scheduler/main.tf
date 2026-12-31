# EventBridge Scheduler puts one small "tick" message on the report queue at a fixed rate. The report
# worker decides on each tick which report schedules (stored in PostgreSQL, edited in the web interface)
# are due. One AWS schedule therefore serves any number of report schedules, and the API needs no
# permission to create AWS schedules.

data "aws_caller_identity" "current" {}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

data "aws_iam_policy_document" "send" {
  statement {
    sid       = "SendTick"
    actions   = ["sqs:SendMessage"]
    resources = [var.queue_arn]
  }

  statement {
    sid       = "EncryptTick"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt"]
    resources = [var.queue_kms_key_arn]
  }
}

resource "aws_iam_role" "this" {
  name               = "${var.name_prefix}-report-scheduler"
  description        = "EventBridge Scheduler: send report ticks to one SQS queue"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "this" {
  name   = "send-report-ticks"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.send.json
}

resource "aws_scheduler_schedule" "tick" {
  name                = "${var.name_prefix}-report-tick"
  description         = "Wakes the report worker to check which report schedules are due"
  schedule_expression = "rate(${var.interval_minutes} minutes)"
  state               = var.enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = var.queue_arn
    role_arn = aws_iam_role.this.arn
    input    = jsonencode({ type = "report-tick" })

    retry_policy {
      maximum_event_age_in_seconds = 300 # a late tick is worthless: the next one is minutes away
      maximum_retry_attempts       = 2
    }
  }
}
