"""Collector throughput benchmark with SYNTHETIC traffic (not real FortiAnalyzer logs).

Runs the real receiver as a subprocess, sends paced synthetic FortiGate-style
lines over TCP, and drains the spool with the real publisher code into an
in-memory sink (no network to Kinesis). Reports measured numbers only.

    python tests/perf/bench.py [--seconds 10] [--event-bytes 700]

Baseline for the project: 60 GB/day = 0.69 MB/s (~1,000 events/s at 700 bytes).
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fixtures import synthetic_fortigate as fx  # noqa: E402
from soc_collector import envelope  # noqa: E402
from soc_collector.config import PublisherConfig, SpoolConfig  # noqa: E402
from soc_collector.publisher import Publisher  # noqa: E402

BASELINE_BYTES_PER_SEC = 60e9 / 86400


class NullKinesis:
    def __init__(self):
        self.events = 0
        self.ids = set()
        self.track_ids = False

    def put_records(self, StreamName, Records):
        for r in Records:
            lines = r["Data"][:-1].split(b"\n")
            self.events += len(lines)
            if self.track_ids:
                for l in lines:
                    self.ids.add(json.loads(l)["event_id"])
        return {"FailedRecordCount": 0, "Records": [{"SequenceNumber": "1", "ShardId": "s"}] * len(Records)}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cpu_seconds(pid):
    with open(f"/proc/{pid}/stat") as f:
        parts = f.read().rsplit(")", 1)[1].split()
    return (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")


def rss_mb(pid):
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS"):
                return int(line.split()[1]) / 1024
    return 0.0


def spawn(spool, port, hport, extra=None):
    env = dict(os.environ, SOC_COLLECTOR_PORT=str(port), SOC_LISTEN_HOST="127.0.0.1",
               SOC_FAZ_SOURCES='{"faz-bench": ["127.0.0.1/32"]}', SOC_ALLOW_PLAINTEXT="true",
               SOC_SPOOL_DIR=spool, SOC_SPOOL_MIN_FREE_BYTES="0", SOC_SPOOL_CAPACITY_BYTES=str(64 << 30),
               SOC_RECEIVER_HEALTH_PORT=str(hport), PYTHONPATH=str(ROOT), SOC_LOG_LEVEL="WARNING", **(extra or {}))
    p = subprocess.Popen([sys.executable, "-m", "soc_collector.receiver"], env=env)
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.05)
    raise SystemExit("receiver did not start")


def metrics(hport):
    with urllib.request.urlopen(f"http://127.0.0.1:{hport}/metrics", timeout=5) as r:
        return json.loads(r.read())


def run_level(name, rate_bps, seconds, payload, n_events, conns=4):
    """rate_bps = None means as fast as possible."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("BENCH_DIR")) as spool:
        port, hport = free_port(), free_port()
        p = spawn(spool, port, hport)
        sink = NullKinesis()
        pub = Publisher(PublisherConfig(stream_name="bench", region="ap-south-1",
                                        spool=SpoolConfig(directory=spool, min_free_bytes=0), idle_sleep=0.01), sink)
        pt = threading.Thread(target=pub.run_forever)
        pt.start()
        sent = [0] * conns
        stop = time.time() + seconds

        def sender(i):
            s = socket.create_connection(("127.0.0.1", port))
            per_conn = (rate_bps / conns) if rate_bps else None
            t0 = time.time()
            nbytes = 0
            while time.time() < stop:
                s.sendall(payload)
                sent[i] += n_events
                nbytes += len(payload)
                if per_conn:
                    ahead = nbytes / per_conn - (time.time() - t0)
                    if ahead > 0:
                        time.sleep(ahead)
            s.close()

        c0, t0 = cpu_seconds(p.pid), time.time()
        threads = [threading.Thread(target=sender, args=(i,)) for i in range(conns)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        total_sent = sum(sent)
        # wait until the receiver has stored everything, then until the publisher has drained it
        deadline = time.time() + 120
        m = metrics(hport)
        while m["received_events_total"] < total_sent and time.time() < deadline:
            time.sleep(0.1)
            m = metrics(hport)
        t_rx = time.time() - t0
        cpu = cpu_seconds(p.pid) - c0
        rss = rss_mb(p.pid)
        while sink.events < m["received_events_total"] and time.time() < deadline:
            time.sleep(0.05)
        t_pub = time.time() - t0
        pub.stop_event.set()
        pt.join()
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=60)
        ev_bytes = len(payload) / n_events
        return {
            "level": name,
            "target_mb_s": round(rate_bps / 1e6, 2) if rate_bps else "max",
            "sent_events": total_sent,
            "received_events": m["received_events_total"],
            "published_events": sink.events,
            "lost_events": total_sent - sink.events,
            "achieved_events_s": round(m["received_events_total"] / t_rx),
            "achieved_mb_s": round(m["received_events_total"] * ev_bytes / t_rx / 1e6, 2),
            "x_baseline": round(m["received_events_total"] * ev_bytes / t_rx / BASELINE_BYTES_PER_SEC, 1),
            "receiver_cpu_pct": round(cpu / t_rx * 100, 1),
            "receiver_rss_mb": round(rss, 1),
            "publish_lag_s": round(t_pub - t_rx, 2),
            "fsyncs": m["spool"]["fsyncs_total"],
        }


