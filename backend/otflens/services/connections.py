"""Connection profiles: secret handling, storage/catalog factories and the five-stage connectivity diagnostics."""

from __future__ import annotations

import re
import secrets as pysecrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.config import get_settings
from otflens.db.models import Connection, Secret, User
from otflens.domain.models import ConnectionProfile
from otflens.errors import NotFound, OtfLensError, PermissionDenied, ValidationFailed
from otflens.plugins.base import CatalogPlugin, get_registry
from otflens.secure import (
    decrypt_secret,
    encrypt_secret,
    redact,
    redact_text,
    validate_outbound_url,
)
from otflens.storage.base import AuthorizedStorage, StorageBackend
from otflens.storage.local import LocalStorage
from otflens.storage.paths import local_to_uri, normalize_uri

# raw credential keys accepted by the API; they are converted into <key>_ref secret references on save
RAW_SECRET_KEYS = {
    "access_key_id": "access_key_id_ref", "secret_access_key": "secret_access_key_ref", "session_token": "session_token_ref",
    "token": "token_ref", "credential": "credential_ref",
}
CATALOG_TYPES = ("rest", "glue", "filesystem", "path")
STORAGE_TYPES = ("s3", "minio", "local")


def db_secret_lookup(db: Session):
    def lookup(name: str) -> str | None:
        row = db.scalar(select(Secret).where(Secret.name == name))
        return decrypt_secret(row.ciphertext) if row else None

    return lookup


def store_secret(db: Session, name: str, value: str, owner_id: int | None) -> str:
    if not value:
        raise ValidationFailed("Secret value must not be empty")
    row = db.scalar(select(Secret).where(Secret.name == name))
    if row:
        row.ciphertext = encrypt_secret(value)
    else:
        db.add(Secret(name=name, ciphertext=encrypt_secret(value), owner_id=owner_id))
    db.flush()
    return f"secret://{name}"


def externalize_secrets(db: Session, cfg: dict[str, Any], prefix: str, owner_id: int | None) -> dict[str, Any]:
    """Replace raw credentials with secret:// references; raw values never reach the connection row."""
    out = dict(cfg or {})
    for raw, ref_key in RAW_SECRET_KEYS.items():
        if raw in out:
            value = out.pop(raw)
            if value:
                out[ref_key] = store_secret(db, f"{prefix}-{raw}-{pysecrets.token_hex(3)}", str(value), owner_id)
    for k, v in list(out.items()):
        if k.endswith("_ref") and v and not re.match(r"^(env|secret|local)://\S+$", str(v)):
            raise ValidationFailed(f"'{k}' must be a secret reference (env://, secret://, local://)", hint="Pass raw values using the un-suffixed key instead.")
    return out


def enforce_ref_policy(db: Session, cfg: dict[str, Any], user: User) -> None:
    """Stop non-admins from pointing a connection at secrets that are not theirs (another user's secret://,
    or server-side env:// / local:// values when the host disallows them)."""
    if user.role == "admin":
        return
    allow_server = get_settings().allow_server_secret_refs
    for k, v in (cfg or {}).items():
        if not k.endswith("_ref") or not v:
            continue
        ref = str(v)
        if ref.startswith(("env://", "local://")) and not allow_server:
            raise PermissionDenied(f"'{k}': env:// and local:// references are disabled on this server",
                                   hint="Enter the credential value itself; it is stored encrypted.")
        if ref.startswith("secret://"):
            row = db.scalar(select(Secret).where(Secret.name == ref[len("secret://"):]))
            if row is not None and row.owner_id != user.id:
                raise PermissionDenied(f"'{k}' references a secret you do not own")


def validate_profile(p: ConnectionProfile) -> None:
    if p.catalog_type not in CATALOG_TYPES:
        raise ValidationFailed(f"Unsupported catalog type '{p.catalog_type}'", hint=f"Supported: {', '.join(CATALOG_TYPES)}")
    if p.storage_type not in STORAGE_TYPES:
        raise ValidationFailed(f"Unsupported storage type '{p.storage_type}'", hint=f"Supported: {', '.join(STORAGE_TYPES)}")
    for u in (p.catalog_config.get("uri"), p.storage_config.get("endpoint_url"), p.catalog_config.get("endpoint")):
        if u:
            validate_outbound_url(u, purpose="Endpoint")
    if p.catalog_type == "rest" and not p.catalog_config.get("uri"):
        raise ValidationFailed("REST catalogs need a 'uri'")
    if p.catalog_type == "filesystem" and not p.catalog_config.get("warehouse"):
        raise ValidationFailed("Filesystem catalogs need a 'warehouse' location")
    if p.catalog_type == "path" and not p.allowed_prefixes:
        raise ValidationFailed("Path-only connections need at least one allowed storage prefix", hint="Add e.g. s3://bucket/warehouse/ to allowed prefixes.")
    for pre in p.allowed_prefixes:
        normalize_uri(pre)


