"""SQL snippet generator (Spark / Trino / Teradata) and Teradata DDL generator.

Templates are configuration (see data/sql_profiles.yaml, data/ddl_templates.yaml); features without a template are
reported as unavailable instead of being invented. Generated DDL is only ever previewed - never executed - and secrets
are never resolved into the output.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from otflens.domain.models import ConnectionProfile, Table, Version
from otflens.errors import ValidationFailed
from otflens.services.config_docs import load_document

_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def quote_ident(name: str, style: str) -> str:
    if _CTRL.search(name):
        raise ValidationFailed("Identifier contains control characters")
    if style == "backtick":
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def quote_str(value: str) -> str:
    if _CTRL.search(value):
        raise ValidationFailed("String literal contains control characters")
    return "'" + value.replace("'", "''") + "'"


def _ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


FEATURE_LABELS = {
    "read_table": "Read the table", "read_snapshot": "Read a specific snapshot", "read_timestamp": "Time travel to a timestamp",
    "read_tag": "Read a tag", "read_branch": "Read a branch", "metadata_snapshots": "Inspect snapshots", "metadata_manifests": "Inspect manifests",
    "metadata_files": "Inspect data files", "metadata_history": "Inspect history", "metadata_refs": "Inspect refs",
    "metadata_partitions": "Inspect partitions",
}


def engines() -> dict[str, Any]:
    doc = load_document("sql_profiles")
    return {"profiles_version": doc.get("profiles_version"), "source": doc["_source"],
            "engines": {k: {"label": v["label"], "versions": v.get("versions", []),
                            "features": {f: {"verified": t.get("verified", False), "source": t.get("source")} for f, t in v.get("features", {}).items()}}
                        for k, v in doc["engines"].items()}}


def generate(table: Table, versions: list[Version], engine: str, *, snapshot_id: str | None = None, catalog: str = "iceberg",
             features: list[str] | None = None) -> dict[str, Any]:
    doc = load_document("sql_profiles")
    prof = doc["engines"].get(engine)
    if prof is None:
        raise ValidationFailed(f"Unknown engine '{engine}'", hint=f"Known: {', '.join(doc['engines'])}")
    q = prof.get("quote", "double")
    warnings: list[str] = []
    if not table.namespace:
        warnings.append("This table was opened by storage path and is not registered in a catalog; register it (or use an engine-specific metadata-location read) before running these statements. The table reference below is a placeholder.")
    ns = ".".join(quote_ident(n, q) for n in table.namespace) or quote_ident("<namespace>", q)
    name = table.name
    cat = quote_ident(catalog, q)
    fq = f"{cat}.{ns}.{quote_ident(name, q)}"
    style = prof.get("metadata_table_style", "spark")

    def metadata_table(kind: str) -> str:
        if style == "trino":
            return f"{cat}.{ns}.{quote_ident(f'{name}${kind}', q)}"
        return f"{cat}.{ns}.{quote_ident(name, q)}.{kind}"

    snap: dict[str, Any] | None = None
    if snapshot_id is not None:
        snap = next(({"id": v.version_id, "ts": v.timestamp_ms} for v in versions if str(v.version_id) == str(snapshot_id)), None)
        if snap is None:
            raise ValidationFailed(f"Snapshot {snapshot_id} is not part of this table")
    sid = snapshot_id or table.current_version_id
    if table.format_version >= 3:
        warnings.append("Table uses Iceberg format version 3: confirm that the selected engine/version can read it before running these statements.")

    wanted = features or list(FEATURE_LABELS)
    snippets: list[dict[str, Any]] = []
    for feat in wanted:
        tpl = prof.get("features", {}).get(feat)
        if feat in ("read_tag", "read_branch"):
            kind = "tag" if feat == "read_tag" else "branch"
            refs = [r for r in table.refs if r.kind == kind]
            if not refs:
                continue
            if tpl is None:
                snippets.append(_unavailable(engine, feat))
                continue
            for r in refs:
                snippets.append(_render(tpl, feat, fq=fq, mt=metadata_table, sid=None, ts=None, ref=r.name, label=f"{FEATURE_LABELS[feat]}: {r.name}"))
            continue
        if tpl is None:
            snippets.append(_unavailable(engine, feat))
            continue
        if feat == "read_snapshot" and sid is None:
            continue
        ts_ms = (snap or {}).get("ts") if snap else table.last_updated_ms
        snippets.append(_render(tpl, feat, fq=fq, mt=metadata_table, sid=sid, ts=_ts(int(ts_ms)) if ts_ms else None, ref=None, label=FEATURE_LABELS.get(feat, feat)))
    for s in snippets:
        if not s["verified"] and s.get("sql"):
            warnings.append(f"{s['label']}: template is marked UNVERIFIED - check the official documentation for your release.")
    return {"engine": engine, "engine_label": prof["label"], "table": f"{table.ident}", "snapshot_id": sid, "snippets": snippets,
            "warnings": sorted(set(warnings)), "profiles_source": doc["_source"]}


def _unavailable(engine: str, feat: str) -> dict[str, Any]:
    return {"feature": feat, "label": FEATURE_LABELS.get(feat, feat), "available": False, "verified": False, "sql": None, "source": None,
            "comment": f"-- No verified template for '{FEATURE_LABELS.get(feat, feat)}' on {engine}. Syntax is not invented; add a template in the SQL profiles configuration once confirmed."}


def _render(tpl: dict[str, Any], feat: str, *, fq: str, mt, sid, ts, ref, label: str) -> dict[str, Any]:
    sql = tpl["sql"]
    sql = re.sub(r"\{metadata_table:(\w+)\}", lambda m: mt(m.group(1)), sql)
    sql = sql.replace("{table}", fq)
    if sid is not None:
        sql = sql.replace("{snapshot_id}", str(int(sid)))
    if ts is not None:
        sql = sql.replace("{timestamp}", ts)
    if ref is not None:
        sql = sql.replace("{ref}", ref.replace("'", "''"))
    if "{" in sql and re.search(r"\{\w+\}", sql):
        return _unavailable("selected engine", feat) | {"comment": f"-- Missing value for template placeholders in '{label}'."}
    comment = tpl.get("comment")
    text = (f"-- {label}\n" + (f"-- {comment}\n" if comment else "") + (f"-- Source: {tpl['source']}\n" if tpl.get("source") else "")
            + ("" if tpl.get("verified") else "-- WARNING: UNVERIFIED template\n") + sql)
    return {"feature": feat, "label": label, "available": True, "verified": bool(tpl.get("verified")), "sql": sql, "text": text, "source": tpl.get("source"),
            "comment": comment}


# ============================================================================ Teradata DDL
_BARE_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _fill(template: str, values: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        kind, key = m.group(1), m.group(2)
        v = values.get(key)
        if v is None or v == "":
            raise ValidationFailed(f"Missing value for '{key}'")
        if kind == "name":
            return v if _BARE_IDENT.match(v) else quote_ident(v, "double")
        return quote_ident(v, "double") if kind == "ident" else quote_str(v)

    return re.sub(r"\{(ident|str|name):(\w+)\}", repl, template)


def generate_ddl(profile: ConnectionProfile, *, release: str = "default", datalake_name: str | None = None, authorization_name: str | None = None,
                 catalog_authorization_name: str | None = None) -> dict[str, Any]:
    doc = load_document("ddl_templates")
    rel = doc["releases"].get(release)
    if rel is None:
        raise ValidationFailed(f"No DDL template for release '{release}'", hint=f"Configured: {', '.join(doc['releases'])}")
    warnings: list[str] = []
    verified_types = rel.get("verified_catalog_types") or []
    if not rel.get("verified") and profile.catalog_type not in verified_types:
        warnings.append("These DDL templates are UNVERIFIED for the selected catalog type/release. Compare with official Teradata documentation before executing anything.")
    elif not rel.get("verified"):
        warnings.append(f"The '{profile.catalog_type}' DDL shape comes from a working user-supplied example; the Teradata release it was run on is not recorded.")
    cat_cfg = profile.catalog_config
    st_cfg = profile.storage_config
    base = re.sub(r"[^A-Za-z0-9_]", "_", profile.name).strip("_") or "otflens"
    dl_name = datalake_name or f"{base}_lake"
    auth_name = authorization_name or f"{base}_storage_auth"
    cat_auth = catalog_authorization_name or auth_name
    for n in (dl_name, auth_name, cat_auth):
        if len(n) > 30:
            warnings.append(f"Identifier '{n}' is longer than 30 characters; older releases may reject it.")
    storage_location = ""
    if profile.allowed_prefixes:
        storage_location = profile.allowed_prefixes[0]
    elif cat_cfg.get("warehouse"):
        storage_location = cat_cfg["warehouse"]
    elif st_cfg.get("bucket"):
        storage_location = f"s3://{st_cfg['bucket']}/"
    if not storage_location:
        warnings.append("No storage location is configured on the connection; a placeholder is used.")
        storage_location = "s3://<BUCKET>/<PREFIX>/"
    ct = profile.catalog_type
    lake_template = rel["create_datalake"]
    if doc["_source"] == "packaged-default" and release == "default":
        lake_template = lake_template.replace("CATALOG {name:authorization_name}", "CATALOG {name:catalog_authorization}")
    if cat_auth != auth_name and "{name:catalog_authorization}" not in lake_template and "{ident:catalog_authorization}" not in lake_template:
        raise ValidationFailed("The selected DDL template does not support a separate catalog authorization.")
    clause_tpl = (rel.get("catalog_clause_templates") or {}).get(ct)
    values = {
        "authorization_name": auth_name, "auth_user": "<SET_ACCESS_KEY_ID>", "auth_password": "<SET_SECRET_ACCESS_KEY>", "datalake_name": dl_name,
        "catalog_authorization": cat_auth, "catalog_type": ct, "storage_location": storage_location,
        "catalog_location": cat_cfg.get("warehouse") or storage_location, "region": st_cfg.get("region") or cat_cfg.get("region") or "<REGION>",
        "rest_uri": cat_cfg.get("uri") or "<CATALOG_URI>",
    }
    if clause_tpl is None:
        warnings.append(f"No catalog clause template for catalog type '{ct}'; the generated DDL omits catalog-specific options.")
        clause_tpl = ""
    clauses = _fill(clause_tpl, values).rstrip() if clause_tpl else ""
    auth_sql = _fill(rel["create_authorization"], values).rstrip()
    catalog_auth_sql = None
    if cat_auth != auth_name:
        catalog_auth_sql = _fill(rel["create_authorization"], values | {"authorization_name": cat_auth}).rstrip()
    lake_tpl = lake_template.replace("{catalog_clauses}", clauses)
    lake_sql = _fill(lake_tpl, values).rstrip()
    refs = [f"{k}: {v}" for k, v in {**cat_cfg, **st_cfg}.items() if isinstance(v, str) and re.match(r"^(env|secret|local)://", v)]
    header = ["-- Generated by OTF Lens - PREVIEW ONLY. OTF Lens never executes this statement.",
              "-- Credentials are intentionally NOT included. Replace the <SET_...> markers yourself."]
    if refs:
        header.append("-- Credential references on the saved connection (values not resolved): " + "; ".join(refs))
    if any(p in auth_sql for p in ("<SET_", "<AWS", "<REGION", "<CATALOG")) or any(p in lake_sql for p in ("<AWS", "<REGION", "<CATALOG", "<BUCKET")):
        warnings.append("The output contains placeholders (<...>) that you must replace before running it.")
    statements = [{"name": "create_authorization", "sql": auth_sql}]
    if catalog_auth_sql:
        statements.append({"name": "create_catalog_authorization", "sql": catalog_auth_sql})
    statements.append({"name": "create_datalake", "sql": lake_sql})
    full = "\n".join(header) + "\n\n" + "\n\n".join(s["sql"] for s in statements) + "\n"
    return {"release": release, "verified_template": bool(rel.get("verified")), "template_source": rel.get("source"), "warnings": warnings,
            "statements": statements, "script": full,
            "templates_source": doc["_source"]}
