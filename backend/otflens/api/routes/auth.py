from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import jwt
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.api.deps import COOKIE, audit, current_user, get_db, perm
from otflens.auth import providers
from otflens.auth.security import (
    PERMISSIONS,
    ROLES,
    authenticate_local,
    claims_summary,
    create_session,
    hash_password,
    revoke_session,
    upsert_external_user,
)
from otflens.config import get_settings
from otflens.db.models import User
from otflens.errors import AuthenticationFailed, Conflict, NotFound, ValidationFailed

router = APIRouter(prefix="/api/v1", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=500)
    provider: str = "local"  # local | ldap


def _set_cookie(resp: Response, token: str, exp: datetime) -> None:
    s = get_settings()
    resp.set_cookie(COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="lax", expires=exp, path="/")


@router.get("/auth/config", summary="Which sign-in methods are enabled (public)")
def auth_config():
    s = get_settings()
    return {"local": s.allow_local_auth, "ldap": providers.ldap_enabled(), "oidc": providers.oidc_enabled(), "demo_mode": s.demo_mode}


@router.post("/auth/login", summary="Sign in and receive a session token")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        if body.provider == "ldap":
            ident = providers.ldap_authenticate(body.username, body.password)
            user = upsert_external_user(db, ident["username"], source="ldap", role=ident["role"], display_name=ident["display_name"], email=ident["email"])
        elif body.provider == "local":
            user = authenticate_local(db, body.username, body.password)
        else:
            raise ValidationFailed("provider must be 'local' or 'ldap'")
    except AuthenticationFailed:
        audit(db, request, body.username, "auth.login_failed", target_type="user", target=body.username)
        db.commit()
        raise
    token, exp = create_session(db, user, request.headers.get("user-agent"))
    audit(db, request, user, "auth.login", target_type="user", target=user.username, details={"provider": body.provider})
    _set_cookie(response, token, exp)
    return {"access_token": token, "token_type": "bearer", "expires_at": exp.isoformat(), "user": claims_summary(user)}


@router.post("/auth/logout", summary="Revoke the current session")
def logout(request: Request, response: Response, db: Session = Depends(get_db), user: User = Depends(current_user)):
    tok = request.cookies.get(COOKIE) or request.headers.get("authorization", "")[7:]
    revoke_session(db, tok)
    audit(db, request, user, "auth.logout")
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me", summary="Current user and permissions")
def me(user: User = Depends(current_user)):
    return claims_summary(user)


@router.get("/auth/oidc/login", summary="Start OIDC sign-in (redirects to the identity provider)")
def oidc_login():
    url, state, nonce = providers.oidc_authorization_url()
    s = get_settings()
    resp = RedirectResponse(url, status_code=302)
    signed = jwt.encode({"state": state, "nonce": nonce, "exp": datetime.now(UTC).timestamp() + 600}, s.secret_key or "otflens-insecure-dev-key-change-me-0123456789abcdef", algorithm="HS256")
    resp.set_cookie("otflens_oidc", signed, httponly=True, secure=s.cookie_secure, samesite="lax", max_age=600, path="/api/v1/auth/oidc")
    return resp


@router.get("/auth/oidc/callback", summary="OIDC redirect target")
def oidc_callback(request: Request, code: str, state: str, db: Session = Depends(get_db)):
    s = get_settings()
    raw = request.cookies.get("otflens_oidc")
    if not raw:
        raise AuthenticationFailed("OIDC login session missing or expired")
    try:
        c = jwt.decode(raw, s.secret_key or "otflens-insecure-dev-key-change-me-0123456789abcdef", algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise AuthenticationFailed("OIDC login session invalid") from exc
    ident = providers.oidc_complete(code, state, c["state"], c["nonce"])
    user = upsert_external_user(db, ident["username"], source="oidc", role=ident["role"], display_name=ident["display_name"], email=ident["email"])
    token, exp = create_session(db, user, request.headers.get("user-agent"))
    audit(db, request, user, "auth.login", target_type="user", target=user.username, details={"provider": "oidc"})
    resp = RedirectResponse("/", status_code=302)
    _set_cookie(resp, token, exp)
    resp.delete_cookie("otflens_oidc", path="/api/v1/auth/oidc")
    return resp


# ----------------------------------------------------------------------------- user administration
class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=120, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str
    role: str = "viewer"
    display_name: str | None = None
    email: str | None = None


class UserPatch(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    password: str | None = None
    display_name: str | None = None


def _user_view(u: User) -> dict[str, Any]:
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "email": u.email, "role": u.role, "is_active": u.is_active,
            "auth_source": u.auth_source, "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/admin/users", tags=["admin"], summary="List users")
def list_users(db: Session = Depends(get_db), _: User = Depends(perm("admin:users"))):
    return {"items": [_user_view(u) for u in db.scalars(select(User).order_by(User.username)).all()], "roles": list(ROLES),
            "permissions": {r: sorted(p) for r, p in PERMISSIONS.items()}}


@router.post("/admin/users", tags=["admin"], status_code=201, summary="Create a local user")
def create_user(body: UserIn, request: Request, db: Session = Depends(get_db), admin: User = Depends(perm("admin:users"))):
    if body.role not in ROLES:
        raise ValidationFailed(f"role must be one of {ROLES}")
    if db.scalar(select(User).where(User.username == body.username)):
        raise Conflict("Username already exists")
    u = User(username=body.username, password_hash=hash_password(body.password), role=body.role, display_name=body.display_name, email=body.email)
    db.add(u)
    db.flush()
    audit(db, request, admin, "admin.user_create", target_type="user", target=u.username, details={"role": u.role})
    return _user_view(u)


@router.patch("/admin/users/{user_id}", tags=["admin"], summary="Change role / activation / password")
def patch_user(user_id: int, body: UserPatch, request: Request, db: Session = Depends(get_db), admin: User = Depends(perm("admin:users"))):
    u = db.get(User, user_id)
    if u is None:
        raise NotFound("User not found")
    changes: dict[str, Any] = {}
    if body.role is not None:
        if body.role not in ROLES:
            raise ValidationFailed(f"role must be one of {ROLES}")
        if u.id == admin.id and body.role != "admin":
            raise ValidationFailed("You cannot remove your own administrator role")
        u.role = body.role
        changes["role"] = body.role
    if body.is_active is not None:
        if u.id == admin.id and not body.is_active:
            raise ValidationFailed("You cannot deactivate yourself")
        u.is_active = body.is_active
        changes["is_active"] = body.is_active
    if body.password:
        if u.auth_source != "local":
            raise ValidationFailed("Password is managed by the external identity provider")
        u.password_hash = hash_password(body.password)
        changes["password"] = "reset"
    if body.display_name is not None:
        u.display_name = body.display_name
    audit(db, request, admin, "admin.user_update", target_type="user", target=u.username, details=changes)
    return _user_view(u)
