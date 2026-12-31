"""/api/v1/sites and /api/v1/firewalls — inventory."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit
from ..deps import Principal, actor_for, DB, require
from ..errors import ApiError, not_found
from ..models import Firewall, FirewallMetadata, FortiAnalyzerInstance, Site
from ..pagination import Page, PageParams, paginate
from ..schemas import Code, In, Out, Str255

sites = APIRouter(prefix="/sites", tags=["sites"])
firewalls = APIRouter(prefix="/firewalls", tags=["firewalls"])

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
MetaKey = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
MetaValue = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)]


def conflict(db: Session, what: str) -> ApiError:
    db.rollback()
    return ApiError(409, "conflict", f"{what} already exists")


def apply_changes(obj, body: In) -> dict:
    changes = {}
    for f, new in body.model_dump(exclude_unset=True).items():
        if new != getattr(obj, f):
            changes[f] = {"from": getattr(obj, f), "to": new}
            setattr(obj, f, new)
    return {k: {a: (str(b) if isinstance(b, uuid.UUID) else b) for a, b in v.items()} for k, v in changes.items()}


# --- Sites ------------------------------------------------------------------------
class SiteOut(Out):
    id: uuid.UUID
    code: str
    name: str
    country: str | None
    timezone: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SiteCreate(In):
    code: Code
    name: Str255
    country: Short | None = None
    timezone: Short | None = None


class SiteUpdate(In):
    name: Str255 | None = None
    country: Short | None = None
    timezone: Short | None = None
    is_active: bool | None = None


@sites.get("", response_model=Page[SiteOut], summary="List sites")
def list_sites(active: bool | None = None, page: PageParams = Depends(),
               p: Principal = Depends(require("inventory.read")), db: Session = DB):
    stmt = select(Site)
    if active is not None:
        stmt = stmt.where(Site.is_active == active)
    rows, total = paginate(db, stmt.order_by(Site.code), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


@sites.post("", response_model=SiteOut, status_code=201, summary="Create a site")
def create_site(body: SiteCreate, request: Request, p: Principal = Depends(require("inventory.manage")),
                db: Session = DB):
    site = Site(**body.model_dump())
    db.add(site)
    try:
        db.flush()
    except IntegrityError as e:
        raise conflict(db, "site code") from e
    audit.record(db, actor_for(request, p), "site.create", resource_type="site", resource_id=site.id,
                 details={"code": site.code})
    db.refresh(site)
    return site


@sites.get("/{site_id}", response_model=SiteOut, summary="Get one site")
def get_site(site_id: uuid.UUID, p: Principal = Depends(require("inventory.read")), db: Session = DB):
    site = db.get(Site, site_id)
    if site is None:
        raise not_found("site")
    return site


@sites.patch("/{site_id}", response_model=SiteOut, summary="Update a site")
def update_site(site_id: uuid.UUID, body: SiteUpdate, request: Request,
                p: Principal = Depends(require("inventory.manage")), db: Session = DB):
    site = db.get(Site, site_id, with_for_update=True)
    if site is None:
        raise not_found("site")
    changes = apply_changes(site, body)
    if changes:
        audit.record(db, actor_for(request, p), "site.update", resource_type="site", resource_id=site.id,
                     details={"changes": changes})
        db.flush()
        db.refresh(site)
    return site


# --- Firewalls ----------------------------------------------------------------------
class FirewallOut(Out):
    id: uuid.UUID
    devid: str
    name: str | None
    site_id: uuid.UUID | None
    fortianalyzer_id: uuid.UUID | None
    is_active: bool
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime
    updated_at: datetime


class FirewallDetail(FirewallOut):
    metadata: dict[str, str]


class FirewallCreate(In):
    devid: Code
    name: Str255 | None = None
    site_id: uuid.UUID | None = None
    fortianalyzer_id: uuid.UUID | None = None


class FirewallUpdate(In):
    name: Str255 | None = None
    site_id: uuid.UUID | None = None
    fortianalyzer_id: uuid.UUID | None = None
    is_active: bool | None = None


class MetaIn(In):
    value: MetaValue


def _check_refs(db: Session, site_id, faz_id) -> None:
    if site_id is not None and db.get(Site, site_id) is None:
        raise ApiError(422, "validation_error", "site_id does not exist")
    if faz_id is not None and db.get(FortiAnalyzerInstance, faz_id) is None:
        raise ApiError(422, "validation_error", "fortianalyzer_id does not exist")


def _detail(fw: Firewall) -> FirewallDetail:
    return FirewallDetail(**FirewallOut.model_validate(fw).model_dump(), metadata={m.key: m.value for m in fw.meta})


@firewalls.get("", response_model=Page[FirewallOut], summary="List firewalls")
def list_firewalls(site_id: uuid.UUID | None = None, active: bool | None = None,
                   q: str | None = Query(None, min_length=2, max_length=64, description="Search in serial and name"),
                   page: PageParams = Depends(), p: Principal = Depends(require("inventory.read")),
                   db: Session = DB):
    stmt = select(Firewall)
    if site_id:
        stmt = stmt.where(Firewall.site_id == site_id)
    if active is not None:
        stmt = stmt.where(Firewall.is_active == active)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(or_(Firewall.devid.ilike(like, escape="\\"), Firewall.name.ilike(like, escape="\\")))
    rows, total = paginate(db, stmt.order_by(Firewall.devid), page)
    return Page(items=rows, total=total, limit=page.limit, offset=page.offset)


@firewalls.post("", response_model=FirewallDetail, status_code=201, summary="Register a firewall")
def create_firewall(body: FirewallCreate, request: Request, p: Principal = Depends(require("inventory.manage")),
                    db: Session = DB):
    _check_refs(db, body.site_id, body.fortianalyzer_id)
    fw = Firewall(**body.model_dump())
    db.add(fw)
    try:
        db.flush()
    except IntegrityError as e:
        raise conflict(db, "firewall serial") from e
    audit.record(db, actor_for(request, p), "firewall.create", resource_type="firewall", resource_id=fw.id,
                 details={"devid": fw.devid})
    db.refresh(fw)
    return _detail(fw)


@firewalls.get("/{firewall_id}", response_model=FirewallDetail, summary="Get one firewall with its metadata")
def get_firewall(firewall_id: uuid.UUID, p: Principal = Depends(require("inventory.read")),
                 db: Session = DB):
    fw = db.get(Firewall, firewall_id)
    if fw is None:
        raise not_found("firewall")
    return _detail(fw)


@firewalls.patch("/{firewall_id}", response_model=FirewallDetail, summary="Update a firewall")
def update_firewall(firewall_id: uuid.UUID, body: FirewallUpdate, request: Request,
                    p: Principal = Depends(require("inventory.manage")), db: Session = DB):
    fw = db.get(Firewall, firewall_id, with_for_update=True)
    if fw is None:
        raise not_found("firewall")
    sent = body.model_dump(exclude_unset=True)
    _check_refs(db, sent.get("site_id"), sent.get("fortianalyzer_id"))
    changes = apply_changes(fw, body)
    if changes:
        audit.record(db, actor_for(request, p), "firewall.update", resource_type="firewall", resource_id=fw.id,
                     details={"changes": changes})
        db.flush()
        db.refresh(fw)
    return _detail(fw)


@firewalls.put("/{firewall_id}/metadata/{key}", response_model=FirewallDetail, summary="Set one metadata value")
def set_metadata(firewall_id: uuid.UUID, key: MetaKey, body: MetaIn, request: Request,
                 p: Principal = Depends(require("inventory.manage")), db: Session = DB):
    fw = db.get(Firewall, firewall_id, with_for_update=True)
    if fw is None:
        raise not_found("firewall")
    row = next((m for m in fw.meta if m.key == key), None)
    if row is None:
        fw.meta.append(FirewallMetadata(key=key, value=body.value))
    else:
        row.value = body.value
    audit.record(db, actor_for(request, p), "firewall.metadata.set", resource_type="firewall", resource_id=fw.id,
                 details={"key": key})
    db.flush()
    db.refresh(fw)
    return _detail(fw)


@firewalls.delete("/{firewall_id}/metadata/{key}", response_model=FirewallDetail, summary="Remove one metadata value")
def delete_metadata(firewall_id: uuid.UUID, key: MetaKey, request: Request,
                    p: Principal = Depends(require("inventory.manage")), db: Session = DB):
    fw = db.get(Firewall, firewall_id, with_for_update=True)
    if fw is None:
        raise not_found("firewall")
    row = next((m for m in fw.meta if m.key == key), None)
    if row is None:
        raise not_found("metadata key")
    fw.meta.remove(row)
    audit.record(db, actor_for(request, p), "firewall.metadata.delete", resource_type="firewall", resource_id=fw.id,
                 details={"key": key})
    db.flush()
    db.refresh(fw)
    return _detail(fw)
