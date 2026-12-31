import hashlib
import json

from soc_collector import envelope


def test_raw_is_preserved_exactly_utf8():
    raw = 'devid="FG1" msg="tab\there \\"q\\" unicode \u00e9\u4e2d \x00nul"'.encode("utf-8")
    key, line = envelope.build(raw, "faz-a", "10.0.0.1", "FG1")
    env = json.loads(line)
    assert key == "FG1" and b"\n" not in line
    assert envelope.raw_bytes(env) == raw
    assert env["raw_sha256"] == hashlib.sha256(raw).hexdigest()
    assert env["faz_id"] == "faz-a" and env["peer_ip"] == "10.0.0.1" and env["v"] == 1


def test_non_utf8_bytes_are_preserved_via_base64():
    raw = b"devid=FG1 msg=\xff\xfe\x80binary"
    _, line = envelope.build(raw, "faz-a", "10.0.0.1", "FG1")
    env = json.loads(line)
    assert "raw" not in env and envelope.raw_bytes(env) == raw
    assert env["raw_sha256"] == hashlib.sha256(raw).hexdigest()


def test_partition_key_falls_back_to_faz_id():
    key, line = envelope.build(b"no device", "faz-b", "10.0.0.2", None)
    assert key == "faz-b" and "devid" not in json.loads(line)


def test_event_ids_are_unique_and_time_ordered():
    ids = [envelope.new_event_id(1_700_000_000_000 + i) for i in range(2000)]
    assert len(set(ids)) == 2000 and all(len(i) == 26 for i in ids)
    assert ids == sorted(ids)
    assert len({envelope.new_event_id(1) for _ in range(5000)}) == 5000


def test_pack_unpack_round_trip():
    key, line = envelope.build(b"devid=FG9 a=1", "faz-a", "10.0.0.1", "FG9")
    assert envelope.unpack(envelope.pack(key, line)) == (key, line)
