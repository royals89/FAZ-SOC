"""FortiGate / FortiAnalyzer key=value log parser and normalizer.

Field names follow the FortiOS 7.6.4 Log Reference (docs/milestone-0/03, section 6).
The exact line layout FortiAnalyzer 7.6.9 forwards is UNVERIFIED, so the parser
is tolerant: any syslog header before the first key=value pair is kept as
``header`` and never required.

Rules:
* The original message is never modified here (the envelope keeps it verbatim).
* No field is discarded: anything not mapped to the normalized schema is kept
  under ``extra``.
* Values that fail type validation stay in ``extra`` as strings instead of
  being coerced or dropped.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta, timezone
from typing import Any

_KV = re.compile(r'([A-Za-z_][\w.\-]*)=(?:"((?:[^"\\]|\\.)*)"|([^\s"]*))')
_PRI = re.compile(r"^<(\d{1,3})>")
_TZ = re.compile(r"^([+-])(\d{2}):?(\d{2})$")
_UNESCAPE = re.compile(r"\\(.)")

_DEVID_BYTES = re.compile(rb'(?:^|[\s,])devid="?([A-Za-z0-9_.\-]{1,64})"?(?:[\s,]|$)')

# normalized name -> source field
_STR_FIELDS = {
    "device_id": "devid",
    "device_name": "devname",
    "vdom": "vd",
    "log_id": "logid",
    "event_type": "type",
    "event_subtype": "subtype",
    "severity": "level",
    "action": "action",
    "user": "user",
    "application": "app",
    "service": "service",
    "src_interface": "srcintf",
    "dst_interface": "dstintf",
    "log_description": "logdesc",
    "message": "msg",
}
_INT_FIELDS = {
    "src_port": "srcport",
    "dst_port": "dstport",
    "protocol": "proto",
    "policy_id": "policyid",
    "bytes_sent": "sentbyte",
    "bytes_received": "rcvdbyte",
    "session_id": "sessionid",
    "duration": "duration",
}
_IP_FIELDS = {"src_ip": "srcip", "dst_ip": "dstip"}
_VPN_FIELDS = {
    "tunnel": "vpntunnel",
    "tunnel_type": "tunneltype",
    "tunnel_id": "tunnelid",
    "remote_ip": "remip",
    "local_ip": "locip",
    "xauth_user": "xauthuser",
    "group": "group",
    "reason": "reason",
}
_THREAT_FIELDS = {
    "attack": "attack",
    "attack_id": "attackid",
    "severity": "severity",
    "reference": "ref",
    "virus": "virus",
    "virus_id": "virusid",
    "virus_category": "viruscat",
    "data_type": "dtype",
    "file_name": "filename",
    "file_hash": "filehash",
    "url": "url",
    "profile": "profile",
    "threat_score": "crscore",
    "threat_level": "crlevel",
}
_TIME_FIELDS = ("eventtime", "date", "time", "tz")


def extract_device_id(raw: bytes) -> str | None:
    """Cheap devid lookup used on the receive path to choose the partition key."""
    m = _DEVID_BYTES.search(raw)
    return m.group(1).decode("ascii") if m else None


def parse_kv(text: str) -> tuple[str, dict[str, str]]:
    """Return (header, fields). ``header`` is whatever precedes the first key=value pair."""
    fields: dict[str, str] = {}
    first = None
    for m in _KV.finditer(text):
        if first is None:
            first = m.start()
        key = m.group(1)
        val = _UNESCAPE.sub(r"\1", m.group(2)) if m.group(2) is not None else m.group(3)
        if key in fields:
            # Duplicate key: keep every occurrence, never overwrite silently.
            n = 2
            while f"{key}#{n}" in fields:
                n += 1
            key = f"{key}#{n}"
        fields[key] = val
    header = text[:first].strip() if first is not None else text.strip()
    return header, fields


def _parse_tz(value: str | None) -> timezone | None:
    if not value:
        return None
    m = _TZ.match(value.strip())
    if not m:
        return None
    delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return timezone(-delta if m.group(1) == "-" else delta)


def _event_time(fields: dict[str, str]) -> tuple[str | None, str | None]:
    """Return (ISO-8601 UTC timestamp, source). Never guesses when data is absent."""
    et = fields.get("eventtime", "")
    if et.isdigit():
        n = len(et)
        # FortiOS eventtime is an epoch value; digit count gives the unit.
        divisor = {10: 1, 13: 10**3, 16: 10**6, 19: 10**9}.get(n)
        if divisor:
            secs, frac = divmod(int(et), divisor)
            try:
                dt = datetime.fromtimestamp(secs, tz=timezone.utc)
                micros = frac * 10**6 // divisor
                return dt.replace(microsecond=micros).isoformat().replace("+00:00", "Z"), "eventtime"
            except (OverflowError, OSError, ValueError):
                pass
    d, t = fields.get("date"), fields.get("time")
    if d and t:
        try:
            naive = datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None, None
        tz = _parse_tz(fields.get("tz"))
        if tz is None:
            # No zone in the log: report the local wall-clock time as-is, flagged.
            return naive.isoformat(), "date_time_no_tz"
        return naive.replace(tzinfo=tz).astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "date_time_tz"
    return None, None


def normalize(raw: str) -> dict[str, Any]:
    """Parse one log line into the normalized schema. Pure function, no I/O."""
    header, fields = parse_kv(raw)
    out: dict[str, Any] = {"parse_ok": bool(fields)}
    used: set[str] = set()

    if header:
        out["syslog_header"] = header
        m = _PRI.match(header)
        if m:
            out["syslog_priority"] = int(m.group(1))

    ts, ts_source = _event_time(fields)
    if ts:
        out["timestamp"] = ts
        out["timestamp_source"] = ts_source
        used.update(k for k in _TIME_FIELDS if k in fields)

    for name, src in _STR_FIELDS.items():
        if src in fields:
            out[name] = fields[src]
            used.add(src)

    for name, src in _INT_FIELDS.items():
        v = fields.get(src)
        if v is not None and v.isdigit():
            out[name] = int(v)
            used.add(src)

    for name, src in _IP_FIELDS.items():
        v = fields.get(src)
        if v is not None:
            try:
                out[name] = str(ipaddress.ip_address(v))
                used.add(src)
            except ValueError:
                pass

    vpn = {name: fields[src] for name, src in _VPN_FIELDS.items() if src in fields}
    # Only report a VPN block for VPN events or when a tunnel field is present.
    if vpn and (fields.get("subtype") == "vpn" or "vpntunnel" in fields or "tunneltype" in fields):
        out["vpn"] = vpn
        used.update(src for src in _VPN_FIELDS.values() if src in fields)

    threat = {name: fields[src] for name, src in _THREAT_FIELDS.items() if src in fields}
    if threat and (fields.get("type") == "utm" or "attack" in fields or "virus" in fields):
        out["threat"] = threat
        used.update(src for src in _THREAT_FIELDS.values() if src in fields)

    extra = {k: v for k, v in fields.items() if k not in used}
    if extra:
        out["extra"] = extra
    return out
