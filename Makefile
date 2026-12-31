# FAZ-SOC developer entry points.
# CHANGE CONTROL: there is deliberately NO `apply` target. Applying Terraform
# requires explicit approval and is done by hand from a reviewed plan file.

TF_ENV ?= infrastructure/terraform/environments/prod
TF_ROOT := infrastructure/terraform

.PHONY: help tf-fmt tf-fmt-check tf-validate tf-test tf-plan discovery collector-test collector-bench pipeline-test backend-test db-test-start db-check rules-test workers-test ai-test hardening-test security-scan perf-outage perf-pipeline restore-drill cost-validate images-lock images-lock-check preplan-check

help:
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

tf-fmt: ## Format all Terraform
	terraform fmt -recursive $(TF_ROOT)

tf-fmt-check: ## Fail if Terraform is not formatted
	terraform fmt -recursive -check -diff $(TF_ROOT)

tf-validate: ## Validate prod environment and bootstrap (no backend, no AWS calls)
	cd $(TF_ENV) && terraform init -backend=false -input=false && terraform validate
	cd $(TF_ROOT)/bootstrap && terraform init -backend=false -input=false && terraform validate

tf-test: ## Offline policy tests with a mocked AWS provider (no credentials used)
	cd $(TF_ENV) && terraform init -backend=false -input=false && terraform test

tf-plan: ## Generate a plan file for review (read-only against AWS; needs backend.hcl + terraform.tfvars)
	cd $(TF_ENV) && terraform init -input=false -backend-config=backend.hcl && terraform plan -input=false -out=foundation.tfplan

discovery: ## Read-only AWS discovery (describe/list/get only)
	AWS_REGION=ap-south-1 ./scripts/discovery/aws_readonly_discovery.sh

collector-test: ## Collector unit, integration and failure tests (synthetic data, no AWS)
	cd collector && python -m pytest -q tests

collector-bench: ## Collector throughput benchmark (synthetic data, loopback, no AWS)
	cd collector && python tests/perf/bench.py --seconds 10

pipeline-test: ## Archive reader/verification tests and the offline end-to-end chain (moto + simulated Firehose)
	cd pipeline && python -m pytest -q tests

db-test-start: ## Start a throwaway local PostgreSQL for backend tests (prints SOC_TEST_DATABASE_URL)
	./scripts/dev/start-test-postgres.sh

backend-test: ## Backend API, authorization and schema tests (real PostgreSQL in SOC_TEST_DATABASE_URL, fake identity provider)
	cd backend && python -m pytest -q tests

db-check: ## Fail if the models and the migrations have drifted (needs SOC_DATABASE_URL at migration head)
	cd database && alembic check

rules-test: ## Run every detection rule's own test cases (synthetic events)
	cd workers && PYTHONPATH=.:../collector python -m soc_workers.detection.selftest ../detection-rules

workers-test: ## Detection engine, stream consumer, incident/alert, indexer, report and health worker tests (real PostgreSQL, emulated Kinesis/SNS/S3, OpenSearch stub)
	cd workers && python -m pytest -q tests

ai-test: ## AI investigation: tools, agent loop, runtime contract, queue worker, DB roles (real PostgreSQL + Strands loop; FAKE model, emulated SQS, stub AgentCore). Needs: pip install -e "ai[runtime,test]"
	cd ai && python -m pytest -q tests

ui-install: ## Install the web interface's pinned dependencies (npm ci)
	cd frontend && npm ci

ui-check: ## Web interface: typecheck, lint, unit/component tests, production build
	cd frontend && npm run typecheck && npm run lint && npm test && npm run build

ui-dev-stack: ## DEV ONLY: real API + dev identity provider + DEMO DATA on loopback (needs SOC_TEST_DATABASE_URL; drops that schema)
	python scripts/dev/ui_stack.py

ui-e2e: ## Browser tests against the real API through the shipped nginx config over TLS (starts and stops its own stack)
	scripts/dev/run-ui-e2e.sh

hardening-test: ## Container, compose and Dockerfile policy tests (static, no Docker needed)
	python -m pytest -q hardening/tests

security-scan: ## Dependency audit, static analysis, Terraform/Dockerfile policy (needs pip-audit, bandit, checkov, npm)
	hardening/security-scan.sh

perf-outage: ## Collector outage and backlog recovery test (synthetic data, loopback, needs ~6 GB free disk)
	python hardening/perf/outage_recovery.py

perf-pipeline: ## Indexer, API and report measurements (LOCAL PostgreSQL + OpenSearch; drops SOC_TEST_DATABASE_URL schema)
	python hardening/perf/pipeline_perf.py

restore-drill: ## Database backup and restore drill on the LOCAL PostgreSQL in SOC_TEST_DATABASE_URL
	python hardening/backup/db_restore_drill.py

cost-validate: ## Monthly cost of the Terraform defaults at the recorded list prices, compared with Milestone 0
	python hardening/cost/validate_cost.py

images-lock: ## Regenerate the hash-locked dependency files of the Python images (needs uv and PyPI)
	deployment/images/lock-dependencies.sh

images-lock-check: ## Fail if a lock file no longer matches its pyproject.toml
	deployment/images/lock-dependencies.sh --check

preplan-check: ## Checks that must pass before terraform plan is requested (no AWS call)
	infrastructure/terraform/preplan-check.sh
