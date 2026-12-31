"""Replay events from the S3 raw archive into a Kinesis stream.

Use: the stream no longer holds a period (a consumer was down for longer than the stream
retention, or the search index must be rebuilt for a period older than the retention).

    python -m soc_pipeline.replay --bucket BUCKET --stream STREAM \
        --start 2027-01-05T10:00Z --end 2027-01-05T11:00Z [--execute] [--state replay.state] [--rate-mib 1] [--json report.json]

WITHOUT --execute NOTHING IS WRITTEN: the tool reads the window and reports what it would send.

What it does
  * Sends every archived envelope line byte for byte, so each event keeps its event_id. Consumers
    treat a replayed event as a duplicate of the original: the index document is overwritten and
    a detection or alert that already exists is not created again.
  * Uses the same partition key as the collector (devid, else faz_id), so per-device order holds.
  * Never sends a line that is malformed or whose content does not match its SHA-256. Those are
    counted and listed, and the exit code is 1.
  * Records each fully sent object in --state. A second run with the same file skips them.
  * Stops (exit 1) when Kinesis keeps rejecting records. Nothing is skipped to keep going.

What to know before using --execute
  * Firehose reads the same stream, so replayed events are ARCHIVED AGAIN, in the partition of
    the replay time. Archive queries must count distinct event_id.
  * --start/--end select archive partitions, which follow ARRIVAL time (UTC), not event time.
  * Detection rules that count events in a time window use the event's receive time, but a
    replay arrives in a burst. Alerts for old events can be raised now.
  * --rate-mib is the total write rate. Live traffic shares the stream's write limit
    (1 MiB/s per shard in provisioned mode): leave room for it.

Exit code: 0 = done, 1 = unreadable content or delivery failure, 2 = bad arguments.
Needs s3:ListBucket, s3:GetObject and kms:Decrypt on the archive, and with --execute
kinesis:PutRecords on the stream (and kms:GenerateDataKey on its key).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .archive import hash_ok, hour_prefixes, list_objects, read_object

MAX_RECORD_BYTES = 256 * 1024          # same aggregation target as the collector's publisher
KINESIS_RECORD_LIMIT = 1024 * 1024
MAX_REQUEST_RECORDS = 500
MAX_REQUEST_BYTES = 4 * 1024 * 1024
MAX_LISTED = 50


class DeliveryFailed(Exception):
    pass


@dataclass
class Report:
    bucket: str
    stream: str
    start: str
    end: str
    executed: bool
    objects: int = 0
    objects_skipped_already_sent: int = 0
    events: int = 0
    events_sent: int = 0
    bytes_sent: int = 0
    records_sent: int = 0
    retried_records: int = 0
    unreadable_lines: int = 0
    hash_mismatches: int = 0
    too_large: int = 0
    problems: list[str] = field(default_factory=list)
    failed: str | None = None
    seconds: float = 0.0

    def note(self, text: str) -> None:
        if len(self.problems) < MAX_LISTED:
            self.problems.append(text)

    @property
    def ok(self) -> bool:
        return not (self.unreadable_lines or self.hash_mismatches or self.too_large or self.failed)


class State:
    """Append-only list of archive objects that were sent completely."""

    def __init__(self, path: str | None) -> None:
        self.path, self.done = path, set()
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.done = {ln.strip() for ln in f if ln.strip()}

    def add(self, key: str) -> None:
        self.done.add(key)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(key + "\n")
                f.flush()
                os.fsync(f.fileno())


def records_for(lines: list[tuple[str, bytes]]) -> list[dict]:
    """Group (partition_key, line) by key into NDJSON records, keeping the order within each key."""
    groups: dict[str, list[bytes]] = {}
    for key, line in lines:
        groups.setdefault(key, []).append(line)
    out = []
    for key, items in groups.items():
        buf, size = [], 0
        for line in items:
            need = len(line) + 1
            if buf and size + need > MAX_RECORD_BYTES:
                out.append({"Data": b"\n".join(buf) + b"\n", "PartitionKey": key, "_events": len(buf)})
                buf, size = [], 0
            buf.append(line)
            size += need
        if buf:
            out.append({"Data": b"\n".join(buf) + b"\n", "PartitionKey": key, "_events": len(buf)})
    return out


def requests_for(records: list[dict]) -> list[list[dict]]:
    reqs, cur, size = [], [], 0
    for r in records:
        n = len(r["Data"]) + len(r["PartitionKey"].encode())
        if cur and (len(cur) >= MAX_REQUEST_RECORDS or size + n > MAX_REQUEST_BYTES):
            reqs.append(cur)
            cur, size = [], 0
        cur.append(r)
        size += n
    if cur:
        reqs.append(cur)
    return reqs


def put(kinesis, stream: str, batch: list[dict], rep: Report, *, attempts: int, sleep) -> None:
    """Send one request; retry only the records Kinesis did not confirm. Raises when attempts run out."""
    pending = batch
    for attempt in range(attempts):
        try:
            resp = kinesis.put_records(StreamName=stream,
                                       Records=[{"Data": r["Data"], "PartitionKey": r["PartitionKey"]} for r in pending])
            results = resp.get("Records", [])
            if len(results) != len(pending):
                failed, why = pending, "response does not match the request"
            else:
                failed = [r for r, res in zip(pending, results) if not res.get("SequenceNumber")]
                why = next((res.get("ErrorCode") for res in results if res.get("ErrorCode")), None)
                for r, res in zip(pending, results):
                    if res.get("SequenceNumber"):
                        rep.records_sent += 1
                        rep.events_sent += r["_events"]
                        rep.bytes_sent += len(r["Data"])
        except Exception as e:  # noqa: BLE001  network, throttling of the whole call, credentials
            failed, why = pending, type(e).__name__
        if not failed:
            return
        rep.retried_records += len(failed)
        pending = failed
        sleep(random.uniform(0, min(20.0, 0.2 * 2 ** attempt)))
    raise DeliveryFailed(f"{len(pending)} record(s) not accepted after {attempts} attempts ({why})")


def replay(s3, kinesis, bucket: str, stream: str, start: datetime, end: datetime, *, execute: bool = False,
           prefix_root: str = "raw/source=fortianalyzer/", state: State | None = None, rate_bytes: float = 0,
           attempts: int = 8, sleep=time.sleep, clock=time.monotonic) -> Report:
    rep = Report(bucket, stream, start.isoformat(), end.isoformat(), execute)
    state = state or State(None)
    t0 = clock()
    try:
        for prefix in hour_prefixes(prefix_root, start, end):
            for obj in sorted(list_objects(s3, bucket, prefix), key=lambda o: o.key):
                rep.objects += 1
                if obj.key in state.done:
                    rep.objects_skipped_already_sent += 1
                    continue
                lines: list[tuple[str, bytes]] = []
                clean = True
                for ln in read_object(s3, bucket, obj.key):
                    if ln.error:
                        rep.unreadable_lines += 1
                        rep.note(f"{ln.key} line {ln.number}: {ln.error}")
                        clean = False
                        continue
                    rep.events += 1
                    ev = ln.event
                    if not hash_ok(ev):
                        rep.hash_mismatches += 1
                        rep.note(f"{ln.key} line {ln.number}: content does not match raw_sha256, not sent")
                        clean = False
                        continue
                    key = str(ev.get("devid") or ev.get("faz_id") or "unknown")
                    if len(ln.raw) + 1 + len(key.encode()) > KINESIS_RECORD_LIMIT:
                        rep.too_large += 1
                        rep.note(f"{ln.key} line {ln.number}: larger than one Kinesis record, not sent")
                        clean = False
                        continue
                    lines.append((key, ln.raw))
                if not execute:
                    continue
                for batch in requests_for(records_for(lines)):
                    put(kinesis, stream, batch, rep, attempts=attempts, sleep=sleep)
                    if rate_bytes > 0:
                        ahead = rep.bytes_sent / rate_bytes - (clock() - t0)
                        if ahead > 0:
                            sleep(ahead)
                if clean:
                    state.add(obj.key)       # an object with unsendable lines is reported again next time
    except DeliveryFailed as e:
        rep.failed = str(e)
    rep.seconds = round(clock() - t0, 2)
    return rep


def _when(text: str) -> datetime:
    d = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="soc_pipeline.replay", description=__doc__.split("\n\n")[0])
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--stream", required=True)
    ap.add_argument("--prefix-root", default="raw/source=fortianalyzer/")
    ap.add_argument("--start", required=True, help="arrival time, UTC, ISO 8601")
    ap.add_argument("--end", required=True, help="arrival time, UTC, ISO 8601")
    ap.add_argument("--execute", action="store_true", help="send to the stream; without it the tool only reads and reports")
    ap.add_argument("--state", help="file that records fully sent objects, so a rerun continues")
    ap.add_argument("--rate-mib", type=float, default=1.0, help="write rate limit in MiB/s (0 = no limit)")
    ap.add_argument("--json", help="write the report to this file")
    ap.add_argument("--region", default="ap-south-1")
    try:
        a = ap.parse_args(argv)
        start, end = _when(a.start), _when(a.end)
        if end < start or a.rate_mib < 0:
            raise ValueError("end is before start, or negative rate")
    except (SystemExit, ValueError) as e:
        if isinstance(e, SystemExit) and e.code == 0:
            return 0
        print(f"bad arguments: {e}", file=sys.stderr)
        return 2
    import boto3
    s3 = boto3.client("s3", region_name=a.region)
    kinesis = boto3.client("kinesis", region_name=a.region) if a.execute else None
    rep = replay(s3, kinesis, a.bucket, a.stream, start, end, execute=a.execute, prefix_root=a.prefix_root,
                 state=State(a.state), rate_bytes=a.rate_mib * 1024 * 1024)
    out = {**asdict(rep), "ok": rep.ok}
    print(json.dumps(out, indent=2))
    if not a.execute:
        print("DRY RUN: nothing was sent. Add --execute to send.", file=sys.stderr)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2)
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
