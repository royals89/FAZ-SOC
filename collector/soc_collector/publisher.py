"""Kinesis publisher: reads the spool and delivers it with at-least-once semantics.

Per window of spool records:
  1. group events by partition key (firewall devid, else FAZ id) and aggregate
     them into NDJSON Kinesis records;
  2. PutRecords, then inspect EVERY entry of the response - a 200 response does
     not mean every record was accepted;
  3. retry only the failed records, with exponential backoff and full jitter,
     for as long as it takes (nothing is dropped after N attempts);
  4. only when every record of the window is confirmed, move the checkpoint.

A crash between (2) and (4) re-sends the window after restart. Event IDs were
assigned at receipt, so the duplicates are identical and consumers drop them.

An event that can never fit in a Kinesis record is written to deadletter/
(fsync'd, counted, replayable) - it is not silently skipped.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import random
import signal
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, envelope
from .config import PublisherConfig
from .spool import SpoolReader, spool_stats

log = logging.getLogger("soc.publisher")

KINESIS_HARD_RECORD_LIMIT = 1024 * 1024  # data + partition key, default stream setting
RETRYABLE_HINT = {"ProvisionedThroughputExceededException", "InternalFailure", "ThrottlingException",
                  "LimitExceededException", "ServiceUnavailable", "RequestTimeout"}


@dataclass
class Entry:
    key: str
    data: bytes
    events: int

    @property
    def size(self) -> int:
        return len(self.data) + len(self.key.encode("utf-8"))


class RateLimiter:
    """Token bucket (units per second, burst of one second). rate <= 0 disables."""

    def __init__(self, rate: float, sleep=time.sleep, clock=time.monotonic) -> None:
        self.rate = rate
        self._sleep, self._clock = sleep, clock
        self._tokens = float(rate)
        self._last = clock()

    def acquire(self, n: float) -> float:
        if self.rate <= 0:
            return 0.0
        now = self._clock()
        self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
        self._last = now
        self._tokens -= n
        if self._tokens >= 0:
            return 0.0
        wait = -self._tokens / self.rate
        self._sleep(wait)
        return wait


class DeadLetter:
    def __init__(self, directory: Path) -> None:
        self.dir = directory / "deadletter"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.count = 0

    def write(self, key: str, line: bytes, reason: str) -> None:
        path = self.dir / f"unpublishable-{time.strftime('%Y%m%d', time.gmtime())}.ndjson"
        rec = {"ts": time.time(), "reason": reason, "key": key, "envelope_b64": base64.b64encode(line).decode("ascii")}
        with open(path, "ab") as f:
            f.write(json.dumps(rec).encode() + b"\n")
            f.flush()
            os.fsync(f.fileno())
        self.count += 1
        log.error("dead-lettered event for key %s: %s", key, reason)


def aggregate(payloads: list[bytes], max_record_bytes: int, deadletter: DeadLetter | None = None) -> list[Entry]:
    """Group spool payloads by key into NDJSON records no larger than max_record_bytes."""
    limit = min(max_record_bytes, KINESIS_HARD_RECORD_LIMIT)
    groups: "OrderedDict[str, list[bytes]]" = OrderedDict()
    for p in payloads:
        key, line = envelope.unpack(p)
        groups.setdefault(key, []).append(line)
    out: list[Entry] = []
    for key, lines in groups.items():
        klen = len(key.encode("utf-8"))
        buf: list[bytes] = []
        size = klen
        for line in lines:
            need = len(line) + 1
            if klen + need > KINESIS_HARD_RECORD_LIMIT:
                if deadletter is None:
                    raise ValueError("event exceeds the Kinesis record limit")
                deadletter.write(key, line, f"event of {len(line)} bytes exceeds the Kinesis record limit")
                continue
            if buf and size + need > limit:
                out.append(Entry(key, b"\n".join(buf) + b"\n", len(buf)))
                buf, size = [], klen
            buf.append(line)
            size += need
        if buf:
            out.append(Entry(key, b"\n".join(buf) + b"\n", len(buf)))
    return out


def chunk_requests(entries: list[Entry], max_records: int, max_bytes: int) -> list[list[Entry]]:
    reqs: list[list[Entry]] = []
    cur: list[Entry] = []
    size = 0
    for e in entries:
        if cur and (len(cur) >= max_records or size + e.size > max_bytes):
            reqs.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += e.size
    if cur:
        reqs.append(cur)
    return reqs


class Publisher:
    def __init__(self, cfg: PublisherConfig, client, reader: SpoolReader | None = None, *,
                 sleep=None, rng: random.Random | None = None) -> None:
        self.cfg = cfg
        self.client = client
        self.stop_event = threading.Event()
        if sleep is None:
            sleep = self.stop_event.wait  # backoff and rate-limit sleeps end early on shutdown
        self.reader = reader or SpoolReader(cfg.spool.directory, retain_published_bytes=cfg.spool.retain_published_bytes)
        self.deadletter = DeadLetter(self.reader.dir)
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._bytes_limit = RateLimiter(cfg.rate_bytes_per_sec, sleep=sleep)
        self._records_limit = RateLimiter(cfg.rate_records_per_sec, sleep=sleep)
        self.started = time.time()
        self._lock = threading.Lock()
        self._samples: list[tuple[float, int, int]] = []
        self.m = {
            "published_events_total": 0, "published_records_total": 0, "published_bytes_total": 0,
            "put_requests_total": 0, "failed_records_total": 0, "retries_total": 0,
            "request_errors_total": 0, "throttled_records_total": 0, "windows_committed_total": 0,
            "rate_limited_seconds_total": 0.0,
            "last_success_ts": None, "last_error": None, "last_error_ts": None,
            "delivery_status": "idle", "consecutive_failures": 0,
        }

    # -- one PutRecords call, evaluated record by record --------------------------
    def _put(self, chunk: list[Entry]) -> tuple[list[Entry], str | None]:
        """Return (entries that were NOT confirmed, error summary)."""
        waited = self._bytes_limit.acquire(sum(e.size for e in chunk)) + self._records_limit.acquire(len(chunk))
        self.m["rate_limited_seconds_total"] += waited
        self.m["put_requests_total"] += 1
        try:
            resp = self.client.put_records(
                StreamName=self.cfg.stream_name,
                Records=[{"Data": e.data, "PartitionKey": e.key} for e in chunk],
            )
        except Exception as e:  # network, throttling of the whole call, auth, missing stream...
            self.m["request_errors_total"] += 1
            code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
            return chunk, f"{code or type(e).__name__}: {e}"

        results = resp.get("Records")
        if not isinstance(results, list) or len(results) != len(chunk):
            # Cannot map results to records: treat nothing as confirmed.
            self.m["request_errors_total"] += 1
            return chunk, "PutRecords response did not contain one result per record"

        failed: list[Entry] = []
        codes: dict[str, int] = {}
        for entry, res in zip(chunk, results):
            if res.get("ErrorCode") or not res.get("SequenceNumber"):
                failed.append(entry)
                code = res.get("ErrorCode") or "NoSequenceNumber"
                codes[code] = codes.get(code, 0) + 1
            else:
                self.m["published_records_total"] += 1
                self.m["published_events_total"] += entry.events
                self.m["published_bytes_total"] += len(entry.data)
        if failed:
            self.m["failed_records_total"] += len(failed)
            self.m["throttled_records_total"] += codes.get("ProvisionedThroughputExceededException", 0)
            return failed, ", ".join(f"{c} x{n}" for c, n in codes.items())
        return [], None

    def _backoff(self, attempt: int) -> float:
        ceiling = min(self.cfg.backoff_cap, self.cfg.backoff_base * (2 ** min(attempt, 30)))
        return self._rng.uniform(0, ceiling)  # full jitter

    def _deliver(self, entries: list[Entry]) -> bool:
        """Deliver every entry. Returns False only if asked to stop first (nothing is committed then)."""
        pending = entries
        attempt = 0
        while pending:
            if self.stop_event.is_set():
                return False
            still: list[Entry] = []
            errors: list[str] = []
            for chunk in chunk_requests(pending, self.cfg.max_request_records, self.cfg.max_request_bytes):
                failed, err = self._put(chunk)
                still.extend(failed)
                if err:
                    errors.append(err)
            if not still:
                self.m.update(last_success_ts=time.time(), delivery_status="ok", consecutive_failures=0)
                return True
            attempt += 1
            self.m["retries_total"] += 1
            self.m["consecutive_failures"] = attempt
            self.m["last_error"] = "; ".join(errors)[:500]
            self.m["last_error_ts"] = time.time()
            # After repeated failures report "blocked"; keep retrying regardless - data stays in the spool.
            self.m["delivery_status"] = "blocked" if attempt >= 8 else "retrying"
            delay = self._backoff(attempt)
            log.warning("PutRecords: %d of %d records not confirmed (%s); retry %d in %.2fs",
                        len(still), len(pending), self.m["last_error"], attempt, delay)
            pending = still
            if delay:
                self._sleep(delay)
        return True

    def run_once(self) -> bool:
        """Publish one window. Returns True if any data was processed."""
        payloads, end = self.reader.read_batch(self.cfg.window_bytes)
        if not payloads:
            if end != self.reader.pos:
                self.reader.commit(end)  # only skipped an exhausted/quarantined segment
            return False
        entries = aggregate(payloads, self.cfg.max_record_bytes, self.deadletter)
        if not self._deliver(entries):
            return False
        self.reader.commit(end)
        self.m["windows_committed_total"] += 1
        return True

    def run_forever(self) -> None:
        log.info("publisher %s -> stream %s (%s)", __version__, self.cfg.stream_name, self.cfg.region)
        while not self.stop_event.is_set():
            try:
                worked = self.run_once()
            except Exception:
                log.exception("publisher loop error; retrying")
                self.m["delivery_status"] = "error"
                worked = False
                self.stop_event.wait(1.0)
            if not worked:
                self.stop_event.wait(self.cfg.idle_sleep)
        self.reader.close()

    # -- health -------------------------------------------------------------------
    def metrics(self) -> dict:
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, self.m["published_events_total"], self.m["published_bytes_total"]))
            self._samples = [s for s in self._samples if now - s[0] <= 60][-120:]
            t0, e0, b0 = self._samples[0]
        dt = now - t0
        sp = spool_stats(self.reader.dir, self.cfg.spool.capacity_bytes, self.cfg.spool.hard_limit_ratio,
                         self.cfg.spool.min_free_bytes)
        return {
            "service": "collector-publisher",
            "version": __version__,
            "uptime_seconds": round(time.time() - self.started, 1),
            **self.m,
            "published_events_per_sec": round((self.m["published_events_total"] - e0) / dt, 2) if dt > 0 else 0.0,
            "published_bytes_per_sec": round((self.m["published_bytes_total"] - b0) / dt, 2) if dt > 0 else 0.0,
            "dead_lettered_total": self.deadletter.count,
            "quarantined_segments_total": self.reader.quarantined_segments,
            "checkpoint": self.reader.pos.as_dict(),
            "queue_depth_bytes": sp.pending_bytes,
            "spool": sp.as_dict(),
            "stream": self.cfg.stream_name,
        }

    def healthy(self) -> tuple[bool, str]:
        status = self.m["delivery_status"]
        return (status in ("ok", "idle", "retrying")), status


def _serve_health(pub: Publisher, host: str, port: int) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/metrics"):
                code, body = 200, pub.metrics()
            elif self.path.startswith("/healthz"):
                ok, status = pub.healthy()
                code, body = (200 if ok else 503), {"status": status}
            else:
                code, body = 404, {"error": "not found"}
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):  # silence access log
            pass

    srv = ThreadingHTTPServer((host, port), H)
    threading.Thread(target=srv.serve_forever, name="health", daemon=True).start()
    return srv


def _cloudwatch_loop(pub: Publisher, cw, namespace: str, interval: float) -> None:
    """Emit operational metrics. Failures here never affect delivery."""
    last = {"e": 0, "b": 0, "f": 0, "r": 0}
    started = time.time()
    while not pub.stop_event.wait(interval):
        try:
            m = pub.metrics()
            data = [
                ("PublishedEvents", m["published_events_total"] - last["e"], "Count"),
                ("PublishedBytes", m["published_bytes_total"] - last["b"], "Bytes"),
                ("FailedRecords", m["failed_records_total"] - last["f"], "Count"),
                ("Retries", m["retries_total"] - last["r"], "Count"),
                ("SpoolPendingBytes", m["spool"]["pending_bytes"], "Bytes"),
                ("SpoolUtilization", m["spool"]["utilization"] * 100, "Percent"),
                ("SpoolFreeBytes", m["spool"]["free_bytes"], "Bytes"),
                ("DeadLettered", m["dead_lettered_total"], "Count"),
                ("SecondsSinceLastPublish",
                 # Before the first success, count from process start: a publisher that never publishes must
                 # still trip the collector-offline alarm.
                 time.time() - (m["last_success_ts"] or started), "Seconds"),
            ]
            last = {"e": m["published_events_total"], "b": m["published_bytes_total"],
                    "f": m["failed_records_total"], "r": m["retries_total"]}
            cw.put_metric_data(Namespace=namespace,
                               MetricData=[{"MetricName": n, "Value": float(v), "Unit": u} for n, v, u in data])
        except Exception as e:
            log.warning("CloudWatch metric publish failed: %s", e)


def main() -> None:
    logging.basicConfig(level=os.environ.get("SOC_LOG_LEVEL", "INFO"),
                        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}')
    from botocore.config import Config

    os.umask(0o007)  # spool files are shared with the other collector process via group soc-spool
    cfg = PublisherConfig()
    # botocore's own retries are disabled: this module owns retry so that every
    # failed record is accounted for and backoff is in one place.
    bc = Config(region_name=cfg.region, retries={"max_attempts": 1, "mode": "standard"},
                connect_timeout=5, read_timeout=30)
    from .awsauth import session
    aws = session()
    client = aws.client("kinesis", config=bc, endpoint_url=cfg.endpoint_url)
    pub = Publisher(cfg, client)
    _serve_health(pub, cfg.health_host, cfg.health_port)
    if cfg.cloudwatch_namespace:
        cw = aws.client("cloudwatch", config=bc)
        threading.Thread(target=_cloudwatch_loop, args=(pub, cw, cfg.cloudwatch_namespace, cfg.cloudwatch_interval),
                         name="cloudwatch", daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: pub.stop_event.set())
    pub.run_forever()


if __name__ == "__main__":
    main()
