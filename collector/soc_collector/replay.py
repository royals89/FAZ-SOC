"""Operator tool for the spool: inspect, replay, recover.

    python -m soc_collector.replay status
    python -m soc_collector.replay rewind --seq N        # re-publish retained segments from N
    python -m soc_collector.replay salvage FILE [--publish]
    python -m soc_collector.replay deadletter-export     # NDJSON envelopes to stdout

``rewind`` and ``salvage --publish`` take the publisher lock, so the publisher
container must be stopped first. Re-published events keep their original
event_id; downstream consumers deduplicate.
"""

from __future__ import annotations

import argparse
import base64
import json
import struct
import sys
import zlib
from pathlib import Path

from .config import PublisherConfig, SpoolConfig
from .spool import MAGIC, MAX_RECORD, Position, _Lock, list_segments, read_checkpoint, seg_name, spool_stats, write_checkpoint

_HDR = struct.Struct(">II")


def salvage_records(path: Path, start: int = 0) -> tuple[list[bytes], int]:
    """Recover every CRC-valid record at or after ``start``, resynchronising past corruption.

    Returns (payloads, bytes skipped as unreadable).
    """
    data = path.read_bytes()
    pos = max(start, len(MAGIC) if data[: len(MAGIC)] == MAGIC else 0)
    out: list[bytes] = []
    skipped = 0
    n = len(data)
    while pos + _HDR.size <= n:
        length, crc = _HDR.unpack_from(data, pos)
        end = pos + _HDR.size + length
        if 0 < length <= MAX_RECORD and end <= n and zlib.crc32(data[pos + _HDR.size : end]) == crc:
            out.append(data[pos + _HDR.size : end])
            pos = end
        else:
            pos += 1
            skipped += 1
    skipped += n - pos
    return out, skipped


def cmd_status(args) -> int:
    d = Path(args.dir)
    cfg = SpoolConfig()
    st = spool_stats(d, cfg.capacity_bytes, cfg.hard_limit_ratio, cfg.min_free_bytes)
    ckpt = read_checkpoint(d)
    info = {
        "spool": st.as_dict(),
        "checkpoint": ckpt.as_dict() if ckpt else None,
        "segments": [{"seq": s, "bytes": p.stat().st_size,
                      "state": "published" if ckpt and s < ckpt.seq else "pending"} for s, p in list_segments(d)],
        "quarantine": sorted(p.name for p in (d / "quarantine").glob("*.wal")) if (d / "quarantine").exists() else [],
        "deadletter": sorted(p.name for p in (d / "deadletter").glob("*") if not p.name.endswith(".json"))
        if (d / "deadletter").exists() else [],
    }
    json.dump(info, sys.stdout, indent=2)
    print()
    return 0


def cmd_rewind(args) -> int:
    d = Path(args.dir)
    seqs = [s for s, _ in list_segments(d)]
    if args.seq not in seqs:
        print(f"segment {args.seq} is not on disk (available: {seqs[:1]}..{seqs[-1:]}); "
              "older data must be replayed from Kinesis retention or the S3 archive", file=sys.stderr)
        return 2
    lock = _Lock(d / "state" / "publisher.lock")  # fails if the publisher is running
    try:
        old = read_checkpoint(d)
        write_checkpoint(d, Position(args.seq, len(MAGIC)))
        print(f"checkpoint moved {old.as_dict() if old else None} -> seq {args.seq}; start the publisher to replay")
    finally:
        lock.release()
    return 0


def cmd_salvage(args) -> int:
    path = Path(args.file)
    start = 0
    side = Path(str(path) + ".json")
    if side.exists():
        start = int(json.loads(side.read_text()).get("corrupt_at_offset", 0))
    payloads, skipped = salvage_records(path, start)
    print(f"{path.name}: {len(payloads)} recoverable records after offset {start}, {skipped} unreadable bytes",
          file=sys.stderr)
    if not args.publish:
        print("dry run; pass --publish to send the recovered records to Kinesis", file=sys.stderr)
        return 0
    from .publisher import Publisher, aggregate

    cfg = PublisherConfig()

    class _NoSpool:  # Publisher needs a reader only for its directory and lock
        dir = Path(args.dir)
        pos = Position(0, 0)
        quarantined_segments = 0

    lock = _Lock(Path(args.dir) / "state" / "publisher.lock")
    try:
        from .awsauth import session
        client = session().client("kinesis", region_name=cfg.region, endpoint_url=cfg.endpoint_url)
        pub = Publisher(cfg, client, _NoSpool())
        ok = pub._deliver(aggregate(payloads, cfg.max_record_bytes, pub.deadletter))
        print(f"published {pub.m['published_events_total']} events" if ok else "interrupted", file=sys.stderr)
        return 0 if ok else 1
    finally:
        lock.release()


def cmd_deadletter_export(args) -> int:
    d = Path(args.dir) / "deadletter"
    n = 0
    for f in sorted(d.glob("unpublishable-*.ndjson")):
        for line in f.read_text().splitlines():
            rec = json.loads(line)
            sys.stdout.write(base64.b64decode(rec["envelope_b64"]).decode("utf-8") + "\n")
            n += 1
    print(f"{n} dead-lettered events exported", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="soc_collector.replay")
    ap.add_argument("--dir", default=SpoolConfig().directory)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    r = sub.add_parser("rewind")
    r.add_argument("--seq", type=int, required=True)
    r.set_defaults(fn=cmd_rewind)
    s = sub.add_parser("salvage")
    s.add_argument("file")
    s.add_argument("--publish", action="store_true")
    s.set_defaults(fn=cmd_salvage)
    sub.add_parser("deadletter-export").set_defaults(fn=cmd_deadletter_export)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
