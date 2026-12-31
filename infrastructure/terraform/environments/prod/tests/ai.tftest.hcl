# Offline plan-level tests for Milestone 6 (AI investigation queue, roles, agent runtime). The AWS provider is mocked: no credentials are used
# and no AWS API is called. All identifiers below are synthetic test fixtures, not real resources.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_region" {
    defaults = { region = "ap-south-1" }
  }
  mock_data "aws_vpc" {
    defaults = { cidr_block = "10.50.0.0/16" }
  }
  mock_data "aws_subnet" {
    defaults = { availability_zone = "ap-south-1a" }
  }
  mock_data "aws_prefix_list" {
    defaults = { id = "pl-0123456789abcdef0" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0123456789abcdef0" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_ecr_repository" {
    defaults = { arn = "arn:aws:ecr:ap-south-1:111122223333:repository/mock" }
  }
}

override_resource {
  target          = module.kms.aws_kms_key.this
  override_during = plan
  values = {
    arn = "arn:aws:kms:ap-south-1:111122223333:key/00000000-0000-0000-0000-000000000000"
  }
}

override_resource {
  target          = module.network.aws_security_group.host
  override_during = plan
  values          = { id = "sg-0aaaaaaaaaaaaaaaa" }
}

override_resource {
  target          = module.rds.aws_security_group.db
  override_during = plan
  values          = { id = "sg-0bbbbbbbbbbbbbbbb" }
}

override_resource {
  target          = module.opensearch.aws_security_group.domain
  override_during = plan
  values          = { id = "sg-0cccccccccccccccc" }
}

variables {
  expected_account_id         = "111122223333"
  owner                       = "soc-test"
  cost_center                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  existing_private_subnet_ids = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  faz_source_cidrs            = { faz-a = "10.10.1.10/32" }
  collector_port              = 6514
  ui_client_cidrs             = ["10.20.0.0/16"]
}

override_resource {
  target          = module.rds.aws_db_instance.this
  override_during = plan
  values          = { resource_id = "db-TESTRESOURCEID0000000000000", address = "soc-test.invalid", db_name = "soc" }
}

override_resource {
  target          = module.ai_runtime.aws_security_group.agent
  override_during = plan
  values          = { id = "sg-0dddddddddddddddd" }
}

override_resource {
  target          = module.network.aws_security_group.endpoints
  override_during = plan
  values          = { id = "sg-0eeeeeeeeeeeeeeee" }
}

run "queue_is_encrypted_and_has_a_dead_letter_queue" {
  command = plan

  assert {
    condition     = module.ai_queue.queue.name == "soc-prod-ai-investigations" && module.ai_queue.queue.dlq_name == "soc-prod-ai-investigations-dlq"
    error_message = "Unexpected queue names."
  }
  assert {
    condition     = module.ai_queue.queue.kms_key == module.kms.key_arns["data"] && module.ai_queue.queue.dlq_kms_key == module.kms.key_arns["data"]
    error_message = "Both queues must be encrypted with the SOC data key."
  }
  assert {
    condition     = module.ai_queue.queue.visibility_timeout == 480
    error_message = "Visibility timeout must exceed the worker's own (invoke timeout 300 s + 120 s)."
  }
  assert {
    condition     = module.ai_queue.queue.dlq_retention == 1209600 && module.ai_queue.queue.max_message_size == 4096
    error_message = "Dead-letter retention must be 14 days and messages must stay small."
  }
  assert {
    condition     = length(module.ai_queue.alarms) == 2
    error_message = "Backlog-age and dead-letter alarms must exist."
  }
}

run "no_runtime_and_no_model_access_by_default" {
  command = plan

  assert {
    condition     = module.ai_runtime.runtime == null && module.ai_runtime.runtime_arn == null
    error_message = "No AgentCore runtime may be created until an image is supplied."
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.ai_agent.statement : s if anytrue([for a in s.actions : startswith(a, "bedrock:")])]) == 0
    error_message = "Without approved model ARNs the agent role must hold no Bedrock permission."
  }
}

run "worker_role_can_queue_and_invoke_but_not_read_evidence" {
  command = plan

  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_worker.statement : s.resources if s.sid == "InvestigationQueue"][0] == toset(["arn:aws:sqs:ap-south-1:111122223333:soc-prod-ai-investigations"])
    error_message = "The worker may use the investigation queue only."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_worker.statement : s.resources if s.sid == "InvokeInvestigationAgent"][0] == toset(["arn:aws:bedrock-agentcore:ap-south-1:111122223333:runtime/soc_prod_investigator-*"])
    error_message = "The worker may invoke the SOC investigation runtime only."
  }
  assert {
    condition = alltrue(flatten([for s in data.aws_iam_policy_document.ai_worker.statement : [for a in s.actions :
    !startswith(a, "bedrock:") && !startswith(a, "es:") && !startswith(a, "athena:") && !startswith(a, "s3:") && !startswith(a, "sns:") && !startswith(a, "kinesis:")]]))
    error_message = "The worker must not call models or read events, the archive, the stream or alert topics."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.db_connect["ai-worker"].statement : s.resources][0] == toset(["arn:aws:rds-db:ap-south-1:111122223333:dbuser:db-TESTRESOURCEID0000000000000/soc_ai"])
    error_message = "The worker connects as soc_ai."
  }
}