def to_profile(row: Connection) -> ConnectionProfile:
    return ConnectionProfile(
        id=row.id, name=row.name, description=row.description, is_demo=row.is_demo, shared=row.shared, owner=str(row.owner_id) if row.owner_id else None,
        catalog_type=row.catalog_type, catalog_config=row.catalog_config or {}, storage_type=row.storage_type, storage_config=row.storage_config or {},
        allowed_prefixes=row.allowed_prefixes or [],
    )


def public_view(row: Connection, owner_name: str | None = None) -> dict[str, Any]:
    """API representation. Secret *references* are shown (they are not secrets); resolved values never are."""
    return redact({
        "id": row.id, "name": row.name, "description": row.description, "is_demo": row.is_demo, "shared": row.shared, "owner": owner_name,
        "catalog_type": row.catalog_type, "catalog_config": row.catalog_config or {}, "storage_type": row.storage_type,
        "storage_config": row.storage_config or {}, "allowed_prefixes": row.allowed_prefixes or [],
        "created_at": row.created_at.isoformat() if row.created_at else None, "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    })


def visible_connections(db: Session, user: User) -> list[Connection]:
    rows = db.scalars(select(Connection).order_by(Connection.is_demo.desc(), Connection.name)).all()
    return [r for r in rows if user.role == "admin" or r.owner_id == user.id or r.shared or r.is_demo]


def get_connection(db: Session, user: User, conn_id: int, *, write: bool = False) -> Connection:
    row = db.get(Connection, conn_id)
    if row is None:
        raise NotFound(f"Connection {conn_id} does not exist")
    visible = user.role == "admin" or row.owner_id == user.id or row.shared or row.is_demo
    if not visible:
        raise NotFound(f"Connection {conn_id} does not exist")  # do not reveal existence
    if write and not (user.role == "admin" or (row.owner_id == user.id and not row.is_demo)):
        raise PermissionDenied("Only the owner or an administrator can modify this connection")
    return row


# ----------------------------------------------------------------------------- factories
def build_storage_backend(p: ConnectionProfile, resolve) -> StorageBackend:
    cfg = p.storage_config
    if p.storage_type == "local":
        settings = get_settings()
        roots = settings.effective_local_roots
        if cfg.get("root"):
            wanted = local_to_uri(cfg["root"])
            if not any(wanted == local_to_uri(r) or wanted.startswith(local_to_uri(r).rstrip("/") + "/") for r in roots):
                raise PermissionDenied("Local storage root is not allowed", hint="Add it to OTFLENS_LOCAL_STORAGE_ROOTS (server-side allow-list).")
            roots = [cfg["root"]]
        return LocalStorage(roots)
    from otflens.storage.s3 import S3Storage

    def ref(k: str) -> str | None:
        v = cfg.get(k)
        return resolve(v) if v else None

    endpoint = cfg.get("endpoint_url")
    if endpoint:
        validate_outbound_url(endpoint, purpose="Storage endpoint")
    source = cfg.get("credential_source", "static" if cfg.get("access_key_id_ref") else "chain")
    return S3Storage(
        endpoint_url=endpoint, region=cfg.get("region"),
        access_key=ref("access_key_id_ref") if source == "static" else None, secret_key=ref("secret_access_key_ref") if source == "static" else None,
        session_token=ref("session_token_ref") if source == "static" else None, role_arn=cfg.get("role_arn") if source == "role" else None,
        path_style=bool(cfg.get("path_style", p.storage_type == "minio")), verify_ssl=cfg.get("verify_ssl", True), profile=cfg.get("profile"),
    )


def build_authorized_storage(p: ConnectionProfile, resolve, extra_prefixes: list[str] | None = None) -> AuthorizedStorage:
    prefixes = list(p.allowed_prefixes)
    if p.catalog_type == "filesystem" and p.catalog_config.get("warehouse"):
        prefixes.append(p.catalog_config["warehouse"])
    if p.catalog_config.get("warehouse") and p.catalog_type in ("rest", "glue") and str(p.catalog_config["warehouse"]).startswith(("s3", "file")):
        prefixes.append(p.catalog_config["warehouse"])
    prefixes += extra_prefixes or []
    from otflens.config import get_settings as gs

    return AuthorizedStorage(build_storage_backend(p, resolve), prefixes, max_download_bytes=gs().max_download_bytes)


def build_catalog(p: ConnectionProfile, resolve, storage: AuthorizedStorage | None = None) -> CatalogPlugin | None:
    if p.catalog_type == "path":
        return None
    reg = get_registry()
    cls = reg.catalogs[p.catalog_type]
    if p.catalog_type == "filesystem":
        assert storage is not None
        return cls(storage, p.catalog_config["warehouse"])  # type: ignore[call-arg]
    return cls(p.catalog_config, resolve)  # type: ignore[call-arg]


# ----------------------------------------------------------------------------- 5-stage diagnostics
def _stage(name: str, fn) -> dict[str, Any]:
    try:
        details = fn()
        return {"stage": name, "status": "ok", "message": "OK", "details": redact(details or {})}
    except OtfLensError as exc:
        return {"stage": name, "status": "failed", "code": exc.code, "message": redact_text(exc.message), "hint": exc.hint}
    except Exception as exc:  # noqa: BLE001 - reported with a generic, secret-free message
        return {"stage": name, "status": "failed", "code": "unexpected", "message": f"{type(exc).__name__}: {redact_text(str(exc))[:200]}", "hint": None}


def skipped(name: str, why: str) -> dict[str, Any]:
    return {"stage": name, "status": "skipped", "message": why}


def test_connection(p: ConnectionProfile, resolve, *, table: str | None = None) -> dict[str, Any]:
    """Catalog -> storage -> metadata -> manifest -> data-file readability. Later stages are skipped once an earlier one fails."""
    stages: list[dict[str, Any]] = []
    state: dict[str, Any] = {}

    def storage_stage():
        state["storage"] = build_authorized_storage(p, resolve)
        candidates: list[Any] = p.allowed_prefixes or [p.catalog_config.get("warehouse")]
        probe = [x for x in candidates[0:1] if x]
        if not probe or not probe[0]:
            return {"note": "No prefix configured to probe; storage client created successfully"}
        return state["storage"].backend.check_access(normalize_uri(probe[0]) if p.storage_type == "local" else probe[0])

    def catalog_stage():
        st = state.get("storage")
        if p.catalog_type == "filesystem" and st is None:
            state["storage"] = build_authorized_storage(p, resolve)
            st = state["storage"]
        state["catalog"] = build_catalog(p, resolve, st)
        return state["catalog"].test() if state["catalog"] else {}

    if p.catalog_type == "path":
        stages.append(skipped("catalog", "Path-only connection: no catalog to test"))
    else:
        if p.catalog_type == "filesystem":
            stages.append(_stage("storage", storage_stage))
            stages.append(_stage("catalog", catalog_stage))
            stages = [stages[1], stages[0]]
        else:
            stages.append(_stage("catalog", catalog_stage))
    if not any(s["stage"] == "storage" for s in stages):
        stages.append(_stage("storage", storage_stage))

    def metadata_stage():
        from otflens.formats.iceberg.plugin import find_latest_metadata  # noqa: F401

        storage = state["storage"]
        ident = table
        if ident is None and state.get("catalog"):
            ns = state["catalog"].list_namespaces()
            for n in ns[:10]:
                ts = state["catalog"].list_tables(n)
                if ts:
                    ident = ts[0].ident
                    break
        if ident is None and p.allowed_prefixes:
            ident = p.allowed_prefixes[0]
        if ident is None:
            raise ValidationFailed("No table available to test metadata readability", hint="Pass a table identifier or location.")
        from otflens.services.table_service import open_handle

        handle, _ = open_handle(p, resolve, ident, storage=storage, catalog=state.get("catalog"))
        state["handle"] = handle
        return {"table": ident, "format_version": handle.md.format_version, "snapshots": len(handle.md.snapshots),
                "metadata_location": handle.md.metadata_location}

    def manifest_stage():
        h = state["handle"]
        cur = h.md.current_snapshot
        if cur is None:
            return {"note": "Table has no snapshots yet"}
        ms = h.manifests(cur.snapshot_id)
        n = 0
        if ms:
            from otflens.formats.iceberg.manifests import ManifestReader

            for _ in ManifestReader(h.storage, ms[0]).iter_entries():
                n += 1
                if n >= 5:
                    break
        return {"manifests": len(ms), "entries_sampled": n}

    def datafile_stage():
        h = state["handle"]
        cur = h.md.current_snapshot
        if cur is None:
            return {"note": "No data files"}
        from otflens.formats.iceberg.manifests import ManifestReader
        from otflens.readers.parquet import ParquetReader

        for m in h.manifests(cur.snapshot_id):
            if m.content != 0:
                continue
            for e in ManifestReader(h.storage, m).iter_entries():
                if e.status != 2:
                    path = e.data_file["file_path"]
                    info = ParquetReader().inspect(h.storage, path, max_row_groups=1)
                    return {"file": path, "rows": info["num_rows"], "row_groups": info["num_row_groups"]}
        return {"note": "No live data files to read"}

    prior_ok = all(s["status"] in ("ok", "skipped") for s in stages)
    stages.append(_stage("metadata", metadata_stage) if prior_ok else skipped("metadata", "Skipped: earlier stage failed"))
    prior_ok = prior_ok and stages[-1]["status"] == "ok"
    stages.append(_stage("manifests", manifest_stage) if prior_ok else skipped("manifests", "Skipped: earlier stage failed"))
    prior_ok = prior_ok and stages[-1]["status"] == "ok"
    stages.append(_stage("data_files", datafile_stage) if prior_ok else skipped("data_files", "Skipped: earlier stage failed"))
    order = {"catalog": 0, "storage": 1, "metadata": 2, "manifests": 3, "data_files": 4}
    stages.sort(key=lambda s: order[s["stage"]])
    return {"ok": all(s["status"] != "failed" for s in stages), "stages": stages}
