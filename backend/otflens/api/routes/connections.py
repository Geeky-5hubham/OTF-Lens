from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from otflens.api.deps import audit, current_user, get_db, perm
from otflens.db.models import Connection, Favorite, RecentTable, Secret, User
from otflens.domain.models import ConnectionProfile, TableFormat
from otflens.errors import Conflict, NotFound, PermissionDenied, ValidationFailed
from otflens.services import resolver, table_service
from otflens.services.connections import (
    build_authorized_storage,
    build_catalog,
    enforce_ref_policy,
    externalize_secrets,
    get_connection,
    public_view,
    store_secret,
    test_connection,
    to_profile,
    validate_profile,
    visible_connections,
)

router = APIRouter(prefix="/api/v1", tags=["connections"])


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = None
    shared: bool = False
    catalog_type: str = "path"
    catalog_config: dict[str, Any] = Field(default_factory=dict)
    storage_type: str = "s3"
    storage_config: dict[str, Any] = Field(default_factory=dict)
    allowed_prefixes: list[str] = Field(default_factory=list)


class TestIn(BaseModel):
    table: str | None = None


def _profile_from(body: ConnectionIn, db: Session, user: User, key: str) -> ConnectionProfile:
    enforce_ref_policy(db, body.catalog_config, user)
    enforce_ref_policy(db, body.storage_config, user)
    p = ConnectionProfile(
        name=body.name, description=body.description, shared=body.shared, catalog_type=body.catalog_type,
        catalog_config=externalize_secrets(db, body.catalog_config, f"{key}-catalog", user.id), storage_type=body.storage_type,
        storage_config=externalize_secrets(db, body.storage_config, f"{key}-storage", user.id), allowed_prefixes=body.allowed_prefixes,
    )
    validate_profile(p)
    return p


@router.get("/connections", summary="Connections visible to you (own, shared, demo)")
def list_connections(db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):
    owners = {u.id: u.username for u in db.scalars(select(User)).all()}
    return {"items": [public_view(c, owners.get(c.owner_id or -1)) for c in visible_connections(db, user)]}


@router.post("/connections", status_code=201, summary="Create a connection profile")
def create_connection(body: ConnectionIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):
    from otflens.auth.security import require

    if user.role not in ("admin", "connection_manager", "analyst"):
        raise PermissionDenied("Your role cannot create connections")
    if body.shared:
        require(user, "connections:share")
    if db.scalar(select(Connection).where(Connection.name == body.name, Connection.owner_id == user.id)):
        raise Conflict("You already have a connection with this name")
    p = _profile_from(body, db, user, f"u{user.id}-{body.name}")
    row = Connection(name=p.name, description=p.description, owner_id=user.id, shared=p.shared, catalog_type=p.catalog_type, catalog_config=p.catalog_config,
                     storage_type=p.storage_type, storage_config=p.storage_config, allowed_prefixes=p.allowed_prefixes)
    db.add(row)
    db.flush()
    audit(db, request, user, "connection.create", target_type="connection", target=str(row.id), details=public_view(row))
    return public_view(row, user.username)


@router.get("/connections/{conn_id}", summary="One connection")
def read_connection(conn_id: int, db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):
    return public_view(get_connection(db, user, conn_id))


@router.put("/connections/{conn_id}", summary="Update a connection (secrets are re-externalised)")
def update_connection(conn_id: int, body: ConnectionIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):
    from otflens.auth.security import require

    row = get_connection(db, user, conn_id, write=True)
    if body.shared and not row.shared:
        require(user, "connections:share")
    old_cfg, old_st = dict(row.catalog_config or {}), dict(row.storage_config or {})
    p = _profile_from(body, db, user, f"u{user.id}-{body.name}")
    # keep existing secret refs the client did not touch
    for k, v in old_cfg.items():
        if k.endswith("_ref") and k not in p.catalog_config and k.replace("_ref", "") not in body.catalog_config:
            p.catalog_config[k] = v
    for k, v in old_st.items():
        if k.endswith("_ref") and k not in p.storage_config and k.replace("_ref", "") not in body.storage_config:
            p.storage_config[k] = v
    row.name, row.description, row.shared = p.name, p.description, p.shared
    row.catalog_type, row.catalog_config, row.storage_type, row.storage_config = p.catalog_type, p.catalog_config, p.storage_type, p.storage_config
    row.allowed_prefixes = p.allowed_prefixes
    table_service.handle_cache.clear()
    audit(db, request, user, "connection.update", target_type="connection", target=str(row.id), details=public_view(row))
    return public_view(row, user.username)


