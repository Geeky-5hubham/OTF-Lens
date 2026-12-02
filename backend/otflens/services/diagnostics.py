"""Diagnostic plugins and the diagnostic/health-score engine.

Every finding is derived from actual metadata or storage evidence. Checks that cannot run (unsupported format/feature,
missing permission) emit NOT_APPLICABLE / SKIPPED findings which are *never* counted against the health score.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from otflens.domain.models import DiagnosticFinding, FindingStatus, Severity
from otflens.observability import DIAGNOSTIC_FINDINGS, DIAGNOSTIC_SECONDS, JOBS
from otflens.plugins.base import DiagnosticContext, DiagnosticPlugin, PluginRegistry
from otflens.services import storage_tree
from otflens.services.analysis import (
    DEFAULT_THRESHOLDS,
    coefficient_of_variation,
    partition_skew,
    snapshot_aggregates,
)

log = logging.getLogger(__name__)

DAY_MS = 86_400_000
SEVERITY_PENALTY = {"critical": 40, "high": 25, "medium": 12, "low": 5, "info": 0}
DEFAULT_SCORING = {
    "penalties": SEVERITY_PENALTY,
    "dimension_weights": {"metadata": 0.3, "layout": 0.3, "delete": 0.2, "statistics": 0.2},
}
DIMENSIONS = ("metadata", "layout", "delete", "statistics")


def mib(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MiB"


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


class _Diag(DiagnosticPlugin):
    """Convenience base: builds findings that inherit this plugin's id/category/formats."""

    def finding(self, status: FindingStatus, description: str, *, suffix: str = "", severity: Severity | None = None,
                node: str | None = None, evidence: list[str] | None = None, measured: dict[str, Any] | None = None,
                why: str | None = None, impact: str | None = None, rec: str | None = None, files: list[str] | None = None,
                snaps: list[str] | None = None, confidence: str = "high") -> DiagnosticFinding:
        sev = (severity or self.default_severity) if status == FindingStatus.FAIL else Severity.INFO
        return DiagnosticFinding(
            finding_id=self.id + (f".{suffix}" if suffix else ""), title=self.title, severity=sev, status=status, category=self.category,
            description=description, affected_node=node, evidence=evidence or [], measured=measured or {}, why_it_matters=why, impact=impact,
            recommendation=rec, affected_files=(files or [])[:50], affected_snapshots=snaps or [], confidence=confidence,
            applicable_formats=list(self.applicable_formats),
        )

    def ok(self, description: str, measured: dict[str, Any] | None = None, suffix: str = "") -> DiagnosticFinding:
        return self.finding(FindingStatus.PASS, description, measured=measured, suffix=suffix)

    def skip(self, why: str) -> DiagnosticFinding:
        return self.finding(FindingStatus.SKIPPED, why)

    def na(self, why: str, measured: dict[str, Any] | None = None) -> DiagnosticFinding:
        return self.finding(FindingStatus.NOT_APPLICABLE, why, measured=measured)


# ======================================================================== structural (metadata dimension)
class SnapshotLineage(_Diag):
    id, title, category = "STRUCT-001", "Snapshot lineage integrity", "structural"
    default_severity = Severity.CRITICAL
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        ids = {s.snapshot_id for s in md.snapshots}
        out = []
        problems = []
        if md.current_snapshot_id is not None and md.current_snapshot_id not in ids:
            problems.append(f"current-snapshot-id {md.current_snapshot_id} is not in 'snapshots'")
        for name, r in md.refs.items():
            if r.get("snapshot-id") not in ids:
                problems.append(f"ref '{name}' points at missing snapshot {r.get('snapshot-id')}")
        if problems:
            out.append(self.finding(
                FindingStatus.FAIL, "Metadata references snapshots that do not exist", suffix="missing", node="refs", evidence=problems,
                measured={"problems": len(problems)},
                why="Readers resolve the table state from these pointers; a dangling pointer makes the table unreadable or time travel fail.",
                impact="Queries against the affected ref fail; catalog commits may be rejected.",
                rec="Restore a metadata.json version where the refs are consistent (see the metadata log) or re-point the ref with a catalog procedure."))
        dangling = [s for s in md.snapshots if s.parent_snapshot_id is not None and s.parent_snapshot_id not in ids]
        if dangling:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(dangling)} snapshot(s) reference a parent that is no longer in the metadata", suffix="dangling-parent",
                severity=Severity.LOW, node="snapshots", confidence="medium",
                evidence=[f"snapshot {s.snapshot_id} -> parent {s.parent_snapshot_id}" for s in dangling[:10]],
                measured={"dangling": len(dangling)}, snaps=[str(s.snapshot_id) for s in dangling],
                why="After snapshot expiration the oldest retained snapshot legitimately keeps the id of an expired parent, so this is usually benign.",
                impact="History before this snapshot cannot be traversed or time-travelled.",
                rec="Verify this matches your expiration policy. If the parent was not expired deliberately, investigate lost metadata files."))
        if not out:
            out.append(self.ok("All refs and the current snapshot resolve; snapshot lineage is consistent", {"snapshots": len(ids)}))
        return out


class MetadataLogCheck(_Diag):
    id, title, category = "STRUCT-002", "Metadata log integrity", "structural"
    default_severity = Severity.HIGH
    health_dimension = "metadata"
    needs_storage = True

    def run(self, ctx):
        md = ctx.handle.md
        if ctx.storage is None:
            return [self.skip("No storage access to verify metadata-log files")]
        entries = md.metadata_log[-50:]
        if not entries:
            return [self.ok("Metadata log is empty (new table)")]
        missing, unauthorised = [], 0
        for e in entries:
            f = e.get("metadata-file")
            try:
                if not ctx.storage.exists(f):
                    missing.append(f)
            except Exception:  # noqa: BLE001 - not authorised / unreachable: reported below as unchecked
                unauthorised += 1
        ts = [e.get("timestamp-ms", 0) for e in md.metadata_log]
        out_of_order = any(b < a for a, b in itertools.pairwise(ts))
        out = []
        if missing:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(missing)} of the last {len(entries)} previous metadata files are missing from storage", suffix="missing",
                node="metadata-log", evidence=missing[:10], measured={"missing": len(missing), "checked": len(entries)}, files=missing,
                why="The metadata log is the rollback path and audit trail of table state.",
                impact="Rollback to those versions is impossible; metadata cleanup may have removed them (check write.metadata.delete-after-commit.enabled).",
                rec="If unintended, restore the files from object-store versioning/backup. Otherwise set write.metadata.previous-versions-max consistently."))
        if out_of_order:
            out.append(self.finding(FindingStatus.FAIL, "Metadata-log timestamps are not monotonic", suffix="order", severity=Severity.MEDIUM,
                                    node="metadata-log", measured={"entries": len(ts)},
                                    why="Out-of-order commit timestamps usually indicate clock skew between writers."))
        if not out:
            out.append(self.ok(f"All {len(entries) - unauthorised} checked metadata-log files exist", {"checked": len(entries), "unchecked": unauthorised}))
        return out


