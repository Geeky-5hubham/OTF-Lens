"""FastAPI dependencies: DB session, authentication, authorisation, auditing, pagination."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, Query, Request
from sqlalchemy.orm import Session

from otflens.auth.security import decode_token, require
from otflens.config import get_settings
from otflens.db.models import AuditLog, User
from otflens.db.session import get_sessionmaker
from otflens.errors import AuthenticationFailed
from otflens.observability import correlation_id
from otflens.secure import redact

COOKIE = "otflens_session"


def get_db() -> Iterator[Session]:
    db = get_sessionmaker()()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _token_from(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE)


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = _token_from(request)
    if not token:
        raise AuthenticationFailed("Authentication required", hint="Sign in, or send 'Authorization: Bearer <token>'.")
    user = decode_token(db, token)
    request.state.user = user.username
    # CSRF defence for cookie-authenticated, state-changing requests: require a custom header browsers cannot send cross-site
    if request.method not in ("GET", "HEAD", "OPTIONS") and not request.headers.get("authorization") and request.headers.get("x-requested-with") != "otflens":
        from otflens.errors import PermissionDenied

        raise PermissionDenied("Missing CSRF header", hint="Send 'X-Requested-With: otflens' with cookie-authenticated requests.")
    return user


def perm(name: str):
    def dep(user: User = Depends(current_user)) -> User:
        require(user, name)
        return user

    return dep


def audit(db: Session, request: Request | None, user: User | str | None, action: str, *, target_type: str | None = None, target: str | None = None,
          details: dict[str, Any] | None = None) -> None:
    uname = user if isinstance(user, str) or user is None else user.username
    ip = None
    if request is not None and request.client:
        ip = request.headers.get("x-forwarded-for", request.client.host).split(",")[0].strip()[:64]
    db.add(AuditLog(username=uname, action=action, target_type=target_type, target=(target or "")[:590], ip=ip, correlation_id=correlation_id.get(),
                    details=redact(details or {})))


@dataclass
class Page:
    offset: int
    limit: int


def page_params(offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1)) -> Page:
    s = get_settings()
    return Page(offset, min(limit or s.default_page_size, s.max_page_size))


def envelope(items: list[Any], total: int, page: Page, **extra: Any) -> dict[str, Any]:
    return {"items": items, "total": total, "offset": page.offset, "limit": page.limit, **extra}
