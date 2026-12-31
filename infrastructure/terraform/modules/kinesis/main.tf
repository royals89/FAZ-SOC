# SOC event stream. Producers: collector publisher. Consumers: Firehose (archive),
# detection worker (Milestone 5).

resource "aws_kinesis_stream" "this" {
  name             = var.stream_name
  retention_period = var.retention_hours
  shard_count      = var.stream_mode == "PROVISIONED" ? var.shard_count : null

  stream_mode_details {
    stream_mode = var.stream_mode
  }

  encryption_type = "KMS"
  kms_key_id      = var.kms_key_arn

  shard_level_metrics = var.shard_level_metrics

  # A registered consumer blocks deletion; the stream is never force-deleted.
  enforce_consumer_deletion = false

  tags = merge(var.tags, { Name = var.stream_name })
}
