"""Event search backend interface.

Events live in OpenSearch (recent, 7 days) and the S3 archive (90 days), not in
PostgreSQL. The OpenSearch domain and its indexing consumer are not built yet,
so the default store reports that plainly instead of returning empty results.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class EventStoreUnavailable(Exception):
    pass


@dataclass
class EventQuery:
    start: datetime
    end: datetime
    devid: str | None = None
    srcip: str | None = None
    dstip: str | None = None
    action: str | None = None
    text: str | None = None
    limit: int = 50
    cursor: str | None = None


class EventStore(Protocol):
    name: str

    def search(self, query: EventQuery) -> dict: ...
    def get(self, event_id: str) -> dict | None: ...
    def healthy(self) -> tuple[bool, str]: ...


class NotConfiguredEventStore:
    name = "not_configured"

    def search(self, query: EventQuery) -> dict:
        raise EventStoreUnavailable("event search backend is not configured")

    def get(self, event_id: str) -> dict | None:
        raise EventStoreUnavailable("event search backend is not configured")

    def healthy(self) -> tuple[bool, str]:
        return False, "not configured (OpenSearch is not implemented yet)"
