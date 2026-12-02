"""Authentication, sessions and role-based access control."""

from __future__ import annotations

import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.config import get_settings
from otflens.db.models import SessionToken, User
from otflens.errors import AuthenticationFailed, PermissionDenied, ValidationFailed

ROLES = ("viewer", "analyst", "connection_manager", "admin")

PERMISSIONS: dict[str, set[str]] = {
    "viewer": {"connections:read", "tables:read", "investigations:read", "jobs:read"},
    "analyst": {"connections:read", "tables:read", "investigations:read", "investigations:write", "downloads:files", "reports:generate",
                "jobs:read", "jobs:run", "planners:run", "alerts:read"},
    "connection_manager": {"connections:read", "connections:write", "connections:share", "tables:read", "investigations:read",
                           "investigations:write", "downloads:files", "reports:generate", "jobs:read", "jobs:run", "planners:run",
                           "alerts:read", "alerts:write", "secrets:write"},
    "admin": {"*"},
}

MIN_PASSWORD = 10
LOCK_AFTER = 5  # defaults; overridable with OTFLENS_LOGIN_LOCK_AFTER / OTFLENS_LOGIN_LOCK_MINUTES
LOCK_MINUTES = 15
_PW_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d).{10,}$")


def has_permission(role: str, perm: str) -> bool:
    perms = PERMISSIONS.get(role, set())
    return "*" in perms or perm in perms


def require(user: User, perm: str) -> None:
    if not has_permission(user.role, perm):
        raise PermissionDenied(f"Your role '{user.role}' does not allow '{perm}'", hint="Ask an administrator to change your role.")


def hash_password(pw: str) -> str:
    if not _PW_RE.match(pw or ""):
        raise ValidationFailed(f"Password must be at least {MIN_PASSWORD} characters and contain letters and digits")
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(rounds=12)).decode()


def verify_password(pw: str, hashed: str | None) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except ValueError:
        return False


def _key() -> str:
    key = get_settings().secret_key
    if not key:
        if get_settings().is_production:
            raise RuntimeError("OTFLENS_SECRET_KEY must be set in production")
        key = "otflens-insecure-dev-key-change-me-0123456789abcdef"
    return key


def create_session(db: Session, user: User, user_agent: str | None = None) -> tuple[str, datetime]:
    ttl = get_settings().session_ttl_minutes
    jti = uuid.uuid4().hex
    exp = datetime.now(UTC) + timedelta(minutes=ttl)
    db.add(SessionToken(jti=jti, user_id=user.id, expires_at=exp, user_agent=(user_agent or "")[:300]))
    token = jwt.encode({"sub": user.username, "uid": user.id, "role": user.role, "jti": jti, "exp": exp, "iat": datetime.now(UTC)}, _key(), algorithm="HS256")
    return token, exp


def decode_token(db: Session, token: str) -> User:
    try:
        claims = jwt.decode(token, _key(), algorithms=["HS256"], options={"require": ["exp", "jti", "uid"]})
    except jwt.ExpiredSignatureError as exc:
        raise AuthenticationFailed("Session expired", hint="Sign in again.") from exc
    except jwt.PyJWTError as exc:
        raise AuthenticationFailed("Invalid session token") from exc
    sess = db.get(SessionToken, claims["jti"])
    if sess is None or sess.revoked:
        raise AuthenticationFailed("Session has been revoked", hint="Sign in again.")
    user = db.get(User, claims["uid"])
    if user is None or not user.is_active:
        raise AuthenticationFailed("Account is disabled")
    return user


def revoke_session(db: Session, token: str) -> None:
    try:
        claims = jwt.decode(token, _key(), algorithms=["HS256"], options={"verify_exp": False})
    except jwt.PyJWTError:
        return
    sess = db.get(SessionToken, claims.get("jti"))
    if sess:
        sess.revoked = True


def authenticate_local(db: Session, username: str, password: str) -> User:
    settings = get_settings()
    generic = AuthenticationFailed("Invalid username or password")
    if not settings.allow_local_auth:
        raise AuthenticationFailed("Local sign-in is disabled", hint="Use single sign-on.")
    user = db.scalar(select(User).where(User.username == username))
    if user is None or user.auth_source != "local":
        bcrypt.checkpw(b"x", bcrypt.hashpw(b"y", bcrypt.gensalt(rounds=4)))  # equalise timing
        raise generic
    now = datetime.now(UTC)
    lock_after = settings.login_lock_after
    lock_minutes = settings.login_lock_minutes
    if user.locked_until and user.locked_until.replace(tzinfo=UTC) > now:
        left = max(1, int((user.locked_until.replace(tzinfo=UTC) - now).total_seconds() // 60) + 1)
        raise AuthenticationFailed("Account temporarily locked after repeated failed sign-ins", hint=f"Try again in about {left} minute(s), or ask an administrator to unlock it.")
    if not user.is_active or not verify_password(password, user.password_hash):
        user.failed_logins = (user.failed_logins or 0) + 1
        if user.failed_logins >= lock_after:
            user.locked_until = now + timedelta(minutes=lock_minutes)
            user.failed_logins = 0
        db.commit()
        raise generic
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    return user


def upsert_external_user(db: Session, username: str, *, source: str, role: str, display_name: str | None = None, email: str | None = None) -> User:
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        user = User(username=username, auth_source=source, role=role, display_name=display_name, email=email)
        db.add(user)
    elif user.auth_source != source:
        raise AuthenticationFailed("A different kind of account already uses this username")
    else:
        user.role = role
        user.display_name = display_name or user.display_name
        user.email = email or user.email
    user.last_login_at = datetime.now(UTC)
    if not user.is_active:
        raise AuthenticationFailed("Account is disabled")
    db.flush()
    return user


def bootstrap_admin(db: Session) -> str | None:
    """Create the initial admin. Returns a generated password only when none was configured (dev convenience, logged once)."""
    settings = get_settings()
    if db.scalar(select(User.id).limit(1)) is not None:
        return None
    pw = settings.bootstrap_admin_password
    generated = None
    if not pw:
        if settings.is_production:
            raise RuntimeError("Set OTFLENS_BOOTSTRAP_ADMIN_PASSWORD for the first start in production")
        pw = generated = secrets.token_urlsafe(12) + "9"
    db.add(User(username=settings.bootstrap_admin_user, display_name="Administrator", role="admin", password_hash=hash_password(pw)))
    db.flush()
    return generated


def map_role(candidates: list[str] | str | None, mapping: dict[str, str] | None = None, default: str = "viewer") -> str:
    vals = [candidates] if isinstance(candidates, str) else list(candidates or [])
    best = default
    for v in vals:
        r = (mapping or {}).get(v, v if v in ROLES else None)
        if r in ROLES and ROLES.index(r) > ROLES.index(best):
            best = r
    return best


def claims_summary(user: User) -> dict[str, Any]:
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "email": user.email, "role": user.role,
            "permissions": sorted(PERMISSIONS.get(user.role, set())), "auth_source": user.auth_source}
