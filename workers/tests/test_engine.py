import dataclasses
import random

import pytest

from conftest import RULES_DIR
from helpers import deny, event, ips, vpn_fail
from soc_workers.detection.conditions import RuleError, compile_match, get_field
from soc_workers.detection.engine import Engine
from soc_workers.detection.rules import CATEGORIES, build_rule, load_lists, load_rules
from soc_workers.detection.selftest import run_rule_tests

RULES = {r.id: r for r in load_rules(RULES_DIR)}


def engine(*ids, **kw):
    return Engine([dataclasses.replace(RULES[i], enabled=True) for i in ids], **kw)


def feed(eng, events):
    return [d for ev in events for d in eng.process(ev)]


# --- rule files ----------------------------------------------------------------------------------
def test_every_rule_file_passes_its_own_test_cases():
    failures = [f for r in RULES.values() for f in run_rule_tests(r)]
    assert failures == [] and len(RULES) == 16


def test_all_fourteen_plan_categories_have_a_rule():
    assert {r.category for r in RULES.values()} == set(CATEGORIES) and len(CATEGORIES) == 14


def test_rules_carry_the_required_metadata():
    for r in RULES.values():
        d = r.definition
        for key in ("id", "name", "description", "category", "severity", "match", "window_seconds", "group_by",
                    "version", "author", "created", "modified", "validation"):
            assert d.get(key) not in (None, "", []), (r.id, key)
        assert len(r.tests) >= 2 and len(r.sha256) == 64


def test_rules_without_a_data_source_ship_disabled():
    for rid in ("outbound.listed_destination", "c2.listed_indicator_repeated"):
        assert RULES[rid].enabled is False
    lists = load_lists(RULES_DIR / "lists")
    assert lists["c2_indicators"] == lists["suspicious_destinations"] == frozenset({"192.0.2.66"})


def base_rule(**over):
    d = {"id": "test.rule", "name": "n", "description": "d", "category": "ips", "severity": "low", "confidence": "low",
         "type": "threshold", "match": {"all": [{"field": "action", "op": "eq", "value": "deny"}]}, "group_by": ["src_ip"],
         "threshold": 2, "window_seconds": 60, "enabled": True, "version": 1, "author": "a", "created": "2026-12-31",
         "modified": "2026-12-31", "validation": "v",
         "tests": [{"name": "a", "events": [], "expect_detections": 1}, {"name": "b", "events": [], "expect_detections": 0}]}
    d.update(over)
    return {k: v for k, v in d.items() if v is not ...}


@pytest.mark.parametrize("change, message", [
    ({"id": "NoDots"}, "id must"), ({"severity": "urgent"}, "severity"), ({"category": "made_up"}, "category"),
    ({"type": "script"}, "type must"), ({"threshold": 0}, "threshold"), ({"threshold": ...}, "threshold"),
    ({"window_seconds": 0}, "window_seconds"), ({"window_seconds": 99999}, "window_seconds"),
    ({"group_by": []}, "group_by"), ({"group_by": ["a b"]}, "group_by"), ({"enabled": "yes"}, "enabled"),
    ({"version": 0}, "version"), ({"created": "yesterday"}, "created"), ({"author": ""}, "author"),
    ({"unexpected": 1}, "unknown keys"), ({"name": ...}, "missing"), ({"distinct_field": "x"}, "distinct_field"),
    ({"type": "distinct"}, "distinct_field"), ({"type": "sum"}, "sum_field"), ({"type": "sequence"}, "then"),
    ({"type": "single"}, "single rule has no threshold"),
    ({"match": {}}, "match must"), ({"match": {"all": []}}, "non-empty"), ({"match": {"or": []}}, "match must"),
    ({"match": {"all": [{"field": "a", "op": "regex", "value": ".*"}]}}, "unknown operator"),
    ({"match": {"all": [{"field": "a", "op": "eq"}]}}, "value is required"),
    ({"match": {"all": [{"field": "a", "op": "in", "value": "x"}]}}, "non-empty list"),
    ({"match": {"all": [{"field": "a", "op": "cidr", "value": "not-a-network"}]}}, "invalid network"),
    ({"match": {"all": [{"field": "a", "op": "in_list", "value": "no_such_list"}]}}, "unknown list"),
    ({"match": {"all": [{"field": "a", "op": "eq", "value": 1, "exec": "x"}]}}, "field/op/value only"),
    ({"tests": []}, "tests are required"),
    ({"tests": [{"name": "a", "events": [], "expect_detections": 1}]}, "one that does not"),
])
def test_invalid_rule_definitions_are_rejected(change, message):
    with pytest.raises(RuleError, match=message):
        build_rule(base_rule(**change), {})


