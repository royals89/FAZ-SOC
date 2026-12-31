"""Run the test cases embedded in each rule file through the real parser and engine.

    python -m soc_workers.detection.selftest detection-rules

Test events are SYNTHETIC lines written by the rule author. They prove the rule
logic, not that real FortiAnalyzer logs look like this.
"""

from __future__ import annotations

import dataclasses
import sys

from ..normalize import iso, to_event
from .engine import Engine
from .rules import Rule, RuleError, load_rules

BASE_TS = 1_800_000_000.0     # fixed synthetic clock


def expand(events: list[dict]) -> list[dict]:
    out = []
    for n, spec in enumerate(events):
        if not isinstance(spec, dict) or "raw" not in spec or set(spec) - {"at", "raw", "every", "count"}:
            raise RuleError(f"test event {n}: use at/raw and optionally every/count")
        for i in range(int(spec.get("count", 1))):
            at = float(spec.get("at", 0)) + i * float(spec.get("every", 0))
            out.append((at, spec["raw"].replace("{i}", str(i))))
    out.sort(key=lambda x: x[0])
    return [to_event({"event_id": f"TEST{n:022d}", "recv_ts": iso(BASE_TS + at), "faz_id": "faz-test", "raw": raw})
            for n, (at, raw) in enumerate(out)]


def run_rule_tests(rule: Rule) -> list[str]:
    failures = []
    for t in rule.tests:
        engine = Engine([dataclasses.replace(rule, enabled=True)])
        got = sum(len(engine.process(ev)) for ev in expand(t["events"]))
        if got != t["expect_detections"]:
            failures.append(f"{rule.id}: test '{t['name']}' expected {t['expect_detections']} detection(s), got {got}")
    return failures


def main(argv: list[str]) -> int:
    directory = argv[1] if len(argv) > 1 else "detection-rules"
    try:
        rules = load_rules(directory)
    except RuleError as e:
        print(f"INVALID: {e}")
        return 1
    failures = [f for r in rules for f in run_rule_tests(r)]
    for r in rules:
        print(f"{'enabled ' if r.enabled else 'disabled'}  {r.severity:<13} {r.type:<9} {r.id}  ({len(r.tests)} tests)")
    for f in failures:
        print("FAIL:", f)
    print(f"{len(rules)} rules, {sum(len(r.tests) for r in rules)} test cases, {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