class ManifestReadability(_Diag):
    id, title, category = "STRUCT-003", "Manifest and manifest-list readability", "structural"
    default_severity = Severity.CRITICAL
    health_dimension = "metadata"
    needs_storage = True

    def run(self, ctx):
        h = ctx.handle
        idx = h.ensure_index()
        bad = idx.rows("SELECT m.path, m.status, m.error FROM manifests m WHERE m.status NOT IN ('ok','pending') LIMIT 200")
        list_errors = getattr(h, "manifest_list_errors", {}) or {}
        out = []
        cur = h.md.current_snapshot_id
        cur_bad = []
        if bad and cur is not None:
            try:
                cur_paths = {m.path for m in h.manifests(cur)}
                cur_bad = [b for b in bad if b["path"] in cur_paths]
            except Exception:  # noqa: BLE001 - current manifest list unreadable is reported below
                cur_bad = []
        if list_errors:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(list_errors)} snapshot manifest list(s) cannot be read", suffix="manifest-list", node="snapshots",
                evidence=[f"snapshot {k}: {v}" for k, v in list(list_errors.items())[:10]], measured={"unreadable_manifest_lists": len(list_errors)},
                snaps=[str(k) for k in list_errors], why="Without the manifest list the files of a snapshot cannot be planned.",
                impact="Time travel to these snapshots fails" + ("; the CURRENT snapshot is affected - the table is unreadable." if cur in list_errors else "."),
                rec="Restore the manifest list files from backup/versioning, or expire the affected snapshots if they are no longer needed.",
                severity=Severity.CRITICAL if cur in list_errors else Severity.HIGH))
        if bad:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(bad)} manifest file(s) are missing or unreadable", suffix="manifests", node="manifests",
                severity=Severity.CRITICAL if cur_bad else Severity.HIGH, evidence=[f"{b['status']}: {b['path']} ({b['error']})" for b in bad[:10]],
                measured={"bad_manifests": len(bad), "in_current_snapshot": len(cur_bad)}, files=[b["path"] for b in bad],
                why="Manifests enumerate the data files of a snapshot; a missing manifest hides files from queries or makes the snapshot unplannable.",
                impact="Queries on affected snapshots fail or return incomplete results; maintenance procedures will fail.",
                rec="Restore the manifests from storage versioning/backup. If unrecoverable, roll back to a snapshot not referencing them and expire the damaged ones."))
        if not out:
            n = idx.scalar("SELECT COUNT(*) FROM manifests")
            out.append(self.ok(f"All {n} manifests and manifest lists are readable", {"manifests": n}))
        return out


class ReferencedFilesExist(_Diag):
    id, title, category = "STRUCT-004", "Referenced files exist in storage", "structural"
    default_severity = Severity.CRITICAL
    health_dimension = "metadata"
    needs_storage = True

    def run(self, ctx):
        info = ctx.thresholds.get("_paths_info") or {}
        if not info.get("listed"):
            why = info.get("listing_error") or "storage listing was not performed"
            return [self.skip(f"Cannot compare metadata with storage: {why}. Metadata-driven views still work.")]
        idx = ctx.handle.ensure_index()
        miss = idx.rows("SELECT path, kind, role, live_current, live_any FROM paths WHERE role = 'missing'")
        out = []
        live_missing = [m for m in miss if m["live_current"]]
        hist_missing = [m for m in miss if not m["live_current"]]
        if live_missing:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(live_missing)} file(s) referenced by the current snapshot do not exist in storage", suffix="live",
                node="storage", evidence=[f"{m['kind']}: {m['path']}" for m in live_missing[:10]],
                measured={"missing_live": len(live_missing), "checked_objects": info.get("objects")}, files=[m["path"] for m in live_missing],
                why="Queries must read every file listed by the current snapshot.",
                impact="Table scans fail with file-not-found errors or (with lenient readers) silently drop data.",
                rec="Restore the objects from versioning/backup or replication. If data is lost, roll the table back to a snapshot that does not reference them."))
        if hist_missing:
            out.append(self.finding(
                FindingStatus.FAIL, f"{len(hist_missing)} file(s) referenced only by older snapshots/metadata are missing", suffix="historical",
                severity=Severity.MEDIUM, node="storage", evidence=[f"{m['kind']}: {m['path']}" for m in hist_missing[:10]],
                measured={"missing_historical": len(hist_missing)}, files=[m["path"] for m in hist_missing],
                why="Retained snapshots/metadata still point at these files.", impact="Time travel to those snapshots fails; snapshot expiration may error.",
                rec="Expire the affected snapshots, or restore the files."))
        if not out:
            out.append(self.ok("Every file referenced by metadata exists in storage", {"checked_objects": info.get("objects")}))
        return out


