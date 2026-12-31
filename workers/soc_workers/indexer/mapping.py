"""Index template, lifecycle policy and access roles for the event indices.

One index per UTC day: soc-events-YYYY.MM.DD. Only fields analysts search or
aggregate on are indexed; everything else the parser extracted is kept in
`extra`, stored but not indexed. Unknown fields never create new mappings.
"""

from __future__ import annotations

from datetime import datetime, timezone

INDEX_PREFIX = "soc-events-"
INDEX_PATTERN = INDEX_PREFIX + "*"
TEMPLATE_NAME = "soc-events"
ISM_POLICY_ID = "soc-events-retention"

_KW = {"type": "keyword", "ignore_above": 256}
_IP = {"type": "ip", "ignore_malformed": True}
_INT = {"type": "integer", "ignore_malformed": True}
_LONG = {"type": "long", "ignore_malformed": True}
_STORED_ONLY = {"type": "keyword", "index": False, "doc_values": False}

PROPERTIES = {
    "event_id": {"type": "keyword"},
    "@timestamp": {"type": "date"},
    "recv_ts": {"type": "date"},
    "ts_source": _KW, "faz_id": _KW, "parse_ok": {"type": "boolean"}, "truncated": {"type": "boolean"},
    "device_id": _KW, "device_name": _KW, "vdom": _KW,
    "log_id": _KW, "message_id": _INT, "event_type": _KW, "event_subtype": _KW, "severity": _KW, "action": _KW,
    "user": _KW, "application": _KW, "service": _KW, "src_interface": _KW, "dst_interface": _KW,
    "src_ip": _IP, "dst_ip": _IP, "actor_ip": _IP, "src_port": _INT, "dst_port": _INT, "protocol": _INT,
    "policy_id": _LONG, "session_id": _LONG, "duration": _LONG, "bytes_sent": _LONG, "bytes_received": _LONG,
    "log_description": _KW,
    "message": {"type": "text"},
    "vpn": {"properties": {"tunnel": _KW, "tunnel_type": _KW, "tunnel_id": _KW, "remote_ip": _IP, "local_ip": _IP,
                           "xauth_user": _KW, "group": _KW, "reason": _KW}},
    "threat": {"properties": {"attack": _KW, "attack_id": _KW, "severity": _KW, "reference": _STORED_ONLY,
                              "virus": _KW, "virus_id": _KW, "virus_category": _KW, "data_type": _KW,
                              "file_name": _KW, "file_hash": _KW, "url": {"type": "keyword", "ignore_above": 2048},
                              "profile": _KW, "threat_score": _INT, "threat_level": _KW}},
    "extra": {"type": "object", "enabled": False},     # kept in _source, not indexed
    "raw": _STORED_ONLY,                               # original message for display, not searchable
}
_TOP_LEVEL = set(PROPERTIES) - {"@timestamp", "extra", "raw", "vpn", "threat"}


def index_template(shards: int = 3, replicas: int = 1) -> dict:
    return {
        "index_patterns": [INDEX_PATTERN],
        "priority": 200,
        "template": {
            "settings": {"index": {"number_of_shards": shards, "number_of_replicas": replicas,
                                   "refresh_interval": "10s", "codec": "best_compression"}},
            "mappings": {"dynamic": False, "properties": PROPERTIES},
        },
        "_meta": {"description": "FAZ-SOC normalized FortiGate events", "managed_by": "soc_workers.indexer.setup"},
    }


def retention_policy(days: int = 7) -> dict:
    """Index State Management policy: delete each daily index `days` after it was created."""
    return {"policy": {
        "description": f"Delete SOC event indices after {days} days",
        "default_state": "hot",
        "states": [
            {"name": "hot", "actions": [], "transitions": [{"state_name": "delete", "conditions": {"min_index_age": f"{days}d"}}]},
            {"name": "delete", "actions": [{"delete": {}}], "transitions": []},
        ],
        "ism_template": [{"index_patterns": [INDEX_PATTERN], "priority": 100}],
    }}


# Fine-grained access control. UNVERIFIED on Amazon OpenSearch Service: action-group names follow the
# OpenSearch security plugin defaults and must be confirmed on the deployed version.
SECURITY_ROLES = {
    "soc_indexer": {"cluster_permissions": ["cluster_composite_ops", "indices:admin/index_template/get"],
                    "index_permissions": [{"index_patterns": [INDEX_PATTERN], "allowed_actions": ["create_index", "index"]}]},
    "soc_reader": {"cluster_permissions": ["cluster_composite_ops_ro"],
                   "index_permissions": [{"index_patterns": [INDEX_PATTERN], "allowed_actions": ["read"]}]},
}


def index_name(ts: float) -> str:
    return INDEX_PREFIX + datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y.%m.%d")


def to_doc(ev: dict, raw: str | None) -> dict:
    """Normalized event -> indexed document."""
    from ..normalize import iso
    doc = {k: ev[k] for k in _TOP_LEVEL if ev.get(k) is not None}
    doc["@timestamp"] = iso(ev["ts"])
    for block in ("vpn", "threat"):
        if ev.get(block):
            doc[block] = {k: v for k, v in ev[block].items() if k in PROPERTIES[block]["properties"]}
    if ev.get("extra"):
        doc["extra"] = ev["extra"]
    if raw is not None:
        doc["raw"] = raw
    return doc
