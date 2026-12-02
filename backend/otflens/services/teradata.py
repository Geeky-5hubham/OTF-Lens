"""Teradata compatibility checker driven entirely by versioned rules (see data/teradata_compat.yaml)."""

from __future__ import annotations

from typing import Any

from otflens.domain.models import TableCapabilities
from otflens.services.config_docs import load_document

STATUS_RANK = {"unsupported": 3, "partial": 2, "unknown": 1, "supported": 0}


def detect_features(cap: TableCapabilities, features: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which catalogued features does this table use? (pure function of TableCapabilities)."""
    used = []
    for f in features:
        d = f["detect"]
        hit = False
        if d.startswith("format_version=="):
            hit = cap.format_version == int(d.split("==")[1])
        elif d.startswith("transform:"):
            hit = d.split(":", 1)[1] in cap.partition_transforms
        else:
            hit = bool(getattr(cap, d, False))
        if hit:
            used.append(f)
    return used


def release_catalog() -> dict[str, Any]:
    doc = load_document("teradata_compat")
    return {"rules_version": doc.get("rules_version"), "source": doc["_source"],
            "releases": doc["releases"], "features": doc["features"]}


def evaluate(cap: TableCapabilities, release_ids: list[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    doc = load_document("teradata_compat")
    default_rule = doc.get("default_rule", {"status": "unknown", "requires_confirmation": True})
    releases = [r for r in doc["releases"] if not release_ids or r["id"] in release_ids]
    used = detect_features(cap, doc["features"])
    notes = doc.get("spec_notes", {})
    result_releases = []
    for rel in releases:
        rows = []
        worst = "supported"
        needs_confirmation = False
        for f in used:
            rule = {**default_rule, **((doc.get("matrix") or {}).get(rel["id"], {}) or {}).get(f["id"], {})}
            status = rule["status"]
            if STATUS_RANK[status] > STATUS_RANK[worst]:
                worst = status
            needs_confirmation = needs_confirmation or bool(rule.get("requires_confirmation", False))
            impact = {
                "unsupported": "Engines on this release are expected to be unable to read/write this feature; queries on this table may fail or return wrong results.",
                "partial": "Only part of this feature is documented as supported; verify the specific usage in this table.",
                "unknown": "Compatibility is not confirmed; do not assume it works until verified.",
                "supported": "No compatibility impact expected by the configured rules.",
            }[status]
            rows.append({
                "feature": f["id"], "label": f["label"], "category": f.get("category"), "used_by_table": True, "status": status,
                "release": rel["id"], "release_name": rel["name"], "since_release": rule.get("since_release"),
                "source": rule.get("source"), "confirmed_by": rule.get("confirmed_by"), "requires_confirmation": bool(rule.get("requires_confirmation", False)),
                "explanation": rule.get("explanation") or notes.get(f["id"]), "spec_note": notes.get(f["id"]), "potential_impact": impact,
            })
        verdict = {"supported": "compatible_per_rules", "partial": "partially_compatible", "unknown": "unverified", "unsupported": "incompatible_features"}[worst]
        result_releases.append({
            "release": rel["id"], "name": rel["name"], "illustrative": rel.get("illustrative", False), "verdict": verdict, "worst_status": worst,
            "requires_confirmation": needs_confirmation, "features": rows,
            "counts": {s: sum(1 for r in rows if r["status"] == s) for s in ("supported", "partial", "unsupported", "unknown")},
        })
    return {
        "rules_version": doc.get("rules_version"), "rules_source": doc["_source"],
        "features_used": [{"id": f["id"], "label": f["label"], "category": f.get("category")} for f in used],
        "releases": result_releases,
        "notice": "Compatibility statuses come from versioned configuration, not from OTF Lens code. 'unknown' means no verified rule exists - "
                  "confirm with official Teradata documentation or an administrator before relying on it.",
    }


def insights(handle, analysis: dict[str, Any] | None, compat: dict[str, Any]) -> list[dict[str, Any]]:
    """Evidence-based Teradata-focused observations. Wording is conditional ('may') and always backed by measured values."""
    cap = handle.capabilities()
    md = handle.md
    out: list[dict[str, Any]] = []
    blockers = {r["release"]: [f for f in r["features"] if f["status"] == "unsupported"] for r in compat["releases"]}
    for rel, feats in blockers.items():
        if feats:
            out.append({"id": "interop-blockers", "title": f"Features that may block interoperability on {rel}", "severity": "high",
                        "evidence": [f"{f['label']}: {f['status']} ({f['source'] or 'no source'})" for f in feats], "measured": {"features": [f["feature"] for f in feats]},
                        "recommendation": "Avoid or migrate away from these features, or confirm support for your exact release."})
    if analysis and not analysis.get("empty"):
        dels = analysis["deletes"]
        if dels:
            out.append({"id": "delete-files", "title": "Delete files must be applied at read time", "severity": "medium",
                        "evidence": [f"{k}: {v['files']} files / {v['records']} rows" for k, v in dels.items()], "measured": {k: v["files"] for k, v in dels.items()},
                        "recommendation": "Check how your Teradata release handles each delete type (see matrix); compact to remove deletes if support is partial/unknown."})
        d = analysis["data"]
        if d["files"] and d["no_bounds"]:
            out.append({"id": "data-skipping", "title": "Data skipping is weakened by missing column bounds", "severity": "medium",
                        "evidence": [f"{d['no_bounds']} of {d['files']} data files have no lower/upper bounds"], "measured": {"files_without_bounds": d["no_bounds"], "files": d["files"]},
                        "recommendation": "Any engine, including Teradata, can only skip files for which bounds exist; rewrite them with metrics enabled."})
    if cap.has_partition_evolution:
        out.append({"id": "partition-evolution", "title": "Table has multiple partition specs", "severity": "medium",
                    "evidence": [f"specs: {[s.spec_id for s in md.specs]}, default spec {md.default_spec_id}"], "measured": {"specs": len(md.specs)},
                    "recommendation": "Verify that the target engine plans queries over files from older partition specs; otherwise rewrite old partitions into the current spec."})
    if cap.has_schema_evolution:
        out.append({"id": "schema-evolution", "title": "Schema evolution history present", "severity": "low",
                    "evidence": [f"{len(md.schemas)} schemas; current id {md.current_schema_id}"], "measured": {"schemas": len(md.schemas)},
                    "recommendation": "Renamed/dropped columns are tracked by field id; verify the engine resolves columns by id when reading old files."})
    cur = md.current_snapshot
    if cur is not None and (md.statistics or md.partition_statistics):
        out.append({"id": "planning-metadata", "title": "Metadata available for query planning", "severity": "info",
                    "evidence": [f"{len(md.statistics)} statistics file(s); manifest list {cur.manifest_list}"], "measured": {"statistics_files": len(md.statistics)},
                    "recommendation": "Whether the engine consumes Puffin statistics depends on the release - confirm in documentation."})
    return out
