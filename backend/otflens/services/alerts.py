"""Watches and alerts: evaluate rules against the current table state and deliver to Slack / Teams / generic webhooks.

Payloads are secret-safe (redacted) and deliveries are retried with exponential backoff and logged.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from otflens.db.models import AlertChannel, AlertDelivery, AlertRule, User
from otflens.errors import ValidationFailed
from otflens.secure import redact, redact_text, resolve_secret_ref, validate_outbound_url
from otflens.services import resolver
from otflens.services.connections import db_secret_lookup

log = logging.getLogger(__name__)
KINDS = ("new_snapshot", "schema_change", "new_findings", "threshold")
THRESHOLD_METRICS = {"health_overall", "small_file_ratio", "snapshot_count", "delete_file_count", "data_file_count", "manifest_count"}
OPS = {">": lambda a, b: a > b, ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}


def validate_rule(kind: str, config: dict[str, Any]) -> None:
    if kind not in KINDS:
        raise ValidationFailed(f"Unknown alert kind '{kind}'", hint=f"Use one of {KINDS}")
    if kind == "threshold":
        if config.get("metric") not in THRESHOLD_METRICS:
            raise ValidationFailed(f"threshold.metric must be one of {sorted(THRESHOLD_METRICS)}")
        if config.get("op") not in OPS:
            raise ValidationFailed("threshold.op must be one of >, >=, <, <=")
        if not isinstance(config.get("value"), int | float):
            raise ValidationFailed("threshold.value must be a number")


def snapshot_state(handle, diagnostics: dict[str, Any] | None) -> dict[str, Any]:
    md = handle.md
    schema = md.current_schema
    sig = hashlib.sha256(json.dumps([(fid, p, f.type, f.required) for fid, (p, f) in sorted(schema.flat().items())] if schema else [], default=str).encode()).hexdigest()[:16]
    state: dict[str, Any] = {"current_snapshot_id": str(md.current_snapshot_id) if md.current_snapshot_id is not None else None,
                             "snapshot_count": len(md.snapshots), "schema_id": md.current_schema_id, "schema_signature": sig,
                             "metadata_location": md.metadata_location}
    if diagnostics:
        state["findings"] = sorted({f["finding_id"] for f in diagnostics["findings"] if f["status"] == "fail"})
        state["health_overall"] = diagnostics["health"]["overall"]
        a = diagnostics.get("analysis_summary") or {}
        state.update(a)
    return state


def evaluate(rule: AlertRule, new: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the events (possibly none) comparing the previous state to the new one. First evaluation only records a baseline."""
    old = rule.last_state or {}
    if not old:
        return []
    cfg = rule.config or {}
    events: list[dict[str, Any]] = []
    if rule.kind == "new_snapshot" and new["current_snapshot_id"] != old.get("current_snapshot_id"):
        events.append({"event": "new_snapshot", "detail": f"Current snapshot changed {old.get('current_snapshot_id')} -> {new['current_snapshot_id']}",
                       "snapshot_count": new["snapshot_count"]})
    elif rule.kind == "schema_change" and new["schema_signature"] != old.get("schema_signature"):
        events.append({"event": "schema_change", "detail": f"Schema changed (schema id {old.get('schema_id')} -> {new['schema_id']})"})
    elif rule.kind == "new_findings":
        fresh = sorted(set(new.get("findings", [])) - set(old.get("findings", [])))
        if fresh:
            events.append({"event": "new_findings", "detail": f"{len(fresh)} new failed diagnostic(s): {', '.join(fresh)}", "findings": fresh})
    elif rule.kind == "threshold":
        metric, op, value = cfg["metric"], cfg["op"], cfg["value"]
        cur = new.get(metric)
        if cur is not None and OPS[op](cur, value) and not (old.get(metric) is not None and OPS[op](old[metric], value)):
            events.append({"event": "threshold", "detail": f"{metric} = {cur} breached {op} {value}", "metric": metric, "value": cur})
    return events


