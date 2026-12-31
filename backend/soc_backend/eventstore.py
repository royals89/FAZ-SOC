"""Event search backends.

Events live in OpenSearch (recent, 7 days) and the S3 archive (90 days), not in
PostgreSQL. Without a configured OpenSearch endpoint the store says so plainly
instead of returning empty results.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from .opensearch import OpenSearchClient, OpenSearchError

INDEX_PATTERN = "soc-events-*"
_SEARCH_PARAMS = {"ignore_unavailable": "true", "allow_no_indices": "true"}


class EventStoreUnavailable(Exception):
    pass


class BadCursor(ValueError):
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
    event_types: tuple[str, ...] | None = None      # e.g. ("utm", "event"); None = all
    severity: str | None = None


class EventStore(Protocol):
    name: str

    def search(self, query: EventQuery) -> dict: ...
    def get(self, event_id: str) -> dict | None: ...
    def healthy(self) -> tuple[bool, str]: ...
    def metrics(self, now: datetime) -> dict | None: ...


class NotConfiguredEventStore:
    name = "not_configured"

    def search(self, query: EventQuery) -> dict:
        raise EventStoreUnavailable("event search backend is not configured")

    def get(self, event_id: str) -> dict | None:
        raise EventStoreUnavailable("event search backend is not configured")

    def healthy(self) -> tuple[bool, str]:
        return False, "not configured (SOC_OPENSEARCH_ENDPOINT is not set)"

    def metrics(self, now: datetime) -> dict | None:
        return None


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def encode_cursor(sort: list) -> str:
    return base64.urlsafe_b64encode(json.dumps(sort, separators=(",", ":")).encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> list:
    try:
        sort = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, UnicodeDecodeError) as e:
        raise BadCursor("invalid cursor") from e
    if (not isinstance(sort, list) or len(sort) != 2 or isinstance(sort[0], bool) or not isinstance(sort[0], int)
            or not isinstance(sort[1], str) or len(sort[1]) > 64):
        raise BadCursor("invalid cursor")
    return sort


class OpenSearchEventStore:
    """Read-only access to the event indices. Every search is bounded by a time range and a page size."""
    name = "opensearch"

    def __init__(self, client: OpenSearchClient) -> None:
        self.client = client

    def _call(self, body: dict) -> dict:
        try:
            return self.client.request("POST", f"/{INDEX_PATTERN}/_search", body=body, params=_SEARCH_PARAMS)
        except OpenSearchError as e:
            raise EventStoreUnavailable(f"event search failed: {e}") from e

    def search(self, q: EventQuery) -> dict:
        filters: list[dict] = [{"range": {"@timestamp": {"gte": _utc(q.start), "lt": _utc(q.end)}}}]
        for field, value in (("device_id", q.devid), ("src_ip", q.srcip), ("dst_ip", q.dstip), ("action", q.action),
                             ("severity", q.severity)):
            if value:
                filters.append({"term": {field: value}})
        if q.event_types:
            filters.append({"terms": {"event_type": list(q.event_types)}})
        boolq: dict = {"filter": filters}
        if q.text:
            # A plain match query: the text is data, never query syntax.
            boolq["must"] = [{"match": {"message": {"query": q.text, "operator": "and"}}}]
        body: dict = {"size": q.limit + 1, "track_total_hits": False, "timeout": "10s",
                      "sort": [{"@timestamp": "desc"}, {"event_id": "desc"}], "query": {"bool": boolq},
                      "_source": {"excludes": ["raw", "extra"]}}
        if q.cursor:
            body["search_after"] = decode_cursor(q.cursor)
        resp = self._call(body)
        hits = resp.get("hits", {}).get("hits", [])
        page = hits[:q.limit]
        out = {"items": [h["_source"] for h in page], "next_cursor": None,
               "timed_out": bool(resp.get("timed_out"))}
        if len(hits) > q.limit and page:
            out["next_cursor"] = encode_cursor(page[-1]["sort"])
        return out

    def get(self, event_id: str) -> dict | None:
        resp = self._call({"size": 1, "track_total_hits": False, "query": {"term": {"event_id": event_id}}})
        hits = resp.get("hits", {}).get("hits", [])
        return hits[0]["_source"] if hits else None

    def healthy(self) -> tuple[bool, str]:
        try:
            self.client.request("POST", f"/{INDEX_PATTERN}/_search", body={"size": 0, "track_total_hits": False},
                                params=_SEARCH_PARAMS)
            return True, "ok"
        except OpenSearchError as e:
            return False, f"unreachable or refused (HTTP {e.status})" if e.status else "unreachable"

    def metrics(self, now: datetime) -> dict | None:
        """Event counts for the last 24 hours, for the dashboard."""
        body = {"size": 0, "track_total_hits": True, "timeout": "10s",
                "query": {"range": {"@timestamp": {"gte": _utc(now - timedelta(hours=24)), "lt": _utc(now)}}},
                "aggs": {"by_type": {"terms": {"field": "event_type", "size": 10}},
                         "by_action": {"terms": {"field": "action", "size": 10}},
                         "by_severity": {"terms": {"field": "severity", "size": 10}},
                         "by_device": {"terms": {"field": "device_id", "size": 10}},
                         "per_hour": {"date_histogram": {"field": "@timestamp", "fixed_interval": "1h"}}}}
        try:
            resp = self._call(body)
        except EventStoreUnavailable:
            return None
        aggs = resp.get("aggregations", {})

        def buckets(name):
            return {str(b.get("key_as_string", b["key"])): b["doc_count"] for b in aggs.get(name, {}).get("buckets", [])}
        return {"window_hours": 24, "events": resp.get("hits", {}).get("total", {}).get("value", 0),
                "by_event_type": buckets("by_type"), "by_action": buckets("by_action"), "per_hour": buckets("per_hour"),
                "by_severity": buckets("by_severity"), "by_device": buckets("by_device")}