@router.delete("/connections/{conn_id}", status_code=204, summary="Delete a connection")
def delete_connection(conn_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):
    row = get_connection(db, user, conn_id, write=True)
    if row.is_demo and user.role != "admin":
        raise PermissionDenied("Demo connections can only be removed by an administrator")
    audit(db, request, user, "connection.delete", target_type="connection", target=str(row.id), details={"name": row.name})
    db.delete(row)
    table_service.handle_cache.clear()


@router.post("/connections/{conn_id}/test", summary="Five-stage connectivity diagnostics for a saved connection")
def test_saved(conn_id: int, body: TestIn | None = None, request: Request = None, db: Session = Depends(get_db), user: User = Depends(perm("connections:read"))):  # type: ignore[assignment]
    row = get_connection(db, user, conn_id)
    res = test_connection(to_profile(row), resolver.resolver_for(db), table=body.table if body else None)
    audit(db, request, user, "connection.test", target_type="connection", target=str(conn_id), details={"ok": res["ok"]})
    return res


@router.post("/connections/test", summary="Test an unsaved connection definition (nothing is stored except secrets are discarded)")
def test_unsaved(body: ConnectionIn, table: str | None = None, db: Session = Depends(get_db), user: User = Depends(perm("connections:write"))):
    enforce_ref_policy(db, body.catalog_config, user)
    enforce_ref_policy(db, body.storage_config, user)
    p = ConnectionProfile(name=body.name, catalog_type=body.catalog_type, catalog_config=_inline_refs(body.catalog_config), storage_type=body.storage_type,
                          storage_config=_inline_refs(body.storage_config), allowed_prefixes=body.allowed_prefixes)
    validate_profile(p)
    base = resolver.resolver_for(db)

    def resolve(ref: str) -> str:
        return ref.split("=", 1)[1] if ref.startswith("transient://") else base(ref)

    return test_connection(p, resolve, table=table)


def _inline_refs(cfg: dict[str, Any]) -> dict[str, Any]:
    """For unsaved tests: raw credentials are used in memory only (via a transient env-like resolver) and never persisted."""
    from otflens.services.connections import RAW_SECRET_KEYS

    out = dict(cfg)
    for raw, ref_key in RAW_SECRET_KEYS.items():
        if raw in out:
            v = out.pop(raw)
            if v:
                out[ref_key] = f"transient://{raw}={v}"
    return out


class SecretIn(BaseModel):
    name: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.-]+$")
    value: str = Field(min_length=1)


@router.post("/secrets", status_code=201, tags=["connections"], summary="Store an encrypted secret and receive its secret:// reference")
def create_secret(body: SecretIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("secrets:write"))):
    existing = db.scalar(select(Secret).where(Secret.name == body.name))
    if existing is not None and existing.owner_id != user.id and user.role != "admin":
        raise Conflict("A secret with this name already exists", hint="Choose a different name.")
    ref = store_secret(db, body.name, body.value, user.id)
    audit(db, request, user, "secret.create", target_type="secret", target=body.name)
    return {"ref": ref}


@router.get("/secrets", summary="Secret names (never values); administrators see all, others only their own")
def list_secrets(db: Session = Depends(get_db), user: User = Depends(perm("secrets:write"))):
    q = select(Secret) if user.role == "admin" else select(Secret).where(Secret.owner_id == user.id)
    return {"items": [{"name": s.name, "ref": f"secret://{s.name}", "created_at": s.created_at.isoformat()} for s in db.scalars(q).all()]}


