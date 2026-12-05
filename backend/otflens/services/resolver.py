"""Resolve a table_ref for a user (permission-checked) and runtime settings overrides."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.config import get_settings
from otflens.db.models import Setting, User
from otflens.errors import ValidationFailed
from otflens.secure import resolve_secret_ref
from otflens.services import table_service
from otflens.services.analysis import DEFAULT_THRESHOLDS
from otflens.services.connections import db_secret_lookup, get_connection, to_profile

SETTING_BOUNDS: dict[str, tuple[int, int]] = {
    "max_row_preview": (1, 10_000), "max_download_bytes": (1024, 50 * 1024**3), "query_timeout_seconds": (1, 3600), "cache_ttl_seconds": (1, 86_400),
    "worker_concurrency": (1, 64), "max_page_size": (10, 10_000), "default_page_size": (1, 1000), "audit_retention_days": (1, 3650),
    "manifest_read_concurrency": (1, 64),
}


def resolver_for(db: Session):
    lookup = db_secret_lookup(db)
    return lambda ref: resolve_secret_ref(ref, lookup)


def load_table(db: Session, user: User, table_ref: str, *, force_reload: bool = False, write: bool = False) -> table_service.CachedTable:
    conn_id, ident = table_service.parse_table_ref(table_ref)
    row = get_connection(db, user, conn_id, write=write)
    return table_service.get_table(conn_id, to_profile(row), resolver_for(db), ident, force_reload=force_reload)


def load_iceberg_table(db: Session, user: User, table_ref: str, feature: str, *, force_reload: bool = False) -> table_service.CachedTable:
    """Like ``load_table`` for features that only understand Iceberg; other formats get a clear, actionable error."""
    ct = load_table(db, user, table_ref, force_reload=force_reload)
    table_service.require_iceberg(ct.handle, feature)
    return ct


def apply_overrides(db: Session) -> dict[str, Any]:
    """Copy DB overrides onto the in-process settings object (administrator-configurable limits)."""
    s = get_settings()
    applied = {}
    for row in db.scalars(select(Setting)).all():
        if row.key in SETTING_BOUNDS and isinstance(row.value, int):
            setattr(s, row.key, row.value)
            applied[row.key] = row.value
    return applied


def effective_settings(db: Session) -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = {k: getattr(s, k) for k in SETTING_BOUNDS}
    rows = {r.key: r.value for r in db.scalars(select(Setting)).all()}
    out["thresholds"] = {**DEFAULT_THRESHOLDS, **(rows.get("thresholds") or {})}
    out["scoring"] = rows.get("scoring") or {}
    out["bounds"] = {k: list(v) for k, v in SETTING_BOUNDS.items()}
    return out


def update_settings(db: Session, changes: dict[str, Any], username: str) -> dict[str, Any]:
    for k, v in changes.items():
        if k in SETTING_BOUNDS:
            lo, hi = SETTING_BOUNDS[k]
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValidationFailed(f"'{k}' must be an integer between {lo} and {hi}")
            _put(db, k, v, username)
        elif k == "thresholds":
            if not isinstance(v, dict):
                raise ValidationFailed("thresholds must be an object")
            unknown = [t for t in v if t not in DEFAULT_THRESHOLDS]
            if unknown:
                raise ValidationFailed(f"Unknown threshold(s): {', '.join(unknown)}", hint=f"Known: {', '.join(DEFAULT_THRESHOLDS)}")
            for t, val in v.items():
                if not isinstance(val, int | float) or isinstance(val, bool) or val < 0:
                    raise ValidationFailed(f"threshold '{t}' must be a non-negative number")
            _put(db, "thresholds", v, username)
        elif k == "scoring":
            if not isinstance(v, dict):
                raise ValidationFailed("scoring must be an object")
            _put(db, "scoring", v, username)
        else:
            raise ValidationFailed(f"Unknown setting '{k}'")
    db.flush()
    apply_overrides(db)
    return effective_settings(db)


def _put(db: Session, key: str, value: Any, username: str) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value, updated_by=username))
    else:
        row.value, row.updated_by = value, username


def thresholds(db: Session) -> dict[str, Any]:
    rows = {r.key: r.value for r in db.scalars(select(Setting).where(Setting.key.in_(["thresholds"]))).all()}
    return {**DEFAULT_THRESHOLDS, **(rows.get("thresholds") or {})}


def scoring(db: Session) -> dict[str, Any]:
    row = db.get(Setting, "scoring")
    return (row.value if row else None) or {}
