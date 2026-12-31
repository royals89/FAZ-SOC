"""Amazon Bedrock AgentCore Runtime entry point.

AgentCore Runtime calls POST /invocations with the JSON payload and GET /ping for health;
BedrockAgentCoreApp (bedrock-agentcore SDK) provides both on port 8080. The payload carries
two identifiers only. Everything else is read through the tools.

Run locally:  python -m soc_ai.runtime_app      (listens on 0.0.0.0:8080)
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from pydantic import ValidationError

from .agent import AgentSettings, build_model, investigate
from .schemas import InvestigationRequest
from .tools import ToolLimits

log = logging.getLogger("soc.ai.runtime")
app = BedrockAgentCoreApp()


def _env(name: str, default: str | None = None) -> str | None:
    return (os.environ.get(name) or "").strip() or default


@lru_cache(maxsize=1)
def dependencies() -> dict:
    """Built once per runtime session, from the environment and the execution role."""
    from soc_backend.awsauth import session as aws_session
    from soc_backend.config import DatabaseSettings
    from soc_backend.db import make_engine, make_session_factory
    from soc_backend.eventstore import NotConfiguredEventStore, OpenSearchEventStore
    from soc_backend.opensearch import OpenSearchClient

    from .archive import AthenaArchive
    from .data import SocData

    settings = AgentSettings.from_env()
    region = _env("AWS_REGION", "ap-south-1")
    events = NotConfiguredEventStore()
    if _env("SOC_OPENSEARCH_ENDPOINT"):
        auth = _env("SOC_OPENSEARCH_AUTH", "sigv4")
        events = OpenSearchEventStore(OpenSearchClient(_env("SOC_OPENSEARCH_ENDPOINT"), auth=auth, region=region,
                                                       allow_insecure=auth == "none"))
    archive = None
    if _env("SOC_ATHENA_DATABASE") and _env("SOC_ATHENA_WORKGROUP"):
        archive = AthenaArchive(aws_session().client("athena", region_name=region),
                                database=_env("SOC_ATHENA_DATABASE"), workgroup=_env("SOC_ATHENA_WORKGROUP"),
                                timeout=float(_env("SOC_AI_ARCHIVE_TIMEOUT_SECONDS", "60")))
    allowed = _env("SOC_AI_ALLOWED_TOOLS")
    limits = ToolLimits(max_calls=int(_env("SOC_AI_MAX_TOOL_CALLS", "30")),
                        timeout_seconds=float(_env("SOC_AI_TOOL_TIMEOUT_SECONDS", "20")),
                        allowed_tools=frozenset(x.strip() for x in allowed.split(",") if x.strip()) if allowed else None)
    return {"settings": settings, "model": build_model(settings), "events": events, "archive": archive,
            "limits": limits, "data": SocData(make_session_factory(make_engine(DatabaseSettings.from_env())))}


@app.entrypoint
async def invoke(payload: dict) -> dict:
    try:
        request = InvestigationRequest.model_validate(payload)
    except ValidationError as e:
        return {"error": "invalid_request", "detail": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5]]}
    d = dependencies()
    s: AgentSettings = d["settings"]
    result = await investigate(request, model=d["model"], model_id=s.model_id, data=d["data"], events=d["events"],
                               archive=d["archive"], limits=d["limits"], max_turns=s.max_turns,
                               max_total_tokens=s.max_total_tokens, timeout_seconds=s.timeout_seconds)
    return result.model_dump(mode="json")


if __name__ == "__main__":
    logging.basicConfig(level=_env("SOC_LOG_LEVEL", "INFO"), format="%(message)s")
    app.run()
