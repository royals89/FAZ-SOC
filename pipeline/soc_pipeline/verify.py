"""End-to-end check of the raw archive: counts, duplicates, integrity, completeness.

Reads the archive for a time window and reports what is there. With
--expected-sha256 it also reports which expected events are missing, so a
known set of test events can be traced collector -> Kinesis -> Firehose -> S3.

    python -m soc_pipeline.verify --bucket BUCKET --start 2027-01-05T10:00Z --end 2027-01-05T11:00Z \
        [--expected-sha256 manifest.txt] [--json report.json]

Exit code: 0 = no problem found, 1 = problem found (missing, corrupt, malformed
or error-prefix objects), 2 = bad arguments. Duplicates alone do not fail the
check: delivery is at-least-once and duplicates share an event_id.

Needs s3:ListBucket and s3:GetObject on the archive bucket and kms:Decrypt on
its key. Read-only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .archive import hash_ok, hour_prefixes, list_objects, read_object

MAX_LISTED = 50


@dataclass
class Report:
    bucket: str
    prefix_root: str
    start: str
    end: str
    objects: int = 0
    compressed_bytes: int = 0
    events: int = 0
    unique_event_ids: int = 0
    duplicate_events: int = 0
    conflicting_event_ids: int = 0   # same event_id, different content: must never happen
    hash_mismatches: int = 0
    missing_fields: int = 0
    malformed_lines: int = 0
    unreadable_objects: int = 0
    truncated_events: int = 0
    error_prefix_objects: int = 0
    first_recv_ts: str | None = None
    last_recv_ts: str | None = None
    events_by_faz: dict = field(default_factory=dict)
    devices: int = 0
    expected: int | None = None
    expected_found: int | None = None
    expected_missing: int | None = None
    missing_sample: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.conflicting_event_ids or self.hash_mismatches or self.missing_fields
                    or self.malformed_lines or self.unreadable_objects or self.error_prefix_objects
                    or (self.expected_missing or 0))


REQUIRED = ("event_id", "recv_ts", "faz_id", "raw_sha256")


def verify(s3, bucket: str, prefix_root: str, start: datetime, end: datetime, *,
           expected_sha256: list[str] | None = None, error_prefix_root: str | None = "errors/raw/") -> Report:
    rep = Report(bucket, prefix_root, start.isoformat(), end.isoformat())
    ids: dict[str, str] = {}            # event_id -> raw_sha256
    seen_hashes: Counter = Counter()
    by_faz: Counter = Counter()
    devices = set()

    def problem(msg: str) -> None:
        if len(rep.problems) < MAX_LISTED:
            rep.problems.append(msg)

    for prefix in hour_prefixes(prefix_root, start, end):
        for obj in list_objects(s3, bucket, prefix):
            rep.objects += 1
            rep.compressed_bytes += obj.size
            for line in read_object(s3, bucket, obj.key):
                if line.error:
                    if line.error.startswith("object unreadable"):
                        rep.unreadable_objects += 1
                    else:
                        rep.malformed_lines += 1
                    problem(f"{line.key}:{line.number}: {line.error}")
                    continue
                ev = line.event
                rep.events += 1
                if any(k not in ev for k in REQUIRED) or ("raw" not in ev and "raw_b64" not in ev):
                    rep.missing_fields += 1
                    problem(f"{line.key}:{line.number}: envelope is missing required fields")
                    continue
                if not hash_ok(ev):
                    rep.hash_mismatches += 1
                    problem(f"{line.key}:{line.number}: raw_sha256 does not match content (event_id {ev['event_id']})")
                    continue
                eid, h = ev["event_id"], ev["raw_sha256"]
                if eid in ids:
                    if ids[eid] == h:
                        rep.duplicate_events += 1
                    else:
                        rep.conflicting_event_ids += 1
                        problem(f"{line.key}:{line.number}: event_id {eid} seen with different content")
                    continue
                ids[eid] = h
                seen_hashes[h] += 1
                by_faz[ev["faz_id"]] += 1
                if ev.get("devid"):
                    devices.add(ev["devid"])
                if ev.get("truncated"):
                    rep.truncated_events += 1
                ts = ev["recv_ts"]
                if rep.first_recv_ts is None or ts < rep.first_recv_ts:
                    rep.first_recv_ts = ts
                if rep.last_recv_ts is None or ts > rep.last_recv_ts:
                    rep.last_recv_ts = ts

    rep.unique_event_ids = len(ids)
    rep.events_by_faz = dict(sorted(by_faz.items()))
    rep.devices = len(devices)

    # Anything under the Firehose error prefix means records failed delivery.
    if error_prefix_root:
        for obj in list_objects(s3, bucket, error_prefix_root):
            rep.error_prefix_objects += 1
            problem(f"Firehose error object present: {obj.key}")

    if expected_sha256 is not None:
        want = Counter(expected_sha256)
        missing = want - seen_hashes     # multiset difference: counts matter
        rep.expected = sum(want.values())
        rep.expected_missing = sum(missing.values())
        rep.expected_found = rep.expected - rep.expected_missing
        rep.missing_sample = sorted(missing)[:MAX_LISTED]
        if rep.expected_missing:
            problem(f"{rep.expected_missing} of {rep.expected} expected events are not in the archive window")
    return rep


def _ts(s: str) -> datetime:
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="soc_pipeline.verify", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--prefix-root", default="raw/source=fortianalyzer/")
    ap.add_argument("--error-prefix-root", default="errors/raw/")
    ap.add_argument("--start", required=True, help="UTC, ISO 8601")
    ap.add_argument("--end", required=True, help="UTC, ISO 8601")
    ap.add_argument("--expected-sha256", help="file with one SHA-256 (hex) per expected event")
    ap.add_argument("--json", help="write the report to this file")
    ap.add_argument("--region", default="ap-south-1")
    a = ap.parse_args(argv)
    try:
        start, end = _ts(a.start), _ts(a.end)
        expected = None
        if a.expected_sha256:
            with open(a.expected_sha256) as f:
                expected = [l.strip() for l in f if l.strip()]
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    import boto3
    s3 = boto3.client("s3", region_name=a.region)
    rep = verify(s3, a.bucket, a.prefix_root, start, end, expected_sha256=expected,
                 error_prefix_root=a.error_prefix_root or None)
    out = {**asdict(rep), "ok": rep.ok}
    text = json.dumps(out, indent=2)
    print(text)
    if a.json:
        with open(a.json, "w") as f:
            f.write(text)
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