def test_one_invalid_file_fails_the_whole_load(tmp_path):
    import yaml
    (tmp_path / "good.yaml").write_text(yaml.safe_dump(base_rule()))
    assert len(load_rules(tmp_path)) == 1
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump(base_rule(id="test.other", severity="urgent")))
    with pytest.raises(RuleError, match="bad.yaml: severity"):
        load_rules(tmp_path)
    (tmp_path / "bad.yaml").write_text(yaml.safe_dump(base_rule()))
    with pytest.raises(RuleError, match="duplicate rule id"):
        load_rules(tmp_path)
    (tmp_path / "bad.yaml").write_text("{ not: [valid yaml")
    with pytest.raises(RuleError, match="bad.yaml"):
        load_rules(tmp_path)
    with pytest.raises(RuleError, match="no rule files"):
        load_rules(tmp_path / "empty")


def test_rule_hash_changes_with_behaviour_but_not_with_tests_or_enabled():
    a = build_rule(base_rule(), {})
    assert build_rule(base_rule(enabled=False), {}).sha256 == a.sha256
    assert build_rule(base_rule(threshold=3), {}).sha256 != a.sha256


def test_yaml_cannot_execute_code(tmp_path):
    (tmp_path / "evil.yaml").write_text("!!python/object/apply:os.system ['echo pwned > /tmp/soc-yaml-pwned']")
    with pytest.raises(RuleError):
        load_rules(tmp_path)
    import os
    assert not os.path.exists("/tmp/soc-yaml-pwned")


# --- conditions -------------------------------------------------------------------------------------
def test_condition_operators():
    ev = {"action": "deny", "dst_port": 3389, "src_ip": "203.0.113.9", "dst_ip": "10.1.1.5", "bytes": "1500",
          "threat": {"severity": "High"}, "msg": "Administrator Admin login failed", "v6": "2001:db8::1"}
    lists = {"bad": frozenset({"203.0.113.9"})}

    def m(field, op, value=None):
        p = {"field": field, "op": op}
        if value is not None:
            p["value"] = value
        return compile_match({"all": [p]}, lists)(ev)
    assert m("action", "eq", "deny") and not m("action", "eq", "accept") and m("action", "ne", "accept")
    assert m("nope", "ne", "x") and not m("nope", "eq", "x")
    assert m("dst_port", "in", [22, 3389]) and not m("dst_port", "in", ["3389"]) and m("dst_port", "not_in", [22])
    assert m("threat.severity", "exists") and m("threat.nope", "missing") and not m("threat.severity", "missing")
    assert m("msg", "contains", "LOGIN FAILED") and m("msg", "startswith", "administrator") and not m("dst_port", "contains", "33")
    assert m("dst_port", "gte", 1024) and not m("dst_port", "lte", 1024) and m("bytes", "gte", 1000) and not m("action", "gte", 1)
    assert m("dst_ip", "cidr", "private") and not m("src_ip", "cidr", "private") and m("src_ip", "not_cidr", "private")
    assert m("src_ip", "cidr", ["198.51.100.0/24", "203.0.113.0/24"]) and m("v6", "not_cidr", "private")
    assert not m("action", "cidr", "private") and not m("action", "not_cidr", "private")       # not an address: neither
    assert not m("nope", "cidr", "private") and not m("nope", "not_cidr", "private")
    assert m("src_ip", "in_list", "bad") and not m("dst_ip", "in_list", "bad") and m("dst_ip", "not_in_list", "bad")
    assert get_field(ev, "threat.severity.deeper") is None


