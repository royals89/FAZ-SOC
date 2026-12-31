"""Limit/offset pagination with a hard page-size cap."""

from __future__ import annotations

from typing import Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

T = TypeVar("T")
MAX_LIMIT = 200


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class PageParams:
    def __init__(self, limit: int = Query(50, ge=1, le=MAX_LIMIT), offset: int = Query(0, ge=0, le=1_000_000)):
        self.limit, self.offset = limit, offset


def paginate(db: Session, stmt: Select, params: PageParams, *, scalars: bool = True) -> tuple[list, int]:
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))
    q = stmt.limit(params.limit).offset(params.offset)
    rows = db.scalars(q).all() if scalars else db.execute(q).all()
    return list(rows), total or 0