run "agent_role_is_read_only_and_limited_to_approved_models" {
  command = plan

  variables {
    ai_model_resource_arns = [
      "arn:aws:bedrock:ap-south-1:111122223333:inference-profile/test.synthetic-profile-v1:0",
      "arn:aws:bedrock:ap-south-1::foundation-model/test.synthetic-model-v1:0",
    ]
  }

  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_agent.statement : s.resources if s.sid == "InvokeApprovedModelsOnly"][0] == toset(var.ai_model_resource_arns)
    error_message = "Model invocation must be limited to the listed resources."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.db_connect["ai-agent"].statement : s.resources][0] == toset(["arn:aws:rds-db:ap-south-1:111122223333:dbuser:db-TESTRESOURCEID0000000000000/soc_ai_reader"])
    error_message = "The agent connects as the read-only database user."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_agent.statement : s.actions if s.sid == "SearchEvents"][0] == toset(["es:ESHttpPost"]) && [for s in data.aws_iam_policy_document.ai_agent.statement : s.resources if s.sid == "SearchEvents"][0] == toset(["arn:aws:es:ap-south-1:111122223333:domain/soc-prod-events/soc-events-*/_search"])
    error_message = "The agent may only send search requests to the event indices."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_agent.statement : s.resources if s.sid == "ReadRawArchive"][0] == toset(["arn:aws:s3:::soc-prod-raw-archive-111122223333/raw/source=fortianalyzer/*"])
    error_message = "Archive reads must be limited to the FortiAnalyzer raw prefix."
  }
  assert {
    condition = alltrue(flatten([for s in data.aws_iam_policy_document.ai_agent.statement : [for a in s.actions : alltrue([
      for p in ["iam:", "ec2:", "ssm:", "sts:", "sns:", "sqs:", "kinesis:", "secretsmanager:", "lambda:", "rds:", "s3:Delete", "es:ESHttpPut", "es:ESHttpDelete", "glue:Create", "glue:Update", "glue:Delete", "athena:Create", "athena:Delete", "athena:Update"] :
    !startswith(a, p)]) && !endswith(a, "*")]]))
    error_message = "The agent role must hold no administrative, response or write action and no wildcard action."
  }
  assert {
    condition     = [for s in data.aws_iam_policy_document.ai_agent.statement : s.resources if s.sid == "AthenaResults"][0] == toset(["arn:aws:s3:::soc-prod-athena-results-111122223333/*"])
    error_message = "The only S3 write is Athena's own result location."
  }
}

run "agent_network_reaches_only_the_database_search_and_endpoints" {
  command = plan

  assert {
    condition     = module.ai_runtime.egress_rules.db.to == "sg-0bbbbbbbbbbbbbbbb" && module.ai_runtime.egress_rules.db.port == 5432
    error_message = "PostgreSQL egress must go to the database security group only."
  }
  assert {
    condition     = module.ai_runtime.egress_rules.https_vpc.to == "10.50.0.0/16" && module.ai_runtime.egress_rules.https_vpc.port == 443
    error_message = "HTTPS egress must stay inside the VPC (no 0.0.0.0/0)."
  }
}

run "runtime_is_private_and_configured_without_secrets" {
  command = plan

  variables {
    ai_runtime_image       = "111122223333.dkr.ecr.ap-south-1.amazonaws.com/soc-prod-ai-agent:test"
    ai_model_id            = "test.synthetic-profile-v1:0"
    ai_model_resource_arns = ["arn:aws:bedrock:ap-south-1:111122223333:inference-profile/test.synthetic-profile-v1:0"]
  }

  assert {
    condition     = module.ai_runtime.runtime.name == "soc_prod_investigator" && module.ai_runtime.runtime.protocol == "HTTP"
    error_message = "Unexpected runtime name or protocol."
  }
  assert {
    condition     = module.ai_runtime.runtime.network_mode == "VPC" && module.ai_runtime.runtime.subnets == toset(var.existing_private_subnet_ids)
    error_message = "The runtime must run in the SOC private subnets, not in public network mode."
  }
  assert {
    condition     = module.ai_runtime.runtime.environment["SOC_DB_USER"] == "soc_ai_reader" && module.ai_runtime.runtime.environment["SOC_DB_AUTH"] == "iam" && module.ai_runtime.runtime.environment["SOC_AI_MODEL_ID"] == "test.synthetic-profile-v1:0"
    error_message = "The agent must use the read-only database user with IAM authentication and the configured model."
  }
  assert {
    condition     = alltrue([for k in keys(module.ai_runtime.runtime.environment) : length(regexall("(?i)(password|secret|token|access_key)", k)) == 0])
    error_message = "No credential may be passed through environment variables."
  }
  assert {
    condition     = module.ai_runtime.runtime.environment["SOC_AI_TIMEOUT_SECONDS"] == "270"
    error_message = "The agent must stop before the worker's invoke timeout."
  }
}

run "rejects_a_runtime_without_an_approved_model" {
  command = plan

  variables {
    ai_runtime_image = "111122223333.dkr.ecr.ap-south-1.amazonaws.com/soc-prod-ai-agent:test"
  }

  expect_failures = [var.ai_runtime_image]
}

run "rejects_wildcard_model_access" {
  command = plan

  variables {
    ai_model_resource_arns = ["arn:aws:bedrock:*::foundation-model/*"]
  }

  expect_failures = [var.ai_model_resource_arns]
}

run "rejects_an_invoke_timeout_beyond_the_worker_limit" {
  command = plan

  variables {
    ai_invoke_timeout_seconds = 3600
  }

  expect_failures = [var.ai_invoke_timeout_seconds]
}
