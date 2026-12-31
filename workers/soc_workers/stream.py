"""Kinesis consumer with per-shard checkpoints in PostgreSQL.

Delivery is at-least-once: a batch is checkpointed only after the handler
returned, so handlers must be idempotent. One instance per consumer name runs
at a time (PostgreSQL advisory lock); there is no lease balancing.

Each Kinesis record holds newline-delimited envelopes (collector aggregation).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from botocore.exceptions import ClientError
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker

from soc_backend.models import StreamCheckpoint

log = logging.getLogger("soc.stream")
MIN_POLL_INTERVAL = 0.25          # GetRecords is limited to 5 calls per second per shard


@dataclass
class Batch:
    shard_id: str
    lines: list[tuple[str, bytes]]        # (sequence_number, envelope line)
    last_sequence: str
    arrival_at: datetime | None
    warmup_through: int | None            # records with sequence <= this were already processed (state rebuild only)

    def is_warmup(self, sequence: str) -> bool:
        return self.warmup_through is not None and int(sequence) <= self.warmup_through


class ConsumerLockError(RuntimeError):
    pass


class StaleCheckpointError(RuntimeError):
    pass


class Checkpoints:
    def __init__(self, factory: sessionmaker, consumer: str, stream: str) -> None:
        self.factory, self.consumer, self.stream = factory, consumer, stream
        self._lock_conn = None

    def acquire_lock(self) -> None:
        """Hold a session-level advisory lock for the life of the process."""
        conn = self.factory.kw["bind"].connect()
        got = conn.execute(text("SELECT pg_try_advisory_lock(hashtext(:k))"),
                           {"k": f"soc-consumer:{self.consumer}:{self.stream}"}).scalar()
        if not got:
            conn.close()
            raise ConsumerLockError(f"another '{self.consumer}' consumer is already running for {self.stream}")
        conn.commit()
        conn.detach()                 # keep this connection out of the pool: the lock lives as long as it does
        self._lock_conn = conn

    def release_lock(self) -> None:
        if self._lock_conn is not None:
            self._lock_conn.close()
            self._lock_conn = None

    def load(self) -> dict[str, StreamCheckpoint]:
        with self.factory() as db:
            rows = db.query(StreamCheckpoint).filter_by(consumer=self.consumer, stream=self.stream).all()
            return {r.shard_id: r for r in rows}

    def save(self, shard_id: str, sequence: str, arrival_at: datetime | None, ended: bool = False) -> None:
        stmt = insert(StreamCheckpoint).values(consumer=self.consumer, stream=self.stream, shard_id=shard_id,
                                               sequence_number=sequence, arrival_at=arrival_at, shard_ended=ended)
        stmt = stmt.on_conflict_do_update(
            index_elements=["consumer", "stream", "shard_id"],
            set_={"sequence_number": sequence, "arrival_at": arrival_at, "shard_ended": ended})
        with self.factory() as db, db.begin():
            db.execute(stmt)


class _Shard:
    def __init__(self, shard_id: str, parents: list[str]) -> None:
        self.id, self.parents = shard_id, parents
        self.iterator: str | None = None
        self.checkpoint: str | None = None
        self.arrival_at: datetime | None = None
        self.warmup_through: int | None = None
        self.ended = False
        self.rewound = False
        self.next_poll = 0.0
        self.behind_ms = 0
        self.failures = 0


class StreamConsumer:
    def __init__(self, client, stream: str, checkpoints: Checkpoints, handler: Callable[[Batch], None], *,
                 initial_position: str = "TRIM_HORIZON", rewind_seconds: float = 0.0, batch_limit: int = 500,
                 idle_sleep: float = 1.0, shard_refresh_seconds: float = 60.0, max_backoff: float = 30.0,
                 sleep=time.sleep, clock=time.monotonic) -> None:
        if initial_position not in ("TRIM_HORIZON", "LATEST"):
            raise ValueError("initial_position must be TRIM_HORIZON or LATEST")
        self.client, self.stream, self.checkpoints, self.handler = client, stream, checkpoints, handler
        self.initial_position, self.rewind = initial_position, rewind_seconds
        self.batch_limit, self.idle_sleep, self.max_backoff = batch_limit, idle_sleep, max_backoff
        self.shard_refresh_seconds = shard_refresh_seconds
        self._sleep, self._clock = sleep, clock
        self.shards: dict[str, _Shard] = {}
        self._last_refresh = float("-inf")
        self.stopping = False
        self.stats = {"kinesis_records": 0, "lines": 0, "batches": 0, "handler_failures": 0, "read_throttled": 0,
                      "iterator_expired": 0}
        self.last_success = clock()

    # --- shard discovery ---------------------------------------------------------------------
    def refresh_shards(self) -> None:
        listed, token = [], None
        while True:
            resp = self.client.list_shards(NextToken=token) if token else self.client.list_shards(StreamName=self.stream)
            listed += resp["Shards"]
            token = resp.get("NextToken")
            if not token:
                break
        saved = self.checkpoints.load()
        present = {s["ShardId"] for s in listed}
        for s in listed:
            sid = s["ShardId"]
            if sid in self.shards:
                continue
            parents = [p for p in (s.get("ParentShardId"), s.get("AdjacentParentShardId")) if p and p in present]
            sh = self.shards[sid] = _Shard(sid, parents)
            cp = saved.get(sid)
            if cp is not None:
                first = s.get("SequenceNumberRange", {}).get("StartingSequenceNumber")
                if first is not None and int(cp.sequence_number) < int(first) and not cp.shard_ended:
                    # The stream was deleted and re-created under the same name. Guessing a position could
                    # skip or re-report events, so an operator decides (see Detection_Operations.md).
                    raise StaleCheckpointError(
                        f"checkpoint for {self.checkpoints.consumer}/{sid} ({cp.sequence_number}) is older than the "
                        f"shard's first sequence number ({first}); the stream appears to have been re-created")
                sh.checkpoint, sh.arrival_at, sh.ended = cp.sequence_number, cp.arrival_at, cp.shard_ended
        self._last_refresh = self._clock()

    def _ready(self, sh: _Shard) -> bool:
        """A child shard is read only after its parents are finished, to keep per-key order."""
        return not sh.ended and all(self.shards[p].ended for p in sh.parents if p in self.shards)

    def _open(self, sh: _Shard) -> None:
        kw: dict = {"StreamName": self.stream, "ShardId": sh.id}
        if sh.checkpoint is None:
            kw["ShardIteratorType"] = self.initial_position
        elif self.rewind > 0 and sh.arrival_at is not None and not sh.rewound:
            # First open after a restart: re-read a little history so in-memory state can be rebuilt.
            kw["ShardIteratorType"] = "AT_TIMESTAMP"
            kw["Timestamp"] = sh.arrival_at - timedelta(seconds=self.rewind)
            sh.warmup_through = int(sh.checkpoint)
        else:
            kw["ShardIteratorType"] = "AFTER_SEQUENCE_NUMBER"
            kw["StartingSequenceNumber"] = sh.checkpoint
        sh.rewound = True          # rewind at most once per process start
        sh.iterator = self.client.get_shard_iterator(**kw)["ShardIterator"]

    # --- main loop -----------------------------------------------------------------------------
    def run_once(self) -> int:
        """Poll every ready shard once. Returns the number of envelope lines handled."""
        if self._clock() - self._last_refresh >= self.shard_refresh_seconds:
            self.refresh_shards()
        handled = 0
        for sh in list(self.shards.values()):
            if self.stopping or not self._ready(sh) or self._clock() < sh.next_poll:
                continue
            handled += self._poll(sh)
        return handled

    def _poll(self, sh: _Shard) -> int:
        try:
            if sh.iterator is None:
                self._open(sh)
            resp = self.client.get_records(ShardIterator=sh.iterator, Limit=self.batch_limit)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code == "ExpiredIteratorException":
                self.stats["iterator_expired"] += 1
                sh.iterator = None
                return 0
            if code in ("ProvisionedThroughputExceededException", "LimitExceededException", "KMSThrottlingException"):
                self.stats["read_throttled"] += 1
                self._fail(sh)
                return 0
            raise
        sh.next_poll = self._clock() + MIN_POLL_INTERVAL
        sh.behind_ms = resp.get("MillisBehindLatest", 0)
        records = resp["Records"]
        n_lines = 0
        if records:
            lines = [(r["SequenceNumber"], ln) for r in records for ln in r["Data"].split(b"\n") if ln]
            last = records[-1]
            batch = Batch(sh.id, lines, last["SequenceNumber"], last.get("ApproximateArrivalTimestamp"), sh.warmup_through)
            try:
                self.handler(batch)
            except Exception:
                # Do not advance: the same records are read again from the checkpoint.
                self.stats["handler_failures"] += 1
                log.exception("handler failed for shard %s; will retry from the checkpoint", sh.id)
                sh.iterator = None
                self._fail(sh)
                return 0
            if sh.warmup_through is None or int(last["SequenceNumber"]) > sh.warmup_through:
                sh.checkpoint, sh.arrival_at = last["SequenceNumber"], batch.arrival_at
                self.checkpoints.save(sh.id, sh.checkpoint, sh.arrival_at)
                sh.warmup_through = None
            self.stats["kinesis_records"] += len(records)
            self.stats["lines"] += len(lines)
            n_lines = len(lines)
            self.stats["batches"] += 1
        sh.failures = 0
        self.last_success = self._clock()
        sh.iterator = resp.get("NextShardIterator")
        if sh.iterator is None:                         # shard closed (resharding) and fully read
            sh.ended = True
            if sh.checkpoint is not None:
                self.checkpoints.save(sh.id, sh.checkpoint, sh.arrival_at, ended=True)
            else:
                self.checkpoints.save(sh.id, "0", None, ended=True)
            log.info("shard %s finished", sh.id)
        elif not records and sh.warmup_through is not None and sh.behind_ms == 0:
            sh.warmup_through = None
        return n_lines

    def _fail(self, sh: _Shard) -> None:
        sh.failures += 1
        sh.next_poll = self._clock() + min(self.max_backoff, 0.5 * 2 ** min(sh.failures, 8))

    def run_forever(self) -> None:
        self.checkpoints.acquire_lock()
        try:
            self.refresh_shards()
            while not self.stopping:
                if self.run_once() == 0:
                    self._sleep(self.idle_sleep)
        finally:
            self.checkpoints.release_lock()

    def lag_ms(self) -> int:
        return max((s.behind_ms for s in self.shards.values() if not s.ended), default=0)

    def failing_shards(self) -> int:
        return sum(1 for s in self.shards.values() if s.failures >= 5)
