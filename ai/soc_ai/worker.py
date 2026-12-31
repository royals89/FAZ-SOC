"""AI queue worker: PostgreSQL outbox -> SQS -> agent runtime -> stored, audited result.

    python -m soc_ai.worker

Two loops in one process:
  dispatcher  sends an SQS message for every investigation row that is queued and not yet sent,
              and closes investigations whose worker died.
  consumer    takes one message at a time, claims the row, calls the agent runtime, validates and
              stores the result, then deletes the message.

A message is deleted only after the outcome is stored. A failed call leaves it on the queue;
SQS redelivers it after the visibility timeout and moves it to the dead-letter queue after
maxReceiveCount. Delivery is at-least-once; the row's status makes processing idempotent.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from pydantic import ValidationError
from sqlalchemy import delete, select, update

from soc_backend import audit
from soc_backend.models import AiEvidenceReference, AiInvestigation, AiToolCall

from .invoker import InvokeError
from .schemas import InvestigationRequest, InvestigationResult

log = logging.getLogger("soc.ai.worker")
ACTOR = audit.Actor(user_id=None, label="ai-worker")
TERMINAL = ("completed", "failed", "timed_out")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Dispatcher:
    def __init__(self, factory, sqs, queue_url: str, *, stale_after: timedelta, now=_now) -> None:
        self.factory, self.sqs, self.queue_url, self.stale_after, self._now = factory, sqs, queue_url, stale_after, now
        self.stats = {"ai_enqueued": 0, "ai_enqueue_failures": 0, "ai_abandoned": 0}

    def dispatch_once(self, limit: int = 10) -> int:
        sent = 0
        with self.factory() as db, db.begin():
            rows = db.scalars(select(AiInvestigation).where(
                AiInvestigation.status == "queued", AiInvestigation.enqueued_at.is_(None))
                .order_by(AiInvestigation.created_at).limit(limit).with_for_update(skip_locked=True)).all()
            for r in rows:
                try:
                    self.sqs.send_message(QueueUrl=self.queue_url, MessageBody=json.dumps(
                        {"investigation_id": str(r.id), "incident_id": str(r.incident_id)}))
                except Exception:
                    self.stats["ai_enqueue_failures"] += 1
                    log.warning("could not queue investigation %s; it stays pending and is retried", r.id, exc_info=True)
                    break
                r.enqueued_at = self._now()
                sent += 1
        self.stats["ai_enqueued"] += sent
        return sent

    def sweep(self) -> int:
        """Close investigations that have been 'running' far longer than any call can take
        (the worker that held them is gone), and 'queued' ones whose message never came back."""
        cutoff = self._now() - self.stale_after
        with self.factory() as db, db.begin():
            rows = db.scalars(select(AiInvestigation).where(
                ((AiInvestigation.status == "running") & (AiInvestigation.started_at < cutoff))
                | ((AiInvestigation.status == "queued") & (AiInvestigation.enqueued_at < cutoff - self.stale_after * 4)))
                .with_for_update(skip_locked=True)).all()
            for r in rows:
                was = r.status
                r.status, r.completed_at = "failed", self._now()
                r.error = ("the worker stopped while this investigation was running" if was == "running"
                           else "the queued request was never processed (see the dead-letter queue)")
                audit.record(db, ACTOR, "ai.investigation.abandon", resource_type="ai_investigation", resource_id=r.id,
                             outcome="failure", details={"previous_status": was})
        self.stats["ai_abandoned"] += len(rows)
        return len(rows)


class Worker:
    def __init__(self, factory, sqs, queue_url: str, invoker, *, timeout_seconds: float = 300.0, max_attempts: int = 2,
                 retry_delay_seconds: int = 60, price_in_per_mtok: float | None = None,
                 price_out_per_mtok: float | None = None, visibility_timeout: int | None = None, now=_now) -> None:
        self.factory, self.sqs, self.queue_url, self.invoker = factory, sqs, queue_url, invoker
        self.timeout_seconds, self.max_attempts, self.retry_delay = timeout_seconds, max_attempts, retry_delay_seconds
        self.price_in, self.price_out, self._now = price_in_per_mtok, price_out_per_mtok, now
        # A message stays hidden for longer than one call can take, so a second worker does not start it.
        self.visibility_timeout = int(timeout_seconds) + 120 if visibility_timeout is None else visibility_timeout
        self.last_poll_ok = time.monotonic()
        self.stats = {"ai_completed": 0, "ai_failed": 0, "ai_timed_out": 0, "ai_retries": 0, "ai_duplicates": 0,
                      "ai_bad_messages": 0, "ai_receive_errors": 0, "ai_input_tokens": 0, "ai_output_tokens": 0,
                      "ai_unverified_citations": 0}

    # --- queue ---------------------------------------------------------------------------
    def poll_once(self, wait_seconds: int = 20) -> int:
        try:
            resp = self.sqs.receive_message(
                QueueUrl=self.queue_url, MaxNumberOfMessages=1, WaitTimeSeconds=wait_seconds,
                VisibilityTimeout=self.visibility_timeout, MessageSystemAttributeNames=["ApproximateReceiveCount"])
        except Exception:
            self.stats["ai_receive_errors"] += 1
            log.warning("queue receive failed", exc_info=True)
            return 0
        self.last_poll_ok = time.monotonic()
        msgs = resp.get("Messages", [])
        for m in msgs:
            self.handle(m)
        return len(msgs)

    def _delete(self, m: dict) -> None:
        self.sqs.delete_message(QueueUrl=self.queue_url, ReceiptHandle=m["ReceiptHandle"])

    def handle(self, m: dict) -> str:
        try:
            req = InvestigationRequest.model_validate(json.loads(m["Body"]))
        except (ValueError, ValidationError):
            # Left on the queue on purpose: SQS moves it to the dead-letter queue, where it can be inspected.
            self.stats["ai_bad_messages"] += 1
            log.error("unreadable queue message %s; leaving it for the dead-letter queue", m.get("MessageId"))
            return "bad_message"
        claim = self._claim(req)
        if claim in ("gone", "done"):
            self.stats["ai_duplicates"] += claim == "done"
            self._delete(m)
            return claim
        if claim == "busy":
            return claim                     # another worker has it; the message returns after the visibility timeout
        receives = int(m.get("Attributes", {}).get("ApproximateReceiveCount", "1"))
        try:
            raw = self.invoker.invoke(req.investigation_id, req.incident_id)
            result = InvestigationResult.model_validate(raw)
            if (result.investigation_id, result.incident_id) != (req.investigation_id, req.incident_id):
                raise InvokeError("the agent runtime answered for a different investigation", retryable=False)
        except (InvokeError, ValidationError) as e:
            retryable = isinstance(e, InvokeError) and e.retryable
            timed_out = isinstance(e, InvokeError) and e.timed_out
            reason = str(e) if isinstance(e, InvokeError) else "the agent runtime returned a result that does not match the schema"
            if retryable and receives < self.max_attempts:
                self._release(req, reason)
                self.stats["ai_retries"] += 1
                try:
                    self.sqs.change_message_visibility(QueueUrl=self.queue_url, ReceiptHandle=m["ReceiptHandle"],
                                                       VisibilityTimeout=self.retry_delay)
                except Exception:
                    log.warning("could not shorten the retry delay", exc_info=True)
                return "retry"
            self._fail(req, "timed_out" if timed_out else "failed", reason)
            self._delete(m)
            return "timed_out" if timed_out else "failed"
        self._store(req, result)
        self._delete(m)
        return result.status

    # --- database ------------------------------------------------------------------------
    def _claim(self, req: InvestigationRequest) -> str:
        with self.factory() as db, db.begin():
            inv = db.get(AiInvestigation, uuid.UUID(req.investigation_id), with_for_update=True)
            if inv is None or str(inv.incident_id) != req.incident_id:
                return "gone"
            if inv.status in TERMINAL:
                return "done"
            fresh = inv.started_at and inv.started_at > self._now() - timedelta(seconds=self.timeout_seconds + 120)
            if inv.status == "running" and fresh:
                return "busy"
            inv.status, inv.started_at, inv.attempts, inv.error = "running", self._now(), inv.attempts + 1, None
            return "claimed"

    def _release(self, req: InvestigationRequest, reason: str) -> None:
        with self.factory() as db, db.begin():
            db.execute(update(AiInvestigation).where(AiInvestigation.id == uuid.UUID(req.investigation_id),
                                                     AiInvestigation.status == "running")
                       .values(status="queued", error=f"will be retried: {reason}"[:1000]))

    def _fail(self, req: InvestigationRequest, status: str, reason: str) -> None:
        with self.factory() as db, db.begin():
            db.execute(update(AiInvestigation).where(AiInvestigation.id == uuid.UUID(req.investigation_id))
                       .values(status=status, error=reason[:1000], completed_at=self._now()))
            audit.record(db, ACTOR, "ai.investigation.complete", resource_type="ai_investigation",
                         resource_id=req.investigation_id, outcome="failure",
                         details={"incident_id": req.incident_id, "status": status, "reason": reason[:300]})
        self.stats["ai_timed_out" if status == "timed_out" else "ai_failed"] += 1

    def _cost(self, r: InvestigationResult) -> float | None:
        if self.price_in is None or self.price_out is None:
            return None
        return round((r.input_tokens * self.price_in + r.output_tokens * self.price_out) / 1_000_000, 4)

    def _store(self, req: InvestigationRequest, r: InvestigationResult) -> None:
        iid = uuid.UUID(req.investigation_id)
        output = r.model_dump(mode="json", exclude={"tool_calls"})
        with self.factory() as db, db.begin():
            db.execute(delete(AiToolCall).where(AiToolCall.investigation_id == iid))            # a retry replaces
            db.execute(delete(AiEvidenceReference).where(AiEvidenceReference.investigation_id == iid))
            db.add_all([AiToolCall(investigation_id=iid, sequence=t.sequence, tool_name=t.tool_name[:64],
                                   arguments=t.arguments, result_summary=t.result_summary[:2000], status=t.status,
                                   duration_ms=t.duration_ms) for t in r.tool_calls])
            db.add_all([AiEvidenceReference(investigation_id=iid, event_id=e.event_id[:26], claim=e.claim,
                                            validated=e.validated) for e in r.evidence_references])
            db.execute(update(AiInvestigation).where(AiInvestigation.id == iid).values(
                status=r.status, model_id=r.model_id[:128], prompt_version=r.prompt_version[:32],
                summary=r.submission.summary if r.submission else None, output=output, error=r.error,
                input_tokens=r.input_tokens, output_tokens=r.output_tokens, estimated_cost_usd=self._cost(r),
                completed_at=self._now()))
            unverified = sum(1 for e in r.evidence_references if not e.validated)
            audit.record(db, ACTOR, "ai.investigation.complete", resource_type="ai_investigation", resource_id=iid,
                         outcome="success" if r.status == "completed" else "failure",
                         details={"incident_id": req.incident_id, "status": r.status, "model_id": r.model_id,
                                  "prompt_version": r.prompt_version, "tool_calls": len(r.tool_calls),
                                  "tool_calls_refused": sum(1 for t in r.tool_calls if t.status in ("denied", "invalid")),
                                  "evidence_references": len(r.evidence_references), "unverified_citations": unverified,
                                  "suggested_severity": r.submission.suggested_severity if r.submission else None,
                                  "detection_severity": r.detection_severity,
                                  "input_tokens": r.input_tokens, "output_tokens": r.output_tokens})
        key = {"completed": "ai_completed", "timed_out": "ai_timed_out"}.get(r.status, "ai_failed")
        self.stats[key] += 1
        self.stats["ai_input_tokens"] += r.input_tokens
        self.stats["ai_output_tokens"] += r.output_tokens
        self.stats["ai_unverified_citations"] += unverified


def main() -> None:
    from botocore.config import Config

    from soc_backend import logging_setup
    from soc_backend.awsauth import session as aws_session
    from soc_backend.config import DatabaseSettings
    from soc_backend.db import make_engine, make_session_factory
    from soc_workers import runtime

    from .invoker import AgentCoreInvoker, HttpInvoker
    env = runtime.env
    logging_setup.configure(env("SOC_LOG_LEVEL", "INFO"))
    region = runtime.require_env("AWS_REGION")
    queue_url = runtime.require_env("SOC_AI_QUEUE_URL")
    timeout = float(env("SOC_AI_INVOKE_TIMEOUT_SECONDS", "300"))
    if not 30 <= timeout <= 840:
        raise SystemExit("configuration error: SOC_AI_INVOKE_TIMEOUT_SECONDS must be between 30 and 840")
    aws = aws_session()
    if env("SOC_AI_RUNTIME_URL"):                      # development: the agent container on this host
        invoker = HttpInvoker(env("SOC_AI_RUNTIME_URL"), timeout)
    else:
        client = aws.client("bedrock-agentcore", region_name=region, config=Config(
            read_timeout=timeout, connect_timeout=10, retries={"max_attempts": 1}))
        invoker = AgentCoreInvoker(client, runtime.require_env("SOC_AI_RUNTIME_ARN"), env("SOC_AI_RUNTIME_QUALIFIER"))
    price = lambda k: float(env(k)) if env(k) else None  # noqa: E731
    factory = make_session_factory(make_engine(DatabaseSettings.from_env()))
    sqs = aws.client("sqs", region_name=region, endpoint_url=env("AWS_ENDPOINT_URL_SQS"))
    worker = Worker(factory, sqs, queue_url, invoker, timeout_seconds=timeout,
                    max_attempts=int(env("SOC_AI_MAX_ATTEMPTS", "2")),
                    price_in_per_mtok=price("SOC_AI_PRICE_INPUT_PER_MTOK"),
                    price_out_per_mtok=price("SOC_AI_PRICE_OUTPUT_PER_MTOK"))
    dispatcher = Dispatcher(factory, sqs, queue_url, stale_after=timedelta(seconds=timeout * 3 + 600))
    stop = threading.Event()

    def backlog() -> int | None:
        try:
            a = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["ApproximateNumberOfMessages"])
            return int(a["Attributes"]["ApproximateNumberOfMessages"])
        except Exception:
            return None

    def metrics() -> dict:
        return {**worker.stats, **dispatcher.stats, "ai_queue_backlog": backlog()}

    def healthy() -> tuple[bool, str]:
        if time.monotonic() - worker.last_poll_ok > timeout + 300:
            return False, "the queue has not been read successfully"
        return True, "ok"

    def background() -> None:
        while not stop.wait(5.0):
            try:
                dispatcher.dispatch_once()
                dispatcher.sweep()
            except Exception:
                log.warning("dispatcher pass failed", exc_info=True)

    runtime.serve_health(metrics, healthy, env("SOC_HEALTH_HOST", "127.0.0.1"), int(env("SOC_HEALTH_PORT", "9105")))
    threading.Thread(target=background, name="ai-dispatch", daemon=True).start()
    if env("SOC_CLOUDWATCH_NAMESPACE"):
        threading.Thread(target=runtime.cloudwatch_loop, name="metrics", daemon=True, args=(
            stop, aws.client("cloudwatch", region_name=region), env("SOC_CLOUDWATCH_NAMESPACE"),
            lambda: {k: v for k, v in metrics().items() if v is not None},
            set(worker.stats) | set(dispatcher.stats), {"ai_queue_backlog"})).start()
    runtime.install_signals(stop.set)
    log.info("ai worker started", extra={"queue": queue_url})
    while not stop.is_set():
        if worker.poll_once(wait_seconds=int(env("SOC_AI_POLL_WAIT_SECONDS", "20"))) == 0:
            stop.wait(0.2)
    log.info("ai worker stopped")


if __name__ == "__main__":
    main()
