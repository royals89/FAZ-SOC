"""Detection worker: Kinesis -> normalize -> rules -> detection results, incidents, alerts.

    python -m soc_workers.detection.worker

Runs without any AI component. See docs/milestone-5/Detection_Operations.md for settings.
"""

from __future__ import annotations

import logging
import threading
import time

from soc_backend import logging_setup
from soc_backend.awsauth import session as aws_session
from soc_backend.config import DatabaseSettings
from soc_backend.db import make_engine, make_session_factory

from .. import runtime
from ..alerts import AlertDispatcher, EscalationPolicy
from ..normalize import BadEnvelope, decode_line, to_event
from ..stream import Batch, Checkpoints, StreamConsumer
from .engine import Engine
from .rules import MAX_WINDOW, load_rules
from .sink import AiPolicy, AlertPolicy, DetectionSink

log = logging.getLogger("soc.detection")
CONSUMER = "detection"


class DetectionWorker:
    def __init__(self, engine: Engine, sink: DetectionSink, dead_letters: runtime.DeadLetters, *,
                 enabled_refresh_seconds: float = 30.0, clock=time.monotonic) -> None:
        self.engine, self.sink, self.dead = engine, sink, dead_letters
        self._refresh, self._clock = enabled_refresh_seconds, clock
        self._last_refresh = clock()
        self._last_sweep = clock()
        self._seen: dict[str, float] = {}
        self.newest_ts = 0.0
        self._pending: list = []                       # detections found but not yet stored
        self._pending_bad: list[dict] = []
        self._engine_through: dict[str, int] = {}      # per shard: last sequence number the engine has processed
        self.stats = {"events": 0, "bad_envelopes": 0, "warmup_events": 0, "warmup_detections_discarded": 0,
                      "redelivered_lines_skipped": 0}

    def handle(self, batch: Batch) -> None:
        """Run the batch through the engine, then store what it found.

        The engine's memory changes as soon as an event is processed, but storing a detection can fail.
        Detections therefore wait in `_pending` until they are stored, and lines the engine has already
        seen are skipped when the consumer re-delivers the batch after a failure. A failed store raises,
        so the consumer does not move its checkpoint.
        """
        done = self._engine_through.get(batch.shard_id, -1)
        for seq, line in batch.lines:
            if int(seq) <= done:
                self.stats["redelivered_lines_skipped"] += 1
                continue
            try:
                ev = to_event(decode_line(line))
            except BadEnvelope as e:
                self.stats["bad_envelopes"] += 1
                self._pending_bad.append({"shard_id": batch.shard_id, "sequence_number": seq, "reason": "bad_envelope",
                                          "error": str(e)})
                continue
            self.stats["events"] += 1
            self.newest_ts = max(self.newest_ts, ev["ts"])
            warm = batch.is_warmup(seq)
            if ev.get("device_id") and not warm:
                self._seen[ev["device_id"]] = max(self._seen.get(ev["device_id"], 0.0), ev["ts"])
            detections = self.engine.process(ev)
            if warm:
                # Already processed before the restart: rebuild window state, do not report again.
                self.stats["warmup_events"] += 1
                self.stats["warmup_detections_discarded"] += len(detections)
                continue
            self._pending.extend(detections)
        self._engine_through[batch.shard_id] = max(done, int(batch.last_sequence))
        while self._pending:
            d = self._pending[0]
            outcome = self.sink.record(d)                 # raises on failure; the detection stays queued
            self._pending.pop(0)
            log.info("detection rule=%s outcome=%s events=%d correlation=%s", d.rule.id, outcome, d.event_count,
                     d.correlation)
        bad, self._pending_bad = self._pending_bad, []
        try:
            self.dead.write(bad)
        except Exception:
            self._pending_bad = bad + self._pending_bad
            raise
        self.housekeeping()

    def housekeeping(self) -> None:
        now = self._clock()
        if now - self._last_refresh >= self._refresh:
            self._last_refresh = now
            self.engine.set_enabled(self.sink.enabled_rules())
            seen, self._seen = self._seen, {}
            self.sink.touch_firewalls(seen)
        if now - self._last_sweep >= 60:
            self._last_sweep = now
            self.engine.sweep(self.newest_ts)

    def metrics(self) -> dict:
        return {**self.stats, **{f"engine_{k}": v for k, v in self.engine.stats.items()}, **self.sink.stats,
                "tracked_keys": self.engine.tracked_keys(), "enabled_rules": len(self.engine.enabled),
                "dead_letters": self.dead.total}


def _background(stop: threading.Event, dispatcher: AlertDispatcher, interval: float = 5.0) -> None:
    last_escalation = 0.0
    while not stop.wait(interval):
        try:
            dispatcher.dispatch_once()
            if time.monotonic() - last_escalation >= 60:
                last_escalation = time.monotonic()
                dispatcher.escalate_once()
                dispatcher.notify_ai_once()
        except Exception:
            log.exception("alert dispatch failed; will retry")


