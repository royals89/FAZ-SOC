import gzip
import hashlib
import json
from datetime import datetime, timezone

import boto3
import pytest
from moto import mock_aws

import sim
from soc_collector import envelope
from soc_pipeline import archive
from soc_pipeline.verify import main as verify_main
from soc_pipeline.verify import verify

BUCKET = "test-raw-archive"
T0 = datetime(2027, 1, 5, 10, 30, tzinfo=timezone.utc)
T1 = datetime(2027, 1, 5, 11, 15, tzinfo=timezone.utc)


@pytest.fixture
def s3(monkeypatch):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-south-1")
    with mock_aws():
        c = boto3.client("s3", region_name="ap-south-1")
        c.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
        yield c


def env(raw: bytes, devid="FG1", faz="faz-test"):
    # One NDJSON line with its terminator, as the publisher writes it into a Kinesis record.
    return envelope.build(raw, faz, "127.0.0.1", devid)[1] + b"\n"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def test_hour_prefixes_cover_window_and_cross_midnight():
    p = archive.hour_prefixes("raw/x/", datetime(2026, 12, 31, 22, 59, tzinfo=timezone.utc),
                              datetime(2027, 1, 1, 1, 0, tzinfo=timezone.utc))
    assert p == ["raw/x/year=2026/month=12/day=31/hour=22/", "raw/x/year=2026/month=12/day=31/hour=23/",
                 "raw/x/year=2027/month=01/day=01/hour=00/", "raw/x/year=2027/month=01/day=01/hour=01/"]
    with pytest.raises(ValueError):
        archive.hour_prefixes("raw/", datetime(2027, 1, 1), datetime(2027, 1, 2))          # naive
    with pytest.raises(ValueError):
        archive.hour_prefixes("raw/", T1, T0)


def test_clean_archive_reports_counts_and_passes(s3):
    raws = [b"devid=FG%d n=%d" % (i % 3, i) for i in range(500)]
    sim.put_object(s3, BUCKET, [env(r, devid="FG%d" % (i % 3)) for i, r in enumerate(raws[:300])], T0)
    sim.put_object(s3, BUCKET, [env(r, devid="FG%d" % (i % 3)) for i, r in enumerate(raws[300:])], T1)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1, expected_sha256=[sha(r) for r in raws])
    assert rep.ok
    assert (rep.objects, rep.events, rep.unique_event_ids, rep.duplicate_events) == (2, 500, 500, 0)
    assert (rep.expected, rep.expected_found, rep.expected_missing) == (500, 500, 0)
    assert rep.events_by_faz == {"faz-test": 500} and rep.devices == 3
    assert rep.first_recv_ts <= rep.last_recv_ts and rep.compressed_bytes > 0


def test_window_excludes_other_hours(s3):
    sim.put_object(s3, BUCKET, [env(b"devid=FG1 early")], datetime(2027, 1, 5, 8, 0, tzinfo=timezone.utc))
    sim.put_object(s3, BUCKET, [env(b"devid=FG1 inside")], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert rep.events == 1


def test_missing_expected_events_fail_the_check(s3):
    raws = [b"devid=FG1 n=%d" % i for i in range(100)]
    sim.put_object(s3, BUCKET, [env(r) for r in raws[:90]], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1, expected_sha256=[sha(r) for r in raws])
    assert not rep.ok and rep.expected_missing == 10 and rep.expected_found == 90
    assert set(rep.missing_sample) == {sha(r) for r in raws[90:]}


def test_expected_counts_are_a_multiset(s3):
    """Two identical log lines are two events; finding one of them is not enough."""
    line = b"devid=FG1 identical"
    sim.put_object(s3, BUCKET, [env(line)], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1, expected_sha256=[sha(line), sha(line)])
    assert rep.expected_missing == 1 and not rep.ok
    sim.put_object(s3, BUCKET, [env(line)], T0)                 # second event, different event_id
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1, expected_sha256=[sha(line), sha(line)])
    assert rep.expected_missing == 0 and rep.ok and rep.duplicate_events == 0