def test_match_groups_all_any_none():
    f = compile_match({"all": [{"field": "t", "op": "eq", "value": "traffic"}],
                       "any": [{"field": "p", "op": "eq", "value": 22}, {"field": "p", "op": "eq", "value": 23}],
                       "none": [{"field": "src", "op": "cidr", "value": "private"}]}, {})
    assert f({"t": "traffic", "p": 23, "src": "203.0.113.1"})
    assert not f({"t": "traffic", "p": 80, "src": "203.0.113.1"})
    assert not f({"t": "traffic", "p": 22, "src": "10.0.0.1"})
    assert not f({"t": "event", "p": 22, "src": "203.0.113.1"})


# --- engine behaviour ---------------------------------------------------------------------------------
def test_detection_carries_evidence_and_event_references():
    eng = engine("vpn.sslvpn_login_failures")
    evs = [event(vpn_fail(user=f"u{i}"), at=i * 10) for i in range(10)]
    d, = feed(eng, evs)
    assert d.rule.id == "vpn.sslvpn_login_failures" and d.correlation == {"actor_ip": "203.0.113.50"}
    assert d.event_count == 10 and [e["event_id"] for e in d.events] == [e["event_id"] for e in evs]
    assert d.first_event_at == evs[0]["ts"] and d.last_event_at == d.matched_at == evs[-1]["ts"]
    assert d.evidence == {"rule_type": "threshold", "window_seconds": 300.0, "threshold": 10.0, "observed_count": 10}
    assert d.devices == ["FGTESTSN00000001"] and d.events[0]["summary"]["user"] == "u0"
    assert d.dedup_key == f"{d.correlation_key}|{evs[-1]['event_id']}" and len(d.correlation_key) <= 255
    assert "raw" not in str(d.events)                                   # references and summaries, not logs


def test_sliding_window_counts_only_events_inside_the_window():
    eng = engine("vpn.sslvpn_login_failures")
    assert feed(eng, [event(vpn_fail(), at=i * 40) for i in range(30)]) == []       # never 10 inside 300 s
    eng = engine("vpn.sslvpn_login_failures")
    burst = [event(vpn_fail(), at=1000 + i) for i in range(10)]
    assert len(feed(eng, [event(vpn_fail(), at=i * 100) for i in range(5)] + burst)) == 1


def test_suppression_then_a_new_detection_after_the_window():
    eng = engine("vpn.sslvpn_login_failures")                             # suppress 900 s
    got = feed(eng, [event(vpn_fail(), at=i) for i in range(200)])
    assert len(got) == 1 and eng.stats["suppressed"] > 0
    later = feed(eng, [event(vpn_fail(), at=1000 + i) for i in range(10)])
    assert len(later) == 1 and later[0].correlation_key == got[0].correlation_key and later[0].dedup_key != got[0].dedup_key


def test_distinct_rule_reports_the_values_it_saw():
    eng = engine("scan.port_scan")
    d, = feed(eng, [event(deny(port=1000 + i), at=i) for i in range(30)])
    assert d.evidence["distinct_count"] == 30 and d.evidence["distinct_values_sample"][:3] == [1000, 1001, 1002]
    assert len(d.evidence["distinct_values_sample"]) == 25


def test_sequence_needs_the_failures_first():
    eng = engine("vpn.login_success_after_failures")
    up = 'logid="0101039424" type="event" subtype="vpn" devid="FGTESTSN00000001" remip=203.0.113.50 user="jdoe"'
    assert feed(eng, [event(up, at=0)] + [event(vpn_fail(), at=10 + i) for i in range(5)]) == []   # success came first
    d, = feed(eng, [event(up, at=60)])
    assert d.evidence["preceding_events"] == 5 and d.event_count == 6 and d.correlation == {"user": "jdoe"}