def crash_exposure(rate_bps, payload, n_events, rcvbuf):
    """SIGKILL the receiver while a paced sender is running; report events sent but not stored."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("BENCH_DIR")) as spool:
        port, hport = free_port(), free_port()
        p = spawn(spool, port, hport, {"SOC_SOCKET_RCVBUF": str(rcvbuf)} if rcvbuf else None)
        sent = 0
        s = socket.create_connection(("127.0.0.1", port))
        t0 = time.time()
        nbytes = 0
        try:
            while True:
                if time.time() - t0 > 3 and p.poll() is None:
                    p.send_signal(signal.SIGKILL)
                    p.wait()
                s.sendall(payload)
                sent += n_events
                nbytes += len(payload)
                ahead = nbytes / rate_bps - (time.time() - t0)
                if ahead > 0:
                    time.sleep(ahead)
                if time.time() - t0 > 8:
                    break
        except OSError:
            pass
        from soc_collector.spool import SpoolReader
        r = SpoolReader(spool)
        stored = 0
        while True:
            recs, end = r.read_batch()
            if not recs:
                break
            stored += len(recs)
            r.pos = end
        r.close()
        return {"rate_mb_s": round(rate_bps / 1e6, 2), "socket_rcvbuf": rcvbuf or "os-default",
                "sent_before_error": sent, "stored": stored, "not_stored": sent - stored}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--event-bytes", type=int, default=700)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    lines = [l.encode() for l in fx.generate(500, pad_to=a.event_bytes)]
    payload = b"".join(l + b"\n" for l in lines)
    ev = len(payload) / len(lines)
    b = BASELINE_BYTES_PER_SEC
    results = [run_level(n, r, a.seconds, payload, len(lines)) for n, r in
               (("1x baseline", b), ("5x", 5 * b), ("10x burst", 10 * b), ("maximum", None))]
    small = [l.encode() for l in fx.generate(500, pad_to=0)]
    small_payload = b"".join(l + b"\n" for l in small)
    results.append({**run_level("maximum, small events", None, a.seconds, small_payload, len(small)),
                    "event_bytes": round(len(small_payload) / len(small))})
    big = [l.encode() for l in fx.generate(100, pad_to=8000)]
    big_payload = b"".join(l + b"\n" for l in big)
    results.append({**run_level("maximum, large events", None, a.seconds, big_payload, len(big)),
                    "event_bytes": round(len(big_payload) / len(big))})
    crash = [crash_exposure(b, payload, len(lines), 0), crash_exposure(b, payload, len(lines), 65536),
             crash_exposure(10 * b, payload, len(lines), 0)]
    out = {"event_bytes": round(ev), "seconds_per_level": a.seconds, "cpu_count": os.cpu_count(),
           "levels": results, "crash_exposure": crash,
           "note": "synthetic traffic, loopback sender on the same host, publisher sink is in-memory (no Kinesis network)"}
    print(json.dumps(out, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
