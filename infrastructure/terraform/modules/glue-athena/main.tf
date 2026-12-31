# Query layer over the raw archive: Glue Data Catalog table with partition
# projection (no crawler, no partition maintenance) and an Athena workgroup
# with a per-query scan limit and encrypted results.

locals {
  raw_location = "s3://${var.raw_bucket_name}/${var.raw_prefix_root}"
}

resource "aws_glue_catalog_database" "this" {
  name        = var.database_name
  description = "SOC FortiAnalyzer log archive"
}

resource "aws_glue_catalog_table" "raw_events" {
  name          = "raw_events"
  database_name = aws_glue_catalog_database.this.name
  description   = "Collector envelopes exactly as archived by Firehose (GZIP NDJSON). The original log line is in raw, or raw_b64 when it was not valid UTF-8."
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    "EXTERNAL"        = "TRUE"
    "classification"  = "json"
    "compressionType" = "gzip"

    # Partition projection: Athena computes partitions from these rules.
    "projection.enabled"        = "true"
    "projection.year.type"      = "integer"
    "projection.year.range"     = "${var.projection_first_year},${var.projection_last_year}"
    "projection.month.type"     = "integer"
    "projection.month.range"    = "1,12"
    "projection.month.digits"   = "2"
    "projection.day.type"       = "integer"
    "projection.day.range"      = "1,31"
    "projection.day.digits"     = "2"
    "projection.hour.type"      = "integer"
    "projection.hour.range"     = "0,23"
    "projection.hour.digits"    = "2"
    "storage.location.template" = "${local.raw_location}year=$${year}/month=$${month}/day=$${day}/hour=$${hour}/"
  }

  partition_keys {
    name = "year"
    type = "string"
  }
  partition_keys {
    name = "month"
    type = "string"
  }
  partition_keys {
    name = "day"
    type = "string"
  }
  partition_keys {
    name = "hour"
    type = "string"
  }

  storage_descriptor {
    location      = local.raw_location
    input_format  = "org.apache.hadoop.mapred.TextInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat"

    ser_de_info {
      name                  = "json"
      serialization_library = "org.openx.data.jsonserde.JsonSerDe"
      # A malformed line fails the query instead of being skipped without notice.
      parameters = {
        "ignore.malformed.json" = "false"
      }
    }

    columns {
      name    = "v"
      type    = "int"
      comment = "Envelope version"
    }
    columns {
      name    = "event_id"
      type    = "string"
      comment = "ULID assigned once at receipt; identical across retries and replays"
    }
    columns {
      name    = "recv_ts"
      type    = "string"
      comment = "Collector receive time, UTC ISO 8601 with milliseconds"
    }
    columns {
      name    = "faz_id"
      type    = "string"
      comment = "Registered FortiAnalyzer identifier"
    }
    columns {
      name    = "peer_ip"
      type    = "string"
      comment = "Source address of the forwarding connection"
    }
    columns {
      name    = "devid"
      type    = "string"
      comment = "Device serial parsed from the log line, when present"
    }
    columns {
      name    = "raw_sha256"
      type    = "string"
      comment = "SHA-256 of the original bytes"
    }
    columns {
      name    = "raw"
      type    = "string"
      comment = "Original log line, unmodified"
    }
    columns {
      name    = "raw_b64"
      type    = "string"
      comment = "Original bytes, base64, when not valid UTF-8"
    }
    columns {
      name    = "truncated"
      type    = "boolean"
      comment = "True when the connection closed in the middle of this message"
    }
  }
}

resource "aws_athena_workgroup" "this" {
  name          = var.workgroup_name
  description   = "SOC archive queries: enforced scan limit and encrypted results"
  state         = "ENABLED"
  force_destroy = false

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.bytes_scanned_cutoff_per_query

    result_configuration {
      output_location = "s3://${var.results_bucket_name}/athena/"
      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.results_kms_key_arn
      }
    }
  }

  tags = var.tags
}