class OrphanFiles(_Diag):
    id, title, category = "LAYOUT-006", "Orphan files", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"
    needs_storage = True

    def run(self, ctx):
        info = ctx.thresholds.get("_paths_info") or {}
        if not info.get("listed"):
            return [self.skip("Storage listing unavailable, orphan detection skipped")]
        idx = ctx.handle.ensure_index()
        grace_ms = int(ctx.thresholds.get("orphan_grace_hours", 72) * 3_600_000)
        now_ms = ctx.thresholds.get("_now_ms") or int(time.time() * 1000)
        rows = idx.rows("SELECT path, size_storage, mtime_ms FROM paths WHERE role = 'orphan'")
        settled = [r for r in rows if r["mtime_ms"] is None or now_ms - r["mtime_ms"] >= grace_ms]
        if not settled:
            extra = f" ({len(rows)} recent unreferenced file(s) ignored: may be in-flight writes)" if rows else ""
            return [self.ok("No orphan files detected" + extra, {"recent_unreferenced": len(rows), "grace_hours": ctx.thresholds.get("orphan_grace_hours", 72)})]
        total = sum(r["size_storage"] or 0 for r in settled)
        return [self.finding(
            FindingStatus.FAIL, f"{len(settled)} unreferenced file(s) occupy {mib(total)}", node="storage", suffix="orphans",
            evidence=[f"{r['path']} ({mib(r['size_storage'] or 0)})" for r in settled[:10]],
            measured={"orphan_files": len(settled), "orphan_bytes": total, "listing_truncated": info.get("listing_truncated", False)},
            files=[r["path"] for r in settled],
            why="Files not referenced by any metadata (current or retained snapshots, manifests, logs, statistics) are leftovers of failed writes or incomplete cleanup.",
            impact=f"{mib(total)} of storage cost with no query benefit.",
            rec="Run remove_orphan_files (Spark: CALL system.remove_orphan_files) with an older_than of at least 3 days after confirming no writer is active. OTF Lens never deletes files.")]


# ======================================================================== specification
class SpecChecks(_Diag):
    id, title, category = "SPEC-001", "Metadata specification consistency", "specification"
    default_severity = Severity.HIGH
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        problems: list[str] = []
        all_ids: set[int] = set()
        for s in md.schemas:
            ids = s.all_field_ids()
            dup = sorted({i for i in ids if ids.count(i) > 1})
            if dup:
                problems.append(f"schema {s.schema_id}: duplicate field ids {dup}")
            all_ids |= set(ids)
        if md.last_column_id is None:
            problems.append("last-column-id is missing")
        elif all_ids and md.last_column_id < max(all_ids):
            problems.append(f"last-column-id ({md.last_column_id}) is lower than the highest field id ({max(all_ids)})")
        if md.schema(md.current_schema_id) is None:
            problems.append(f"current-schema-id {md.current_schema_id} does not exist")
        spec_ids = [s.spec_id for s in md.specs]
        if len(spec_ids) != len(set(spec_ids)):
            problems.append("duplicate partition spec ids")
        if md.spec(md.default_spec_id) is None:
            problems.append(f"default-spec-id {md.default_spec_id} does not exist")
        if md.sort_orders and not any(o.order_id == md.default_sort_order_id for o in md.sort_orders):
            problems.append(f"default-sort-order-id {md.default_sort_order_id} does not exist")
        union_ids: set[int] = set()
        for s in md.schemas:
            union_ids |= set(s.flat())
        max_pid = 0
        for sp in md.specs:
            for f in sp.fields:
                if f.source_id not in union_ids:
                    problems.append(f"spec {sp.spec_id} field '{f.name}' has unknown source-id {f.source_id}")
                if f.field_id is not None:
                    max_pid = max(max_pid, f.field_id)
                    if f.field_id < 1000 and md.format_version >= 2:
                        problems.append(f"spec {sp.spec_id} field '{f.name}' uses partition field id {f.field_id} (< 1000)")
        if md.last_partition_id is not None and max_pid and md.last_partition_id < max_pid:
            problems.append(f"last-partition-id ({md.last_partition_id}) is lower than the highest partition field id ({max_pid})")
        for s in md.snapshots:
            if s.schema_id is not None and md.schema(s.schema_id) is None:
                problems.append(f"snapshot {s.snapshot_id} references unknown schema-id {s.schema_id}")
        if problems:
            return [self.finding(
                FindingStatus.FAIL, f"{len(problems)} specification violation(s) found", node="metadata-json", evidence=problems[:20],
                measured={"violations": len(problems)}, why="Writers and readers rely on these invariants to map columns by id and to allocate new ids.",
                impact="Schema evolution can reuse ids (silent data corruption) or engines may reject the table.",
                rec="Fix with the engine that produced the metadata, or restore a consistent metadata.json from the metadata log.")]
        return [self.ok("Field ids, last-column-id, partition specs and sort orders are consistent",
                        {"schemas": len(md.schemas), "specs": len(md.specs), "sort_orders": len(md.sort_orders)})]


class SequenceNumbers(_Diag):
    id, title, category = "SPEC-002", "Sequence number ordering", "specification"
    default_severity = Severity.HIGH
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        if md.format_version < 2:
            return [self.na("Sequence numbers do not exist in format version 1")]
        problems = []
        by_id = {s.snapshot_id: s for s in md.snapshots}
        for s in md.snapshots:
            if s.sequence_number is None:
                problems.append(f"snapshot {s.snapshot_id} has no sequence-number")
                continue
            p = by_id.get(s.parent_snapshot_id)
            if p and p.sequence_number is not None and s.sequence_number <= p.sequence_number:
                problems.append(f"snapshot {s.snapshot_id} (seq {s.sequence_number}) is not newer than its parent {p.snapshot_id} (seq {p.sequence_number})")
            if md.last_sequence_number is not None and s.sequence_number > md.last_sequence_number:
                problems.append(f"snapshot {s.snapshot_id} seq {s.sequence_number} exceeds last-sequence-number {md.last_sequence_number}")
        idx = ctx.handle.ensure_index()
        for m in idx.rows("SELECT path, seq, min_seq FROM manifests WHERE seq IS NOT NULL AND min_seq IS NOT NULL AND min_seq > seq LIMIT 20"):
            problems.append(f"manifest {m['path']} min_sequence_number {m['min_seq']} > sequence_number {m['seq']}")
        seqs = [s.sequence_number for s in sorted(md.snapshots, key=lambda s: s.timestamp_ms) if s.sequence_number is not None]
        if any(b < a for a, b in itertools.pairwise(seqs)):
            problems.append("sequence numbers are not monotonically increasing with commit time (possible clock skew)")
        if problems:
            return [self.finding(
                FindingStatus.FAIL, f"{len(problems)} sequence-number problem(s)", node="snapshots", evidence=problems[:15],
                measured={"problems": len(problems)},
                why="Delete files only apply to data files with a lower sequence number; wrong ordering makes deletes apply incorrectly.",
                impact="Deleted rows can reappear or live rows can disappear.", rec="Do not write to the table until resolved; restore a consistent metadata version.")]
        return [self.ok("Sequence numbers are strictly ordered along snapshot lineage", {"last_sequence_number": md.last_sequence_number})]


