"""Reader for the S3 raw archive written by Firehose.

Layout (see infrastructure/terraform/modules/firehose):

    <prefix_root>year=YYYY/month=MM/day=DD/hour=HH/<object>.ndjson.gz

Each object is GZIP NDJSON; each line is one collector envelope. Partition
times are the Firehose ARRIVAL time in UTC, not the event time, so an event
received at 10:59:58 can be in the hour=11 partition.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator


def hour_prefixes(prefix_root: str, start: datetime, end: datetime) -> list[str]:
    """Hourly partition prefixes covering [start, end] (both inclusive, UTC)."""
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware")
    if end < start:
        raise ValueError("end is before start")
    t = start.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    last = end.astimezone(timezone.utc)
    out = []
    while t <= last:
        out.append(f"{prefix_root}year={t:%Y}/month={t:%m}/day={t:%d}/hour={t:%H}/")
        t += timedelta(hours=1)
    return out


@dataclass
class ObjectRef:
    key: str
    size: int


def list_objects(s3, bucket: str, prefix: str) -> Iterator[ObjectRef]:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            yield ObjectRef(o["Key"], o["Size"])


@dataclass
class Line:
    """One archive line. Exactly one of `event` / `error` is set."""
    key: str
    number: int
    event: dict | None = None
    error: str | None = None
    raw: bytes | None = None       # the line exactly as stored, without its terminator


def read_object(s3, bucket: str, key: str) -> Iterator[Line]:
    """Yield every line of one archive object. Unreadable content is reported, never skipped."""
    body = s3.get_object(Bucket=bucket, Key=key)["Body"]
    n = 0
    try:
        with gzip.GzipFile(fileobj=body) as gz:
            for raw_line in gz:
                n += 1
                if not raw_line.strip():
                    continue
                try:
                    ev = json.loads(raw_line)
                    if not isinstance(ev, dict):
                        raise ValueError("line is not a JSON object")
                    yield Line(key, n, event=ev, raw=raw_line.rstrip(b"\r\n"))
                except ValueError as e:
                    yield Line(key, n, error=f"malformed line: {e}")
    except (OSError, EOFError) as e:
        # Truncated or non-gzip object: everything after this point is unreadable.
        yield Line(key, n + 1, error=f"object unreadable after line {n}: {e}")


def raw_bytes(event: dict) -> bytes:
    """Original log bytes from an envelope."""
    if "raw_b64" in event:
        return base64.b64decode(event["raw_b64"])
    return event["raw"].encode("utf-8")


def hash_ok(event: dict) -> bool:
    try:
        return hashlib.sha256(raw_bytes(event)).hexdigest() == event["raw_sha256"]
    except (KeyError, ValueError, AttributeError):
        return False
