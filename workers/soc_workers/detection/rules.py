"""Detection rule files: loading and strict validation.

One YAML file per rule in detection-rules/. Reference lists (one value per line)
live in detection-rules/lists/. See docs/milestone-5/Detection_Rules.md.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable

import yaml

from .conditions import RuleError, compile_match

SEVERITIES = ("informational", "low", "medium", "high", "critical")
CONFIDENCES = ("low", "medium", "high")
TYPES = ("single", "threshold", "distinct", "sum", "sequence")
CATEGORIES = (
    "vpn_authentication", "login_after_failures", "distributed_login_failures", "port_scan", "inbound_attempts",
    "denied_traffic_volume", "ips", "malware", "suspicious_outbound", "admin_login", "config_change",
    "traffic_anomaly", "blocked_destination", "command_and_control",
)
REQUIRED = ("id", "name", "description", "category", "severity", "confidence", "type", "match", "group_by",
            "window_seconds", "enabled", "version", "author", "created", "modified", "validation", "tests")
OPTIONAL = ("threshold", "distinct_field", "sum_field", "then", "suppress_seconds", "references", "title")
_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
_FIELD = re.compile(r"^[A-Za-z_@][\w@]*(\.[\w#-]+)*$")
MAX_WINDOW = 3600


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    description: str
    category: str
    severity: str
    confidence: str
    type: str
    group_by: tuple[str, ...]
    window: float
    threshold: float
    suppress: float
    enabled: bool
    version: int
    distinct_field: str | None
    sum_field: str | None
    title: str | None
    matches: Callable[[dict], bool] = field(compare=False, repr=False)
    then: Callable[[dict], bool] | None = field(compare=False, repr=False)
    definition: dict = field(compare=False, repr=False)
    sha256: str = ""
    tests: tuple = field(default=(), compare=False, repr=False)


def load_lists(directory: Path) -> dict[str, frozenset[str]]:
    out: dict[str, frozenset[str]] = {}
    if directory.is_dir():
        for f in sorted(directory.glob("*.txt")):
            vals = [ln.strip().lower() for ln in f.read_text().splitlines()]
            out[f.stem] = frozenset(v for v in vals if v and not v.startswith("#"))
    return out


def _date(v: Any, name: str) -> str:
    if isinstance(v, date):
        return v.isoformat()
    try:
        return date.fromisoformat(str(v)).isoformat()
    except ValueError as e:
        raise RuleError(f"{name} must be a date (YYYY-MM-DD)") from e


def _canonical(d: dict) -> dict:
    return json.loads(json.dumps(d, default=str, sort_keys=True))


def build_rule(d: dict, lists: dict[str, frozenset[str]]) -> Rule:
    if not isinstance(d, dict):
        raise RuleError("a rule file must contain one mapping")
    missing = [k for k in REQUIRED if k not in d]
    unknown = sorted(set(d) - set(REQUIRED) - set(OPTIONAL))
    if missing:
        raise RuleError(f"missing: {', '.join(missing)}")
    if unknown:
        raise RuleError(f"unknown keys: {', '.join(unknown)}")
    rid = d["id"]
    if not isinstance(rid, str) or not _ID.match(rid) or len(rid) > 100:
        raise RuleError("id must look like 'area.rule_name' (lowercase, digits, underscores)")
    for k in ("name", "description", "author", "validation"):
        if not isinstance(d[k], str) or not d[k].strip():
            raise RuleError(f"{k} must be a non-empty string")
    if d["category"] not in CATEGORIES:
        raise RuleError(f"category must be one of {', '.join(CATEGORIES)}")
    if d["severity"] not in SEVERITIES:
        raise RuleError(f"severity must be one of {', '.join(SEVERITIES)}")
    if d["confidence"] not in CONFIDENCES:
        raise RuleError(f"confidence must be one of {', '.join(CONFIDENCES)}")
    rtype = d["type"]
    if rtype not in TYPES:
        raise RuleError(f"type must be one of {', '.join(TYPES)}")
    if not isinstance(d["enabled"], bool):
        raise RuleError("enabled must be true or false")
    if not isinstance(d["version"], int) or isinstance(d["version"], bool) or d["version"] < 1:
        raise RuleError("version must be a positive integer")
    _date(d["created"], "created")
    _date(d["modified"], "modified")
    group_by = d["group_by"]
    if not isinstance(group_by, list) or not group_by or not all(isinstance(g, str) and _FIELD.match(g) for g in group_by):
        raise RuleError("group_by must be a non-empty list of field names (correlation keys)")
    window = d["window_seconds"]
    if not isinstance(window, (int, float)) or isinstance(window, bool) or not 0 < window <= MAX_WINDOW:
        raise RuleError(f"window_seconds must be between 1 and {MAX_WINDOW}")
    suppress = d.get("suppress_seconds", window)
    if not isinstance(suppress, (int, float)) or isinstance(suppress, bool) or not 0 <= suppress <= 86_400:
        raise RuleError("suppress_seconds must be between 0 and 86400")
    threshold = d.get("threshold")
    if rtype == "single":
        if threshold is not None:
            raise RuleError("a single rule has no threshold")
        threshold = 1
    elif not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or threshold < 1:
        raise RuleError("threshold must be a number >= 1")
    for key, needed_by in (("distinct_field", "distinct"), ("sum_field", "sum"), ("then", "sequence")):
        if (key in d) != (rtype == needed_by):
            raise RuleError(f"{key} is required for, and only allowed on, a {needed_by} rule")
    for key in ("distinct_field", "sum_field"):
        if key in d and not (isinstance(d[key], str) and _FIELD.match(d[key])):
            raise RuleError(f"{key} must be a field name")
    matches = compile_match(d["match"], lists)
    then = compile_match(d["then"], lists) if rtype == "sequence" else None
    tests = d["tests"]
    if not isinstance(tests, list) or not tests:
        raise RuleError("tests are required")
    expects = []
    for t in tests:
        if not isinstance(t, dict) or set(t) != {"name", "events", "expect_detections"} or not isinstance(t["events"], list):
            raise RuleError("each test needs name, events and expect_detections")
        if not isinstance(t["expect_detections"], int) or t["expect_detections"] < 0:
            raise RuleError("expect_detections must be a non-negative integer")
        expects.append(t["expect_detections"])
    if not any(e > 0 for e in expects) or 0 not in expects:
        raise RuleError("tests must include at least one case that fires and one that does not")
    # The hash covers what changes behaviour or meaning, not the test cases.
    behaviour = _canonical({k: v for k, v in d.items() if k not in ("tests", "enabled")})
    sha = hashlib.sha256(json.dumps(behaviour, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return Rule(id=rid, name=d["name"].strip(), description=d["description"].strip(), category=d["category"],
                severity=d["severity"], confidence=d["confidence"], type=rtype, group_by=tuple(group_by),
                window=float(window), threshold=float(threshold), suppress=float(suppress), enabled=d["enabled"],
                version=d["version"], distinct_field=d.get("distinct_field"), sum_field=d.get("sum_field"),
                title=d.get("title"), matches=matches, then=then, definition=behaviour, sha256=sha, tests=tuple(tests))


def load_rules(directory: str | Path) -> list[Rule]:
    """Load every rule file. Any invalid file is an error: a broken rule must never be skipped silently."""
    directory = Path(directory)
    files = sorted(directory.glob("*.yaml"))
    if not files:
        raise RuleError(f"no rule files in {directory}")
    lists = load_lists(directory / "lists")
    rules, seen = [], {}
    for f in files:
        try:
            rule = build_rule(yaml.safe_load(f.read_text()), lists)
        except (RuleError, yaml.YAMLError) as e:
            raise RuleError(f"{f.name}: {e}") from e
        if rule.id in seen:
            raise RuleError(f"{f.name}: duplicate rule id {rule.id} (also in {seen[rule.id]})")
        seen[rule.id] = f.name
        rules.append(rule)
    return rules
