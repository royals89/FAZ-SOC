"""Kinesis consumer against an emulated stream (moto) and real PostgreSQL checkpoints."""
import boto3
import pytest
from moto import mock_aws

from helpers import line, vpn_fail
from soc_workers.stream import Checkpoints, ConsumerLockError, StaleCheckpointError, StreamConsumer

STREAM = "soc-test-stream"


@pytest.fixture
def kinesis():
    with mock_aws():
        k = boto3.client("kinesis", region_name="ap-south-1")
        k.create_stream(StreamName=STREAM, ShardCount=3)
        k.get_waiter("stream_exists").wait(StreamName=STREAM)
        yield k


def put(k, n, start=0, per_record=4):
    """n envelope lines, aggregated per_record to a Kinesis record like the collector does."""
    ids = []
    for i in range(start, start + n, per_record):
        lines = [line(vpn_fail(user=f"u{j}"), at=j) for j in range(i, min(i + per_record, start + n))]
        ids += [__import__("json").loads(ln)["event_id"] for ln in lines]
        k.put_record(StreamName=STREAM, Data=b"\n".join(lines) + b"\n", PartitionKey=f"dev{i % 7}")
    return ids


def consumer(k, factory, handler, name="t", **kw):
    c = StreamConsumer(k, STREAM, Checkpoints(factory, name, STREAM), handler, sleep=lambda s: None, **kw)
    c.refresh_shards()
    return c


def drain(c, rounds=6):
    import time
    total = 0
    for _ in range(rounds):
        for sh in c.shards.values():
            sh.next_poll = 0.0
        total += c.run_once()
    return total


def ids_of(batches):
    import json
    return [json.loads(ln)["event_id"] for b in batches for _, ln in b.lines]


def test_reads_every_line_once_and_checkpoints_each_shard(kinesis, factory, sql):
    sent = put(kinesis, 100)
    got = []
    c = consumer(kinesis, factory, got.append)
    assert drain(c) == 100 and sorted(ids_of(got)) == sorted(sent)
    rows = sql("SELECT shard_id, sequence_number, arrival_at IS NOT NULL FROM stream_checkpoints WHERE consumer = 't'")
    assert len(rows) == len({b.shard_id for b in got}) and all(r[2] for r in rows)
    assert drain(c) == 0 and c.stats["lines"] == 100


def test_restart_continues_after_the_checkpoint_without_duplicates_or_gaps(kinesis, factory):
    first = put(kinesis, 40)
    a = []
    drain(consumer(kinesis, factory, a.append))
    second = put(kinesis, 40, start=40)
    b = []
    drain(consumer(kinesis, factory, b.append))                         # a new process
    assert sorted(ids_of(a)) == sorted(first) and sorted(ids_of(b)) == sorted(second)


def test_handler_failure_does_not_advance_the_checkpoint(kinesis, factory, sql):
    sent = put(kinesis, 30)
    calls, got = {"n": 0}, []

    def flaky(batch):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("downstream unavailable")
        got.append(batch)
    c = consumer(kinesis, factory, flaky)
    drain(c, rounds=10)
    assert c.stats["handler_failures"] == 2 and sorted(ids_of(got)) == sorted(sent)      # retried, nothing lost
    assert len(ids_of(got)) == len(set(ids_of(got)))


def test_failed_batches_are_redelivered_after_a_crash(kinesis, factory):
    sent = put(kinesis, 20)

    def crash(batch):
        raise RuntimeError("crash before commit")
    c = consumer(kinesis, factory, crash)
    drain(c, rounds=2)
    assert c.failing_shards() == 0 and c.stats["handler_failures"] > 0
    got = []
    drain(consumer(kinesis, factory, got.append))
    assert sorted(ids_of(got)) == sorted(sent)


def test_consumers_have_independent_positions(kinesis, factory):
    sent = put(kinesis, 24)
    a, b = [], []
    drain(consumer(kinesis, factory, a.append, name="indexer"))
    drain(consumer(kinesis, factory, b.append, name="detection"))
    assert sorted(ids_of(a)) == sorted(ids_of(b)) == sorted(sent)


def test_latest_start_skips_history_but_trim_horizon_is_the_default(kinesis, factory):
    put(kinesis, 12)
    got = []
    c = consumer(kinesis, factory, got.append, initial_position="LATEST")
    assert drain(c) == 0
    with pytest.raises(ValueError):
        StreamConsumer(kinesis, STREAM, None, None, initial_position="AT_TIMESTAMP")


