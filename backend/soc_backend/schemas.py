"""Shared request/response types."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

from .models import DECISIONS, INCIDENT_STATUSES, SEVERITIES

Severity = Literal[SEVERITIES]            # type: ignore[valid-type]
IncidentStatus = Literal[INCIDENT_STATUSES]  # type: ignore[valid-type]
Decision = Literal[DECISIONS]             # type: ignore[valid-type]

Str255 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Text10k = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10_000)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")   # unknown fields are rejected, not ignored


class UserRef(Out):
    id: uuid.UUID
    display_name: str | None
    email: str | None


class Message(BaseModel):
    message: str


__all__ = ["Severity", "IncidentStatus", "Decision", "Str255", "Text10k", "Code", "Out", "In", "UserRef",
           "Message", "uuid", "datetime"]