class FormatVersionFeatures(_Diag):
    id, title, category = "SPEC-003", "Features consistent with format version", "specification"
    default_severity = Severity.HIGH
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        cap = ctx.handle.capabilities()
        problems = []
        if md.format_version < 2 and (cap.uses_position_deletes or cap.uses_equality_deletes):
            problems.append("delete files present in a format-version 1 table")
        if md.format_version < 3:
            if cap.uses_deletion_vectors:
                problems.append("deletion vectors require format version 3")
            if cap.uses_row_lineage:
                problems.append("row lineage fields require format version 3")
            if cap.uses_default_values:
                problems.append("column default values require format version 3")
            if cap.uses_variant_type or cap.uses_geo_types or cap.uses_timestamp_nanos or cap.uses_unknown_type:
                problems.append("variant/geometry/geography/nanosecond/unknown types require format version 3")
        if problems:
            return [self.finding(
                FindingStatus.FAIL, "Table uses features not defined for its format version", node="metadata-json", evidence=problems,
                measured={"format_version": md.format_version}, why="Engines implementing the specification strictly will refuse such tables.",
                rec="Upgrade the table format version (ALTER TABLE ... SET TBLPROPERTIES ('format-version'='3')) or remove the feature.")]
        return [self.ok(f"Features used are valid for format version {md.format_version}")]


# ======================================================================== snapshots
class SnapshotCount(_Diag):
    id, title, category = "SNAP-001", "Excessive snapshot count", "snapshot"
    default_severity = Severity.MEDIUM
    health_dimension = "metadata"

    def run(self, ctx):
        n = len(ctx.handle.md.snapshots)
        limit = ctx.thresholds["max_snapshots_warn"]
        if n > limit:
            return [self.finding(
                FindingStatus.FAIL, f"Table retains {n} snapshots (threshold {limit})", node="snapshots", measured={"snapshots": n, "threshold": limit},
                why="Every snapshot enlarges metadata.json, slows commits and keeps old data/manifest files alive.",
                impact="Slower planning and commits, higher storage cost.",
                rec="Run expire_snapshots and set history.expire.max-snapshot-age-ms / min-snapshots-to-keep. Use the Retention Planner to preview the effect.")]
        return [self.ok(f"{n} snapshots retained (threshold {limit})", {"snapshots": n})]


class StaleSnapshots(_Diag):
    id, title, category = "SNAP-002", "Stale snapshots", "snapshot"
    default_severity = Severity.LOW
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        now = ctx.thresholds.get("_now_ms") or int(time.time() * 1000)
        days = ctx.thresholds["stale_snapshot_days"]
        ref_ids = {r.get("snapshot-id") for r in md.refs.values()}
        stale = [s for s in md.snapshots if now - s.timestamp_ms > days * DAY_MS and s.snapshot_id not in ref_ids]
        if len(md.snapshots) > 1 and stale:
            oldest = min(s.timestamp_ms for s in stale)
            return [self.finding(
                FindingStatus.FAIL, f"{len(stale)} snapshot(s) are older than {days} days and not referenced by any branch/tag", node="snapshots",
                measured={"stale": len(stale), "days": days, "oldest": datetime.fromtimestamp(oldest / 1000, UTC).isoformat()},
                snaps=[str(s.snapshot_id) for s in stale],
                evidence=[f"snapshot {s.snapshot_id} @ {datetime.fromtimestamp(s.timestamp_ms / 1000, UTC).isoformat()}" for s in stale[:10]],
                why="Old snapshots keep deleted/replaced files alive and bloat metadata.", impact="Wasted storage until expired.",
                rec="Expire them via expire_snapshots (preview in the Retention Planner).")]
        return [self.ok(f"No unreferenced snapshots older than {days} days")]


class RetentionViolations(_Diag):
    id, title, category = "SNAP-003", "Snapshot retention rule violations", "snapshot"
    default_severity = Severity.MEDIUM
    health_dimension = "metadata"

    def run(self, ctx):
        md = ctx.handle.md
        now = ctx.thresholds.get("_now_ms") or int(time.time() * 1000)
        props = md.properties
        out = []
        by_id = {s.snapshot_id: s for s in md.snapshots}
        main_age = _int(props.get("history.expire.max-snapshot-age-ms"))
        main_min = _int(props.get("history.expire.min-snapshots-to-keep")) or 1
        main_chain = md.ancestry(md.refs.get("main", {}).get("snapshot-id"))
        if main_age:
            over = [s for s in main_chain[main_min:] if now - s.timestamp_ms > main_age]
            if over:
                out.append(self.finding(
                    FindingStatus.FAIL, f"{len(over)} snapshot(s) on 'main' exceed history.expire.max-snapshot-age-ms", suffix="main", node="snapshots",
                    measured={"max_snapshot_age_ms": main_age, "min_snapshots_to_keep": main_min, "violations": len(over)},
                    snaps=[str(s.snapshot_id) for s in over],
                    why="The table declares a retention policy but nobody has run expiration since these snapshots aged out.",
                    rec="Schedule expire_snapshots; the policy only takes effect when the procedure runs."))
        for name, r in md.refs.items():
            if name == "main":
                continue
            age = r.get("max-ref-age-ms")
            snap = by_id.get(r.get("snapshot-id"))
            if age and snap and now - snap.timestamp_ms > age:
                out.append(self.finding(
                    FindingStatus.FAIL, f"{r.get('type', 'branch')} '{name}' is older than its max-ref-age-ms", suffix=f"ref-{name}", node=f"ref:{name}",
                    measured={"max_ref_age_ms": age, "age_ms": now - snap.timestamp_ms}, snaps=[str(snap.snapshot_id)], severity=Severity.LOW,
                    why="Expired refs are removed by expire_snapshots; until then they pin old snapshots and files.",
                    rec=f"Drop the {r.get('type', 'branch')} if no longer needed or extend max-ref-age-ms."))
        if not out:
            out.append(self.ok("No retention rule violations (rules evaluated: table properties and per-ref settings)",
                               {"table_rules": {k: v for k, v in props.items() if k.startswith("history.expire")}}))
        return out


