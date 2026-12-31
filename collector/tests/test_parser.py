from fixtures import synthetic_fortigate as fx
from soc_collector.parser import extract_device_id, normalize, parse_kv


def test_traffic_fields():
    n = normalize(fx.TRAFFIC)
    assert n["parse_ok"]
    assert n["device_id"] == "FGTESTSN00000001" and n["device_name"] == "FGT-TEST-01"
    assert n["src_ip"] == "10.1.1.10" and n["dst_ip"] == "198.51.100.20"
    assert n["src_port"] == 51544 and n["dst_port"] == 443 and n["protocol"] == 6
    assert n["action"] == "close" and n["policy_id"] == 12 and n["user"] == "test.user"
    assert n["application"] == "HTTPS.BROWSER" and n["event_type"] == "traffic" and n["event_subtype"] == "forward"
    assert n["severity"] == "notice" and n["src_interface"] == "port1" and n["dst_interface"] == "port2"
    assert n["bytes_sent"] == 1200 and n["bytes_received"] == 5300
    assert n["extra"]["srccountry"] == "Reserved"  # unmapped fields are kept


def test_eventtime_nanoseconds_is_utc():
    n = normalize(fx.TRAFFIC)
    assert n["timestamp_source"] == "eventtime"
    assert n["timestamp"] == "2026-01-15T10:15:30.123456Z"


def test_date_time_with_tz_converted_to_utc():
    n = normalize(fx.DENY)
    assert n["timestamp_source"] == "date_time_tz"
    assert n["timestamp"] == "2026-01-15T04:45:31Z"  # 10:15:31 +05:30


def test_date_time_without_tz_is_flagged_not_guessed():
    n = normalize(fx.QUOTED)
    assert n["timestamp_source"] == "date_time_no_tz" and n["timestamp"] == "2026-01-15T10:19:00"


def test_quoted_values_and_escapes():
    n = normalize(fx.QUOTED)
    assert n["extra"]["cfgattr"] == 'comments[old value->a "quoted" word and a back\\slash]'
    assert n["message"] == "Edit firewall.policy 12" and n["log_description"] == "Attribute configured"


def test_admin_login_failure():
    n = normalize(fx.ADMIN_LOGIN_FAIL)
    assert n["log_id"] == "0100032002" and n["action"] == "login"
    assert n["extra"]["status"] == "failed" and n["extra"]["reason"] == "name_invalid"
    assert "vpn" not in n


def test_vpn_block():
    n = normalize(fx.SSLVPN_LOGIN_FAIL)
    assert n["vpn"]["tunnel_type"] == "ssl-web" and n["vpn"]["remote_ip"] == "203.0.113.50"
    assert n["vpn"]["reason"] == "sslvpn_login_permission_denied" and n["user"] == "jdoe"


def test_threat_block():
    n = normalize(fx.IPS)
    assert n["threat"]["attack"] == "Test.Signature.Name" and n["threat"]["severity"] == "high"
    assert n["threat"]["reference"].endswith("VID12345") and n["severity"] == "alert"


def test_syslog_header_is_kept_not_required():
    n = normalize("<189>Jan 15 10:15:30 faz-test " + fx.DENY)
    assert n["syslog_priority"] == 189 and n["syslog_header"].startswith("<189>Jan 15")
    assert n["device_id"] == "FGTESTSN00000002"


def test_invalid_typed_values_stay_in_extra():
    n = normalize('devid="X1" srcip=not-an-ip srcport=abc dstport=70')
    assert "src_ip" not in n and "src_port" not in n and n["dst_port"] == 70
    assert n["extra"]["srcip"] == "not-an-ip" and n["extra"]["srcport"] == "abc"


def test_duplicate_keys_are_all_kept():
    _, fields = parse_kv("a=1 a=2 a=3")
    assert fields == {"a": "1", "a#2": "2", "a#3": "3"}


def test_malformed_line_is_flagged_not_dropped():
    n = normalize("this is not a fortigate log line")
    assert n["parse_ok"] is False and n["syslog_header"] == "this is not a fortigate log line"


def test_all_fixture_fields_survive():
    for line in fx.ALL:
        _, fields = parse_kv(line)
        n = normalize(line)
        flat = str(n)
        for v in fields.values():
            assert v in flat or v.isdigit() or ":" in v or "-" in v or v.startswith("+")


def test_extract_device_id():
    assert extract_device_id(fx.TRAFFIC.encode()) == "FGTESTSN00000001"
    assert extract_device_id(b"devid=FG100 x=1") == "FG100"
    assert extract_device_id(b"xdevid=FG100") is None
    assert extract_device_id(b"no device here") is None
