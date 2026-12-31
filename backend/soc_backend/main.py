"""Application factory.

    uvicorn --factory soc_backend.main:create_app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI

from . import __version__, errors, logging_setup
from .api import admin, auth, dashboard, events, incidents, inventory, records, system, ui
from .config import ConfigError, Settings
from .db import make_engine, make_session_factory
from .eventstore import NotConfiguredEventStore, OpenSearchEventStore
from .opensearch import OpenSearchClient
from .platform_metrics import CloudWatchMetrics, parse_resources
from .reportstore import DirectoryStore, S3Store
from .middleware import RateLimiter, RequestContextMiddleware
from .security import sessions
from .security.oidc import OidcClient

DESCRIPTION = """
FAZ-SOC backend API.

**Authentication:** browser session cookie set by `/api/v1/auth/callback` after OIDC single sign-on.
**CSRF:** every POST/PUT/PATCH/DELETE must send the `X-CSRF-Token` header with the value from `/api/v1/auth/me`.
**Errors:** `{"error": {"code", "message", "correlation_id"}}`.
**Optional services:** event search (OpenSearch), AI investigations and report storage answer 503 with a specific code when they are not configured.
"""


def create_app(settings: Settings | None = None, *, engine=None, oidc_client: OidcClient | None = None,
               event_store=None, limiter: RateLimiter | None = None, report_store=None,
               platform_metrics=None) -> FastAPI:
    settings = settings or Settings.from_env()
    logging_setup.configure(settings.log_level)
    engine = engine or make_engine(settings.database)
    factory = make_session_factory(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            with factory() as db, db.begin():
                sessions.purge_expired(db)
        except Exception:
            logging.getLogger("soc.api").warning("startup session purge skipped (database not ready)", exc_info=True)
        yield
        engine.dispose()

    docs = settings.docs_enabled
    app = FastAPI(title="FAZ-SOC API", version=__version__, description=DESCRIPTION, lifespan=lifespan,
                  docs_url="/api/docs" if docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None)
    app.state.settings = settings
    app.state.session_factory = factory
    app.state.oidc = oidc_client if oidc_client is not None else (OidcClient(settings.oidc) if settings.oidc else None)
    if event_store is None and settings.opensearch_endpoint:
        event_store = OpenSearchEventStore(OpenSearchClient(
            settings.opensearch_endpoint, auth=settings.opensearch_auth, region=settings.aws_region,
            allow_insecure=settings.opensearch_auth == "none"))
    app.state.event_store = event_store or NotConfiguredEventStore()
    app.state.stream_clients = 0
    if report_store is None and settings.reports_enabled:
        if settings.report_bucket:
            from .awsauth import session as aws_session
            report_store = S3Store(aws_session().client("s3", region_name=settings.aws_region), settings.report_bucket)
        elif settings.report_local_dir and settings.environment != "prod":
            report_store = DirectoryStore(settings.report_local_dir)
        else:
            raise ConfigError("SOC_REPORTS_ENABLED needs SOC_REPORT_BUCKET")
    app.state.report_store = report_store
    if platform_metrics is None and settings.monitored_resources:
        from .awsauth import session as aws_session
        platform_metrics = CloudWatchMetrics(aws_session().client("cloudwatch", region_name=settings.aws_region),
                                             parse_resources(settings.monitored_resources))
    app.state.platform_metrics = platform_metrics
    app.state.log = logging.getLogger("soc.api")

    errors.install(app)
    app.add_middleware(RequestContextMiddleware, settings=settings, limiter=limiter)

    v1 = APIRouter(prefix="/api/v1")
    for r in (auth.router, dashboard.router, events.router, incidents.router, records.detections, records.ai,
              inventory.sites, inventory.firewalls, records.reports, records.audit_router, admin.router,
              system.router, ui.router):
        v1.include_router(r)
    app.include_router(v1)
    return app
