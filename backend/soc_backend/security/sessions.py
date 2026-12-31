"""Server-side sessions. The cookie holds a random token; the database holds only its SHA-256."""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..config import Settings
from ..models import UserSession


def now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(db: Session, settings: Settings, user_id, ip: str | None, user_agent: str | None) -> tuple[str, UserSession]:
    token = secrets.token_urlsafe(48)
    t = now()
    row = UserSession(token_hash=_hash(token), user_id=user_id, csrf_token=secrets.token_urlsafe(32),
                      last_seen_at=t, idle_expires_at=t + timedelta(minutes=settings.session_idle_minutes),
                      absolute_expires_at=t + timedelta(hours=settings.session_absolute_hours),
                      ip=ip, user_agent=(user_agent or "")[:512] or None)
    db.add(row)
    return token, row


def lookup(db: Session, settings: Settings, token: str) -> UserSession | None:
    """Return the live session for a cookie value and extend its idle timeout."""
    row = db.get(UserSession, _hash(token))
    t = now()
    if row is None or row.revoked_at is not None or row.idle_expires_at <= t or row.absolute_expires_at <= t:
        return None
    # Avoid a write on every request: refresh at most once a minute.
    if (t - row.last_seen_at).total_seconds() >= 60:
        row.last_seen_at = t
        row.idle_expires_at = min(t + timedelta(minutes=settings.session_idle_minutes), row.absolute_expires_at)
    return row


def revoke(db: Session, token: str) -> bool:
    r = db.execute(update(UserSession).where(UserSession.token_hash == _hash(token), UserSession.revoked_at.is_(None))
                   .values(revoked_at=now()))
    return r.rowcount > 0


def revoke_all_for_user(db: Session, user_id) -> int:
    r = db.execute(update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
                   .values(revoked_at=now()))
    return r.rowcount


def purge_expired(db: Session) -> int:
    r = db.execute(delete(UserSession).where(UserSession.absolute_expires_at < now() - timedelta(days=1)))
    return r.rowcount


def active_count(db: Session, user_id) -> int:
    t = now()
    return len(db.scalars(select(UserSession.token_hash).where(
        UserSession.user_id == user_id, UserSession.revoked_at.is_(None),
        UserSession.idle_expires_at > t, UserSession.absolute_expires_at > t)).all())