class TinyCommitBursts(_Diag):
    id, title, category = "SNAP-004", "Tiny-commit bursts", "snapshot"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        th = ctx.thresholds
        snaps = sorted(ctx.handle.md.snapshots, key=lambda s: s.timestamp_ms)
        tiny = [s for s in snaps if 0 < (s.summary_int("added-records") or 0) < th["tiny_commit_records"]
                and s.summary.get("operation") in ("append", "overwrite")]
        window = th["tiny_commit_window_minutes"] * 60_000
        best: list = []
        j = 0
        for i in range(len(tiny)):
            while tiny[i].timestamp_ms - tiny[j].timestamp_ms > window:
                j += 1
            if i - j + 1 > len(best):
                best = tiny[j: i + 1]
        if len(best) >= th["tiny_commit_burst"]:
            apps: dict[str, int] = {}
            for s in best:
                k = s.summary.get("app-id", "unknown")
                apps[k] = apps.get(k, 0) + 1
            return [self.finding(
                FindingStatus.FAIL, f"{len(best)} commits of < {th['tiny_commit_records']} records within {th['tiny_commit_window_minutes']} minutes",
                node="snapshots", measured={"burst_commits": len(best), "writers": apps, "window_minutes": th["tiny_commit_window_minutes"]},
                snaps=[str(s.snapshot_id) for s in best], evidence=[f"writers (app-id): {apps}"],
                why="Streaming/micro-batch writers that commit tiny batches create many small data files, manifests and snapshots.",
                impact="Metadata growth, small-file fragmentation and slow planning.",
                rec="Increase the commit interval / batch size of the writer(s) listed, and schedule compaction (rewrite_data_files).")]
        return [self.ok("No bursts of tiny commits detected", {"tiny_commits": len(tiny)})]


# ======================================================================== layout
class SmallFiles(_Diag):
    id, title, category = "LAYOUT-001", "Small-file fragmentation", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        d, th = a["data"], a["thresholds"]
        files = d["files"]
        if files == 0:
            return [self.ok("No data files")]
        ratio = d["small_files"] / files
        measured = {"data_files": files, "small_files": d["small_files"], "small_ratio": round(ratio, 3), "small_threshold_bytes": a["small_file_bytes"],
                    "avg_file_bytes": d["avg_size"], "target_file_bytes": a["target_file_bytes"], "small_bytes": d["small_bytes"]}
        if d["small_files"] >= th["small_file_min_count"] and ratio >= th["small_file_ratio_warn"]:
            sev = Severity.HIGH if ratio >= th["small_file_ratio_high"] else Severity.MEDIUM
            return [self.finding(
                FindingStatus.FAIL, f"{d['small_files']} of {files} data files ({ratio:.0%}) are smaller than {mib(a['small_file_bytes'])}", severity=sev,
                node="manifests", measured=measured,
                evidence=[f"average data-file size is {mib(d['avg_size'])} vs a target of {mib(a['target_file_bytes'])}"],
                why="Each file costs an object-store request and a task; many small files multiply planning and open overhead.",
                impact=f"Scans open {d['small_files']} tiny files; compaction could reduce them to roughly {max(1, int(d['small_bytes'] / a['target_file_bytes']) + 1)}.",
                rec="Compact with rewrite_data_files (use the Compaction Planner for an estimate) and tune writer batch sizes / write.target-file-size-bytes.")]
        return [self.ok(f"{ratio:.0%} of data files are below {mib(a['small_file_bytes'])}", measured)]


class OversizedFiles(_Diag):
    id, title, category = "LAYOUT-002", "Oversized data files", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        n = a["data"]["oversized_files"]
        if n:
            return [self.finding(
                FindingStatus.FAIL, f"{n} data file(s) are larger than {mib(a['oversized_file_bytes'])}", node="manifests",
                measured={"oversized_files": n, "max_file_bytes": a["data"]["max_size"], "target_file_bytes": a["target_file_bytes"]},
                why="Oversized files reduce parallelism and make selective reads and compaction expensive.",
                rec="Set write.target-file-size-bytes and split large files with rewrite_data_files (split-offsets allow parallel reads).")]
        return [self.ok("No oversized data files", {"max_file_bytes": a["data"]["max_size"]})]


class PartitionSkewCheck(_Diag):
    id, title, category = "LAYOUT-003", "Partition skew", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        th = a["thresholds"]
        parts = [p for p in a["partitions"] if p["k"]]
        sk = partition_skew(parts, int(th["partition_skew_min_partitions"]))
        if sk is None:
            return [self.na("Table is unpartitioned or has too few partitions to measure skew", {"partitions": len(parts)})]
        if sk["ratio"] >= th["partition_skew_ratio"]:
            return [self.finding(
                FindingStatus.FAIL, f"Largest partition is {sk['ratio']:.1f}x the median partition", node="partitions", measured=sk,
                evidence=[f"{t['partition']}: {mib(t['bytes'])} in {t['files']} files" for t in sk["top"]],
                why="Skewed partitions create straggler tasks and hot spots.", impact="Queries touching the hot partition dominate runtime.",
                rec="Revisit the partition strategy (finer granularity for hot values, bucket transforms) and rewrite the skewed partitions.")]
        return [self.ok(f"Partition sizes are balanced (max/median = {sk['ratio']:.1f}x)", sk)]


class ExcessiveManifests(_Diag):
    id, title, category = "LAYOUT-004", "Excessive or fragmented manifests", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        th = a["thresholds"]
        n = sum(m["n"] for m in a["manifests"])
        entries = sum(m["entries"] for m in a["manifests"])
        avg = entries / n if n else 0
        measured = {"manifests": n, "entries": entries, "avg_entries_per_manifest": round(avg, 1), "threshold": th["max_manifests_warn"]}
        if n > th["max_manifests_warn"] or (n >= 10 and avg < th["manifest_small_avg_entries"]):
            return [self.finding(
                FindingStatus.FAIL, f"Current snapshot has {n} manifests averaging {avg:.1f} entries", node="manifests", measured=measured,
                why="Query planning reads every manifest of the snapshot; many tiny manifests add latency before any data is read.",
                impact="Slow planning, especially on object stores.", rec="Run rewrite_manifests to cluster entries by partition.")]
        return [self.ok(f"{n} manifests with {avg:.1f} entries on average", measured)]