def main() -> None:
    env = runtime.env
    logging_setup.configure(env("SOC_LOG_LEVEL", "INFO"))
    stream = runtime.require_env("SOC_KINESIS_STREAM")
    region = runtime.require_env("AWS_REGION")
    mode = env("SOC_DETECTION_MODE", "observe")
    rules = load_rules(env("SOC_RULES_DIR", "/app/detection-rules"))      # an invalid rule file stops the start

    factory = make_session_factory(make_engine(DatabaseSettings.from_env()))
    aws = aws_session()
    base_url = env("SOC_PUBLIC_BASE_URL")
    sink = DetectionSink(factory, mode=mode, alerts=AlertPolicy(
        topic_arn=env("SOC_ALERT_TOPIC_ARN"), min_severity=env("SOC_ALERT_MIN_SEVERITY", "high"),
        max_per_10_minutes=int(env("SOC_ALERT_MAX_PER_10MIN", "30")), public_base_url=base_url),
        ai=AiPolicy(severities=frozenset(x.strip() for x in env("SOC_AI_AUTO_SEVERITIES", "").split(",") if x.strip()),
                    daily_limit=int(env("SOC_AI_AUTO_DAILY_LIMIT", "100"))))
    engine = Engine(rules, max_keys=int(env("SOC_DETECTION_MAX_KEYS", "100000")))
    engine.set_enabled(sink.sync_rules(rules))
    worker = DetectionWorker(engine, sink, runtime.DeadLetters(factory, CONSUMER))

    kinesis = aws.client("kinesis", region_name=region, endpoint_url=env("SOC_KINESIS_ENDPOINT_URL"))
    consumer = StreamConsumer(
        kinesis, stream, Checkpoints(factory, CONSUMER, stream), worker.handle,
        initial_position=env("SOC_STREAM_INITIAL_POSITION", "TRIM_HORIZON"),
        # After a restart, re-read one maximum rule window so sliding-window state is complete.
        rewind_seconds=float(env("SOC_DETECTION_REWIND_SECONDS", str(MAX_WINDOW))))

    stop = threading.Event()

    def metrics() -> dict:
        return {**worker.metrics(), **consumer.stats, **dispatcher.stats, "lag_ms": consumer.lag_ms(), "mode": mode}

    def healthy() -> tuple[bool, str]:
        if consumer.failing_shards():
            return False, "stream reads or processing are failing"
        if time.monotonic() - consumer.last_success > 300:
            return False, "no successful stream read for 5 minutes"
        return True, "ok"

    dispatcher = AlertDispatcher(
        factory, aws.client("sns", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_SNS")),
        public_base_url=base_url, ai_topic_arn=env("SOC_ALERT_TOPIC_ARN"),
        ai_events=frozenset(x.strip() for x in env("SOC_AI_NOTIFY", "completed,failed").split(",") if x.strip()),
        escalation=EscalationPolicy(
            topic_arn=env("SOC_ALERT_ESCALATION_TOPIC_ARN"),
            after_minutes={"critical": int(env("SOC_ESCALATE_CRITICAL_MINUTES", "15")),
                           "high": int(env("SOC_ESCALATE_HIGH_MINUTES", "60"))}))
    runtime.serve_health(metrics, healthy, env("SOC_HEALTH_HOST", "127.0.0.1"), int(env("SOC_HEALTH_PORT", "9103")))
    threading.Thread(target=_background, args=(stop, dispatcher), name="alerts", daemon=True).start()
    if env("SOC_CLOUDWATCH_NAMESPACE"):
        cw = aws.client("cloudwatch", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_CLOUDWATCH"))
        counters = {"events", "bad_envelopes", "results", "duplicates", "incidents_created", "incidents_joined",
                    "alerts_queued", "alerts_suppressed", "escalations_queued", "ai_notifications_queued", "ai_queued", "ai_skipped_daily_limit", "alerts_sent", "alerts_failed_attempts", "alerts_abandoned",
                    "handler_failures", "read_throttled", "dead_letters", "engine_keys_evicted", "engine_entries_evicted"}
        threading.Thread(target=runtime.cloudwatch_loop, name="metrics", daemon=True,
                         args=(stop, cw, env("SOC_CLOUDWATCH_NAMESPACE"), metrics, counters, {"lag_ms", "tracked_keys"})).start()

    def shutdown() -> None:
        consumer.stopping = True
        stop.set()

    runtime.install_signals(shutdown)
    log.info("detection worker starting: stream=%s mode=%s rules=%d enabled=%d", stream, mode, len(rules), len(engine.enabled))
    consumer.run_forever()
    log.info("detection worker stopped")


if __name__ == "__main__":
    main()
