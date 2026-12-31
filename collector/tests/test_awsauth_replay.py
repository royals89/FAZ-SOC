import json
from datetime import datetime, timedelta, timezone

from helpers import FakeKinesis, pub_cfg, run, write_events
from soc_collector import awsauth, replay
from soc_collector.publisher import Publisher
from soc_collector.spool import list_segments, read_checkpoint


def _creds(path, key, minutes):
    exp = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    path.write_text(json.dumps({"AccessKeyId": key, "SecretAccessKey": "s", "SessionToken": "t", "Expiration": exp}))


def test_file_credentials_are_used_and_refreshed_before_expiry(tmp_path):
    f = tmp_path / "creds.json"
    _creds(f, "AKIDFIRST", minutes=1)          # inside botocore's mandatory refresh window -> re-read on next use
    s = awsauth.session(str(f))
    _creds(f, "AKIDSECOND", minutes=60)
    assert s.get_credentials().get_frozen_credentials().access_key == "AKIDSECOND"
    _creds(f, "AKIDTHIRD", minutes=60)         # not near expiry: no needless re-read
    assert s.get_credentials().get_frozen_credentials().access_key == "AKIDSECOND"


def test_rewind_replays_retained_segments(tmp_path, capsys):
    raws = [b"devid=FG1 n=%d" % i for i in range(300)]
    run(write_events(tmp_path, raws, segment_max_bytes=4000))
    k = FakeKinesis()
    pub = Publisher(pub_cfg(tmp_path, spool=__import__("helpers").spool_cfg(tmp_path, retain_published_bytes=1 << 30)),
                    k, sleep=lambda s: None)
    while pub.run_once():
        pass
    pub.reader.close()
    assert len(k.raws()) == 300
    first = list_segments(tmp_path)[0][0]
    assert replay.main(["--dir", str(tmp_path), "rewind", "--seq", str(first)]) == 0
    assert read_checkpoint(tmp_path).seq == first
    pub2 = Publisher(pub_cfg(tmp_path), k, sleep=lambda s: None)
    while pub2.run_once():
        pass
    pub2.reader.close()
    envs = k.envelopes()
    assert len(envs) == 600 and len({e["event_id"] for e in envs}) == 300   # replayed with identical IDs
    assert replay.main(["--dir", str(tmp_path), "rewind", "--seq", "999999"]) == 2
    assert replay.main(["--dir", str(tmp_path), "status"]) == 0
    assert '"checkpoint"' in capsys.readouterr().out


def test_rewind_refuses_while_publisher_is_running(tmp_path):
    import pytest
    run(write_events(tmp_path, [b"devid=FG1 a=1"]))
    pub = Publisher(pub_cfg(tmp_path), FakeKinesis(), sleep=lambda s: None)
    seq = list_segments(tmp_path)[0][0]
    with pytest.raises(RuntimeError):
        replay.main(["--dir", str(tmp_path), "rewind", "--seq", str(seq)])
    pub.reader.close()


def test_salvage_recovers_records_after_a_corrupt_region(tmp_path):
    from soc_collector.spool import MAGIC, encode_record
    good = [b"record-%d" % i for i in range(10)]
    blob = MAGIC + b"".join(encode_record(g) for g in good[:4]) + b"\x00\x00\x00\x09garbage!!" \
        + b"".join(encode_record(g) for g in good[4:])
    f = tmp_path / "seg.wal"
    f.write_bytes(blob)
    recs, skipped = replay.salvage_records(f)
    assert recs == good and skipped == 13
