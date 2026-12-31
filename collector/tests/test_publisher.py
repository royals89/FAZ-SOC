import json
import random

from botocore.exceptions import ClientError, EndpointConnectionError

from fixtures import synthetic_fortigate as fx
from helpers import FakeKinesis, pub_cfg, run, write_events
from soc_collector import envelope
from soc_collector.publisher import (KINESIS_HARD_RECORD_LIMIT, DeadLetter, Publisher, RateLimiter, aggregate,
                                     chunk_requests)
from soc_collector.spool import SpoolReader, read_checkpoint


def make(tmp, n=200, script=None, **cfg):
    raws = [l.encode() for l in fx.generate(n)]
    run(write_events(tmp, raws))
    k = FakeKinesis(script)
    pub = Publisher(pub_cfg(tmp, **cfg), k, sleep=lambda s: None, rng=random.Random(1))
    return raws, k, pub


def drain(pub):
    while pub.run_once():
        pass


def test_all_events_delivered_once_and_grouped_by_device(tmp_path):
    raws, k, pub = make(tmp_path)
    drain(pub)
    assert sorted(k.raws()) == sorted(raws)
    assert len(k.accepted) == 20                           # 20 synthetic devices -> 20 aggregated records
    for env in k.envelopes():
        assert env["_partition_key"] == env["devid"]       # stable firewall identity
    assert pub.m["published_events_total"] == 200 and pub.m["failed_records_total"] == 0
    pub.reader.close()


def test_partial_failure_retries_only_failed_records(tmp_path):
    raws, k, pub = make(tmp_path, script=[("fail", [0, 3, 7]), ("fail", [1]), "ok"])
    drain(pub)
    assert k.calls[:3] == [20, 3, 1]                       # 20 sent, 3 retried, then 1
    assert sorted(k.raws()) == sorted(raws)                # nothing lost
    assert len(k.accepted) == 20                           # nothing sent twice
    assert pub.m["failed_records_total"] == 4 and pub.m["retries_total"] == 2
    assert pub.m["throttled_records_total"] == 4
    pub.reader.close()


def test_success_response_is_not_trusted_without_per_record_check(tmp_path):
    raws, k, pub = make(tmp_path, script=["noseq"])
    drain(pub)
    ids = [e["event_id"] for e in k.envelopes()]
    assert len(set(ids)) == 200 and sorted(k.raws()) == sorted(raws)
    assert pub.m["failed_records_total"] == 1
    pub.reader.close()


def test_response_with_wrong_result_count_confirms_nothing(tmp_path):
    raws, k, pub = make(tmp_path, script=["short"])
    drain(pub)
    assert k.calls[:2] == [20, 20]                         # whole request repeated
    ids = [e["event_id"] for e in k.envelopes()]
    assert len(ids) == 400 and len(set(ids)) == 200        # duplicates are identical events
    pub.reader.close()


def test_whole_call_errors_are_retried_until_success(tmp_path):
    throttle = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "PutRecords")
    net = EndpointConnectionError(endpoint_url="https://kinesis.ap-south-1.amazonaws.com")
    raws, k, pub = make(tmp_path, script=[("raise", throttle), ("raise", net), ("raise", TimeoutError()), "ok"])
    drain(pub)
    assert sorted(k.raws()) == sorted(raws) and len(k.accepted) == 20
    assert pub.m["request_errors_total"] == 3 and pub.m["delivery_status"] == "ok"
    pub.reader.close()


def test_non_retryable_error_never_drops_data(tmp_path):
    denied = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "PutRecords")
    raws, k, pub = make(tmp_path, script=[("raise", denied)] * 12)
    drain(pub)
    assert sorted(k.raws()) == sorted(raws)
    assert pub.m["retries_total"] == 12
    pub.reader.close()


def test_status_becomes_blocked_and_checkpoint_does_not_move_while_failing(tmp_path):
    denied = ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "no stream"}}, "PutRecords")
    raws, k, pub = make(tmp_path, script=[("raise", denied)] * 1000, backoff_base=0.01)
    calls = {"n": 0}

    def sleeper(_):
        calls["n"] += 1
        if calls["n"] >= 10:
            pub.stop_event.set()
    pub._sleep = sleeper
    assert pub.run_once() is False
    assert pub.m["delivery_status"] == "blocked" and pub.healthy()[0] is False
    assert "ResourceNotFoundException" in pub.m["last_error"]
    assert read_checkpoint(tmp_path) is None and k.accepted == []
    pub.reader.close()


