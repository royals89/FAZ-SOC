# Amazon OpenSearch Service domain for 7-day event search. VPC-only, encrypted, fine-grained access control.
# Index templates, the 7-day lifecycle policy and the access roles live inside the domain and are applied by
# `python -m soc_workers.indexer.setup` (see docs/milestone-5/Detection_Operations.md).
#
# PREREQUISITE: the account must already have the service-linked role AWSServiceRoleForAmazonOpenSearchService
# (needed for VPC domains). Set create_service_linked_role = true only if discovery shows it is missing.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  domain_arn = "arn:${data.aws_partition.current.partition}:es:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:domain/${var.domain_name}"

  # One subnet per Availability Zone, at most three.
  subnet_by_az = { for s in var.subnets : s.availability_zone => s.id... }
  azs          = slice(sort(keys(local.subnet_by_az)), 0, min(3, length(local.subnet_by_az)))
  subnet_ids   = [for az in local.azs : local.subnet_by_az[az][0]]
  multi_az     = length(local.azs) > 1
}

resource "aws_iam_service_linked_role" "opensearch" {
  count            = var.create_service_linked_role ? 1 : 0
  aws_service_name = "opensearchservice.amazonaws.com"
}

resource "aws_security_group" "domain" {
  name        = "${var.name_prefix}-opensearch"
  description = "SOC OpenSearch: HTTPS from the SOC host only"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-opensearch" })
}

resource "aws_vpc_security_group_ingress_rule" "from_host" {
  security_group_id            = aws_security_group.domain.id
  description                  = "HTTPS from the SOC host"
  referenced_security_group_id = var.client_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# The host security group has no general egress; open HTTPS to the domain only.
resource "aws_vpc_security_group_egress_rule" "host_to_domain" {
  security_group_id            = var.client_security_group_id
  description                  = "HTTPS to the SOC OpenSearch domain"
  referenced_security_group_id = aws_security_group.domain.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_cloudwatch_log_group" "domain" {
  for_each          = toset(["audit", "application"])
  name              = "${var.log_group_prefix}/opensearch/${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn
  tags              = var.tags
}

data "aws_iam_policy_document" "log_delivery" {
  statement {
    sid       = "OpenSearchLogDelivery"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for g in aws_cloudwatch_log_group.domain : "${g.arn}:*"]
    principals {
      type        = "Service"
      identifiers = ["es.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = [local.domain_arn]
    }
  }
}

resource "aws_cloudwatch_log_resource_policy" "domain" {
  policy_name     = "${var.name_prefix}-opensearch-logs"
  policy_document = data.aws_iam_policy_document.log_delivery.json
}

# Only the named IAM roles may send requests; what each may do inside the domain is decided by
# fine-grained access control roles (soc_indexer, soc_reader).
data "aws_iam_policy_document" "access" {
  statement {
    sid       = "NamedRolesOnly"
    actions   = ["es:ESHttp*"]
    resources = ["${local.domain_arn}/*"]
    principals {
      type        = "AWS"
      identifiers = concat([var.master_role_arn], var.client_role_arns)
    }
  }
}

resource "aws_opensearch_domain" "this" {
  domain_name     = var.domain_name
  engine_version  = var.engine_version
  access_policies = data.aws_iam_policy_document.access.json
  tags            = var.tags

  cluster_config {
    instance_type            = var.data_instance_type
    instance_count           = var.data_instance_count
    dedicated_master_enabled = var.dedicated_master_count > 0
    dedicated_master_type    = var.dedicated_master_count > 0 ? var.dedicated_master_type : null
    dedicated_master_count   = var.dedicated_master_count > 0 ? var.dedicated_master_count : null
    zone_awareness_enabled   = local.multi_az

    dynamic "zone_awareness_config" {
      for_each = local.multi_az ? [1] : []
      content {
        availability_zone_count = length(local.azs)
      }
    }
  }

  ebs_options {
    ebs_enabled = true
    volume_type = "gp3"
    volume_size = var.volume_size_gb
    iops        = var.volume_iops
    throughput  = var.volume_throughput
  }

  vpc_options {
    subnet_ids         = local.subnet_ids
    security_group_ids = [aws_security_group.domain.id]
  }

  encrypt_at_rest {
    enabled    = true
    kms_key_id = var.kms_key_arn
  }

  node_to_node_encryption {
    enabled = true
  }

  domain_endpoint_options {
    enforce_https       = true
    tls_security_policy = var.tls_security_policy
  }

  advanced_security_options {
    enabled                        = true
    internal_user_database_enabled = false
    master_user_options {
      master_user_arn = var.master_role_arn
    }
  }

  log_publishing_options {
    log_type                 = "AUDIT_LOGS"
    cloudwatch_log_group_arn = aws_cloudwatch_log_group.domain["audit"].arn
  }

  log_publishing_options {
    log_type                 = "ES_APPLICATION_LOGS"
    cloudwatch_log_group_arn = aws_cloudwatch_log_group.domain["application"].arn
  }

  software_update_options {
    auto_software_update_enabled = false
  }

  depends_on = [aws_cloudwatch_log_resource_policy.domain, aws_iam_service_linked_role.opensearch]

  lifecycle {
    precondition {
      condition     = var.data_instance_count % length(local.azs) == 0
      error_message = "data_instance_count must be a multiple of the number of Availability Zones used (${length(local.azs)})."
    }
  }
}