class UnbalancedDistribution(_Diag):
    id, title, category = "LAYOUT-005", "Unbalanced file-size distribution", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty") or a["data"]["files"] < 10:
            return [self.na("Fewer than 10 data files; distribution not meaningful")]
        sizes = [r["size"] for r in ctx.handle.ensure_index().rows(
            "SELECT e.size FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? "
            "WHERE e.status != 2 AND e.file_type = 'data' LIMIT 200000", [a["snapshot_id"]]) if r["size"] is not None]
        cv = coefficient_of_variation(sizes)
        if cv is not None and cv > a["thresholds"]["unbalanced_cv"]:
            return [self.finding(
                FindingStatus.FAIL, f"File sizes vary strongly (coefficient of variation {cv:.2f})", node="manifests",
                measured={"cv": round(cv, 2), "min": min(sizes), "max": max(sizes), "files": len(sizes)},
                why="A mix of tiny and huge files causes uneven task durations.", rec="Compact to a uniform target size.")]
        return [self.ok(f"File sizes are reasonably uniform (CV {cv:.2f})" if cv is not None else "Distribution OK")]


# ======================================================================== deletes
class DeleteRatio(_Diag):
    id, title, category = "DELETE-001", "High delete-file ratio", "delete"
    default_severity = Severity.MEDIUM
    health_dimension = "delete"

    def run(self, ctx):
        if ctx.handle.md.format_version < 2:
            return [self.na("Format version 1 has no delete files")]
        a = ctx.analysis
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        th = a["thresholds"]
        del_files = sum(v["files"] for v in a["deletes"].values())
        del_rows = sum(v["records"] for v in a["deletes"].values())
        data_rows, data_files = a["data"]["records"], a["data"]["files"]
        if del_files == 0:
            return [self.ok("No delete files in the current snapshot", {"data_files": data_files})]
        row_ratio = del_rows / data_rows if data_rows else 1.0
        file_ratio = del_files / data_files if data_files else 1.0
        measured = {"delete_files": del_files, "delete_records": del_rows, "data_files": data_files, "data_records": data_rows,
                    "row_ratio": round(row_ratio, 4), "file_ratio": round(file_ratio, 3), "by_type": {k: v["files"] for k, v in a["deletes"].items()}}
        if row_ratio >= th["delete_ratio_warn"] or file_ratio >= th["delete_files_per_data_file_warn"]:
            sev = Severity.HIGH if row_ratio >= th["delete_ratio_high"] else Severity.MEDIUM
            return [self.finding(
                FindingStatus.FAIL, f"{del_files} delete files hold {del_rows} deleted-row markers ({row_ratio:.1%} of {data_rows} rows)", severity=sev,
                node="manifests", measured=measured,
                why="Merge-on-read applies delete files at scan time; the more there are, the more every query pays.",
                impact="Scan time grows with delete volume; equality deletes are the most expensive to apply.",
                rec="Compact data files that are affected by deletes (rewrite_data_files with delete-file-threshold) to physically remove deleted rows.")]
        return [self.ok(f"Delete volume is low ({row_ratio:.1%} of rows)", measured)]


class EqualityDeletes(_Diag):
    id, title, category = "DELETE-002", "Equality delete files in use", "delete"
    default_severity = Severity.LOW
    health_dimension = "delete"

    def run(self, ctx):
        if ctx.handle.md.format_version < 2:
            return [self.na("Format version 1 has no delete files")]
        a = ctx.analysis
        eq = a.get("deletes", {}).get("equality_delete") if a else None
        if eq and eq["files"]:
            return [self.finding(
                FindingStatus.FAIL, f"{eq['files']} equality delete file(s) with {eq['records']} rows", node="manifests", measured=dict(eq),
                why="Equality deletes must be joined against every data file with a lower sequence number, and not all engines can apply them.",
                impact="Slower scans and potential interoperability gaps (see Teradata compatibility).",
                rec="Convert to position deletes/deletion vectors by compacting affected partitions.")]
        return [self.ok("No equality delete files")]


class DeletionVectorIntegrity(_Diag):
    id, title, category = "DELETE-003", "Deletion vector integrity", "delete"
    default_severity = Severity.HIGH
    health_dimension = "delete"
    needs_storage = True

    def run(self, ctx):
        if ctx.handle.md.format_version < 3:
            return [self.na("Deletion vectors exist only in format version 3")]
        from otflens.readers.delete_files import inspect_deletion_vector

        a = ctx.analysis
        idx = ctx.handle.ensure_index()
        if not a or a.get("empty"):
            return [self.skip("Table has no snapshot")]
        rows = idx.rows(
            "SELECT e.path, e.dv_offset, e.dv_size, e.ref_file FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ? "
            "WHERE e.status != 2 AND e.file_type = 'deletion_vector' LIMIT 200", [a["snapshot_id"]])
        if not rows:
            return [self.na("No deletion vectors in the current snapshot")]
        probs = []
        for r in rows:
            try:
                res = inspect_deletion_vector(ctx.storage, r["path"], r["dv_offset"], r["dv_size"], referenced_data_file=r["ref_file"])
                probs += [f"{r['path']}@{r['dv_offset']}: {p}" for p in res["problems"]]
            except Exception as exc:  # noqa: BLE001 - becomes evidence on the finding
                probs.append(f"{r['path']}@{r['dv_offset']}: {getattr(exc, 'message', exc)}")
        if probs:
            return [self.finding(
                FindingStatus.FAIL, f"{len(probs)} deletion vector problem(s)", node="manifests", evidence=probs[:10],
                measured={"checked": len(rows), "invalid": len(probs)},
                why="A corrupt deletion vector makes engines either fail or apply the wrong deletes.", impact="Deleted rows may reappear.",
                rec="Restore the Puffin file or rewrite the affected data files.")]
        return [self.ok(f"{len(rows)} deletion vector(s) decoded with valid CRC-32", {"checked": len(rows)})]


