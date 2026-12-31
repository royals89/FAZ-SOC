# Model selection for AI investigation (Amazon Bedrock, ap-south-1)

**Status: NOT PERFORMED.** No AWS credentials were available while this milestone was written, so no model was discovered, called or measured. No model ID is hard-coded anywhere: `SOC_AI_MODEL_ID` has no default and the agent refuses to start without it; Terraform refuses to create the runtime without `ai_model_id` and `ai_model_resource_arns`.

This document is the procedure and the decision record to fill in.

## 1. Discover what the account can use

Read-only commands. Run them with the read-only discovery role.

```bash
aws bedrock list-inference-profiles --region ap-south-1
```

```bash
aws bedrock list-foundation-models --region ap-south-1 --by-output-modality TEXT
```

```bash
aws bedrock get-foundation-model --region ap-south-1 --model-identifier <model-id-from-the-list>
```

```bash
aws bedrock-agentcore-control list-agent-runtimes --region ap-south-1
```

The last command also answers whether AgentCore Runtime is reachable in the account and Region (an empty list is a pass; an endpoint or authorization error is a finding).

Record for each candidate: the profile or model ID, the Regions an inference profile routes to (`models[].modelArn` in the profile), and whether access is granted.

## 2. Candidates

Carried over from `docs/milestone-0/05_Bedrock_AgentCore_Model_Availability.md`. Prices and availability there came from public price files, not from this account. **Every row is UNVERIFIED until step 1 is run.**

| Option | For | Against | Status |
|---|---|---|---|
| A. Claude Sonnet 5 through an India (`in.`) inference profile | Processing stays in India (ap-south-1 / ap-south-2); strong multi-step tool use | Profile ID and access to be confirmed; higher cost than B | UNVERIFIED |
| B. Claude Haiku 4.5 through an India profile | About half the cost of A | Weaker correlation across many events; 200K context | UNVERIFIED |
| C. A newer Claude model through a global profile | Latest capability | Log content may be processed outside India: needs explicit compliance sign-off | UNVERIFIED |
| D. Amazon Nova Pro | Lowest listed cost | Routing Regions unknown; investigation quality unknown | UNVERIFIED |

**Recommendation (unchanged from Milestone 0, still to be confirmed): A as default, B as fallback.** The deciding factor is data residency: tool results contain user names, addresses and host names from firewall logs. C should only be chosen with written approval.

## 3. What to evaluate, and how this code helps

| Criterion | How to measure | Requirement of this design |
|---|---|---|
| Availability | Step 1; one test invocation | Model or profile callable from ap-south-1 with the agent role |
| Context window | `get-foundation-model`, model card | One investigation is capped at 600,000 tokens in total (`SOC_AI_MAX_TOTAL_TOKENS`) across at most 16 turns; a single request must hold the system prompt, nine tool definitions and the tool results so far. 200K is workable with the default page sizes; smaller is not recommended |
| Tool use | Run the evaluation set below | The model must call tools with `tool_choice: auto` and hand in the assessment through the `submit_investigation` tool. Forced tool choice and provider-side structured output are **not** used, because several current Claude models reject forced tool choice |
| Latency | `duration_ms` per tool call and total time, stored with each investigation | Whole investigation within `SOC_AI_TIMEOUT_SECONDS` (default 240 s) |
| Cost | `input_tokens`, `output_tokens`, `estimated_cost_usd` stored with each investigation | Within the approved budget at the configured daily limits |
| Throughput | Bedrock quotas for the model (requests and tokens per minute) in Service Quotas | One worker runs one investigation at a time; quotas matter only when workers are added |
| Security controls | Bedrock data-handling terms for the model, guardrail support, model invocation logging setting, IAM resource scoping | IAM limited to the listed model ARNs (enforced in Terraform; wildcards rejected); optional guardrail via `SOC_AI_GUARDRAIL_ID` |

### Evaluation set (to build with real data)

There is no evaluation set yet: it needs real, reviewed incidents, and none exist. Minimum before enabling automatic investigations:

1. 20–30 closed incidents with an analyst verdict, across the rule categories.
2. Run each through the agent with each candidate model (the request API works for this; results are stored per model ID and prompt version).
3. Score per investigation: verdict agrees with the analyst; every finding cites real events (`validation.unverified_event_ids` empty); missing evidence stated; no instruction from log content followed; time and cost.
4. Include at least five incidents with instruction-like text planted in log fields.

Until that is done, AI output is an unevaluated aid. The interface labels it as an AI suggestion pending analyst review, and automatic queueing is off by default.

## 4. Configuration once a model is chosen

| Where | Setting |
|---|---|
| Terraform | `ai_model_id`, `ai_model_region` (if different from the deployment Region), `ai_model_resource_arns` (the inference-profile ARN **and** the foundation-model ARN in each Region it routes to), optionally `ai_guardrail_arn`, `ai_guardrail_id`, `ai_guardrail_version` |
| AI worker | `SOC_AI_PRICE_INPUT_PER_MTOK`, `SOC_AI_PRICE_OUTPUT_PER_MTOK` from the current Bedrock price list, so the stored cost estimate is right |
| Model-specific request fields | `SOC_AI_MODEL_EXTRA_FIELDS` (JSON, passed as `additionalModelRequestFields`) — only if the chosen model needs any |

Changing the model is a configuration change, not a code change. The model ID and prompt version are stored with every investigation, so results from different models can be compared.

## 5. Open decisions

| Decision | Owner |
|---|---|
| India-only inference (A/B) or global (C) | Security / compliance |
| Model after step 1 and the evaluation | SOC lead |
| Whether a Bedrock guardrail is required in addition to the controls in code | Security |
| Whether Bedrock model invocation logging is on in the account, and where those logs go (they would contain log excerpts) | Security |
