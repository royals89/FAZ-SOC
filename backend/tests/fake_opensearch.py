"""HAND-WRITTEN STUB of the few OpenSearch endpoints the SOC uses. NOT OpenSearch.

It checks request shape and gives deterministic answers so the indexer and the
search API can be tested without a cluster. It does not prove that a real
OpenSearch accepts the mappings, policies or queries.
"""
import json
import re
from datetime import datetime, timezone

import httpx


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


class FakeOpenSearch:
    def __init__(self):
        self.templates, self.policies, self.roles, self.mappings = {}, {}, {}, {}
        self.indices: dict[str, dict[str, dict]] = {}
        self.requests: list[tuple[str, str]] = []
        self.searches: list[dict] = []
        self.fail_requests: list[int] = []            # HTTP statuses returned for the next requests
        self.item_status: dict[str, list[int]] = {}   # event_id -> statuses returned for successive attempts
        self.bulk_calls = 0
        self.transport = httpx.MockTransport(self._handle)

    def docs(self):
        return [d for idx in self.indices.values() for d in idx.values()]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.requests.append((method, path))
        if self.fail_requests:
            code = self.fail_requests.pop(0)
            if code == 0:
                raise httpx.ConnectError("stub: connection refused")
            return httpx.Response(code, json={"error": {"type": "stub_failure", "reason": "injected"}, "status": code})
        body = request.content
        m = re.fullmatch(r"/_index_template/([\w-]+)", path)
        if m:
            if method == "PUT":
                self.templates[m.group(1)] = json.loads(body)
                return httpx.Response(200, json={"acknowledged": True})
            if m.group(1) in self.templates:
                return httpx.Response(200, json={"index_templates": [{"name": m.group(1)}]})
            return httpx.Response(404, json={"error": {"type": "resource_not_found_exception", "reason": "missing"}})
        m = re.fullmatch(r"/_plugins/_ism/policies/([\w-]+)", path)
        if m:
            cur = self.policies.get(m.group(1))
            if method == "GET":
                if cur is None:
                    return httpx.Response(404, json={"error": {"type": "status_exception", "reason": "Policy not found"}})
                return httpx.Response(200, json={"_id": m.group(1), "_seq_no": cur["seq"], "_primary_term": 1, "policy": cur["policy"]})
            if cur is not None and request.url.params.get("if_seq_no") != str(cur["seq"]):
                return httpx.Response(409, json={"error": {"type": "version_conflict_engine_exception", "reason": "conflict"}})
            self.policies[m.group(1)] = {"seq": (cur["seq"] + 1 if cur else 0), "policy": json.loads(body)["policy"]}
            return httpx.Response(201 if cur is None else 200, json={"_id": m.group(1)})
        m = re.fullmatch(r"/_plugins/_security/api/(roles|rolesmapping)/([\w-]+)", path)
        if m and method == "PUT":
            (self.roles if m.group(1) == "roles" else self.mappings)[m.group(2)] = json.loads(body)
            return httpx.Response(200, json={"status": "OK"})
        if path == "/_bulk" and method == "POST":
            return self._bulk(request)
        if path.endswith("/_search") and method == "POST":
            return self._search(path, json.loads(body))
        return httpx.Response(400, json={"error": {"type": "stub_unsupported", "reason": f"{method} {path}"}})

    def _bulk(self, request):
        assert request.headers["content-type"] == "application/x-ndjson" and request.content.endswith(b"\n")
        self.bulk_calls += 1
        lines = request.content.decode().splitlines()
        assert len(lines) % 2 == 0
        items, errors = [], False
        for head, doc in zip(lines[::2], lines[1::2]):
            action = json.loads(head)["index"]
            doc = json.loads(doc)
            queue = self.item_status.get(action["_id"])
            status = queue.pop(0) if queue else 201
            if 200 <= status < 300:
                existed = action["_id"] in self.indices.setdefault(action["_index"], {})
                self.indices[action["_index"]][action["_id"]] = doc
                items.append({"index": {"_index": action["_index"], "_id": action["_id"], "status": 200 if existed else 201}})
            else:
                errors = True
                kind = "es_rejected_execution_exception" if status == 429 else "mapper_parsing_exception"
                items.append({"index": {"_index": action["_index"], "_id": action["_id"], "status": status,
                                        "error": {"type": kind, "reason": "injected by stub"}}})
        return httpx.Response(200, json={"took": 1, "errors": errors, "items": items})

    def _search(self, path, body):
        self.searches.append(body)
        pattern = path.split("/")[1]
        rx = re.compile("^" + re.escape(pattern).replace(r"\*", ".*") + "$")
        docs = [d for name, idx in self.indices.items() if rx.match(name) for d in idx.values()]
        q = body.get("query", {"match_all": {}})

        def match(d, clause):
            (kind, spec), = clause.items()
            if kind == "match_all":
                return True
            if kind == "range":
                (field, r), = spec.items()
                v = _ms(d[field]) if field in d else None
                return v is not None and ("gte" not in r or v >= _ms(r["gte"])) and ("lt" not in r or v < _ms(r["lt"]))
            if kind == "term":
                (field, v), = spec.items()
                return d.get(field) == v
            if kind == "terms":
                (field, values), = spec.items()
                return d.get(field) in values
            if kind == "match":
                (field, m), = spec.items()
                assert m["operator"] == "and"
                text = str(d.get(field, "")).lower()
                return all(tok in re.findall(r"\w+", text) for tok in re.findall(r"\w+", m["query"].lower()))
            if kind == "bool":
                return all(match(d, c) for c in spec.get("filter", []) + spec.get("must", []))
            raise AssertionError(f"stub does not support query {kind}")
        hits = [d for d in docs if match(d, q)]
        key = lambda d: (_ms(d["@timestamp"]), d["event_id"])
        if body.get("sort"):
            assert body["sort"] == [{"@timestamp": "desc"}, {"event_id": "desc"}]
            hits.sort(key=key, reverse=True)
            if "search_after" in body:
                after = tuple(body["search_after"])
                hits = [d for d in hits if key(d) < after]
        out = {"took": 1, "timed_out": False, "hits": {"hits": []}}
        if body.get("track_total_hits"):
            out["hits"]["total"] = {"value": len(hits), "relation": "eq"}
        excl = set(body.get("_source", {}).get("excludes", [])) if isinstance(body.get("_source"), dict) else set()
        for d in hits[:body.get("size", 10)]:
            out["hits"]["hits"].append({"_id": d["event_id"], "_source": {k: v for k, v in d.items() if k not in excl},
                                        "sort": list(key(d))})
        if "aggs" in body:
            out["aggregations"] = {}
            for name, agg in body["aggs"].items():
                counts = {}
                if "terms" in agg:
                    for d in hits:
                        v = d.get(agg["terms"]["field"])
                        if v is not None:
                            counts[v] = counts.get(v, 0) + 1
                    buckets = [{"key": k, "doc_count": n} for k, n in sorted(counts.items(), key=lambda x: -x[1])]
                else:
                    for d in hits:
                        h = _ms(d["@timestamp"]) // 3_600_000 * 3_600_000
                        counts[h] = counts.get(h, 0) + 1
                    buckets = [{"key": k, "key_as_string": datetime.fromtimestamp(k / 1000, tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%S.000Z"), "doc_count": n} for k, n in sorted(counts.items())]
                out["aggregations"][name] = {"buckets": buckets}
        return httpx.Response(200, json=out)
