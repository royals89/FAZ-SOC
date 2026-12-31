"""/api/v1/auth — OIDC login, session, logout."""

from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import audit, rbac
from ..deps import Principal, actor_for, current_principal, DB
from ..errors import ApiError
from ..models import OidcLoginState, Role, User, UserRoleAssignment
from ..security import sessions
from ..security.oidc import Identity, OidcError, new_pkce

router = APIRouter(prefix="/auth", tags=["auth"])
log = logging.getLogger("soc.auth")


def _safe_return_to(value: str | None) -> str:
    """Only same-site relative paths; anything else falls back to '/' (no open redirect)."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value or len(value) > 512:
        return "/"
    if any(ord(c) < 0x20 for c in value):
        return "/"
    return value


def _oidc(request: Request):
    client = request.app.state.oidc
    if client is None:
        raise ApiError(503, "login_not_configured", "Single sign-on is not configured")
    return client


@router.get("/login", status_code=302, response_class=RedirectResponse,
            summary="Start single sign-on (redirects to the identity provider)")
def login(request: Request, return_to: str | None = Query(None, max_length=512), db: Session = DB):
    client = _oidc(request)
    settings = request.app.state.settings
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier, challenge = new_pkce()
    t = sessions.now()
    db.execute(delete(OidcLoginState).where(OidcLoginState.expires_at < t))
    db.add(OidcLoginState(state_hash=hashlib.sha256(state.encode()).hexdigest(), nonce=nonce, code_verifier=verifier,
                          return_to=_safe_return_to(return_to),
                          expires_at=t + timedelta(minutes=settings.login_state_minutes)))
    try:
        url = client.authorization_url(state=state, nonce=nonce, code_challenge=challenge)
    except OidcError as e:
        log.error("login start failed: %s", e)
        raise ApiError(503, "identity_provider_unavailable", "The identity provider is not reachable") from e
    return RedirectResponse(url, status_code=302)


def _sync_roles(db: Session, user: User, ident: Identity, oidc_settings) -> None:
    roles = {r.name: r for r in db.scalars(select(Role)).all()}
    current = {a.role_id: a for a in db.scalars(
        select(UserRoleAssignment).where(UserRoleAssignment.user_id == user.id)).all()}

    if ident.subject in oidc_settings.bootstrap_admin_subjects:
        admin = roles[rbac.ROLE_ADMIN]
        if admin.id not in current:
            a = UserRoleAssignment(user_id=user.id, role_id=admin.id, source="bootstrap")
            db.add(a)
            current[admin.id] = a

    # Roles that come from identity-provider groups follow the token on every login.
    wanted = {roles[name].id for g in ident.groups
              if (name := oidc_settings.group_role_map.get(g)) in roles}
    for role_id in wanted:
        if role_id not in current:
            db.add(UserRoleAssignment(user_id=user.id, role_id=role_id, source="idp_group"))
    for role_id, a in current.items():
        if a.source == "idp_group" and role_id not in wanted:
            db.delete(a)


@router.get("/callback", status_code=302, response_class=RedirectResponse,
            summary="OIDC redirect target: completes login and sets the session cookie")
def callback(request: Request, code: str | None = Query(None, max_length=4096),
             state: str | None = Query(None, max_length=512), error: str | None = Query(None, max_length=128),
             db: Session = DB):
    client = _oidc(request)
    app_state = request.app.state
    settings = app_state.settings

    def fail(reason: str, detail: str = "", label: str = "anonymous", user_id=None):
        log.warning("login failed: %s %s", reason, detail)
        a = actor_for(request, label=label)
        a.user_id = user_id
        audit.record_now(app_state.session_factory, a, "auth.login", outcome="failure", details={"reason": reason})
        return ApiError(401, "login_failed", "Login could not be completed")

    if error or not code or not state:
        raise fail("provider_error" if error else "missing_parameters", error or "")
    pending = db.get(OidcLoginState, hashlib.sha256(state.encode()).hexdigest())
    if pending is None or pending.expires_at <= sessions.now():
        raise fail("unknown_or_expired_state")
    nonce, verifier, return_to = pending.nonce, pending.code_verifier, pending.return_to
    db.delete(pending)      # single use
    db.flush()

    try:
        ident = client.verify_id_token(client.exchange_code(code, verifier), nonce=nonce)
    except OidcError as e:
        db.commit()         # keep the state consumed even though login failed
        raise fail(e.code, e.detail) from e

    user = db.scalar(select(User).where(User.oidc_issuer == ident.issuer, User.oidc_subject == ident.subject))
    if user is None:
        user = User(oidc_issuer=ident.issuer, oidc_subject=ident.subject)
        db.add(user)
    user.email = ident.email if ident.email_verified or user.email is None else user.email
    user.display_name = ident.name or user.display_name
    db.flush()
    if not user.is_active:
        db.commit()
        raise fail("account_disabled", label=user.email or user.oidc_subject, user_id=user.id)

    _sync_roles(db, user, ident, settings.oidc)
    user.last_login_at = sessions.now()
    token, sess = sessions.create(db, settings, user.id, getattr(request.state, "client_ip", None),
                                  request.headers.get("user-agent"))
    a = actor_for(request, label=user.email or user.oidc_subject)
    a.user_id = user.id
    audit.record(db, a, "auth.login", resource_type="user", resource_id=user.id)

    resp = RedirectResponse(settings.public_base_url + return_to, status_code=302)
    resp.set_cookie(settings.session_cookie_name, token, httponly=True, secure=settings.cookie_secure,
                    samesite="lax", path="/", max_age=settings.session_absolute_hours * 3600)
    return resp


class MeOut(BaseModel):
    id: str
    email: str | None
    display_name: str | None
    roles: list[str]
    permissions: list[str]
    csrf_token: str
    demo_data: bool = False
    session_idle_expires_at: str
    session_absolute_expires_at: str


@router.get("/me", response_model=MeOut, summary="Current user, roles, permissions and CSRF token")
def me(request: Request, p: Principal = Depends(current_principal)):
    return MeOut(id=str(p.user.id), email=p.user.email, display_name=p.user.display_name, roles=sorted(p.roles),
                 permissions=sorted(p.permissions), csrf_token=p.session.csrf_token, demo_data=request.app.state.settings.demo_data,
                 session_idle_expires_at=p.session.idle_expires_at.isoformat(),
                 session_absolute_expires_at=p.session.absolute_expires_at.isoformat())


class LogoutOut(BaseModel):
    message: str
    identity_provider_logout_url: str | None = None


@router.post("/logout", response_model=LogoutOut, summary="End the session")
def logout(request: Request, p: Principal = Depends(current_principal), db: Session = DB):
    settings = request.app.state.settings
    sessions.revoke(db, request.cookies[settings.session_cookie_name])
    audit.record(db, actor_for(request, p), "auth.logout", resource_type="user", resource_id=p.user.id)
    client = request.app.state.oidc
    body = LogoutOut(message="logged out",
                     identity_provider_logout_url=client.end_session_endpoint() if client else None)
    resp = JSONResponse(body.model_dump())
    resp.delete_cookie(settings.session_cookie_name, path="/", secure=settings.cookie_secure, httponly=True,
                       samesite="lax")
    return resp
