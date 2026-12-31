"""Archive -> Kinesis replay. S3 and Kinesis are moto fakes; events are SYNTHETIC."""
import gzip
import json
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

import sim
from soc_collector import envelope
from soc_pipeline import replay as rp
from soc_pipeline.replay import State, main, replay

BUCKET, STREAM = "test-raw-archive", "test-stream"
T0 = datetime(2027, 1, 5, 10, 30, tzinfo=timezone.utc)
T1 = datetime(2027, 1, 5, 11, 15, tzinfo=timezone.utc)


@pytest.fixture
def aws(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    with mock_aws():
        s3 = boto3.client("s3", region_name="ap-south-1")
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        k = boto3.client("kinesis", region_name="ap-south-1")
        k.create_stream(StreamName=STREAM, ShardCount=2)
        yield s3, k


def env(i, devid="FG1"):
    return envelope.build(b'devid="%s" seq=%d msg="synthetic"' % (devid.encode(), i), "faz-test", "127.0.0.1", devid)[1] + b"\n"


def stream_lines(k):
    out = []
    for shard in k.list_shards(StreamName=STREAM)["Shards"]:
        it = k.get_shard_iterator(StreamName=STREAM, ShardId=shard["ShardId"], ShardIteratorType="TRIM_HORIZON")["ShardIterator"]
        while True:
            r = k.get_records(ShardIterator=it, Limit=1000)
            if not r["Records"]:
                break
            for rec in r["Records"]:
                out += [(rec["PartitionKey"], ln) for ln in rec["Data"].splitlines()]
            it = r["NextShardIterator"]
    return out


def test_dry_run_reads_and_reports_but_sends_nothing(aws):
    s3, k = aws
    sim.put_object(s3, BUCKET, [env(i) for i in range(40)], T0)
    rep = replay(s3, k, BUCKET, STREAM, T0, T1)
    assert (rep.objects, rep.events, rep.events_sent, rep.executed, rep.ok) == (1, 40, 0, False, True)
    assert stream_lines(k) == []


def test_replay_sends_every_event_byte_for_byte_with_the_collector_partition_key(aws):
    s3, k = aws
    a = [env(i, "FG1") for i in range(60)] + [env(i, "FG2") for i in range(60)]
    b = [envelope.build(b"no device id here", "faz-test", "127.0.0.1", None)[1] + b"\n"]
    sim.put_object(s3, BUCKET, a, T0)
    sim.put_object(s3, BUCKET, b, T1)
    rep = replay(s3, k, BUCKET, STREAM, T0, T1, execute=True)
    assert rep.ok and rep.events == rep.events_sent == 121
    got = stream_lines(k)
    assert sorted(ln for _, ln in got) == sorted(x.rstrip(b"\n") for x in a + b)          # identical bytes, so identical event_id
    assert {key for key, _ in got} == {"FG1", "FG2", "faz-test"}
    for dev in ("FG1", "FG2"):                                                               # order kept per device
        seqs = [int(json.loads(ln)["raw"].split("seq=")[1].split(" ")[0]) for key, ln in got if key == dev]
        assert seqs == list(range(60))


def test_rerun_with_state_skips_sent_objects_and_only_sends_new_ones(aws, tmp_path):
    s3, k = aws
    sim.put_object(s3, BUCKET, [env(i) for i in range(10)], T0)
    st = str(tmp_path / "replay.state")
    assert replay(s3, k, BUCKET, STREAM, T0, T1, execute=True, state=State(st)).events_sent == 10
    sim.put_object(s3, BUCKET, [env(i) for i in range(10, 15)], T1)
    rep = replay(s3, k, BUCKET, STREAM, T0, T1, execute=True, state=State(st))
    assert (rep.objects, rep.objects_skipped_already_sent, rep.events_sent) == (2, 1, 5)
    assert len(stream_lines(k)) == 15


def test_corrupt_and_malformed_lines_are_reported_and_never_sent(aws, tmp_path):
    s3, k = aws
    good = [env(i) for i in range(5)]
    bad = json.loads(env(99))
    bad["raw"] = "tampered"
    key = sim.key_for(T0)
    s3.put_object(Bucket=BUCKET, Key=key, Body=gzip.compress(b"".join(good) + json.dumps(bad).encode() + b"\n" + b"{not json\n"))
    st = State(str(tmp_path / "s"))
    rep = replay(s3, k, BUCKET, STREAM, T0, T1, execute=True, state=st)
    assert (rep.events_sent, rep.hash_mismatches, rep.unreadable_lines, rep.ok) == (5, 1, 1, False)
    assert len(rep.problems) == 2 and key not in st.done           # reported again on the next run
    assert all(b"tampered" not in ln for _, ln in stream_lines(k))


class Flaky:
    """Rejects the first `n` calls entirely, then one record per call `m` times, then accepts."""

    def __init__(self, n=0, m=0):
        self.n, self.m, self.accepted = n, m, []

    def put_records(self, StreamName, Records):
        if self.n > 0:
            self.n -= 1
            raise ConnectionError("simulated")
        out = []
        for i, r in enumerate(Records):
            if i == 0 and self.m > 0:
                self.m -= 1
                out.append({"ErrorCode": "ProvisionedThroughputExceededException"})
            else:
                self.accepted.append(r)
                out.append({"SequenceNumber": "1"})
        return {"Records": out}


def test_throttling_and_outage_are_retried_without_loss_or_double_sending(aws):
    s3, _ = aws
    sim.put_object(s3, BUCKET, [env(i, f"FG{i % 7}") for i in range(70)], T0)
    k = Flaky(n=2, m=3)
    rep = replay(s3, k, BUCKET, STREAM, T0, T1, execute=True, sleep=lambda s: None)
    assert rep.ok and rep.events_sent == 70 and rep.retried_records > 0
    assert sum(len(r["Data"].splitlines()) for r in k.accepted) == 70


def test_persistent_failure_stops_with_an_error_and_leaves_the_object_unmarked(aws, tmp_path):
    s3, _ = aws
    sim.put_object(s3, BUCKET, [env(i) for i in range(10)], T0)
    st = State(str(tmp_path / "s"))
    rep = replay(s3, Flaky(n=99), BUCKET, STREAM, T0, T1, execute=True, state=st, attempts=3, sleep=lambda s: None)
    assert not rep.ok and "not accepted after 3 attempts" in rep.failed and rep.events_sent == 0 and not st.done


def test_large_objects_are_split_within_kinesis_limits_and_rate_is_limited(aws):
    s3, _ = aws
    lines = [envelope.build(b"x" * 3000 + b" seq=%d" % i, "faz-test", "127.0.0.1", "FG1")[1] + b"\n" for i in range(400)]
    sim.put_object(s3, BUCKET, lines, T0)
    k, slept, now = Flaky(), [], [0.0]
    rep = replay(s3, k, BUCKET, STREAM, T0, T1, execute=True, rate_bytes=100_000, sleep=slept.append, clock=lambda: now[0])
    assert rep.events_sent == 400 and len(k.accepted) > 1
    assert all(len(r["Data"]) <= rp.MAX_RECORD_BYTES for r in k.accepted)
    assert slept and max(slept) >= rep.bytes_sent / 100_000 * 0.9          # it waited for the configured rate


def test_command_line_defaults_to_dry_run_and_rejects_bad_arguments(aws, capsys):
    s3, k = aws
    sim.put_object(s3, BUCKET, [env(i) for i in range(3)], T0)
    args = ["--bucket", BUCKET, "--stream", STREAM, "--start", "2027-01-05T10:00Z", "--end", "2027-01-05T11:59Z"]
    assert main(args) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["events"] == 3 and "DRY RUN" in out.err and stream_lines(k) == []
    assert main(args + ["--execute", "--rate-mib", "0"]) == 0 and len(stream_lines(k)) == 3
    assert main(["--bucket", BUCKET, "--stream", STREAM, "--start", "2027-01-05T12:00Z", "--end", "2027-01-05T11:00Z"]) == 2
    assert main(["--bucket", BUCKET]) == 2
