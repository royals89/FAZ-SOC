"""SYNTHETIC event builders for worker tests. Not real FortiAnalyzer output."""
import json

from soc_workers.normalize import iso, to_event

T0 = 1_800_000_000.0
_n = [0]


def envelope(raw: str, at: float = 0.0, **extra) -> dict:
    _n[0] += 1
    return {"v": 1, "event_id": f"01TEST{_n[0]:020d}", "recv_ts": iso(T0 + at), "faz_id": "faz-test",
            "peer_ip": "10.10.1.10", "raw": raw, **extra}


def line(raw: str, at: float = 0.0, **extra) -> bytes:
    return json.dumps(envelope(raw, at, **extra)).encode()


def event(raw: str, at: float = 0.0) -> dict:
    return to_event(envelope(raw, at))


def vpn_fail(ip="203.0.113.50", user="jdoe", dev="FGTESTSN00000001") -> str:
    return (f'logid="0101039426" type="event" subtype="vpn" devid="{dev}" remip={ip} user="{user}" '
            f'reason="sslvpn_login_permission_denied"')


def ips(severity="high", dev="FGTESTSN00000002", src="203.0.113.77", attack="Test.Signature.Name") -> str:
    return (f'logid="0419016384" type="utm" subtype="ips" devid="{dev}" severity="{severity}" srcip={src} '
            f'dstip=10.1.1.20 attack="{attack}" attackid=12345 action="dropped"')


def deny(src="203.0.113.9", dst="10.1.1.5", port=443, dev="FGTESTSN00000001") -> str:
    return (f'logid="0000000013" type="traffic" subtype="forward" devid="{dev}" srcip={src} dstip={dst} '
            f'dstport={port} action="deny"')