# ----------------------------------------------------------------------------- catalog browsing
def _catalog_for(db: Session, user: User, conn_id: int):
    row = get_connection(db, user, conn_id)
    p = to_profile(row)
    resolve = resolver.resolver_for(db)
    storage = build_authorized_storage(p, resolve)
    cat = build_catalog(p, resolve, storage)
    if cat is None:
        raise ValidationFailed("This connection has no catalog. Open tables by storage location instead.")
    return p, cat


@router.get("/connections/{conn_id}/namespaces", summary="List namespaces (lazy: one level at a time)")
def namespaces(conn_id: int, parent: str | None = Query(None, description="dot separated parent namespace"), db: Session = Depends(get_db),
               user: User = Depends(perm("tables:read"))):
    _, cat = _catalog_for(db, user, conn_id)
    parent_l = parent.split(".") if parent else None
    return {"items": [{"namespace": n, "name": ".".join(n)} for n in cat.list_namespaces(parent_l)]}


@router.get("/connections/{conn_id}/tables", summary="List tables of a namespace")
def tables(conn_id: int, namespace: str, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    _, cat = _catalog_for(db, user, conn_id)
    ents = cat.list_tables(namespace.split("."))
    return {"items": [{"ident": e.ident, "name": e.name, "namespace": e.namespace, "table_ref": table_service.make_table_ref(conn_id, e.ident),
                       "metadata_location": e.metadata_location, "format": e.format_hint.value if e.format_hint else None} for e in ents]}


class OpenIn(BaseModel):
    connection_id: int
    ident: str = Field(min_length=1, description="catalog identifier 'ns.table' or a storage location")


@router.post("/tables/open", summary="Open a table by catalog identifier or by storage path (format is auto-detected)")
def open_table(body: OpenIn, request: Request, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    ref = table_service.make_table_ref(body.connection_id, body.ident)
    ct = resolver.load_table(db, user, ref, force_reload=True)
    t = ct.handle.table()
    t.connection_id = body.connection_id
    existing = db.scalar(select(RecentTable).where(RecentTable.user_id == user.id, RecentTable.table_ref == ref))
    if existing:
        existing.opened_at = datetime.now(UTC)
    else:
        db.add(RecentTable(user_id=user.id, table_ref=ref, label=t.ident))
    audit(db, request, user, "table.open", target_type="table", target=ref, details={"ident": body.ident})
    return {"table_ref": ref, "table": t.model_dump(mode="json")}


@router.get("/search/tables", summary="Search tables across catalogs and by metadata")
def search_tables(q: str | None = None, fmt: str | None = Query(None, alias="format"), format_version: int | None = None, column: str | None = None,
                  partition_field: str | None = None, property: str | None = Query(None, description="key or key=value"),  # noqa: A002
                  updated_after_ms: int | None = None, connection_id: int | None = None, max_candidates: int = Query(200, le=1000),
                  db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    """Name filtering is cheap; metadata filters (format version, column, partition field, property, update time) load candidate tables'
    metadata (bounded by ``max_candidates``) and report when the candidate list was truncated."""
    metadata_filters = any(x is not None for x in (fmt, format_version, column, partition_field, property, updated_after_ms))
    results, scanned, truncated, errors = [], 0, False, []
    for c in visible_connections(db, user):
        if connection_id and c.id != connection_id:
            continue
        p = to_profile(c)
        if p.catalog_type == "path":
            continue
        resolve = resolver.resolver_for(db)
        try:
            storage = build_authorized_storage(p, resolve)
            cat = build_catalog(p, resolve, storage)
            assert cat is not None
            stack = [n for n in cat.list_namespaces()]
            seen: list[Any] = []
            while stack and len(seen) < max_candidates:
                ns = stack.pop()
                try:
                    sub = cat.list_namespaces(ns) if p.catalog_type != "glue" else []
                except Exception:  # noqa: BLE001 - catalogs without nested namespaces
                    sub = []
                stack += sub
                for e in cat.list_tables(ns):
                    if q and q.lower() not in e.ident.lower():
                        continue
                    seen.append(e)
                    if len(seen) >= max_candidates:
                        truncated = True
                        break
        except Exception as exc:  # noqa: BLE001
            errors.append({"connection": c.name, "error": getattr(exc, "message", type(exc).__name__)})
            continue
        for e in seen:
            item = {"connection_id": c.id, "connection": c.name, "ident": e.ident, "table_ref": table_service.make_table_ref(c.id, e.ident)}
            if metadata_filters:
                scanned += 1
                try:
                    ct = table_service.get_table(c.id, p, resolve, e.ident)
                except Exception as exc:  # noqa: BLE001
                    errors.append({"table": e.ident, "error": getattr(exc, "message", type(exc).__name__)})
                    continue
                if ct.handle.format == TableFormat.DELTA:
                    h = ct.handle
                    if fmt and fmt.lower() != "delta":
                        continue
                    if format_version and h.table().format_version != format_version:
                        continue
                    names = [path for path, _f in h.schemas[-1].flat().values()]
                    if column and not any(column.lower() in n.lower() for n in names):
                        continue
                    if partition_field and not any(partition_field.lower() in c.lower() for cols in h.partition_columns for c in cols):
                        continue
                    props = h.table().properties
                    if property:
                        k, _, v = property.partition("=")
                        if k not in props or (v and props[k] != v):
                            continue
                    last_ms = h.versions[-1].timestamp_ms
                    if updated_after_ms and (last_ms or 0) < updated_after_ms:
                        continue
                    item.update(format="delta", format_version=h.table().format_version, last_updated_ms=last_ms, location=h.location)
                    results.append(item)
                    continue
                md = ct.handle.md
                if fmt and fmt.lower() != "iceberg":
                    continue
                if format_version and md.format_version != format_version:
                    continue
                cur = md.current_schema
                names = [path for _, (path, _f) in (cur.flat().items() if cur else [])]
                if column and not any(column.lower() in n.lower() for n in names):
                    continue
                if partition_field and not any(partition_field.lower() in f.name.lower() for s in md.specs for f in s.fields):
                    continue
                if property:
                    k, _, v = property.partition("=")
                    if k not in md.properties or (v and md.properties[k] != v):
                        continue
                if updated_after_ms and (md.last_updated_ms or 0) < updated_after_ms:
                    continue
                item.update(format="iceberg", format_version=md.format_version, last_updated_ms=md.last_updated_ms, location=md.location)
            results.append(item)
    return {"items": results, "total": len(results), "metadata_tables_loaded": scanned, "candidates_truncated": truncated, "errors": errors}


# ----------------------------------------------------------------------------- favorites / recents
class FavoriteIn(BaseModel):
    table_ref: str
    label: str | None = None


@router.get("/favorites")
def favorites(db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"items": [{"table_ref": f.table_ref, "label": f.label} for f in db.scalars(select(Favorite).where(Favorite.user_id == user.id)).all()]}


@router.post("/favorites", status_code=201)
def add_favorite(body: FavoriteIn, db: Session = Depends(get_db), user: User = Depends(perm("tables:read"))):
    if not db.scalar(select(Favorite).where(Favorite.user_id == user.id, Favorite.table_ref == body.table_ref)):
        db.add(Favorite(user_id=user.id, table_ref=body.table_ref, label=body.label))
    return {"ok": True}


@router.delete("/favorites", status_code=204)
def remove_favorite(table_ref: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    db.execute(delete(Favorite).where(Favorite.user_id == user.id, Favorite.table_ref == table_ref))


@router.get("/recents")
def recents(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.scalars(select(RecentTable).where(RecentTable.user_id == user.id).order_by(RecentTable.opened_at.desc()).limit(20)).all()
    return {"items": [{"table_ref": r.table_ref, "label": r.label, "opened_at": r.opened_at.isoformat()} for r in rows]}


_ = NotFound
