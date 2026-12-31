"""The investigation agent: Strands Agents SDK loop over the read-only tool box.

The model is asked for tool calls only (tool choice stays automatic; no forced tool use,
which several current models reject). The assessment arrives through submit_investigation,
is validated against its schema, and is then checked here, in code, against the evidence the
tools actually returned: cited event IDs that no tool returned are removed and reported.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from . import PROMPT_VERSION
from .prompts import KICKOFF, NUDGE, SYSTEM_PROMPT
from .schemas import EvidenceReference, InvestigationRequest, InvestigationResult, Submission
from .tools import Scope, ToolBox, ToolLimits

log = logging.getLogger("soc.ai.agent")


class ConfigError(RuntimeError):
    pass


@dataclass
class AgentSettings:
    model_id: str
    region: str
    max_tokens: int = 8000                 # per model response
    max_turns: int = 16
    max_total_tokens: int = 600_000        # across the whole investigation
    timeout_seconds: float = 240.0
    guardrail_id: str | None = None
    guardrail_version: str | None = None
    extra_request_fields: dict | None = None

    @staticmethod
    def from_env() -> "AgentSettings":
        e = lambda k, d=None: (os.environ.get(k) or "").strip() or d  # noqa: E731
        model_id = e("SOC_AI_MODEL_ID")
        if not model_id:
            # No default on purpose: the model or inference profile must be one that was verified
            # in this account and region (see docs/milestone-6/Model_Selection.md).
            raise ConfigError("SOC_AI_MODEL_ID is required")
        extra = e("SOC_AI_MODEL_EXTRA_FIELDS")
        try:
            extra = json.loads(extra) if extra else None
        except ValueError as err:
            raise ConfigError(f"SOC_AI_MODEL_EXTRA_FIELDS is not valid JSON: {err}") from err
        gid, gver = e("SOC_AI_GUARDRAIL_ID"), e("SOC_AI_GUARDRAIL_VERSION")
        if bool(gid) != bool(gver):
            raise ConfigError("SOC_AI_GUARDRAIL_ID and SOC_AI_GUARDRAIL_VERSION must be set together")
        return AgentSettings(
            model_id=model_id, region=e("SOC_AI_MODEL_REGION", e("AWS_REGION", "ap-south-1")),
            max_tokens=int(e("SOC_AI_MAX_TOKENS", "8000")), max_turns=int(e("SOC_AI_MAX_TURNS", "16")),
            max_total_tokens=int(e("SOC_AI_MAX_TOTAL_TOKENS", "600000")),
            timeout_seconds=float(e("SOC_AI_TIMEOUT_SECONDS", "240")),
            guardrail_id=gid, guardrail_version=gver, extra_request_fields=extra)


def build_model(s: AgentSettings):
    """Amazon Bedrock through the Strands BedrockModel (Converse API)."""
    from botocore.config import Config
    from strands.models import BedrockModel
    cfg: dict = {"model_id": s.model_id, "max_tokens": s.max_tokens}
    if s.guardrail_id:
        cfg.update(guardrail_id=s.guardrail_id, guardrail_version=s.guardrail_version)
    if s.extra_request_fields:
        cfg["additional_request_fields"] = s.extra_request_fields
    return BedrockModel(region_name=s.region, boto_client_config=Config(
        read_timeout=max(60, int(s.timeout_seconds)), connect_timeout=10,
        retries={"max_attempts": 3, "mode": "adaptive"}), **cfg)


def strands_tools(box: ToolBox) -> list:
    from strands.tools.tools import PythonAgentTool

    def make(name: str):
        def run(tool_use, **_):
            payload = box.call(name, tool_use.get("input"))
            return {"toolUseId": tool_use["toolUseId"], "status": "success" if payload.get("ok") else "error",
                    "content": [{"text": json.dumps(payload, default=str, separators=(",", ":"))}]}
        run.__name__ = name
        return run

    return [PythonAgentTool(t.name, {"name": t.name, "description": t.description,
                                     "inputSchema": {"json": t.input_model.model_json_schema()}}, make(t.name))
            for t in box.tools.values()
            if box.limits.allowed_tools is None or t.name in box.limits.allowed_tools or t.name == "submit_investigation"]


class RefusedToolAudit:
    """Strands hook: a call to a tool that does not exist never reaches the tool box, so it is
    recorded here. Such calls are what a successful prompt injection would look like."""

    def __init__(self, box: ToolBox) -> None:
        self.box = box

    def register_hooks(self, registry, **_) -> None:
        from strands.hooks import BeforeToolCallEvent
        registry.add_callback(BeforeToolCallEvent, self._before)

    def _before(self, event) -> None:
        if event.selected_tool is None:
            refusal = self.box.call(str(event.tool_use.get("name")), event.tool_use.get("input"))
            event.cancel_tool = json.dumps(refusal, separators=(",", ":"))


def check_evidence(sub: Submission, box: ToolBox) -> tuple[Submission, list[EvidenceReference], dict]:
    """Deterministic check of the model's assessment against what the tools returned."""
    seen, refs, unverified, unsupported = box.seen_events, {}, set(), []
    for kind, items in (("finding", sub.findings), ("timeline", sub.timeline)):
        for it in items:
            claim = it.title if kind == "finding" else it.description
            for eid in it.event_ids:
                ok = eid in seen
                refs.setdefault((eid, claim), EvidenceReference(event_id=eid[:26], claim=claim[:500], validated=ok))
                if not ok:
                    unverified.add(eid)
            if kind == "finding" and not any(e in seen for e in it.event_ids):
                unsupported.append(it.title)
            it.event_ids = [e for e in it.event_ids if e in seen]
    unknown_fw = [d for d in sub.affected_firewalls if d not in box.seen_devids]
    unknown_sites = [s for s in sub.affected_sites if s not in box.seen_sites]
    sub.affected_firewalls = [d for d in sub.affected_firewalls if d in box.seen_devids]
    sub.affected_sites = [s for s in sub.affected_sites if s in box.seen_sites]
    supporting = sorted({r.event_id for r in refs.values() if r.validated})
    adjustments = []
    if not supporting and sub.confidence != "low":
        adjustments.append(f"confidence lowered from {sub.confidence} to low: no cited event was returned by a tool")
        sub.confidence = "low"
    validation = {
        "unverified_event_ids": sorted(unverified)[:200],       # cited by the model but never returned by a tool
        "unsupported_findings": unsupported,                    # findings without any verified event
        "unknown_firewalls": unknown_fw, "unknown_sites": unknown_sites,
        "adjustments": adjustments,
        "possible_prompt_injection_in_evidence": box.injection_warnings > 0,
        "response_actions_require_analyst_approval": True,
        "note": "validated means the event was returned by a tool during this investigation; whether it supports "
                "the claim is for the analyst to judge",
    }
    return sub, list(refs.values()), validation