def test_events_without_the_correlation_field_are_counted_not_guessed():
    eng = engine("ips.high_severity_signature")
    no_src = 'logid="0419016384" type="utm" subtype="ips" devid="FGTESTSN00000002" severity="high" attack="Test.Signature.Name"'
    assert feed(eng, [event(no_src)]) == [] and eng.stats["missing_group_field"] == 1


def test_out_of_order_events_within_the_window_still_count():
    evs = [event(vpn_fail(), at=i * 10) for i in range(10)]
    random.Random(7).shuffle(evs)
    assert len(feed(engine("vpn.sslvpn_login_failures"), evs)) == 1


def test_events_older_than_the_window_are_counted_as_late():
    eng = engine("vpn.sslvpn_login_failures")
    feed(eng, [event(vpn_fail(), at=5000)])
    assert feed(eng, [event(vpn_fail(), at=i) for i in range(20)]) == [] and eng.stats["late_events"] == 20


def test_replay_of_the_same_events_gives_identical_detections():
    def run():
        from helpers import _n
        _n[0] = 0
        evs = [event(deny(src=f"203.0.113.{i % 7}", port=2000 + i), at=i * 0.1) for i in range(400)]
        evs += [event(vpn_fail(ip=f"198.51.100.{i % 3}"), at=i) for i in range(60)]
        evs.sort(key=lambda e: e["ts"])
        return [(d.rule.id, d.dedup_key, d.event_count) for d in feed(engine(*RULES), evs)]
    first = run()
    assert first == run() and len(first) >= 5


def test_memory_is_bounded_and_drops_are_counted():
    eng = engine("vpn.sslvpn_login_failures", max_keys=100)
    feed(eng, [event(vpn_fail(ip=f"198.51.{i // 250}.{i % 250 + 1}"), at=i * 0.01) for i in range(1000)])
    assert eng.tracked_keys() == 100 and eng.stats["keys_evicted"] == 900
    eng = engine("scan.port_scan", max_entries=20)                         # needs 30 distinct ports, can hold 20
    assert feed(eng, [event(deny(port=1000 + i), at=i * 0.1) for i in range(40)]) == []
    assert eng.stats["entries_evicted"] == 20                              # visible, not silent


def test_sweep_releases_idle_keys():
    eng = engine("vpn.sslvpn_login_failures", "scan.port_scan")
    feed(eng, [event(vpn_fail(ip=f"198.51.100.{i + 1}"), at=0) for i in range(50)] + [event(deny(), at=0)])
    assert eng.tracked_keys() == 51
    assert eng.sweep(now_ts=event(deny(), at=100)["ts"]) == 1 and eng.sweep(now_ts=event(deny(), at=400)["ts"]) == 50
    assert eng.tracked_keys() == 0


def test_disabling_a_rule_stops_it_and_clears_its_state():
    eng = engine("vpn.sslvpn_login_failures")
    feed(eng, [event(vpn_fail(), at=i) for i in range(9)])
    eng.set_enabled(set())
    assert feed(eng, [event(vpn_fail(), at=9)]) == [] and eng.tracked_keys() == 0
    eng.set_enabled({"vpn.sslvpn_login_failures", "unknown.rule"})
    assert feed(eng, [event(vpn_fail(), at=10)]) == []                     # counting starts again from zero


def test_ordinary_traffic_produces_no_detections():
    """Synthetic benign mix: accepted web traffic, a few denials, one failed login."""
    evs = [event(f'logid="0000000013" type="traffic" subtype="forward" devid="FGTESTSN0000000{i % 3}" srcip=10.1.{i % 9}.{i % 200 + 1} '
                 f'dstip=198.51.100.{i % 50 + 1} dstport=443 action="close" sentbyte={i * 131 % 90000}', at=i * 0.2) for i in range(3000)]
    evs += [event(deny(src="10.1.1.10", dst="198.51.100.9", port=8443), at=i * 60) for i in range(5)]
    evs += [event(vpn_fail(), at=30), event(ips(severity="low"), at=40)]
    evs.sort(key=lambda e: e["ts"])
    assert feed(engine(*RULES), evs) == []
