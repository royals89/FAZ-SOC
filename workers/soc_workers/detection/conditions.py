"""Rule conditions: a small, closed set of field predicates. No expressions, no code evaluation."""

from __future__ import annotations

import ipaddress
from typing import Any, Callable

NAMED_NETWORKS = {
    # Addresses that are not public Internet addresses.
    "private": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10",
                "fc00::/7", "fe80::/10", "::1/128"],
}
OPS = ("eq", "ne", "in", "not_in", "exists", "missing", "contains", "startswith", "gte", "lte", "cidr", "not_cidr",
       "in_list", "not_in_list")


class RuleError(ValueError):
    pass


def get_field(event: dict, path: str) -> Any:
    cur: Any = event
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _networks(value) -> list:
    items = value if isinstance(value, list) else [value]
    nets = []
    for item in items:
        for cidr in NAMED_NETWORKS.get(item, [item]):
            try:
                nets.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError as e:
                raise RuleError(f"invalid network {item!r}") from e
    if not nets:
        raise RuleError("empty network list")
    return nets


def _in_networks(v, nets) -> bool | None:
    try:
        ip = ipaddress.ip_address(v)
    except (ValueError, TypeError):
        return None
    return any(ip.version == n.version and ip in n for n in nets)


def _num(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def compile_predicate(pred: dict, lists: dict[str, frozenset[str]]) -> Callable[[dict], bool]:
    if not isinstance(pred, dict) or set(pred) - {"field", "op", "value"}:
        raise RuleError(f"a condition needs field/op/value only: {pred!r}")
    field, op, value = pred.get("field"), pred.get("op"), pred.get("value")
    if not isinstance(field, str) or not field:
        raise RuleError(f"condition without a field: {pred!r}")
    if op not in OPS:
        raise RuleError(f"unknown operator {op!r} (allowed: {', '.join(OPS)})")
    if op in ("exists", "missing"):
        if value is not None:
            raise RuleError(f"{op} takes no value")
        want = op == "exists"
        return lambda e: (get_field(e, field) is not None) is want
    if value is None:
        raise RuleError(f"{field} {op}: value is required")
    if op in ("eq", "ne"):
        if isinstance(value, (list, dict)):
            raise RuleError(f"{field} {op}: value must be a scalar")
        want = op == "eq"
        return lambda e: (get_field(e, field) == value) is want if get_field(e, field) is not None else not want
    if op in ("in", "not_in"):
        if not isinstance(value, list) or not value:
            raise RuleError(f"{field} {op}: value must be a non-empty list")
        vals = set(value)
        want = op == "in"
        return lambda e: (get_field(e, field) in vals) is want if get_field(e, field) is not None else not want
    if op in ("contains", "startswith"):
        if not isinstance(value, str) or not value:
            raise RuleError(f"{field} {op}: value must be a non-empty string")
        low = value.lower()
        if op == "contains":
            return lambda e: isinstance(get_field(e, field), str) and low in get_field(e, field).lower()
        return lambda e: isinstance(get_field(e, field), str) and get_field(e, field).lower().startswith(low)
    if op in ("gte", "lte"):
        bound = _num(value)
        if bound is None:
            raise RuleError(f"{field} {op}: value must be a number")
        if op == "gte":
            return lambda e: (n := _num(get_field(e, field))) is not None and n >= bound
        return lambda e: (n := _num(get_field(e, field))) is not None and n <= bound
    if op in ("cidr", "not_cidr"):
        nets = _networks(value)
        want = op == "cidr"
        # A missing or unparseable address matches neither cidr nor not_cidr.
        return lambda e: _in_networks(get_field(e, field), nets) is want
    if op in ("in_list", "not_in_list"):
        if not isinstance(value, str) or value not in lists:
            raise RuleError(f"{field} {op}: unknown list {value!r}")
        members = lists[value]
        want = op == "in_list"
        return lambda e: (str(get_field(e, field)).lower() in members) is want if get_field(e, field) is not None else False
    raise RuleError(f"unhandled operator {op}")  # pragma: no cover


def compile_match(match: dict, lists: dict[str, frozenset[str]]) -> Callable[[dict], bool]:
    """match: {all: [...], any: [...], none: [...]} - every group present must hold."""
    if not isinstance(match, dict) or not match or set(match) - {"all", "any", "none"}:
        raise RuleError("match must contain all/any/none groups")
    groups = {}
    for name in ("all", "any", "none"):
        preds = match.get(name)
        if preds is None:
            continue
        if not isinstance(preds, list) or not preds:
            raise RuleError(f"match.{name} must be a non-empty list")
        groups[name] = [compile_predicate(p, lists) for p in preds]
    all_, any_, none_ = groups.get("all", []), groups.get("any"), groups.get("none", [])

    def test(e: dict) -> bool:
        for p in all_:
            if not p(e):
                return False
        if any_ is not None and not any(p(e) for p in any_):
            return False
        for p in none_:
            if p(e):
                return False
        return True
    return test