def test_rewind_replays_history_marked_as_warmup(kinesis, factory):
    put(kinesis, 30)
    drain(consumer(kinesis, factory, lambda b: None, name="d"))
    new = put(kinesis, 10, start=30)
    seen = {"warm": 0, "fresh": []}

    def handler(batch):
        import json
        for seq, ln in batch.lines:
            if batch.is_warmup(seq):
                seen["warm"] += 1
            else:
                seen["fresh"].append(json.loads(ln)["event_id"])
    drain(consumer(kinesis, factory, handler, name="d", rewind_seconds=3600))
    assert seen["warm"] == 30 and sorted(seen["fresh"]) == sorted(new)
    again = {"n": 0}
    drain(consumer(kinesis, factory, lambda b: again.__setitem__("n", again["n"] + sum(not b.is_warmup(s) for s, _ in b.lines)),
                   name="d", rewind_seconds=3600))
    assert again["n"] == 0                                                # nothing is reported twice


def test_only_one_instance_per_consumer_name(kinesis, factory):
    a = Checkpoints(factory, "detection", STREAM)
    b = Checkpoints(factory, "detection", STREAM)
    other = Checkpoints(factory, "indexer", STREAM)
    a.acquire_lock()
    try:
        with pytest.raises(ConsumerLockError):
            b.acquire_lock()
        other.acquire_lock()
        other.release_lock()
    finally:
        a.release_lock()
    b.acquire_lock()
    b.release_lock()


def test_expired_iterator_and_throttling_are_retried(kinesis, factory):
    from botocore.exceptions import ClientError
    sent = put(kinesis, 16)
    got, fail = [], {"codes": ["ExpiredIteratorException", "ProvisionedThroughputExceededException"]}
    real = kinesis.get_records

    def get_records(**kw):
        if fail["codes"]:
            raise ClientError({"Error": {"Code": fail["codes"].pop(0), "Message": "x"}}, "GetRecords")
        return real(**kw)
    kinesis.get_records = get_records
    c = consumer(kinesis, factory, got.append)
    drain(c, rounds=8)
    assert sorted(ids_of(got)) == sorted(sent) and c.stats["iterator_expired"] == 1 and c.stats["read_throttled"] == 1


class ResharedKinesis:
    """Hand-written stub of the documented behaviour after a shard split: the closed parent returns
    no NextShardIterator once fully read. (The moto emulator does not model this.) Not a real stream."""

    def __init__(self):
        mk = lambda lo, n, tag: [{"SequenceNumber": str(lo + i), "Data": line(vpn_fail(user=f"{tag}{i}")) + b"\n",
                                  "ApproximateArrivalTimestamp": None} for i in range(n)]
        self.data = {"parent": mk(100, 25, "p"), "child-a": mk(200, 10, "a"), "child-b": mk(300, 10, "b")}
        self.closed = {"parent"}

    def list_shards(self, **kw):
        return {"Shards": [{"ShardId": "child-a", "ParentShardId": "parent"}, {"ShardId": "parent"},
                           {"ShardId": "child-b", "ParentShardId": "parent"},
                           {"ShardId": "orphan", "ParentShardId": "expired-parent"}]}

    def get_shard_iterator(self, StreamName, ShardId, ShardIteratorType, StartingSequenceNumber=None, **kw):
        recs = self.data.get(ShardId, [])
        pos = 0 if StartingSequenceNumber is None else 1 + [r["SequenceNumber"] for r in recs].index(StartingSequenceNumber)
        return {"ShardIterator": f"{ShardId}:{pos}"}

    def get_records(self, ShardIterator, Limit):
        sid, pos = ShardIterator.rsplit(":", 1)
        recs = self.data.get(sid, [])[int(pos):int(pos) + 10]
        end = int(pos) + len(recs)
        out = {"Records": recs, "MillisBehindLatest": 0}
        if not (sid in self.closed and end >= len(self.data[sid])):
            out["NextShardIterator"] = f"{sid}:{end}"
        return out


def test_child_shards_wait_for_their_parents(factory, sql):
    k = ResharedKinesis()
    order = []
    c = consumer(k, factory, lambda b: order.append(b.shard_id))
    drain(c, rounds=8)
    assert c.stats["lines"] == 45 and c.shards["parent"].ended
    last_parent = max(n for n, sid in enumerate(order) if sid == "parent")
    first_child = min(n for n, sid in enumerate(order) if sid.startswith("child"))
    assert first_child > last_parent
    assert "orphan" in c.shards and c.shards["orphan"].parents == []          # parent no longer listed: read directly
    assert sql("SELECT shard_ended FROM stream_checkpoints WHERE shard_id = 'parent'")[0][0] is True
    again = consumer(k, factory, lambda b: order.append("again"))             # restart: parent is not re-read
    drain(again, rounds=4)
    assert "again" not in order and again.shards["parent"].ended


def test_checkpoint_from_a_recreated_stream_stops_the_consumer(factory):
    class Recreated(ResharedKinesis):
        def list_shards(self, **kw):
            return {"Shards": [{"ShardId": "parent", "SequenceNumberRange": {"StartingSequenceNumber": "5000"}}]}
    Checkpoints(factory, "t", STREAM).save("parent", "120", None)
    with pytest.raises(StaleCheckpointError, match="re-created"):
        consumer(Recreated(), factory, lambda b: None)