# ======================================================================== statistics
def _bounds_coverage(ctx) -> dict[str, Any] | None:
    a = ctx.analysis
    if not a or a.get("empty") or a["data"]["files"] == 0:
        return None
    idx = ctx.handle.ensure_index()
    rows = idx.rows(
        "SELECT json_extract(j.value,'$.field_id') AS fid, COUNT(*) AS files, SUM(json_extract(j.value,'$.lower_bound') IS NOT NULL) AS with_bounds, "
        "SUM(json_extract(j.value,'$.null_count') IS NOT NULL) AS with_nulls "
        "FROM entries e JOIN manifest_snapshots ms ON ms.manifest = e.manifest AND ms.snapshot_id = ?, json_each(e.stats_json) j "
        "WHERE e.status != 2 AND e.file_type = 'data' AND e.stats_json IS NOT NULL GROUP BY fid", [a["snapshot_id"]])
    schema = ctx.handle.md.current_schema
    top = {fid: path for fid, (path, f) in schema.flat().items() if not f.children and not f.type.startswith(("list", "map", "struct"))} if schema else {}
    return {"rows": rows, "files": a["data"]["files"], "columns": top}


class MissingBounds(_Diag):
    id, title, category = "STATS-001", "Missing column bounds (data skipping)", "statistics"
    default_severity = Severity.MEDIUM
    health_dimension = "statistics"

    def run(self, ctx):
        cov = _bounds_coverage(ctx)
        if cov is None:
            return [self.skip("No data files to evaluate")]
        files = cov["files"]
        by_fid = {r["fid"]: r for r in cov["rows"]}
        weak = []
        for fid, name in cov["columns"].items():
            r = by_fid.get(fid)
            have = r["with_bounds"] if r else 0
            if have < files * (1 - ctx.thresholds["stats_missing_ratio_warn"]):
                weak.append({"column": name, "field_id": fid, "files_with_bounds": have, "files": files})
        if weak:
            return [self.finding(
                FindingStatus.FAIL, f"{len(weak)} column(s) lack lower/upper bounds in more than {ctx.thresholds['stats_missing_ratio_warn']:.0%} of data files",
                node="manifests", measured={"columns": weak[:30], "files_without_any_bounds": ctx.analysis["data"]["no_bounds"], "files": files},
                evidence=[f"{w['column']}: bounds in {w['files_with_bounds']}/{w['files']} files" for w in weak[:10]],
                why="Min/max bounds are what lets planners skip files for range and equality predicates.",
                impact="Predicates on these columns cannot prune files, forcing full scans.",
                rec="Check write.metadata.metrics.default / write.metadata.metrics.column.* (use 'truncate(16)' or 'full'), and rewrite files written by writers that disable metrics.")]
        return [self.ok("Column bounds are present for (nearly) all columns in all data files", {"files": files})]


class MissingNullCounts(_Diag):
    id, title, category = "STATS-002", "Missing null/value counts", "statistics"
    default_severity = Severity.LOW
    health_dimension = "statistics"

    def run(self, ctx):
        cov = _bounds_coverage(ctx)
        if cov is None:
            return [self.skip("No data files to evaluate")]
        n = ctx.analysis["data"]["no_null_counts"]
        files = cov["files"]
        if n and n / files > ctx.thresholds["stats_missing_ratio_warn"]:
            return [self.finding(
                FindingStatus.FAIL, f"{n} of {files} data files carry no null-value counts", node="manifests",
                measured={"files_without_null_counts": n, "files": files},
                why="IS NULL / IS NOT NULL predicates and aggregate pushdown (COUNT) depend on null counts.",
                rec="Enable metrics collection (write.metadata.metrics.default=truncate(16)).")]
        return [self.ok("Null counts are present", {"files": files})]


class MissingFileMetrics(_Diag):
    id, title, category = "STATS-003", "Files without any column metrics", "statistics"
    default_severity = Severity.HIGH
    health_dimension = "statistics"

    def run(self, ctx):
        a = ctx.analysis
        if not a or a.get("empty") or a["data"]["files"] == 0:
            return [self.skip("No data files to evaluate")]
        n, files = a["data"]["no_metrics"], a["data"]["files"]
        if n:
            sev = Severity.HIGH if n / files > 0.5 else Severity.MEDIUM
            return [self.finding(
                FindingStatus.FAIL, f"{n} of {files} data files have no column metrics at all", severity=sev, node="manifests",
                measured={"files_without_metrics": n, "files": files},
                why="Without per-file metrics no file can be pruned by column predicates and the planner has no size estimates.",
                impact="Full scans for every filtered query.", rec="Rewrite these files with metrics enabled (write.metadata.metrics.default).")]
        return [self.ok("All data files carry column metrics", {"files": files})]


class StatisticsFiles(_Diag):
    id, title, category = "STATS-004", "Table statistics (Puffin NDV) availability", "statistics"
    default_severity = Severity.INFO
    health_dimension = "statistics"

    def run(self, ctx):
        md = ctx.handle.md
        cur = md.current_snapshot_id
        if cur is None:
            return [self.skip("No snapshot")]
        have = [s for s in md.statistics if s.get("snapshot-id") == cur]
        if have:
            return [self.ok("Puffin statistics exist for the current snapshot", {"blobs": sum(len(s.get("blob-metadata", [])) for s in have)})]
        return [self.finding(
            FindingStatus.FAIL, "No Puffin statistics (NDV sketches) for the current snapshot", severity=Severity.INFO, node="statistics",
            measured={"statistics_files": len(md.statistics)},
            why="Engines such as Trino use NDV statistics from Puffin files for join ordering and cost-based planning.",
            rec="Generate them with the engine's ANALYZE command if your engine consumes them (optional).")]


ALL_DIAGNOSTICS: list[type[_Diag]] = [
    SnapshotLineage, MetadataLogCheck, ManifestReadability, ReferencedFilesExist, OrphanFiles, SpecChecks, SequenceNumbers, FormatVersionFeatures,
    SnapshotCount, StaleSnapshots, RetentionViolations, TinyCommitBursts, SmallFiles, OversizedFiles, PartitionSkewCheck, ExcessiveManifests,
    UnbalancedDistribution, DeleteRatio, EqualityDeletes, DeletionVectorIntegrity, MissingBounds, MissingNullCounts, MissingFileMetrics, StatisticsFiles,
]


def register_diagnostics(reg: PluginRegistry) -> None:
    for cls in ALL_DIAGNOSTICS:
        reg.register_diagnostic(cls())


