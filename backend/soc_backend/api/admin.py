"""/api/v1/admin — users and roles, FortiAnalyzer registrations, system configuration."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, rbac
from ..deps import Principal, actor_for, DB, require
from ..errors import ApiError, not_found
from ..models import (FortiAnalyzerInstance, Permission, Role, RolePermission, Site, SystemConfiguration, User,
                      UserRoleAssignment)
from ..pagination import Page, PageParams, paginate
from ..schemas import Code, In, Out, Str255
from ..security import sessions
from .inventory import apply_changes, conflict

router = APIRouter(prefix="/admin", tags=["admin"])
ConfigKey = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_.]{1,127}$")]


# --- Users and roles ----------------------------------------------------------------
class RoleOut(Out):
    name: str
    description: str
    permissions: list[str]


class UserOut(Out):
    id: uuid.UUID
    email: str | None
    display_name: str | None
    oidc_subject: str
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime
    roles: list[dict] = []


class UserUpdate(In):
    is_active: bool


class RoleAssignIn(In):
    role: str = Field(pattern=r"^[a-z_]{1,64}$")


def _user_out(db: Session, u: User) -> UserOut:
    out = UserOut.model_validate(u)
    out.roles = [{"role": name, "source": source} for name, source in db.execute(
        select(Role.name, UserRoleAssignment.source).join(Role, Role.id == UserRoleAssignment.role_id)
        .where(UserRoleAssignment.user_id == u.id).order_by(Role.name)).all()]
    return out


def _active_admins(db: Session, *, excluding=None) -> int:
    stmt = (select(func.count(func.distinct(User.id))).select_from(User)
            .join(UserRoleAssignment, UserRoleAssignment.user_id == User.id)
            .join(Role, Role.id == UserRoleAssignment.role_id)
            .where(Role.name == rbac.ROLE_ADMIN, User.is_active))
    if excluding is not None:
        stmt = stmt.where(User.id != excluding)
    return db.scalar(stmt) or 0


@router.get("/roles", response_model=list[RoleOut], summary="Roles and their permissions")
def list_roles(p: Principal = Depends(require("admin.users")), db: Session = DB):
    out = []
    for role in db.scalars(select(Role).order_by(Role.name)).all():
        codes = db.scalars(select(Permission.code).join(RolePermission, RolePermission.permission_id == Permission.id)
                           .where(RolePermission.role_id == role.id).order_by(Permission.code)).all()
        out.append(RoleOut(name=role.name, description=role.description, permissions=list(codes)))
    return out


@router.get("/users", response_model=Page[UserOut], summary="List users")
def list_users(q: str | None = Query(None, min_length=2, max_length=100), active: bool | None = None,
               page: PageParams = Depends(), p: Principal = Depends(require("admin.users")),
               db: Session = DB):
    stmt = select(User)
    if active is not None:
        stmt = stmt.where(User.is_active == active)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(or_(User.email.ilike(like, escape="\\"), User.display_name.ilike(like, escape="\\")))
    rows, total = paginate(db, stmt.order_by(User.created_at, User.id), page)
    return Page(items=[_user_out(db, u) for u in rows], total=total, limit=page.limit, offset=page.offset)


@router.patch("/users/{user_id}", response_model=UserOut, summary="Enable or disable a user")
def update_user(user_id: uuid.UUID, body: UserUpdate, request: Request,
                p: Principal = Depends(require("admin.users")), db: Session = DB):
    u = db.get(User, user_id, with_for_update=True)
    if u is None:
        raise not_found("user")
    if u.is_active != body.is_active:
        if not body.is_active:
            if u.id == p.user.id:
                raise ApiError(409, "self_lockout", "You cannot disable your own account")
            if _active_admins(db, excluding=u.id) == 0:
                raise ApiError(409, "last_admin", "This is the last active administrator")
        u.is_active = body.is_active
        revoked = sessions.revoke_all_for_user(db, u.id) if not body.is_active else 0
        audit.record(db, actor_for(request, p), "user.enable" if body.is_active else "user.disable",
                     resource_type="user", resource_id=u.id, details={"sessions_revoked": revoked})
        db.flush()
    return _user_out(db, u)


@router.post("/users/{user_id}/roles", response_model=UserOut, summary="Assign a role to a user")
def assign_role(user_id: uuid.UUID, body: RoleAssignIn, request: Request,
                p: Principal = Depends(require("admin.users")), db: Session = DB):
    u = db.get(User, user_id)
    role = db.scalar(select(Role).where(Role.name == body.role))
    if u is None:
        raise not_found("user")
    if role is None:
        raise ApiError(422, "validation_error", "unknown role")
    existing = db.scalar(select(UserRoleAssignment).where(UserRoleAssignment.user_id == u.id,
                                                          UserRoleAssignment.role_id == role.id))
    if existing is None:
        db.add(UserRoleAssignment(user_id=u.id, role_id=role.id, source="manual", assigned_by=p.user.id))
        audit.record(db, actor_for(request, p), "user.role.assign", resource_type="user", resource_id=u.id,
                     details={"role": role.name})
        db.flush()
    return _user_out(db, u)


@router.delete("/users/{user_id}/roles/{role_name}", response_model=UserOut, summary="Remove a role from a user")
def remove_role(user_id: uuid.UUID, request: Request, role_name: str = Path(pattern=r"^[a-z_]{1,64}$"),
                p: Principal = Depends(require("admin.users")), db: Session = DB):
    u = db.get(User, user_id)
    if u is None:
        raise not_found("user")
    a = db.scalar(select(UserRoleAssignment).join(Role, Role.id == UserRoleAssignment.role_id)
                  .where(UserRoleAssignment.user_id == u.id, Role.name == role_name))
    if a is None:
        raise not_found("role assignment")
    if role_name == rbac.ROLE_ADMIN:
        if u.id == p.user.id:
            raise ApiError(409, "self_lockout", "You cannot remove your own administrator role")
        if _active_admins(db, excluding=u.id) == 0:
            raise ApiError(409, "last_admin", "This is the last active administrator")
    db.delete(a)
    audit.record(db, actor_for(request, p), "user.role.remove", resource_type="user", resource_id=u.id,
                 details={"role": role_name, "source": a.source})
    db.flush()
    return _user_out(db, u)


# --- FortiAnalyzer registrations -------------------------------------------------------
class FazOut(Out):
    id: uuid.UUID
    faz_id: str
    name: str
    site_id: uuid.UUID | None
    source_cidr: str | None
    firmware_version: str | None
    is_active: bool
    last_seen_at: datetime | None
    created_at: datetime
    updated_at: datetime


def _cidr(v: str | None) -> str | None:
    if v is None:
        return v
    net = ipaddress.ip_network(v, strict=True)
    if net.prefixlen < 24 and net.version == 4:
        raise ValueError("source_cidr must be /24 or narrower")
    return str(net)


class FazCreate(In):
    faz_id: Code
    name: Str255
    site_id: uuid.UUID | None = None
    source_cidr: str | None = Field(None, max_length=64)
    firmware_version: str | None = Field(None, pattern=r"^[0-9]+(\.[0-9]+){1,3}$")

    _v = field_validator("source_cidr")(_cidr)


class FazUpdate(In):
    name: Str255 | None = None
    site_id: uuid.UUID | None = None
    source_cidr: str | None = Field(None, max_length=64)
    firmware_version: str | None = Field(None, pattern=r"^[0-9]+(\.[0-9]+){1,3}$")
    is_active: bool | None = None

    _v = field_validator("source_cidr")(_cidr)


@router.get("/fortianalyzers", response_model=list[FazOut], summary="List registered FortiAnalyzers")
def list_faz(p: Principal = Depends(require("inventory.read")), db: Session = DB):
    return db.scalars(select(FortiAnalyzerInstance).order_by(FortiAnalyzerInstance.faz_id)).all()


@router.post("/fortianalyzers", response_model=FazOut, status_code=201,
             summary="Register a FortiAnalyzer (inventory record only; does not change the collector or the device)")
def create_faz(body: FazCreate, request: Request, p: Principal = Depends(require("inventory.manage")),
               db: Session = DB):
    if body.site_id and db.get(Site, body.site_id) is None:
        raise ApiError(422, "validation_error", "site_id does not exist")
    faz = FortiAnalyzerInstance(**body.model_dump())
    db.add(faz)
    try:
        db.flush()
    except IntegrityError as e:
        raise conflict(db, "faz_id") from e
    audit.record(db, actor_for(request, p), "fortianalyzer.create", resource_type="fortianalyzer",
                 resource_id=faz.id, details={"faz_id": faz.faz_id})
    db.refresh(faz)
    return faz


@router.patch("/fortianalyzers/{faz_pk}", response_model=FazOut, summary="Update a FortiAnalyzer registration")
def update_faz(faz_pk: uuid.UUID, body: FazUpdate, request: Request,
               p: Principal = Depends(require("inventory.manage")), db: Session = DB):
    faz = db.get(FortiAnalyzerInstance, faz_pk, with_for_update=True)
    if faz is None:
        raise not_found("fortianalyzer")
    sent = body.model_dump(exclude_unset=True)
    if sent.get("site_id") and db.get(Site, sent["site_id"]) is None:
        raise ApiError(422, "validation_error", "site_id does not exist")
    changes = apply_changes(faz, body)
    if changes:
        audit.record(db, actor_for(request, p), "fortianalyzer.update", resource_type="fortianalyzer",
                     resource_id=faz.id, details={"changes": changes})
        db.flush()
        db.refresh(faz)
    return faz


# --- System configuration ----------------------------------------------------------------
class ConfigOut(Out):
    key: str
    value: Any
    description: str | None
    version: int
    updated_at: datetime


class ConfigIn(In):
    value: dict = Field(description="JSON object. Never store secrets here.")
    description: str | None = Field(None, max_length=512)
    version: int | None = Field(None, description="Current version when updating; omit when creating")


@router.get("/config", response_model=list[ConfigOut], summary="List configuration entries")
def list_config(p: Principal = Depends(require("admin.config")), db: Session = DB):
    return db.scalars(select(SystemConfiguration).order_by(SystemConfiguration.key)).all()


@router.put("/config/{key}", response_model=ConfigOut, summary="Create or update a configuration entry")
def put_config(key: ConfigKey, body: ConfigIn, request: Request, p: Principal = Depends(require("admin.config")),
               db: Session = DB):
    if len(str(body.value)) > 16_000:
        raise ApiError(422, "validation_error", "value is too large")
    row = db.get(SystemConfiguration, key, with_for_update=True)
    if row is None:
        if body.version is not None:
            raise ApiError(409, "version_conflict", "The entry does not exist")
        row = SystemConfiguration(key=key, value=body.value, description=body.description, updated_by=p.user.id)
        db.add(row)
        action = "config.create"
    else:
        if body.version != row.version:
            raise ApiError(409, "version_conflict", "The entry was changed by someone else; reload and retry")
        row.value, row.version, row.updated_by = body.value, row.version + 1, p.user.id
        if body.description is not None:
            row.description = body.description
        action = "config.update"
    db.flush()
    # Values are not copied into the audit trail; the key and version identify the change.
    audit.record(db, actor_for(request, p), action, resource_type="config", resource_id=key,
                 details={"version": row.version})
    db.refresh(row)
    return row
