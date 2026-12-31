"""Deterministic detection engine.

Pure in-memory evaluation: `Engine.process(event)` returns the detections that
event completes. No I/O, no clock: time is the event's own timestamp, so a
replay of the same events in the same order gives the same detections.

Memory is bounded: per rule at most `max_keys` correlation keys (least recently
used are dropped) and per key at most `max_entries` events. Every drop is
counted in `Engine.stats`; nothing is discarded silently.
"""

from __future__ import annotations

import bisect
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass, field

from ..normalize import summary
from .conditions import get_field
from .rules import Rule

MAX_EVENT_REFS = 50
MAX_SAMPLE_VALUES = 25


@dataclass
class Detection:
    rule: Rule
    correlation: dict
    correlation_key: str
    dedup_key: str
    matched_at: float
    first_event_at: float
    last_event_at: float
    event_count: int
    events: list[dict]              # references: event_id, ts, device_id, summary
    evidence: dict
    devices: list[str] = field(default_factory=list)


class _KeyState:
    __slots__ = ("entries", "suppress_until", "total", "last_ts")

    def __init__(self) -> None:
        self.entries: list[tuple] = []      # (ts, event_id, device_id, value, summary), sorted by ts
        self.suppress_until = float("-inf")
        self.total = 0.0
        self.last_ts = float("-inf")


class _RuleState:
    def __init__(self, rule: Rule, max_keys: int, max_entries: int) -> None:
        self.rule = rule
        self.keys: OrderedDict[tuple, _KeyState] = OrderedDict()
        self.max_keys = max_keys
        # A threshold rule only needs `threshold` entries to decide, so it can hold fewer.
        self.max_entries = max(int(rule.threshold) * 2, 64) if rule.type == "threshold" else max_entries


def correlation_key(rule_id: str, values: tuple) -> str:
    digest = hashlib.sha256(json.dumps(values, default=str, separators=(",", ":")).encode()).hexdigest()[:32]
    return f"{rule_id}|{digest}"


