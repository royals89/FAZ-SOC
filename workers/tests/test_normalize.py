import json

import pytest

from helpers import T0, envelope, vpn_fail
from soc_workers.normalize import BadEnvelope, decode_line, iso, summary, to_event


def test_normalized_event_has_identity_time_and_derived_fields():
    ev = to_event(envelope(vpn_fail(), at=5))
    assert ev["event_id"].startswith("01TEST") and ev["faz_id"] == "faz-test" and ev["device_id"] == "FGTESTSN00000001"
    assert ev["ts"] == T0 + 5 and ev["ts_source"] == "received"
    assert ev["message_id"] == 39426 and ev["actor_ip"] == "203.0.113.50" and ev["vpn"]["remote_ip"] == "203.0.113.50"
    assert "raw" not in ev and "peer_ip" not in ev


def test_event_time_is_used_when_it_has_a_zone_and_is_plausible():
    raw = 'date=2027-01-15 time=13:16:35 tz="+0530" logid="0000000013" type="traffic" devid="FGTESTSN00000001" srcip=10.1.1.1'
    recv = iso(1_800_000_000.0)                                   # 2027-01-15T08:00:00Z
    ev = to_event({"event_id": "A" * 26, "recv_ts": recv, "raw": raw})
    assert ev["ts_source"] == "date_time_tz" and ev["ts"] == 1_800_000_000.0 - 13 * 60 - 25


@pytest.mark.parametrize("raw, source", [
    ('date=2027-01-15 time=07:46:35 logid="0000000013" type="traffic"', "received"),                      # no zone
    ('date=2031-01-01 time=00:00:00 tz="+0000" logid="0000000013" type="traffic"', "received_clock_skew"),   # future
    ('date=2020-01-01 time=00:00:00 tz="+0000" logid="0000000013" type="traffic"', "received_clock_skew"),   # far past
])
def test_untrustworthy_event_times_fall_back_to_receive_time(raw, source):
    ev = to_event({"event_id": "A" * 26, "recv_ts": iso(1_800_000_000.0), "raw": raw})
    assert ev["ts"] == 1_800_000_000.0 and ev["ts_source"] == source


def test_message_id_only_from_a_well_formed_log_id():
    assert "message_id" not in to_event(envelope('logid="39426" type="event"'))
    assert "message_id" not in to_event(envelope('logid="01010394AB" type="event"'))
    assert to_event(envelope('srcip=10.1.1.1 type="traffic"'))["actor_ip"] == "10.1.1.1"


def test_binary_and_truncated_messages_are_kept_as_unparsed_events():
    ev = to_event({"event_id": "A" * 26, "recv_ts": iso(T0), "raw_b64": "//79", "devid": "FGTESTSN00000009", "truncated": True})
    assert ev["parse_ok"] is False and ev["device_id"] == "FGTESTSN00000009" and ev["truncated"] is True


@pytest.mark.parametrize("line", [b"not json", b"[]", b'{"event_id": "x"}', b'{"event_id": "x", "recv_ts": "t"}',
                                  b'{"event_id": 5, "recv_ts": "t", "raw": "a"}', b"\xff\xfe"])
def test_bad_envelopes_are_rejected(line):
    with pytest.raises(BadEnvelope):
        decode_line(line)


def test_bad_receive_time_is_a_bad_envelope():
    with pytest.raises(BadEnvelope):
        to_event({"event_id": "A" * 26, "recv_ts": "yesterday", "raw": "a=b"})


def test_summary_is_small_and_has_no_raw_log():
    s = summary(to_event(envelope(vpn_fail() + ' msg="' + "x" * 5000 + '"')))
    assert set(s) <= {"event_type", "event_subtype", "action", "src_ip", "dst_ip", "dst_port", "user", "log_id", "service"}
    assert len(json.dumps(s)) < 300