def _usage(agent) -> tuple[int, int]:
    try:
        u = agent.event_loop_metrics.accumulated_usage
        return int(u.get("inputTokens", 0)), int(u.get("outputTokens", 0))
    except Exception:
        return 0, 0


async def investigate(request: InvestigationRequest, *, model, model_id: str, data, events, archive=None,
                      limits: ToolLimits | None = None, max_turns: int = 16, max_total_tokens: int = 600_000,
                      timeout_seconds: float = 240.0, now=lambda: datetime.now(timezone.utc)) -> InvestigationResult:
    from strands import Agent

    def result(status: str, **kw) -> InvestigationResult:
        return InvestigationResult(investigation_id=request.investigation_id, incident_id=request.incident_id,
                                   status=status, model_id=model_id, prompt_version=PROMPT_VERSION,
                                   investigated_at=now(), **kw)

    incident = data.incident(request.incident_id)
    if incident is None:
        return result("failed", error="incident not found")
    box = ToolBox(scope=Scope(request.investigation_id, request.incident_id), data=data, events=events,
                  archive=archive, limits=limits or ToolLimits(), now=now,
                  deadline=time.monotonic() + max(5.0, timeout_seconds - 30.0))
    agent = Agent(model=model, tools=strands_tools(box), system_prompt=SYSTEM_PROMPT, callback_handler=None,
                  load_tools_from_directory=False, name="soc-investigator", hooks=[RefusedToolAudit(box)])
    box.on_submitted = lambda: agent.cancel(after_current_tools=True)
    run_limits = {"turns": max_turns, "total_tokens": max_total_tokens}
    stop_reason, error, status = None, None, "completed"
    started = time.monotonic()
    try:
        prompt = KICKOFF.format(incident_id=request.incident_id, investigation_id=request.investigation_id)
        for attempt in range(2):
            left = timeout_seconds - (time.monotonic() - started)
            if left <= 0:
                raise asyncio.TimeoutError
            r = await asyncio.wait_for(agent.invoke_async(prompt, limits=run_limits), timeout=left)
            stop_reason = str(r.stop_reason)
            if box.submission is not None or stop_reason != "end_turn":
                break
            prompt = NUDGE          # the model ended its turn without handing in the assessment: ask once
    except asyncio.TimeoutError:
        agent.cancel()
        status, error = "timed_out", f"investigation exceeded {timeout_seconds:.0f} s"
    except Exception as e:
        log.exception("investigation %s failed", request.investigation_id)
        status, error = "failed", f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        box.close()
    tokens_in, tokens_out = _usage(agent)
    common = dict(detection_severity=incident["detection_severity"], tool_calls=box.records,
                  input_tokens=tokens_in, output_tokens=tokens_out, stop_reason=stop_reason)
    if box.submission is None:
        if status == "completed":
            status, error = "failed", f"no assessment was submitted (stop reason: {stop_reason})"
        return result(status, error=error, **common)
    # An assessment submitted before a timeout or error is still complete and is kept.
    sub, refs, validation = check_evidence(box.submission, box)
    return result("completed", submission=sub, evidence_references=refs,
                  supporting_event_ids=sorted({r.event_id for r in refs if r.validated}), validation=validation, **common)
