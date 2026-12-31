"""Shared worker plumbing: JSON logs, health endpoint, CloudWatch metrics, signals, dead letters."""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from soc_backend.models import PipelineDeadLetter

log = logging.getLogger("soc.worker")
MAX_DEAD_LETTER_ROWS_PER_BATCH = 100


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name, "").strip()
    return v or default


def require_env(name: str) -> str:
    v = env(name)
    if not v:
        raise SystemExit(f"configuration error: {name} is required")
    return v


def serve_health(metrics: Callable[[], dict], healthy: Callable[[], tuple[bool, str]], host: str, port: int):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/metrics"):
                code, body = 200, metrics()
            elif self.path.startswith("/healthz"):
                ok, status = healthy()
                code, body = (200 if ok else 503), {"status": status}
            else:
                code, body = 404, {"error": "not found"}
            raw = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((host, port), H)
    threading.Thread(target=srv.serve_forever, name="health", daemon=True).start()
    return srv


def cloudwatch_loop(stop: threading.Event, cw, namespace: str, metrics: Callable[[], dict], counters: set[str],
                    gauges: set[str], interval: float = 60.0) -> None:
    """Counters are sent as the increase since the last report, gauges as they are. Never affects processing."""
    last: dict[str, float] = {}
    while not stop.wait(interval):
        try:
            m = metrics()
            data = []
            for name in sorted(counters):
                cur = float(m.get(name, 0))
                data.append({"MetricName": name, "Value": max(0.0, cur - last.get(name, 0.0)), "Unit": "Count"})
                last[name] = cur
            for name in sorted(gauges):
                data.append({"MetricName": name, "Value": float(m.get(name, 0)), "Unit": "None"})
            for i in range(0, len(data), 20):
                cw.put_metric_data(Namespace=namespace, MetricData=data[i:i + 20])
        except Exception:
            log.warning("metric emission failed", exc_info=True)


def install_signals(stop: Callable[[], None]) -> None:
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop())


class DeadLetters:
    """Records what could not be processed (reference and reason only). Rows per batch are capped;
    everything beyond the cap is still counted and logged."""

    def __init__(self, factory, consumer: str) -> None:
        self.factory, self.consumer = factory, consumer
        self.total = 0

    def write(self, items: list[dict]) -> None:
        if not items:
            return
        self.total += len(items)
        log.error("%d record(s) could not be processed by %s; first reason: %s: %s", len(items), self.consumer,
                  items[0].get("reason"), items[0].get("error"))
        rows = [PipelineDeadLetter(consumer=self.consumer, shard_id=i.get("shard_id"),
                                   sequence_number=i.get("sequence_number"), event_id=(i.get("event_id") or None),
                                   reason=i["reason"][:64], error=(i.get("error") or "")[:1024] or None)
                for i in items[:MAX_DEAD_LETTER_ROWS_PER_BATCH]]
        with self.factory() as db, db.begin():
            db.add_all(rows)
