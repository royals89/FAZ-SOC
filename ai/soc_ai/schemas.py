"""Schemas: what the model may submit, what a tool accepts, what is stored.

Every model-facing schema forbids unknown fields and bounds every string and list,
so a model cannot smuggle extra content into the stored record.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["informational", "low", "medium", "high", "critical"]
ULID = Field(pattern=r"^[0-9A-HJKMNP-TV-Z]{26}$")
EventIds = list[str]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --- What the model submits ---------------------------------------------------------------

class TimelineEntry(Strict):
    ts: datetime = Field(description="Event time in UTC, copied from the evidence")
    description: str = Field(min_length=1, max_length=500)
    event_ids: EventIds = Field(default_factory=list, max_length=20, description="IDs of the events this entry rests on")


class Finding(Strict):
    title: str = Field(min_length=1, max_length=200)
    detail: str = Field(min_length=1, max_length=2000)
    event_ids: EventIds = Field(default_factory=list, max_length=50,
                                description="IDs of events returned by tools that support this finding")


class RecommendedAction(Strict):
    action: str = Field(min_length=1, max_length=500)
    rationale: str = Field(min_length=1, max_length=1000)
    kind: Literal["investigate", "contain", "remediate", "tune_detection", "no_action"] = "investigate"


class Submission(Strict):
    """The assessment the model hands in. There is deliberately no value meaning 'confirmed':
    confirming an incident is an analyst decision."""
    summary: str = Field(min_length=1, max_length=4000)
    assessment: Literal["likely_malicious", "suspicious", "likely_benign", "inconclusive"]
    suggested_severity: Severity
    confidence: Literal["low", "medium", "high"]
    affected_sites: list[str] = Field(default_factory=list, max_length=50)
    affected_firewalls: list[str] = Field(default_factory=list, max_length=100,
                                          description="Device serial numbers (devid) seen in the evidence")
    timeline: list[TimelineEntry] = Field(default_factory=list, max_length=100)
    findings: list[Finding] = Field(default_factory=list, max_length=30)
    alternative_explanations: list[str] = Field(default_factory=list, max_length=20)
    missing_evidence: list[str] = Field(default_factory=list, max_length=30)
    recommended_actions: list[RecommendedAction] = Field(default_factory=list, max_length=20)


# --- Request and stored result ------------------------------------------------------------

class InvestigationRequest(Strict):
    investigation_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    incident_id: str = Field(pattern=r"^[0-9a-f-]{36}$")


class ToolCallRecord(BaseModel):
    sequence: int
    tool_name: str
    arguments: dict
    status: Literal["ok", "error", "denied", "invalid", "timeout"]
    duration_ms: int
    result_summary: str


class EvidenceReference(BaseModel):
    event_id: str
    claim: str
    validated: bool          # True only when a tool returned this event during this investigation


class InvestigationResult(BaseModel):
    """What the runtime returns to the worker and what is stored in ai_investigations.output."""
    investigation_id: str
    incident_id: str
    status: Literal["completed", "failed", "timed_out"]
    model_id: str
    prompt_version: str
    investigated_at: datetime
    detection_severity: Severity | None = None     # from the deterministic detection; never changed by the AI
    submission: Submission | None = None
    evidence_references: list[EvidenceReference] = Field(default_factory=list)
    supporting_event_ids: list[str] = Field(default_factory=list)
    validation: dict = Field(default_factory=dict)
    analyst_review_status: Literal["pending"] = "pending"
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None
    error: str | None = None
