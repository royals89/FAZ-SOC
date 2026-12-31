"""Request dependencies: database session, authenticated principal, permission and CSRF checks."""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass, field
from typing import Iterator
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .errors import ApiError
from .models import Permission, Role, RolePermission, User, UserRoleAssignment, UserSession
from .security import sessions

log = logging.getLogger("soc.authz")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_db(request: Request) -> Iterator[Session]:
    """One transaction per request: commit on success, roll back on any error."""
    db: Session = request.app.state.session_factory()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@dataclass
class Principal:
    user: User
    session: UserSession
    roles: frozenset[str] = field(default_factory=frozenset)
    permissions: frozenset[str] = field(default_factory=frozenset)

    def can(self, permission: str) -> bool:
        return permission in self.permissions


def actor_for(request: Request, principal: Principal | None = None, label: str | None = None) -> audit.Actor:
    st = request.state
    return audit.Actor(
        user_id=principal.user.id if principal else None,
        label=label or (principal.user.email or principal.user.oidc_subject if principal else "anonymous"),
        ip=getattr(st, "client_ip", None), user_agent=request.headers.get("user-agent"),
        correlation_id=getattr(st, "correlation_id", None))


def load_access(db: Session, user_id) -> tuple[frozenset[str], frozenset[str]]:
    """Roles and permissions are read from the database on every request, so a removed role
    or a deactivated account takes effect immediately."""
    roles = frozenset(db.scalars(
        select(Role.name).join(UserRoleAssignment, UserRoleAssignment.role_id == Role.id)
        .where(UserRoleAssignment.user_id == user_id)).all())
    perms = frozenset(db.scalars(
        select(Permission.code).join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(UserRoleAssignment, UserRoleAssignment.role_id == RolePermission.role_id)
        .where(UserRoleAssignment.user_id == user_id)).all())
    return roles, perms


def _check_csrf(request: Request, session: UserSession) -> None:
    settings = request.app.state.settings
    origin = request.headers.get("origin")
    if origin is None:
        ref = request.headers.get("referer")
        if ref:
            u = urlsplit(ref)
            origin = f"{u.scheme}://{u.netloc}"
    if origin is not None and origin != settings.allowed_origin:
        raise ApiError(403, "csrf_failed", "Cross-site request rejected")
    sent = request.headers.get("x-csrf-token", "")
    if not hmac.compare_digest(sent.encode(), session.csrf_token.encode()):
        raise ApiError(403, "csrf_failed", "Missing or invalid CSRF token")


# The transaction is committed BEFORE the response is sent ("function" scope), so a failed commit
# becomes an error response instead of a success the database never recorded.
DB = Depends(get_db, scope="function")


def current_principal(request: Request, db: Session = DB) -> Principal:
    settings = request.app.state.settings
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise ApiError(401, "not_authenticated", "Authentication required")
    session = sessions.lookup(db, settings, token)
    if session is None:
        raise ApiError(401, "session_expired", "Session expired or invalid")
    user = session.user
    if not user.is_active:
        raise ApiError(401, "account_disabled", "Account is disabled")
    if request.method not in SAFE_METHODS:
        _check_csrf(request, session)
    roles, perms = load_access(db, user.id)
    p = Principal(user=user, session=session, roles=roles, permissions=perms)
    request.state.principal = p
    return p


def require(*permissions: str):
    """Dependency: the caller must hold at least one of the given permissions.
    Denials are written to the audit trail."""

    def dep(request: Request, principal: Principal = Depends(current_principal)) -> Principal:
        if not any(principal.can(p) for p in permissions):
            deny(request, principal, "authorization.denied", details={"required": list(permissions)})
        return principal

    return dep


def deny(request: Request, principal: Principal, action: str, *, resource_type: str | None = None,
         resource_id=None, details: dict | None = None, message: str = "You do not have permission to do this"):
    d = {"method": request.method, "path": request.url.path, **(details or {})}
    audit.record_now(request.app.state.session_factory, actor_for(request, principal), action,
                     resource_type=resource_type, resource_id=resource_id, outcome="denied", details=d)
    raise ApiError(403, "forbidden", message)
