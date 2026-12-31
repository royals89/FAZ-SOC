"""One-time (and after every mapping change) OpenSearch setup. Run with an administrator identity.

    python -m soc_workers.indexer.setup                 # index template + 7-day retention policy
    python -m soc_workers.indexer.setup --security      # also the two access roles and their IAM role mappings

Environment: SOC_OPENSEARCH_ENDPOINT, AWS_REGION, SOC_OPENSEARCH_AUTH (sigv4|none),
SOC_INDEX_SHARDS (3), SOC_INDEX_REPLICAS (1), SOC_EVENT_RETENTION_DAYS (7),
with --security: SOC_INDEXER_ROLE_ARN, SOC_READER_ROLE_ARN.

STATUS: tested against a local OpenSearch 3.9.0 node; NOT TESTED against Amazon OpenSearch Service.
"""

from __future__ import annotations

import sys

from soc_backend.opensearch import OpenSearchClient, OpenSearchError

from .. import runtime
from .mapping import ISM_POLICY_ID, SECURITY_ROLES, TEMPLATE_NAME, index_template, retention_policy


def apply_template(client: OpenSearchClient, shards: int, replicas: int) -> None:
    client.request("PUT", f"/_index_template/{TEMPLATE_NAME}", body=index_template(shards, replicas))


def apply_retention(client: OpenSearchClient, days: int) -> str:
    """Create or update the lifecycle policy. Returns 'created' or 'updated'."""
    path = f"/_plugins/_ism/policies/{ISM_POLICY_ID}"
    try:
        cur = client.request("GET", path)
    except OpenSearchError as e:
        if e.status != 404:
            raise
        client.request("PUT", path, body=retention_policy(days))
        return "created"
    client.request("PUT", path, body=retention_policy(days),
                   params={"if_seq_no": str(cur["_seq_no"]), "if_primary_term": str(cur["_primary_term"])})
    return "updated"


def apply_security(client: OpenSearchClient, indexer_role_arn: str, reader_role_arn: str) -> None:
    """reader_role_arn may list several roles separated by commas (backend, AI agent runtime)."""
    readers = [a.strip() for a in reader_role_arn.split(",") if a.strip()]
    for name, role in SECURITY_ROLES.items():
        client.request("PUT", f"/_plugins/_security/api/roles/{name}", body=role)
    for name, arns in (("soc_indexer", [indexer_role_arn]), ("soc_reader", readers)):
        client.request("PUT", f"/_plugins/_security/api/rolesmapping/{name}", body={"backend_roles": arns})


def main(argv: list[str]) -> int:
    env = runtime.env
    auth = env("SOC_OPENSEARCH_AUTH", "sigv4")
    client = OpenSearchClient(runtime.require_env("SOC_OPENSEARCH_ENDPOINT"), auth=auth,
                              region=env("AWS_REGION"), allow_insecure=auth == "none")
    days = int(env("SOC_EVENT_RETENTION_DAYS", "7"))
    apply_template(client, int(env("SOC_INDEX_SHARDS", "3")), int(env("SOC_INDEX_REPLICAS", "1")))
    print(f"index template '{TEMPLATE_NAME}' applied")
    print(f"retention policy '{ISM_POLICY_ID}' {apply_retention(client, days)} ({days} days)")
    if "--security" in argv:
        apply_security(client, runtime.require_env("SOC_INDEXER_ROLE_ARN"), runtime.require_env("SOC_READER_ROLE_ARN"))
        print("access roles soc_indexer and soc_reader applied and mapped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
