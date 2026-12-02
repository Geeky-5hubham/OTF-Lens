"""Versioned configuration documents (YAML) with admin overrides.

Precedence: admin override stored in the database  >  file named by OTFLENS_COMPAT_RULES_PATH (compat rules only)
>  packaged default in otflens/data. No compatibility claim lives in code.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from otflens.config import DATA_DIR, get_settings
from otflens.errors import ValidationFailed

DOCUMENTS = {
    "teradata_compat": "teradata_compat.yaml",
    "sql_profiles": "sql_profiles.yaml",
    "ddl_templates": "ddl_templates.yaml",
}

_override_provider: Callable[[str], str | None] | None = None


def set_override_provider(fn: Callable[[str], str | None] | None) -> None:
    global _override_provider
    _override_provider = fn


def raw_document(name: str) -> tuple[str, str]:
    """Return (yaml text, source) where source is 'admin-override' | 'file:<path>' | 'packaged-default'."""
    if name not in DOCUMENTS:
        raise ValidationFailed(f"Unknown configuration document '{name}'", hint=f"Known: {', '.join(DOCUMENTS)}")
    if _override_provider:
        text = _override_provider(name)
        if text:
            return text, "admin-override"
    path = get_settings().compat_rules_path if name == "teradata_compat" else None
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8"), f"file:{path}"
    return (DATA_DIR / DOCUMENTS[name]).read_text(encoding="utf-8"), "packaged-default"


def validate_document(name: str, text: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValidationFailed("Document is not valid YAML", hint=str(exc)[:300]) from exc
    if not isinstance(doc, dict):
        raise ValidationFailed("Document must be a YAML mapping")
    if doc.get("schema_version") != 1:
        raise ValidationFailed("Unsupported or missing schema_version (expected 1)")
    if name == "teradata_compat":
        for key in ("releases", "features", "matrix"):
            if key not in doc:
                raise ValidationFailed(f"Compatibility rules need a '{key}' section")
        valid = set(doc.get("status_values", ["supported", "partial", "unsupported", "unknown"]))
        feature_ids = {f["id"] for f in doc["features"]}
        release_ids = {r["id"] for r in doc["releases"]}
        for rel, feats in (doc.get("matrix") or {}).items():
            if rel not in release_ids:
                raise ValidationFailed(f"matrix references unknown release '{rel}'")
            for fid, rule in (feats or {}).items():
                if fid not in feature_ids:
                    raise ValidationFailed(f"matrix[{rel}] references unknown feature '{fid}'")
                if rule.get("status") not in valid:
                    raise ValidationFailed(f"matrix[{rel}][{fid}] has invalid status '{rule.get('status')}'", hint=f"Use one of {sorted(valid)}")
                if rule["status"] != "unknown" and not rule.get("requires_confirmation", True) and not (rule.get("source") or rule.get("confirmed_by")):
                    raise ValidationFailed(f"matrix[{rel}][{fid}] claims {rule['status']} without a `source` or `confirmed_by`",
                                           hint="Record the official documentation reference or the administrator who confirmed it.")
    elif name == "sql_profiles":
        if "engines" not in doc:
            raise ValidationFailed("SQL profiles need an 'engines' section")
    elif name == "ddl_templates" and "releases" not in doc:
        raise ValidationFailed("DDL templates need a 'releases' section")
    return doc


def load_document(name: str) -> dict[str, Any]:
    text, source = raw_document(name)
    doc = validate_document(name, text)
    doc["_source"] = source
    return doc
