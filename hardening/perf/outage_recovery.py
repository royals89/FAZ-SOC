"""Outage and backlog recovery test for the collector, with SYNTHETIC traffic.

What it does, with the real receiver process, the real spool and the real publisher code:

  1. AWS endpoint outage: every publish attempt fails while senders keep sending. Events
     accumulate in the spool on disk.
  2. Recovery: the endpoint answers again while ingestion continues at the 1x baseline rate.
     The publisher is stopped and started once in the middle of the drain (process restart).
  3. Accounting: every event the receiver stored must be published. Events are counted by
     event_id, so losses and duplicates are both measured, not assumed.
  4. Rate-limited drain: the publisher's own limiter is set to a Kinesis write limit
     (shards x 1 MiB/s) and the achieved rate is measured.

The sink is in-memory. Real Kinesis latency, throttling behaviour and network are NOT measured.
The five-day figure is an EXTRAPOLATION from the measured rates and the stated Kinesis limit;
a five-day backlog was not created.

    python hardening/perf/outage_recovery.py [--backlog-gb 2] [--shards 6] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "collector"))
sys.path.insert(0, str(ROOT / "collector" / "tests"))
sys.path.insert(0, str(ROOT / "collector" / "tests" / "perf"))

import bench  # noqa: E402  (helpers: spawn, metrics, free_port)
from fixtures import synthetic_fortigate as fx  # noqa: E402
from soc_collector.config import PublisherConfig, SpoolConfig  # noqa: E402
from soc_collector.publisher import Publisher  # noqa: E402

BASELINE = 60e9 / 86400            # bytes per second of raw log at 60 GB/day
MIB = 1024 * 1024


class Sink:
    """Counts what Kinesis would have accepted. `down` makes every call fail like an unreachable endpoint."""

    def __init__(self):
        self.down = False
        self.seen: set[str] = set()
        self.delivered = 0
        self.bytes = 0
        self.failed_calls = 0
        self.lock = threading.Lock()

    def put_records(self, StreamName, Records):
        if self.down:
            self.failed_calls += 1
            raise ConnectionError("simulated: endpoint unreachable")
        ids = []
        n = 0
        for r in Records:
            n += len(r["Data"])
            for line in r["Data"][:-1].split(b"\n"):
                i = line.find(b'"event_id":"') + 12
                ids.append(line[i:i + 26].decode())
        with self.lock:
            self.delivered += len(ids)
            self.bytes += n
            self.seen.update(ids)
        return {"FailedRecordCount": 0, "Records": [{"SequenceNumber": "1", "ShardId": "s"}] * len(Records)}


def publisher(spool, sink, rate=0):
    cfg = PublisherConfig(stream_name="bench", region="ap-south-1", rate_bytes_per_sec=rate, backoff_cap=1.0,
                          spool=SpoolConfig(directory=spool, min_free_bytes=0), idle_sleep=0.01)
    pub = Publisher(cfg, sink)
    t = threading.Thread(target=pub.run_forever, daemon=True)
    t.start()
    return pub, t


def stop(pub, t):
    pub.stop_event.set()
    t.join(timeout=60)


def send(port, payload, n_events, *, total_bytes=None, rate=None, until=None, counter=None):
    s = socket.create_connection(("127.0.0.1", port))
    t0, sent = time.time(), 0
    while (total_bytes is None or sent < total_bytes) and (until is None or not until.is_set()):
        s.sendall(payload)
        sent += len(payload)
        counter[0] += n_events
        if rate:
            ahead = sent / rate - (time.time() - t0)
            if ahead > 0:
                time.sleep(ahead)
    s.close()


def wait_received(hport, n, timeout=600):
    end = time.time() + timeout
    m = bench.metrics(hport)
    while m["received_events_total"] < n and time.time() < end:
        time.sleep(0.2)
        m = bench.metrics(hport)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backlog-gb", type=float, default=2.0)
    ap.add_argument("--shards", type=int, default=6)
    ap.add_argument("--event-bytes", type=int, default=700)
    ap.add_argument("--json")
    a = ap.parse_args()

    lines = [l.encode() for l in fx.generate(500, pad_to=a.event_bytes)]
    payload = b"".join(l + b"\n" for l in lines)
    n_events = len(lines)
    backlog = int(a.backlog_gb * 1e9)
    out = {"synthetic": True, "event_bytes": round(len(payload) / n_events), "cpu_count": os.cpu_count(), "backlog_raw_gb": a.backlog_gb}

    with tempfile.TemporaryDirectory(dir=os.environ.get("BENCH_DIR")) as spool:
        port, hport = bench.free_port(), bench.free_port()
        proc = bench.spawn(spool, port, hport)
        sink = Sink()
        try:
            # 1. outage
            sink.down = True
            pub, pt = publisher(spool, sink)
            sent = [0]
            t0 = time.time()
            threads = [threading.Thread(target=send, args=(port, payload, n_events),
                                        kwargs=dict(total_bytes=backlog // 4, counter=sent)) for _ in range(4)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            m = wait_received(hport, sent[0])
            fill_s = time.time() - t0
            spool_bytes = sum(f.stat().st_size for f in Path(spool).rglob("*") if f.is_file())
            raw_bytes = sent[0] * len(payload) / n_events
            out["outage"] = {"events_sent": sent[0], "events_stored": m["received_events_total"], "published_during_outage": sink.delivered,
                             "failed_publish_calls": sink.failed_calls, "fill_seconds": round(fill_s, 1),
                             "fill_mb_s": round(raw_bytes / fill_s / 1e6, 1), "spool_bytes": spool_bytes,
                             "spool_bytes_per_raw_byte": round(spool_bytes / raw_bytes, 3)}
            assert sink.delivered == 0

            # 2. recovery with 1x live traffic and one publisher restart mid-drain
            live_stop, live = threading.Event(), [0]
            lt = threading.Thread(target=send, args=(port, payload, n_events), kwargs=dict(rate=BASELINE, until=live_stop, counter=live))
            lt.start()
            sink.down = False
            t1 = time.time()
            restarted = False
            while True:
                total = sent[0] + live[0]
                if not restarted and sink.delivered > sent[0] * 0.4:
                    stop(pub, pt)                       # process restart in the middle of the drain
                    pub, pt = publisher(spool, sink)
                    restarted = True
                if sink.delivered >= sent[0] and restarted:        # the outage backlog is through
                    break
                if time.time() - t1 > 1800:
                    break
                time.sleep(0.05)
            drain_s = time.time() - t1
            drained_bytes = sink.bytes
            live_stop.set()
            lt.join()
            total = sent[0] + live[0]
            m = wait_received(hport, total)
            end = time.time() + 120
            while len(sink.seen) < m["received_events_total"] and time.time() < end:
                time.sleep(0.05)
            stop(pub, pt)
            out["recovery"] = {"drain_seconds": round(drain_s, 1), "drain_mb_s": round(drained_bytes / drain_s / 1e6, 1),
                               "live_ingest_during_drain": "1x baseline", "publisher_restarted_mid_drain": restarted}
            out["accounting"] = {"events_sent": total, "events_stored_by_receiver": m["received_events_total"],
                                 "unique_events_published": len(sink.seen), "publish_deliveries": sink.delivered,
                                 "lost": m["received_events_total"] - len(sink.seen),
                                 "duplicates_delivered": sink.delivered - len(sink.seen)}
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=60)

    # 4. rate-limited drain: does the limiter hold the configured Kinesis write limit?
    with tempfile.TemporaryDirectory(dir=os.environ.get("BENCH_DIR")) as spool:
        port, hport = bench.free_port(), bench.free_port()
        proc = bench.spawn(spool, port, hport)
        sink = Sink()
        try:
            sent = [0]
            limit = a.shards * MIB
            send(port, payload, n_events, total_bytes=int(limit * 25), counter=sent)       # about 25 s of backlog at the limit
            wait_received(hport, sent[0])
            pub, pt = publisher(spool, sink, rate=limit)
            t0 = time.time()
            time.sleep(15)
            got, dt = sink.bytes, time.time() - t0
            stop(pub, pt)
            out["rate_limited_drain"] = {"shards": a.shards, "configured_limit_mib_s": a.shards, "measured_mib_s": round(got / dt / MIB, 2)}
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=60)

    # 5. extrapolation to five days (NOT measured)
    k = out["outage"]["spool_bytes_per_raw_byte"]
    five_day_raw = 5 * 60e9
    five_day_spool = five_day_raw * k
    ingest_published = BASELINE * k
    rows = []
    for shards in sorted({4, a.shards, 8, 10, 16}):
        cap = shards * MIB
        net = cap - ingest_published
        rows.append({"shards": shards, "write_limit_mib_s": shards,
                     "hours_to_clear_five_day_backlog_with_1x_live": round(five_day_spool / net / 3600, 1) if net > 0 else None})
    out["five_day_extrapolation"] = {
        "status": "EXTRAPOLATED, NOT MEASURED",
        "assumption": "Kinesis provisioned write limit of 1 MiB/s per shard is the bottleneck; payload evenly spread over shards",
        "five_day_raw_gb": 300, "five_day_spool_gb": round(five_day_spool / 1e9, 1), "by_shards": rows}
    print(json.dumps(out, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
