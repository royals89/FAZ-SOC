"""Full chain offline: test sender -> collector receiver -> spool -> publisher ->
Kinesis (moto) -> SIMULATED Firehose -> S3 (moto) -> archive verification.

Kinesis and S3 are moto emulations and Firehose is the simulation in sim.py.
This proves the code paths and the data format agree; it does not prove
behaviour of the real AWS services.
"""
import asyncio
import hashlib
import threading
from datetime import datetime, timezone

import boto3
from moto import mock_aws

import sim
from helpers import pub_cfg, rx_cfg
from soc_collector.publisher import Publisher
from soc_collector.receiver import Receiver
from soc_pipeline import testsend
from soc_pipeline.verify import verify

STREAM, BUCKET = "test-stream", "test-raw-archive"


def _collect(tmp_path, lines, send_fn):
    async def go():
        rx = Receiver(rx_cfg(tmp_path))
        await rx.start()
        t = threading.Thread(target=send_fn, args=(rx.port,))
        t.start()
        while rx.events < len(lines):
            await asyncio.sleep(0.02)
        await asyncio.get_running_loop().run_in_executor(None, t.join)
        await rx.stop()
    asyncio.run(asyncio.wait_for(go(), 60))


def test_known_events_are_traced_from_socket_to_archive(tmp_path, monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    lines = testsend.make_lines(3000, "testrun00001")
    assert len(set(lines)) == 3000 and all(b"SYNTHETIC TEST EVENT" in l for l in lines)
    manifest = [hashlib.sha256(l).hexdigest() for l in lines]

    _collect(tmp_path, lines, lambda port: testsend.send("127.0.0.1", port, lines, rate=0))

    arrival = datetime(2027, 1, 5, 10, 30, tzinfo=timezone.utc)
    with mock_aws():
        kinesis = boto3.client("kinesis", region_name="ap-south-1")
        kinesis.create_stream(StreamName=STREAM, ShardCount=6)
        kinesis.get_waiter("stream_exists").wait(StreamName=STREAM)
        s3 = boto3.client("s3", region_name="ap-south-1")
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})

        pub = Publisher(pub_cfg(tmp_path, max_record_bytes=32 * 1024), kinesis, sleep=lambda s: None)
        while pub.run_once():
            pass
        pub.reader.close()
        assert pub.m["published_events_total"] == 3000 and pub.m["failed_records_total"] == 0

        keys = sim.drain_stream_to_s3(kinesis, STREAM, s3, BUCKET, arrival, records_per_object=10)
        assert len(keys) > 1

        rep = verify(s3, BUCKET, sim.PREFIX_ROOT, arrival, arrival, expected_sha256=manifest)

    assert rep.ok, rep.problems
    assert (rep.events, rep.unique_event_ids, rep.duplicate_events) == (3000, 3000, 0)
    assert (rep.expected_found, rep.expected_missing) == (3000, 0)
    assert rep.malformed_lines == 0 and rep.hash_mismatches == 0 and rep.unreadable_objects == 0
    assert rep.events_by_faz == {"faz-test": 3000} and rep.devices == 4
    assert rep.objects == len(keys)