# ======================================================================== engine
@dataclass
class DiagnosticReport:
    findings: list[DiagnosticFinding]
    health: dict[str, Any]
    ran: list[str]
    duration_ms: int
    snapshot_id: str | None
    generated_at_ms: int
    storage_comparison: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.model_dump(mode="json") for f in self.findings], "health": self.health, "ran": self.ran,
            "duration_ms": self.duration_ms, "snapshot_id": self.snapshot_id, "generated_at_ms": self.generated_at_ms,
            "storage_comparison": self.storage_comparison,
        }


def compute_health(findings: list[DiagnosticFinding], diag_dims: dict[str, str], scoring: dict[str, Any] | None = None) -> dict[str, Any]:
    sc = scoring or {}
    penalties = {**SEVERITY_PENALTY, **sc.get("penalties", {})}
    weights = {**DEFAULT_SCORING["dimension_weights"], **sc.get("dimension_weights", {})}  # type: ignore[dict-item]
    dims: dict[str, dict[str, Any]] = {}
    for dim in DIMENSIONS:
        ran = [f for f in findings if diag_dims.get(f.finding_id.split(".")[0]) == dim and f.status in (FindingStatus.PASS, FindingStatus.FAIL)]
        fails = [f for f in ran if f.status == FindingStatus.FAIL]
        worst: dict[str, int] = {}  # one penalty per diagnostic: its worst finding severity
        for f in fails:
            key = f.finding_id.split(".")[0]
            worst[key] = max(worst.get(key, 0), penalties.get(f.severity.value, 0))
        total_penalty = sum(worst.values())
        dims[dim] = {"score": None if not ran else max(0, 100 - total_penalty), "checks_run": len({f.finding_id.split(".")[0] for f in ran}),
                     "checks_failed": len(worst), "penalty": total_penalty}
    scored = {d: v for d, v in dims.items() if v["score"] is not None}
    wsum = sum(weights.get(d, 0) for d in scored)
    overall = round(sum(v["score"] * weights.get(d, 0) for d, v in scored.items()) / wsum) if scored and wsum else None
    return {
        "overall": overall, "dimensions": dims,
        "methodology": {
            "summary": "Each dimension starts at 100. Every failed diagnostic subtracts a penalty based on its worst finding severity. "
                       "PASS, NOT_APPLICABLE and SKIPPED results never reduce the score; dimensions with no executed checks are not scored. "
                       "The overall score is the weighted mean of scored dimensions.",
            "penalties": penalties, "dimension_weights": weights,
        },
    }


def _meta_finding(d: DiagnosticPlugin, status: FindingStatus, description: str) -> DiagnosticFinding:
    return DiagnosticFinding(finding_id=d.id, title=d.title, severity=Severity.INFO, status=status, category=d.category, description=description)


def run_diagnostics(handle, storage, *, thresholds: dict[str, Any] | None = None, scoring: dict[str, Any] | None = None,
                    snapshot_id: int | None = None, only: list[str] | None = None, include_storage: bool = True,
                    progress: Callable[[float, str], None] | None = None, cancel: Callable[[], None] | None = None,
                    registry: PluginRegistry | None = None) -> DiagnosticReport:
    from otflens.plugins.base import get_registry

    reg = registry or get_registry()
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    t0 = time.perf_counter()
    cap = handle.capabilities()
    snap = handle.resolve_snapshot(snapshot_id)
    handle.ensure_index(progress=(lambda f, m: progress and progress(f * 0.4, m)), cancel=cancel)
    analysis = snapshot_aggregates(handle, snap.snapshot_id if snap else None, th)
    storage_comparison = None
    if include_storage and storage is not None:
        try:
            storage_comparison = storage_tree.ensure_paths(handle, storage, progress=(lambda f, m: progress and progress(0.4 + f * 0.3, m)), cancel=cancel)
        except Exception as exc:  # noqa: BLE001 - surfaced as skipped checks with the reason
            log.warning("storage comparison failed: %s", exc)
            storage_comparison = {"listed": False, "listing_error": getattr(exc, "message", str(exc))}
    th["_paths_info"] = storage_comparison or {"listed": False, "listing_error": "storage comparison disabled"}
    findings: list[DiagnosticFinding] = []
    ran: list[str] = []
    dims: dict[str, str] = {}
    diags = [d for d in reg.diagnostics.values() if not only or d.id in only]
    for i, d in enumerate(diags):
        if cancel:
            cancel()
        dims[d.id] = d.health_dimension
        if progress:
            progress(0.7 + 0.3 * i / max(len(diags), 1), f"Running {d.id}")
        if handle.format not in d.applicable_formats:
            findings.append(_meta_finding(d, FindingStatus.NOT_APPLICABLE, f"Not applicable to {handle.format.value} tables"))
            continue
        missing = [c for c in d.required_capabilities if c not in cap.supports]
        if missing:
            findings.append(_meta_finding(d, FindingStatus.NOT_APPLICABLE, f"Requires unsupported capability: {', '.join(missing)}"))
            continue
        if d.needs_storage and storage is None:
            findings.append(_meta_finding(d, FindingStatus.SKIPPED, "Storage access is required for this check"))
            continue
        ctx = DiagnosticContext(handle=handle, storage=storage, thresholds=th, analysis=analysis, cancel=cancel)
        with DIAGNOSTIC_SECONDS.labels(d.id).time():
            try:
                res = list(d.run(ctx))
            except Exception as exc:  # noqa: BLE001 - a crashing check must not hide others; it is reported, never swallowed
                log.exception("diagnostic %s crashed", d.id)
                res = [_meta_finding(d, FindingStatus.SKIPPED, f"Check could not complete: {type(exc).__name__}: {getattr(exc, 'message', str(exc))[:300]}")]
        for f in res:
            if f.status == FindingStatus.FAIL:
                DIAGNOSTIC_FINDINGS.labels(d.id, f.severity.value).inc()
        findings.extend(res)
        ran.append(d.id)
    JOBS.labels("diagnostics", "completed").inc()
    health = compute_health(findings, dims, scoring)
    if progress:
        progress(1.0, "Diagnostics complete")
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    findings.sort(key=lambda f: (0 if f.status == FindingStatus.FAIL else 1, order[f.severity.value], f.finding_id))
    return DiagnosticReport(findings=findings, health=health, ran=ran, duration_ms=int((time.perf_counter() - t0) * 1000),
                            snapshot_id=str(snap.snapshot_id) if snap else None, generated_at_ms=int(time.time() * 1000),
                            storage_comparison=storage_comparison)
