# AI investigation agent on Amazon Bedrock AgentCore Runtime.
#
# Always created (no running cost): the execution role and the security group, so that database,
# search-domain and endpoint access can be prepared and reviewed in advance.
# Created only when var.container_uri is set: the agent runtime and its endpoint.
#
# NOT TESTED against AWS. The resource arguments are checked against the provider schema
# (hashicorp/aws 6.75.0) by `terraform validate`; the trust policy and the permissions AgentCore
# itself needs (image pull, logs) follow the AWS documentation and still have to be confirmed in
# the target account - see docs/milestone-6/AI_Operations.md.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

data "aws_prefix_list" "s3" {
  name = "com.amazonaws.${data.aws_region.current.region}.s3"
}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
}

# --- Execution role ------------------------------------------------------------------------------
data "aws_iam_policy_document" "trust" {
  statement {
    sid     = "AgentCoreRuntimeOnly"
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:bedrock-agentcore:${local.region}:${local.account_id}:*"]
    }
  }
}

resource "aws_iam_role" "agent" {
  name               = "${var.name_prefix}-ai-agent"
  description        = "AI investigation agent (AgentCore Runtime): read-only evidence access and model invocation"
  assume_role_policy = data.aws_iam_policy_document.trust.json
  tags               = var.tags
}

data "aws_iam_policy_document" "platform" {
  statement {
    sid       = "EcrAuth"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid       = "PullAgentImage"
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [var.ecr_repository_arn]
  }

  statement {
    sid       = "RuntimeLogGroups"
    actions   = ["logs:CreateLogGroup", "logs:DescribeLogStreams"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"]
  }

  statement {
    sid       = "RuntimeLogStreams"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*"]
  }
}

resource "aws_iam_role_policy" "platform" {
  name   = "agentcore-platform"
  role   = aws_iam_role.agent.id
  policy = data.aws_iam_policy_document.platform.json
}

resource "aws_iam_role_policy" "evidence" {
  name   = "least-privilege"
  role   = aws_iam_role.agent.id
  policy = var.policy_json
}

# --- Network: the agent reaches the database, the search domain and AWS endpoints, nothing else ----
resource "aws_security_group" "agent" {
  name        = "${var.name_prefix}-ai-agent"
  description = "AI investigation agent runtime: no inbound; outbound to the SOC database, search domain and AWS endpoints"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-ai-agent" })
}

resource "aws_vpc_security_group_egress_rule" "db" {
  security_group_id            = aws_security_group.agent.id
  description                  = "PostgreSQL to the SOC database"
  referenced_security_group_id = var.db_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_egress_rule" "https_vpc" {
  security_group_id = aws_security_group.agent.id
  description       = "HTTPS to the search domain and interface VPC endpoints"
  cidr_ipv4         = var.vpc_cidr_block
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "https_s3" {
  security_group_id = aws_security_group.agent.id
  description       = "HTTPS to S3 via gateway endpoint"
  prefix_list_id    = data.aws_prefix_list.s3.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "dns" {
  for_each = toset(["udp", "tcp"])

  security_group_id = aws_security_group.agent.id
  description       = "DNS (${each.key}) to the VPC resolver"
  cidr_ipv4         = var.vpc_cidr_block
  ip_protocol       = each.key
  from_port         = 53
  to_port           = 53
}

resource "aws_vpc_security_group_ingress_rule" "db_from_agent" {
  security_group_id            = var.db_security_group_id
  description                  = "PostgreSQL from the AI agent runtime"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "https_from_agent" {
  for_each = { opensearch = var.opensearch_security_group_id, endpoints = var.endpoints_security_group_id }

  security_group_id            = each.value
  description                  = "HTTPS from the AI agent runtime"
  referenced_security_group_id = aws_security_group.agent.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

# --- Runtime (only when an image is supplied) -------------------------------------------------
resource "aws_bedrockagentcore_agent_runtime" "this" {
  count = var.container_uri == null ? 0 : 1

  agent_runtime_name    = var.runtime_name
  description           = "SOC AI investigation agent: read-only evidence tools, structured findings"
  role_arn              = aws_iam_role.agent.arn
  environment_variables = var.environment_variables
  tags                  = var.tags

  agent_runtime_artifact {
    container_configuration {
      container_uri = var.container_uri
    }
  }

  network_configuration {
    network_mode = "VPC"
    network_mode_config {
      security_groups = [aws_security_group.agent.id]
      subnets         = var.subnet_ids
    }
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  lifecycle_configuration = [{
    idle_runtime_session_timeout = var.idle_session_timeout_seconds
    max_lifetime                 = var.max_session_lifetime_seconds
  }]

  lifecycle {
    precondition {
      condition     = length(var.subnet_ids) >= 1
      error_message = "The agent runtime needs at least one private subnet."
    }
  }

  depends_on = [aws_iam_role_policy.platform, aws_iam_role_policy.evidence]
}

resource "aws_bedrockagentcore_agent_runtime_endpoint" "this" {
  count = var.container_uri == null ? 0 : 1

  name             = var.endpoint_name
  agent_runtime_id = aws_bedrockagentcore_agent_runtime.this[0].agent_runtime_id
  description      = "Endpoint the SOC AI worker invokes"
  tags             = var.tags
}