def test_crash_before_commit_resends_identical_events(tmp_path):
    raws, k, pub = make(tmp_path)
    payloads, end = pub.reader.read_batch()
    assert pub._deliver(aggregate(payloads, pub.cfg.max_record_bytes, pub.deadletter))
    pub.reader.close()                                     # "crash": delivered but never committed
    pub2 = Publisher(pub_cfg(tmp_path), k, sleep=lambda s: None)
    drain(pub2)
    ids = [e["event_id"] for e in k.envelopes()]
    assert len(ids) == 400 and len(set(ids)) == 200
    assert sorted(set(k.raws())) == sorted(raws)
    pub2.reader.close()


def test_aggregate_respects_record_size_and_keeps_every_event(tmp_path):
    payloads = [envelope.pack(*envelope.build(l.encode(), "faz", "127.0.0.1", f"FG{i % 3}"))
                for i, l in enumerate(fx.generate(3000, pad_to=700))]
    entries = aggregate(payloads, 64 * 1024)
    assert all(e.size <= 64 * 1024 for e in entries)
    assert sum(e.events for e in entries) == 3000
    assert {e.key for e in entries} == {"FG0", "FG1", "FG2"}
    for e in entries:
        for line in e.data[:-1].split(b"\n"):
            assert json.loads(line)["devid"] == e.key
    for req in chunk_requests(entries, 5, 200 * 1024):
        assert len(req) <= 5 and sum(e.size for e in req) <= 200 * 1024


def test_event_larger_than_kinesis_limit_is_dead_lettered_not_dropped(tmp_path):
    huge = b"devid=FGBIG msg=" + b"h" * (KINESIS_HARD_RECORD_LIMIT + 10)
    run(write_events(tmp_path, [b"devid=FG1 a=1", huge, b"devid=FG1 a=2"]))
    k = FakeKinesis()
    pub = Publisher(pub_cfg(tmp_path), k, sleep=lambda s: None)
    drain(pub)
    assert sorted(k.raws()) == [b"devid=FG1 a=1", b"devid=FG1 a=2"]
    assert pub.deadletter.count == 1 and pub.metrics()["dead_lettered_total"] == 1
    files = list((tmp_path / "deadletter").glob("unpublishable-*.ndjson"))
    rec = json.loads(files[0].read_text().splitlines()[0])
    import base64
    assert envelope.raw_bytes(json.loads(base64.b64decode(rec["envelope_b64"]))) == huge
    pub.reader.close()


def test_backoff_is_bounded_exponential_with_jitter(tmp_path):
    pub = Publisher(pub_cfg(tmp_path, backoff_base=0.2, backoff_cap=30.0), FakeKinesis(), sleep=lambda s: None,
                    rng=random.Random(3))
    for attempt in range(1, 40):
        d = [pub._backoff(attempt) for _ in range(50)]
        assert 0 <= min(d) and max(d) <= min(30.0, 0.2 * 2 ** attempt)
        assert len(set(d)) > 1
    pub.reader.close()


def test_rate_limiter_enforces_rate():
    t = {"now": 0.0, "slept": 0.0}

    def sleep(s):
        t["slept"] += s
        t["now"] += s
    rl = RateLimiter(1000, sleep=sleep, clock=lambda: t["now"])
    for _ in range(10):
        rl.acquire(500)                                    # 5000 units at 1000/s with a 1000 burst
    assert 3.9 <= t["slept"] <= 4.1
    assert RateLimiter(0).acquire(10**9) == 0.0


def test_metrics_expose_required_fields(tmp_path):
    raws, k, pub = make(tmp_path, n=50)
    drain(pub)
    m = pub.metrics()
    for field in ("uptime_seconds", "published_events_total", "published_events_per_sec", "failed_records_total",
                  "retries_total", "queue_depth_bytes", "last_success_ts", "delivery_status", "checkpoint", "spool"):
        assert field in m
    assert m["spool"]["pending_bytes"] <= 8 and m["last_success_ts"] is not None
    pub.reader.close()