class Engine:
    def __init__(self, rules: list[Rule], *, max_keys: int = 100_000, max_entries: int = 10_000) -> None:
        self._states = {r.id: _RuleState(r, max_keys, max_entries) for r in rules}
        self.enabled = {r.id for r in rules if r.enabled}
        self.stats = {"events": 0, "matched": 0, "detections": 0, "suppressed": 0, "late_events": 0,
                      "keys_evicted": 0, "entries_evicted": 0, "missing_group_field": 0}

    @property
    def rules(self) -> list[Rule]:
        return [s.rule for s in self._states.values()]

    def set_enabled(self, rule_ids: set[str]) -> None:
        """Apply the enabled set from the database. State of a disabled rule is dropped."""
        for rid in self.enabled - rule_ids:
            if rid in self._states:
                self._states[rid].keys.clear()
        self.enabled = set(rule_ids) & set(self._states)

    def tracked_keys(self) -> int:
        return sum(len(s.keys) for s in self._states.values())

    def process(self, event: dict) -> list[Detection]:
        self.stats["events"] += 1
        out: list[Detection] = []
        for rid in sorted(self.enabled):
            st = self._states[rid]
            rule = st.rule
            first = rule.matches(event)
            second = rule.then(event) if rule.then is not None else False
            if not first and not second:
                continue
            values = tuple(get_field(event, f) for f in rule.group_by)
            if any(v is None for v in values):
                self.stats["missing_group_field"] += 1
                continue
            self.stats["matched"] += 1
            d = self._apply(st, values, event, first, second)
            if d is not None:
                out.append(d)
                self.stats["detections"] += 1
        return out

    def sweep(self, now_ts: float) -> int:
        """Drop keys with nothing left inside their window. Call periodically with the newest event time."""
        dropped = 0
        for st in self._states.values():
            horizon = now_ts - st.rule.window
            for key in [k for k, ks in st.keys.items() if ks.last_ts < horizon and ks.suppress_until < now_ts]:
                del st.keys[key]
                dropped += 1
        return dropped

    # ------------------------------------------------------------------------------------------
    def _apply(self, st: _RuleState, values: tuple, event: dict, first: bool, second: bool) -> Detection | None:
        rule, ts = st.rule, float(event["ts"])
        ks = st.keys.get(values)
        if ks is None:
            ks = st.keys[values] = _KeyState()
            if len(st.keys) > st.max_keys:
                st.keys.popitem(last=False)
                self.stats["keys_evicted"] += 1
        else:
            st.keys.move_to_end(values)

        newest = max(ks.last_ts, ts)
        if ts < newest - rule.window:
            self.stats["late_events"] += 1       # older than the current window: cannot contribute
            return None
        ks.last_ts = newest
        horizon = newest - rule.window
        if ks.entries and ks.entries[0][0] < horizon:
            cut = bisect.bisect_left(ks.entries, (horizon,))
            if rule.type == "sum":
                ks.total -= sum(e[3] for e in ks.entries[:cut])
            del ks.entries[:cut]

        value = None
        if rule.type == "distinct":
            value = get_field(event, rule.distinct_field)
            if value is None:
                return None
        elif rule.type == "sum":
            raw = get_field(event, rule.sum_field)
            if not isinstance(raw, (int, float)) or isinstance(raw, bool) or raw < 0:
                return None
            value = float(raw)

        entry = (ts, event["event_id"], event.get("device_id"), value, summary(event))
        if rule.type == "sequence":
            if second and len(ks.entries) >= rule.threshold:
                return self._fire(st, ks, values, ts, extra_entry=entry)
            if first:
                self._add(st, ks, entry)
            return None

        self._add(st, ks, entry)
        if rule.type == "sum":
            ks.total += value
            observed = ks.total
        elif rule.type == "distinct":
            observed = len({e[3] for e in ks.entries})
        else:
            observed = len(ks.entries)
        if observed < rule.threshold:
            return None
        return self._fire(st, ks, values, ts, observed=observed)

    def _add(self, st: _RuleState, ks: _KeyState, entry: tuple) -> None:
        if not ks.entries or entry[0] >= ks.entries[-1][0]:
            ks.entries.append(entry)
        else:
            bisect.insort(ks.entries, entry, key=lambda e: e[0])
        if len(ks.entries) > st.max_entries:
            dropped = ks.entries.pop(0)
            if st.rule.type == "sum":
                ks.total -= dropped[3]
            self.stats["entries_evicted"] += 1

    def _fire(self, st: _RuleState, ks: _KeyState, values: tuple, ts: float, *, observed=None,
              extra_entry: tuple | None = None) -> Detection | None:
        rule = st.rule
        if ts < ks.suppress_until:
            self.stats["suppressed"] += 1
            return None
        entries = ks.entries + ([extra_entry] if extra_entry else [])
        evidence: dict = {"rule_type": rule.type, "window_seconds": rule.window, "threshold": rule.threshold}
        if rule.type == "distinct":
            distinct = sorted({e[3] for e in entries}, key=str)
            evidence.update(distinct_field=rule.distinct_field, distinct_count=len(distinct),
                            distinct_values_sample=distinct[:MAX_SAMPLE_VALUES])
        elif rule.type == "sum":
            evidence.update(sum_field=rule.sum_field, observed_sum=observed)
        elif rule.type == "sequence":
            evidence.update(preceding_events=len(ks.entries), completing_event_id=extra_entry[1])
        else:
            evidence.update(observed_count=len(entries))
        tail = entries[-MAX_EVENT_REFS:]
        refs = [{"event_id": e[1], "ts": e[0], "device_id": e[2], "summary": e[4]} for e in tail]
        devices = sorted({e[2] for e in entries if e[2]})
        ckey = correlation_key(rule.id, values)
        det = Detection(
            rule=rule, correlation=dict(zip(rule.group_by, values)), correlation_key=ckey,
            dedup_key=f"{ckey}|{entries[-1][1]}", matched_at=ts, first_event_at=entries[0][0],
            last_event_at=entries[-1][0], event_count=len(entries), events=refs, evidence=evidence, devices=devices)
        # Start counting again after a detection; repeat detections for this key wait out the suppression window.
        ks.entries = []
        ks.total = 0.0
        ks.suppress_until = ts + rule.suppress
        return det