def format_payload(kind: str, rule: AlertRule, table_label: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    text = f"OTF Lens alert '{rule.name}' on {table_label}: " + "; ".join(e["detail"] for e in events)
    text = redact_text(text)
    if kind == "slack":
        return {"text": text}
    if kind == "teams":
        return {"@type": "MessageCard", "@context": "https://schema.org/extensions", "summary": f"OTF Lens: {rule.name}", "themeColor": "2563EB", "title": f"OTF Lens - {rule.name}",
                "text": text}
    return redact({"source": "otflens", "rule": rule.name, "table": table_label, "events": events, "text": text, "timestamp": datetime.now(UTC).isoformat()})


def deliver(db: Session, channel: AlertChannel, rule: AlertRule, payload: dict[str, Any], *, max_attempts: int = 3, backoff: float = 1.0, client: httpx.Client | None = None) -> AlertDelivery:
    url = resolve_secret_ref(channel.url_ref, db_secret_lookup(db))
    validate_outbound_url(url, purpose="Webhook", allow_schemes=("https", "http"))
    owns = client is None
    client = client or httpx.Client(timeout=10, follow_redirects=False)
    attempts, status, code, err = 0, "failed", None, None
    try:
        while attempts < max_attempts:
            attempts += 1
            try:
                r = client.post(url, json=payload)
                code = r.status_code
                if 200 <= r.status_code < 300:
                    status, err = "delivered", None
                    break
                err = f"HTTP {r.status_code}"
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    break  # client errors will not succeed on retry
            except httpx.HTTPError as exc:
                err = type(exc).__name__
            time.sleep(backoff * (2 ** (attempts - 1)) if attempts < max_attempts else 0)
    finally:
        if owns:
            client.close()
    d = AlertDelivery(rule_id=rule.id, channel_id=channel.id, status=status, attempts=attempts, response_code=code, error=err, summary=redact_text(payload.get("text", ""))[:380])
    db.add(d)
    db.flush()
    return d


def run_rule(db: Session, rule: AlertRule, *, owner: User, backoff: float = 1.0, client: httpx.Client | None = None, force_event: bool = False) -> dict[str, Any]:
    from otflens.services.job_handlers import diagnostics_for

    ct = resolver.load_iceberg_table(db, owner, rule.table_ref, "Alerts", force_reload=True)
    diag = None
    if rule.kind in ("new_findings",) or (rule.kind == "threshold" and rule.config.get("metric") in ("health_overall", "small_file_ratio", "delete_file_count", "data_file_count", "manifest_count")):
        diag = diagnostics_for(db, owner, rule.table_ref, include_storage=False, use_cache=False)
        from otflens.services.analysis import snapshot_aggregates

        a = snapshot_aggregates(ct.handle, ct.handle.md.current_snapshot_id)
        d = a.get("data", {})
        diag["analysis_summary"] = {"small_file_ratio": (d.get("small_files", 0) / d["files"]) if d.get("files") else 0.0, "data_file_count": d.get("files", 0),
                                    "delete_file_count": sum(v["files"] for v in a.get("deletes", {}).values()), "manifest_count": sum(m["n"] for m in a.get("manifests", []))}
    new = snapshot_state(ct.handle, diag)
    baseline = not bool(rule.last_state)
    events = evaluate(rule, new)
    if force_event and not events:
        events = [{"event": "test", "detail": "Test notification"}]
    deliveries = []
    if events:
        for cid in rule.channel_ids or []:
            ch = db.get(AlertChannel, cid)
            if ch and ch.enabled:
                payload = format_payload(ch.kind, rule, ct.handle.table().ident, events)
                deliveries.append(deliver(db, ch, rule, payload, backoff=backoff, client=client))
    rule.last_state = new
    rule.last_run_at = datetime.now(UTC)
    return {"rule_id": rule.id, "events": events, "deliveries": [{"channel_id": d.channel_id, "status": d.status, "attempts": d.attempts, "error": d.error} for d in deliveries],
            "baseline_recorded": baseline}


def due_rules(db: Session, now: datetime | None = None) -> list[AlertRule]:
    now = now or datetime.now(UTC)
    out = []
    for r in db.scalars(select(AlertRule).where(AlertRule.enabled.is_(True))).all():
        last = r.last_run_at.replace(tzinfo=UTC) if r.last_run_at and r.last_run_at.tzinfo is None else r.last_run_at
        if last is None or (now - last).total_seconds() >= r.interval_minutes * 60:
            out.append(r)
    return out


def tick(db: Session) -> list[dict[str, Any]]:
    results = []
    for rule in due_rules(db):
        owner = db.get(User, rule.owner_id) if rule.owner_id else None
        if owner is None:
            continue
        try:
            results.append(run_rule(db, rule, owner=owner))
        except Exception as exc:  # noqa: BLE001 - one broken watch must not stop the others
            log.warning("alert rule %s failed: %s", rule.id, type(exc).__name__)
            results.append({"rule_id": rule.id, "error": getattr(exc, "message", type(exc).__name__)})
    return results
