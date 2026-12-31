# 05 — Bedrock AgentCore and Model Availability Report (ap-south-1)

Evidence levels as in doc 04: **PRICED-IN-MUMBAI** (SKU present in the ap-south-1 price file), **PARTIAL** (search summary of an official page), **UNVERIFIED**. Nothing here is account-verified; `bedrock_foundation_models.json`, `bedrock_inference_profiles.json` and `agentcore_runtimes.json` from the discovery script are the authoritative check.

## 1. AgentCore

| Fact | Level |
|---|---|
| AgentCore Runtime is offered in Mumbai (Runtime vCPU/GB-hour SKUs in the ap-south-1 `AmazonBedrockAgentCore` offer; Mumbai listed for Runtime VPC mode with three AZs) | PRICED-IN-MUMBAI + PARTIAL |
| Gateway, Memory, Browser, Code Interpreter SKUs exist for Mumbai | PRICED-IN-MUMBAI |
| Policy and Evaluations: price SKUs exist, but the official regions page reportedly lists them as not supported in Mumbai | Conflict — UNVERIFIED. Not used by this design |
| Runtime limits: session max 8 h; idle timeout default 15 min; synchronous request timeout 15 min; payload 100 MB; 2 vCPU / 8 GB per session | PARTIAL |
| Container contract: listen on 0.0.0.0:8080, `POST /invocations`, `GET /ping`; ARM64 is the default architecture (x86_64 reportedly allowed on a newer platform version) | PARTIAL — build `linux/arm64` |
| VPC mode: ENIs in your subnets, security groups control reach to private OpenSearch/RDS | PARTIAL |
| Execution role trusted by `bedrock-agentcore.amazonaws.com`; invoke with `bedrock-agentcore:InvokeAgentRuntime` | PARTIAL |
| PrivateLink data-plane endpoint `com.amazonaws.<region>.bedrock-agentcore` exists | PARTIAL; availability in ap-south-1 UNVERIFIED |
| Terraform resources `aws_bedrockagentcore_agent_runtime`, `aws_bedrockagentcore_agent_runtime_endpoint` exist in hashicorp/aws | PARTIAL; first provider version UNVERIFIED — will be pinned from the registry in Milestone 1, not from memory |
| Two generations of Runtime price SKUs (plain and `-v2`); which applies to a new deployment | UNVERIFIED |

Components used by this design: **Runtime only**. Gateway, Memory, Identity, Browser, Code Interpreter, Policy and Evaluations are not required — the agent's eight tools are plain read-only functions inside the runtime container, calling a tool API in the SOC VPC. Not using Code Interpreter/Browser also removes two guardrail risks (arbitrary code, external browsing).

## 2. Strands Agents SDK

| Fact | Level |
|---|---|
| Python ≥ 3.10 | PARTIAL |
| Structured output via a Pydantic model (`structured_output_model`), validated; failure raises an exception | PARTIAL |
| Deployment to AgentCore by wrapping the agent in `BedrockAgentCoreApp` from the `bedrock-agentcore` SDK | PARTIAL |
| Exact current version; `BedrockModel(model_id=…, region_name=…)` parameter names; `@app.entrypoint` | UNVERIFIED — to be confirmed from the installed package in Milestone 6 |

Compatibility verdict: **plausible, not yet proven.** Milestone 6 starts with a minimal "hello" agent built for `linux/arm64` and run locally against the `/invocations` contract before any AWS deployment.

## 3. Models reachable from Mumbai

Prices are USD per 1M tokens from the ap-south-1 price file (PRICED-IN-MUMBAI). "In-region" / "global" is read from the SKU's usage-type suffix.

| Model | In-region price (in / out) | Global price (in / out) | Routing note |
|---|---|---|---|
| Claude Haiku 4.5 | 1.10 / 5.50 | 1.00 / 5.00 | India geo profile reported (PARTIAL) |
| Claude Sonnet 5 | 2.20 / 11.00 | 2.00 / 10.00 | India geo profile `in.anthropic.claude-sonnet-5` reported (PARTIAL) |
| Claude Sonnet 5.6 | 2.20 / 11.00 | 2.00 / 10.00 | In-region SKU exists; profile ID UNVERIFIED |
| Claude Opus 5 | 5.50 / 27.50 | 5.00 / 25.00 | India geo profile reported (PARTIAL) |
| Claude Haiku 5.5 | 0.11 / 0.55 | 0.10 / 0.50 | In-region SKU exists; profile ID UNVERIFIED. Price is 10x below Haiku 4.5 — treat as UNVERIFIED until checked on the pricing page |
| Claude Sonnet 4.5 / 4.6 / 5.5, Opus 4.x / 5.5 / 5.6 | — | global only | Data may be processed outside India |
| Amazon Nova Micro / Lite / Pro | 0.041/0.164, 0.071/0.284, 0.94/3.76 | — | Nova Lite reported as APAC geo profile (PARTIAL); destination regions UNVERIFIED |
| Amazon Nova 2 Lite / Pro | — | global only | |

Data residency:
- An **India geo inference profile** (prefix `in.`, routing only between ap-south-1 and ap-south-2) was reportedly launched 2026-09-29 for Opus 5, Sonnet 5 and Haiku 4.5 — PARTIAL (AWS blog seen via syndication).
- **Global** profiles can route to commercial regions worldwide — log excerpts would leave India.
- Tool-use support and context window per model: UNVERIFIED in this review.

## 4. Recommendation

| Option | Pros | Cons |
|---|---|---|
| A. Claude Sonnet 5 via India (`in.`) profile | Stays in India; strong tool use and reasoning for multi-step investigation | ~$0.18 per investigation at the assumed size; profile ID must be confirmed |
| B. Claude Haiku 4.5 via India profile | About half the cost | Weaker correlation reasoning; one third-party report of a structured-output gap on this profile (UNVERIFIED) |
| C. Global profile, newer model (e.g. Sonnet 5.6 global) | Latest capability, slightly cheaper | Data leaves India — needs explicit compliance sign-off |
| D. Amazon Nova Pro | Lowest cost with in-region SKU | Geo routing destinations UNVERIFIED; investigation quality to be tested |

**Pick: A as default, B as the configurable fallback**, both subject to confirmation with `aws bedrock list-inference-profiles --region ap-south-1`. The model ID is a runtime setting stored in `system_configurations`; nothing is hard-coded. A short evaluation set (recorded investigations scored for evidence accuracy, latency, cost) decides between A and B in Milestone 6.

## Sources

Price files `AmazonBedrock`, `AmazonBedrockFoundationModels`, `AmazonBedrockAgentCore` for ap-south-1 (published 2026-12-22 … 2026-12-29); search summaries of the AgentCore developer guide (regions, limits, VPC, runtime contract, permissions, interface endpoints), Bedrock model cards, the AWS blog on in-country inference in India, strandsagents.com structured-output and deployment pages, and the terraform-provider-aws changelog.