def test_duplicates_are_counted_once_and_do_not_fail(s3):
    lines = [env(b"devid=FG1 n=%d" % i) for i in range(50)]
    sim.put_object(s3, BUCKET, lines, T0)
    sim.put_object(s3, BUCKET, lines[:20], T1)                  # redelivery of the same envelopes
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert rep.ok and rep.events == 70 and rep.unique_event_ids == 50 and rep.duplicate_events == 20


def test_same_event_id_with_different_content_is_flagged(s3):
    a = json.loads(env(b"devid=FG1 original"))
    b = json.loads(env(b"devid=FG1 different"))
    b["event_id"] = a["event_id"]
    sim.put_object(s3, BUCKET, [json.dumps(a).encode() + b"\n", json.dumps(b).encode() + b"\n"], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert not rep.ok and rep.conflicting_event_ids == 1


def test_tampered_content_is_detected_by_hash(s3):
    e = json.loads(env(b"devid=FG1 action=deny"))
    e["raw"] = "devid=FG1 action=accept"
    sim.put_object(s3, BUCKET, [json.dumps(e).encode() + b"\n", env(b"devid=FG1 fine")], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert not rep.ok and rep.hash_mismatches == 1 and rep.unique_event_ids == 1
    assert "raw_sha256 does not match" in rep.problems[0]


def test_malformed_lines_and_missing_fields_are_reported_not_skipped(s3):
    sim.put_object(s3, BUCKET, [env(b"devid=FG1 ok"), b"{not json}\n", b"[1,2]\n", b'{"event_id":"x"}\n'], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert not rep.ok and rep.malformed_lines == 2 and rep.missing_fields == 1 and rep.unique_event_ids == 1


def test_truncated_gzip_object_is_reported_and_earlier_lines_still_counted(s3):
    import random
    rnd = random.Random(7)
    lines = [env(("devid=FG1 n=%d pad=%s" % (i, "".join(rnd.choices("abcdefghijklmnop0123456789", k=300)))).encode())
             for i in range(2000)]
    blob = gzip.compress(b"".join(lines))
    s3.put_object(Bucket=BUCKET, Key=sim.key_for(T0), Body=blob[: len(blob) // 2])
    s3.put_object(Bucket=BUCKET, Key=sim.key_for(T0), Body=b"this is not gzip")
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert not rep.ok and rep.unreadable_objects == 2
    assert 0 < rep.unique_event_ids < 2000


def test_firehose_error_objects_fail_the_check(s3):
    sim.put_object(s3, BUCKET, [env(b"devid=FG1 ok")], T0)
    s3.put_object(Bucket=BUCKET, Key="errors/raw/processing-failed/year=2027/month=01/day=05/hour=10/x", Body=b"x")
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1)
    assert not rep.ok and rep.error_prefix_objects == 1


def test_non_utf8_events_round_trip(s3):
    raw = b"\xff\xfe binary \x00 payload"
    sim.put_object(s3, BUCKET, [env(raw, devid=None)], T0)
    rep = verify(s3, BUCKET, sim.PREFIX_ROOT, T0, T1, expected_sha256=[sha(raw)])
    assert rep.ok and rep.expected_found == 1
    obj = next(archive.list_objects(s3, BUCKET, sim.PREFIX_ROOT))
    line = next(archive.read_object(s3, BUCKET, obj.key))
    assert archive.raw_bytes(line.event) == raw


def test_cli_exit_codes_and_report_file(s3, tmp_path, capsys):
    raws = [b"devid=FG1 n=%d" % i for i in range(10)]
    sim.put_object(s3, BUCKET, [env(r) for r in raws], T0)
    manifest = tmp_path / "m.txt"
    manifest.write_text("".join(sha(r) + "\n" for r in raws))
    out = tmp_path / "r.json"
    args = ["--bucket", BUCKET, "--start", "2027-01-05T10:00Z", "--end", "2027-01-05T11:00Z"]
    assert verify_main(args + ["--expected-sha256", str(manifest), "--json", str(out)]) == 0
    assert json.loads(out.read_text())["ok"] is True
    manifest.write_text(sha(b"never sent") + "\n")
    assert verify_main(args + ["--expected-sha256", str(manifest)]) == 1
    assert verify_main(["--bucket", BUCKET, "--start", "garbage", "--end", "2027-01-05T11:00Z"]) == 2
    capsys.readouterr()
