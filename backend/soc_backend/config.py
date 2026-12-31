"""Backend configuration from environment variables. No secrets in code or in the repository.

Secrets (database password in password mode, OIDC client secret) are read from
FILES whose paths are given in the environment, so they can be mounted as
container secrets and never appear in `docker inspect` or process listings.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ConfigError(RuntimeError):
    pass


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _req(name: str) -> str:
    v = _env(name)
    if v is None:
        raise ConfigError(f"{name} is required")
    return v


def _bool(name: str, default: bool) -> bool:
    v = _env(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    return int(_env(name, str(default)))


def _read_secret_file(path: str | None) -> str | None:
    if not path:
        return None
    with open(path) as f:
        return f.read().strip()


@dataclass(frozen=True)
class DatabaseSettings:
    # Either a full URL (development and tests) ...
    url: str | None = None
    # ... or discrete settings (deployment).
    host: str | None = None
    port: int = 5432
    name: str = "soc"
    user: str = "soc_api"
    auth: str = "iam"                 # iam = RDS IAM database authentication, password_file = secret file
    password_file: str | None = None
    sslmode: str = "verify-full"
    sslrootcert: str | None = None    # RDS CA bundle path
    region: str = "ap-south-1"
    pool_size: int = 10
    max_overflow: int = 10

    @staticmethod
    def from_env() -> "DatabaseSettings":
        s = DatabaseSettings(
            url=_env("SOC_DATABASE_URL"), host=_env("SOC_DB_HOST"), port=_int("SOC_DB_PORT", 5432),
            name=_env("SOC_DB_NAME", "soc"), user=_env("SOC_DB_USER", "soc_api"), auth=_env("SOC_DB_AUTH", "iam"),
            password_file=_env("SOC_DB_PASSWORD_FILE"), sslmode=_env("SOC_DB_SSLMODE", "verify-full"),
            sslrootcert=_env("SOC_DB_SSLROOTCERT"), region=_env("AWS_REGION", "ap-south-1"),
            pool_size=_int("SOC_DB_POOL_SIZE", 10), max_overflow=_int("SOC_DB_MAX_OVERFLOW", 10))
        if not s.url and not s.host:
            raise ConfigError("Set SOC_DATABASE_URL or SOC_DB_HOST")
        if not s.url and s.auth not in ("iam", "password_file"):
            raise ConfigError("SOC_DB_AUTH must be iam or password_file")
        if not s.url and s.auth == "password_file" and not s.password_file:
            raise ConfigError("SOC_DB_PASSWORD_FILE is required when SOC_DB_AUTH=password_file")
        return s


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str | None = None          # None = public client (PKCE only)
    scopes: str = "openid profile email"
    allowed_algs: tuple[str, ...] = ("RS256", "ES256")
    groups_claim: str = "groups"
    group_role_map: dict = field(default_factory=dict)   # IdP group -> role name
    bootstrap_admin_subjects: frozenset = frozenset()    # OIDC `sub` values granted soc_admin at login
    post_logout_redirect_uri: str | None = None
    http_timeout: float = 10.0

    @staticmethod
    def from_env() -> "OidcSettings":
        issuer = _req("SOC_OIDC_ISSUER").rstrip("/")
        if urlsplit(issuer).scheme != "https" and not _bool("SOC_OIDC_ALLOW_INSECURE_ISSUER", False):
            raise ConfigError("SOC_OIDC_ISSUER must be an https URL")
        try:
            gmap = json.loads(_env("SOC_OIDC_GROUP_ROLE_MAP", "{}"))
        except ValueError as e:
            raise ConfigError(f"SOC_OIDC_GROUP_ROLE_MAP is not valid JSON: {e}") from e
        algs = tuple(a.strip() for a in _env("SOC_OIDC_ALLOWED_ALGS", "RS256,ES256").split(",") if a.strip())
        if any(a.lower() == "none" or a.upper().startswith("HS") for a in algs):
            raise ConfigError("SOC_OIDC_ALLOWED_ALGS must list asymmetric algorithms only")
        return OidcSettings(
            issuer=issuer, client_id=_req("SOC_OIDC_CLIENT_ID"), redirect_uri=_req("SOC_OIDC_REDIRECT_URI"),
            client_secret=_read_secret_file(_env("SOC_OIDC_CLIENT_SECRET_FILE")),
            scopes=_env("SOC_OIDC_SCOPES", "openid profile email"), allowed_algs=algs,
            groups_claim=_env("SOC_OIDC_GROUPS_CLAIM", "groups"), group_role_map=gmap,
            bootstrap_admin_subjects=frozenset(
                s.strip() for s in _env("SOC_BOOTSTRAP_ADMIN_SUBJECTS", "").split(",") if s.strip()),
            post_logout_redirect_uri=_env("SOC_OIDC_POST_LOGOUT_REDIRECT_URI"))


@dataclass(frozen=True)
class Settings:
    database: DatabaseSettings
    oidc: OidcSettings | None                 # None = login disabled (API answers 503 on /auth/login)
    public_base_url: str                      # e.g. https://soc.example.internal ; used for origin checks
    environment: str = "prod"
    cookie_secure: bool = True
    session_idle_minutes: int = 30
    session_absolute_hours: int = 8
    login_state_minutes: int = 10
    require_four_eyes: bool = True            # a decision cannot be approved by its proposer
    rate_limit_per_minute: int = 300          # per session (or per client address when anonymous)
    rate_limit_address_multiplier: int = 10   # ceiling per client address = rate_limit_per_minute x this, whatever cookie is sent
    auth_rate_limit_per_minute: int = 20      # /auth/login and /auth/callback per client address
    trusted_proxy_hops: int = 1               # number of reverse proxies that append X-Forwarded-For
    max_stream_clients: int = 50
    stream_poll_seconds: float = 2.0
    stream_recheck_seconds: float = 30.0      # how often an open event stream re-checks its session and permission
    docs_enabled: bool = False                # interactive API docs and the OpenAPI document; off unless switched on
    log_level: str = "INFO"
    opensearch_endpoint: str | None = None
    opensearch_auth: str = "sigv4"
    aws_region: str = "ap-south-1"
    ai_enabled: bool = False                  # true once the AI worker and agent runtime are deployed
    ai_daily_limit: int = 200                 # investigations (any trigger) per UTC day; a cost guard
    reports_enabled: bool = False             # true once the report worker is deployed
    report_bucket: str | None = None          # S3 bucket the report worker writes to; the API reads downloads from it
    report_local_dir: str | None = None       # development only: reports in a local directory instead of S3
    monitored_resources: str | None = None    # JSON: AWS resource names for the Health page (see platform_metrics.py)
    demo_data: bool = False                   # the database holds synthetic DEMO DATA; the interface says so on every page

    @property
    def session_cookie_name(self) -> str:
        # __Host- prefix: browser enforces Secure, Path=/ and no Domain attribute.
        return "__Host-soc_session" if self.cookie_secure else "soc_session"

    @property
    def allowed_origin(self) -> str:
        u = urlsplit(self.public_base_url)
        return f"{u.scheme}://{u.netloc}"

    @staticmethod
    def from_env() -> "Settings":
        base = _req("SOC_PUBLIC_BASE_URL").rstrip("/")
        secure = _bool("SOC_COOKIE_SECURE", True)
        if secure and urlsplit(base).scheme != "https":
            raise ConfigError("SOC_PUBLIC_BASE_URL must be https when secure cookies are on")
        oidc = OidcSettings.from_env() if _env("SOC_OIDC_ISSUER") else None
        return Settings(
            database=DatabaseSettings.from_env(), oidc=oidc, public_base_url=base,
            environment=_env("SOC_ENVIRONMENT", "prod"), cookie_secure=secure,
            session_idle_minutes=_int("SOC_SESSION_IDLE_MINUTES", 30),
            session_absolute_hours=_int("SOC_SESSION_ABSOLUTE_HOURS", 8),
            require_four_eyes=_bool("SOC_REQUIRE_FOUR_EYES", True),
            rate_limit_per_minute=_int("SOC_RATE_LIMIT_PER_MINUTE", 300),
            auth_rate_limit_per_minute=_int("SOC_AUTH_RATE_LIMIT_PER_MINUTE", 20),
            trusted_proxy_hops=_int("SOC_TRUSTED_PROXY_HOPS", 1),
            max_stream_clients=_int("SOC_MAX_STREAM_CLIENTS", 50),
            docs_enabled=_bool("SOC_API_DOCS_ENABLED", False), log_level=_env("SOC_LOG_LEVEL", "INFO"),
            opensearch_endpoint=_env("SOC_OPENSEARCH_ENDPOINT"), opensearch_auth=_env("SOC_OPENSEARCH_AUTH", "sigv4"),
            aws_region=_env("AWS_REGION", "ap-south-1"),
            ai_enabled=_bool("SOC_AI_ENABLED", False), ai_daily_limit=_int("SOC_AI_DAILY_LIMIT", 200),
            reports_enabled=_bool("SOC_REPORTS_ENABLED", False), report_bucket=_env("SOC_REPORT_BUCKET"),
            report_local_dir=_env("SOC_REPORT_LOCAL_DIR"), monitored_resources=_env("SOC_MONITORED_RESOURCES"),
            demo_data=_bool("SOC_DEMO_DATA", False))
