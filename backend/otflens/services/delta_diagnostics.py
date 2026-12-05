"""Delta Lake diagnostics. Findings use the shared finding model and health score, so the existing diagnostics UI renders them.

Every finding is derived from the transaction log or an object listing. Checks that cannot run emit SKIPPED / NOT_APPLICABLE and
never lower the score.
"""

from __future__ import annotations

import logging
import statistics
import time
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from otflens.domain.models import DiagnosticFinding, FindingStatus, Severity, TableFormat
from otflens.errors import OtfLensError
from otflens.formats.delta import DeltaFile, DeltaTableHandle
from otflens.plugins.base import DiagnosticContext
from otflens.services.analysis import DEFAULT_THRESHOLDS, coefficient_of_variation
from otflens.services.delta import (
    ObjectListing,
    list_table_objects,
    parse_interval_hours,
    partition_key,
    storage_comparison,
    target_file_bytes,
)
from otflens.services.delta_planners import plan_vacuum
from otflens.services.diagnostics import DiagnosticReport, _Diag, compute_health, mib
from otflens.storage.base import AuthorizedStorage

log = logging.getLogger(__name__)

DELTA_THRESHOLDS: dict[str, Any] = {
    **DEFAULT_THRESHOLDS,
    "delta_commits_since_checkpoint_warn": 50,
    "delta_commits_since_checkpoint_high": 200,
    "delta_over_partition_min_partitions": 100,
    "delta_dv_integrity_sample": 200,
    "delta_min_deleted_file_retention_hours": 24,
    "delta_unreferenced_high_ratio": 0.05,
}


class _DeltaDiag(_Diag):
    applicable_formats = (TableFormat.DELTA,)


def _files(ctx: DiagnosticContext) -> list[DeltaFile]:
    return ctx.analysis["files"]


def _storage_info(ctx: DiagnosticContext) -> dict[str, Any] | None:
    info = ctx.analysis.get("storage")
    return info if info and info.get("listed") and not info.get("truncated") else None


# ======================================================================== metadata
class LogCheckpointing(_DeltaDiag):
    id, title, category = "DELTA-001", "Transaction log checkpointing", "structural"
    default_severity = Severity.MEDIUM
    health_dimension = "metadata"

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        cps = h.checkpoint_versions
        latest = h.latest_version
        since = latest - cps[-1] if cps else latest + 1
        warn, high = ctx.thresholds["delta_commits_since_checkpoint_warn"], ctx.thresholds["delta_commits_since_checkpoint_high"]
        measured = {"latest_version": latest, "latest_checkpoint": cps[-1] if cps else None, "commits_since_checkpoint": since, "checkpoints_found": len(cps)}
        if since < warn:
            return [self.ok("Recent checkpoint keeps log replay short", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{since} commits are not covered by a checkpoint" if cps else f"No checkpoint exists for {since} commits",
            severity=Severity.HIGH if since >= high else Severity.MEDIUM, node="_delta_log", measured=measured,
            evidence=[f"latest version {latest}", f"latest checkpoint {cps[-1]}" if cps else "no checkpoint files found"],
            why="Readers rebuild table state from the latest checkpoint plus every later JSON commit; a long tail slows every query's planning.",
            impact="Higher metadata read latency and more object-store requests for each table open.",
            rec="Check that the writer creates checkpoints (delta.checkpointInterval, default 10) and that checkpoint writes are not failing.")]


class ReferencedFilesExist(_DeltaDiag):
    id, title, category = "DELTA-002", "Referenced files exist", "structural"
    default_severity = Severity.CRITICAL
    health_dimension = "metadata"
    needs_storage = True

    def run(self, ctx):
        info = _storage_info(ctx)
        if info is None:
            return [self.skip("A complete object listing is required")]
        out = []
        if info["missing_total"]:
            out.append(self.finding(
                FindingStatus.FAIL, f"{info['missing_total']} active data file(s) are missing from storage", suffix="data", node="files",
                evidence=[m["path"] for m in info["missing_files"][:10]], measured={"missing": info["missing_total"], "live_files": info["live_files"]},
                files=[m["path"] for m in info["missing_files"]],
                why="Every active file must exist for the current table version to be readable.",
                impact="Queries touching these files fail; the table may be partially or fully unreadable.",
                rec="Restore the files from backup or object versioning. A VACUUM with too short a retention or an external delete are common causes."))
        if info["missing_dv_total"]:
            out.append(self.finding(
                FindingStatus.FAIL, f"{info['missing_dv_total']} deletion vector file(s) are missing", suffix="deletion-vectors", node="deletion vectors",
                evidence=[m["location"] or m["path"] for m in info["missing_deletion_vectors"][:10]], measured={"missing": info["missing_dv_total"]},
                why="A data file with a deletion vector cannot be read correctly without it.",
                impact="Reads of the affected files fail, or deleted rows could reappear in engines that ignore the failure.",
                rec="Restore the deletion vector files, or restore the table to a version before they were referenced."))
        return out or [self.ok("All active data files and deletion vector files exist", {"live_files": info["live_files"]})]


class ExternalFiles(_DeltaDiag):
    id, title, category = "DELTA-003", "Files outside the table location", "structural"
    default_severity = Severity.MEDIUM
    health_dimension = "metadata"

    def run(self, ctx):
        external = [f for f in _files(ctx) if f.external]
        if not external:
            return [self.ok("All active files are inside the table location")]
        return [self.finding(
            FindingStatus.FAIL, f"{len(external)} active file(s) are referenced by absolute path outside the table location", node="files",
            evidence=[f.uri for f in external[:10]], measured={"files": len(external)}, files=[f.uri for f in external],
            why="Shallow clones and some migrations reference files owned by another table; those files cannot be inspected or vacuumed with this table.",
            impact="Access to these files needs separate permissions, and deleting the source table can break this one.",
            rec="Confirm the sharing is intended, or materialize the files with a deep clone.")]


def _hours(cfg: dict[str, str], key: str) -> float | None:
    return parse_interval_hours(cfg.get(key))


class RetentionConfig(_DeltaDiag):
    id, title, category = "DELTA-004", "Retention configuration", "specification"
    default_severity = Severity.MEDIUM
    health_dimension = "metadata"

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        cfg = h.config_at(h.latest_version)
        deleted = _hours(cfg, "delta.deletedFileRetentionDuration")
        log_ret = _hours(cfg, "delta.logRetentionDuration")
        minimum = ctx.thresholds["delta_min_deleted_file_retention_hours"]
        measured = {"deleted_file_retention_hours": deleted, "log_retention_hours": log_ret}
        out = []
        if deleted is not None and deleted < minimum:
            out.append(self.finding(
                FindingStatus.FAIL, f"Removed files are retained for only {deleted:g} hours", suffix="deleted-files", node="configuration", measured=measured,
                why="Readers that started before a file was removed, and time travel, rely on removed files staying in storage.",
                impact="Long-running queries or recent time travel can fail with missing-file errors after VACUUM.",
                rec="Use at least the 7-day default for delta.deletedFileRetentionDuration unless every reader is short-lived."))
        if deleted is not None and log_ret is not None and log_ret < deleted:
            out.append(self.finding(
                FindingStatus.FAIL, "Log retention is shorter than removed-file retention", suffix="log-shorter", severity=Severity.LOW, node="configuration", measured=measured,
                why="Versions cannot be time-travelled once their log entries are cleaned up, however long their data files are kept.",
                impact="Retained data files are not reachable through time travel.",
                rec="Set delta.logRetentionDuration at least as long as delta.deletedFileRetentionDuration."))
        return out or [self.ok("Retention settings are consistent", measured)]


# ======================================================================== layout
class UnreferencedFiles(_DeltaDiag):
    id, title, category = "DELTA-005", "Unreferenced files", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"
    needs_storage = True

    def run(self, ctx):
        info = _storage_info(ctx)
        if info is None:
            return [self.skip("A complete object listing is required")]
        total = sum(f.size or 0 for f in _files(ctx)) or 1
        if not info["unreferenced_total"]:
            return [self.ok("No unreferenced files older than the grace period", {"grace_hours": info["grace_hours"]})]
        ratio = info["unreferenced_bytes"] / total
        sev = Severity.MEDIUM if ratio >= ctx.thresholds["delta_unreferenced_high_ratio"] else Severity.LOW
        return [self.finding(
            FindingStatus.FAIL, f"{info['unreferenced_total']} unreferenced file(s) use {mib(info['unreferenced_bytes'])}", severity=sev, node="storage",
            evidence=[u["path"] for u in info["unreferenced"][:10]], measured={"files": info["unreferenced_total"], "bytes": info["unreferenced_bytes"], "share_of_table": round(ratio, 4)},
            files=[u["path"] for u in info["unreferenced"]], confidence="medium",
            why="Files that no version of the loaded log references waste storage. Failed or aborted writes leave them behind.",
            impact="Storage cost; they are also invisible to readers, so they are only a hygiene issue.",
            rec="VACUUM removes them once they are older than the retention period. Verify with VACUUM ... DRY RUN first.")]


class SmallFiles(_DeltaDiag):
    id, title, category = "DELTA-006", "Small files", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        files = _files(ctx)
        th = ctx.thresholds
        if len(files) < th["small_file_min_count"]:
            return [self.na(f"Only {len(files)} files; at least {th['small_file_min_count']} are needed to judge", {"files": len(files)})]
        small = [f for f in files if (f.size or 0) < th["small_file_bytes"]]
        ratio = len(small) / len(files)
        measured = {"files": len(files), "small_files": len(small), "ratio": round(ratio, 4), "threshold_bytes": th["small_file_bytes"]}
        if ratio < th["small_file_ratio_warn"]:
            return [self.ok(f"{len(small)} of {len(files)} files are below {mib(th['small_file_bytes'])}", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{ratio:.0%} of files ({len(small)} of {len(files)}) are below {mib(th['small_file_bytes'])}",
            severity=Severity.HIGH if ratio >= th["small_file_ratio_high"] else Severity.MEDIUM, node="files", measured=measured,
            evidence=[f"{f.path}: {mib(f.size or 0)}" for f in small[:10]], files=[f.path for f in small],
            why="Many small files add per-file planning and open overhead, and slow every scan.",
            impact="Slower queries and more object-store requests than a compacted layout.",
            rec="Run OPTIMIZE (see the OPTIMIZE planner for a simulation) and consider auto-compaction or larger write batches.")]


class OversizedFiles(_DeltaDiag):
    id, title, category = "DELTA-007", "Oversized files", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"

    def run(self, ctx):
        files = _files(ctx)
        target = target_file_bytes(ctx.handle)
        limit = target * ctx.thresholds["oversized_factor"]
        big = [f for f in files if (f.size or 0) > limit]
        measured = {"target_bytes": target, "limit_bytes": int(limit), "oversized": len(big)}
        if not big:
            return [self.ok(f"No file is larger than {mib(limit)}", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{len(big)} file(s) exceed {ctx.thresholds['oversized_factor']:g}x the {mib(target)} target size", node="files", measured=measured,
            evidence=[f"{f.path}: {mib(f.size or 0)}" for f in big[:10]], files=[f.path for f in big],
            why="Very large files limit parallelism and make a small update expensive.",
            impact="Less parallel scans; larger rewrites on UPDATE or DELETE without deletion vectors.",
            rec="Lower the target size (delta.targetFileSize) or re-partition so files stay near the target.")]


class PartitionSkewCheck(_DeltaDiag):
    id, title, category = "DELTA-008", "Partition skew", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        if not h.partition_columns[-1]:
            return [self.na("The table is not partitioned")]
        counts: dict[str, int] = defaultdict(int)
        for f in _files(ctx):
            counts[partition_key(h, f)] += 1
        th = ctx.thresholds
        if len(counts) < th["partition_skew_min_partitions"]:
            return [self.na(f"{len(counts)} partitions; at least {th['partition_skew_min_partitions']} are needed to judge", {"partitions": len(counts)})]
        median = statistics.median(counts.values())
        top = max(counts, key=lambda k: counts[k])
        ratio = counts[top] / median if median else 0.0
        measured = {"partitions": len(counts), "median_files": median, "max_files": counts[top], "ratio": round(ratio, 2), "largest_partition": top}
        if ratio < th["partition_skew_ratio"]:
            return [self.ok(f"Largest partition holds {ratio:.1f}x the median file count", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"Partition '{top}' has {counts[top]} files, {ratio:.1f}x the median ({median:g})", node=top, measured=measured,
            evidence=[f"{k}: {n} files" for k, n in sorted(counts.items(), key=lambda kv: -kv[1])[:5]],
            why="A skewed partition column concentrates data and write contention on a few partitions.",
            impact="Uneven task sizes and hot partitions during reads and OPTIMIZE.",
            rec="Pick a partition column with a more even distribution, or add a finer-grained column.")]


class OverPartitioning(_DeltaDiag):
    id, title, category = "DELTA-009", "Over-partitioning", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        if not h.partition_columns[-1]:
            return [self.na("The table is not partitioned")]
        sizes: dict[str, int] = defaultdict(int)
        for f in _files(ctx):
            sizes[partition_key(h, f)] += f.size or 0
        minimum = ctx.thresholds["delta_over_partition_min_partitions"]
        if len(sizes) < minimum:
            return [self.na(f"{len(sizes)} partitions; at least {minimum} are needed to judge", {"partitions": len(sizes)})]
        avg = sum(sizes.values()) / len(sizes)
        small = ctx.thresholds["small_file_bytes"]
        measured = {"partitions": len(sizes), "average_partition_bytes": int(avg)}
        if avg >= small:
            return [self.ok(f"Average partition holds {mib(avg)}", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{len(sizes)} partitions average only {mib(avg)}", node="partitioning", measured=measured,
            evidence=[f"partition columns: {', '.join(h.partition_columns[-1])}"],
            why="Partitions below a file's worth of data make small files unavoidable.",
            impact="Small files, slower listing, and little benefit from partition pruning.",
            rec="Use a coarser partition column, or remove partitioning and rely on data skipping or clustering.")]


class UnbalancedSizes(_DeltaDiag):
    id, title, category = "DELTA-010", "File size balance", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"

    def run(self, ctx):
        sizes = [float(f.size or 0) for f in _files(ctx)]
        if len(sizes) < 10:
            return [self.na("At least 10 files are needed", {"files": len(sizes)})]
        cv = coefficient_of_variation(sizes)
        limit = ctx.thresholds["unbalanced_cv"]
        measured = {"files": len(sizes), "coefficient_of_variation": round(cv, 3) if cv is not None else None, "limit": limit}
        if cv is None or cv <= limit:
            return [self.ok("File sizes are reasonably uniform", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"File sizes vary widely (coefficient of variation {cv:.2f})", node="files", measured=measured,
            why="Highly uneven files cause stragglers: a few tasks read far more data than the rest.",
            impact="Longer wall-clock query time than the total data volume suggests.",
            rec="Compact with OPTIMIZE so files converge on the target size.")]


class TinyCommitBursts(_DeltaDiag):
    id, title, category = "DELTA-011", "Bursts of tiny commits", "layout"
    default_severity = Severity.MEDIUM
    health_dimension = "layout"

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        th = ctx.thresholds
        tiny = sorted((v for v in h.versions if v.added_files and not v.removed_files and v.added_records is not None and v.added_records <= th["tiny_commit_records"] and v.timestamp_ms),
                      key=lambda v: v.timestamp_ms)
        window = th["tiny_commit_window_minutes"] * 60_000
        best: list = []
        left = 0
        for right in range(len(tiny)):
            while tiny[right].timestamp_ms - tiny[left].timestamp_ms > window:
                left += 1
            if right - left + 1 > len(best):
                best = tiny[left: right + 1]
        measured = {"tiny_commits": len(tiny), "largest_burst": len(best), "burst_limit": th["tiny_commit_burst"], "window_minutes": th["tiny_commit_window_minutes"]}
        if len(best) < th["tiny_commit_burst"]:
            return [self.ok("No burst of tiny commits", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{len(best)} commits of at most {th['tiny_commit_records']} rows within {th['tiny_commit_window_minutes']} minutes", node="commits", measured=measured,
            evidence=[f"version {v.version_id}: {v.added_records} rows in {v.added_files} file(s)" for v in best[:10]], snaps=[v.version_id for v in best],
            why="Frequent tiny writes create many small files and a long transaction log.",
            impact="Small-file overhead and fast-growing log, even when the total data volume is small.",
            rec="Batch writes (larger micro-batch intervals) or enable auto-compaction and optimize-write.")]


class VacuumBacklog(_DeltaDiag):
    id, title, category = "DELTA-012", "VACUUM backlog", "layout"
    default_severity = Severity.LOW
    health_dimension = "layout"
    needs_storage = True

    def run(self, ctx):
        listing: ObjectListing | None = ctx.analysis.get("listing")
        if listing is None or listing.error or listing.truncated:
            return [self.skip("A complete object listing is required")]
        plan = plan_vacuum(ctx.handle, ctx.storage, listing=listing, sample_size=10)
        total = sum(f.size or 0 for f in _files(ctx)) or 1
        measured = {"deletable_files": plan["deletable_files"], "deletable_bytes": plan["deletable_bytes"], "retention_hours": plan["retention_hours"]}
        if not plan["deletable_files"]:
            return [self.ok("Nothing is waiting for VACUUM", measured)]
        ratio = plan["deletable_bytes"] / total
        return [self.finding(
            FindingStatus.FAIL, f"VACUUM could remove {plan['deletable_files']} file(s), {mib(plan['deletable_bytes'])}", severity=Severity.MEDIUM if ratio >= 0.5 else Severity.LOW,
            node="storage", measured={**measured, "share_of_table": round(ratio, 4)}, evidence=[s["path"] for s in plan["samples"][:10]], confidence="medium",
            why="Removed data files stay in storage until VACUUM deletes them once they are older than the retention period.",
            impact="Storage cost. Deleting them also ends time travel to the versions that used them.",
            rec="Review the VACUUM planner, run VACUUM ... DRY RUN, and schedule regular VACUUM if the history is not needed.")]


# ======================================================================== delete (deletion vectors)
class DeletionVectorRatio(_DeltaDiag):
    id, title, category = "DELTA-013", "Deleted-row ratio", "delete"
    default_severity = Severity.MEDIUM
    health_dimension = "delete"

    def run(self, ctx):
        files = _files(ctx)
        with_dv = [f for f in files if f.dv]
        if not with_dv:
            return [self.na("No active file has a deletion vector")]
        th = ctx.thresholds
        heavy = [f for f in with_dv if (f.deleted_ratio or 0) >= th["delete_ratio_warn"]]
        total_rows = sum(f.num_records or 0 for f in files)
        deleted = sum(f.dv.cardinality for f in with_dv if f.dv)
        overall = deleted / total_rows if total_rows else 0.0
        measured = {"files_with_vectors": len(with_dv), "deleted_rows": deleted, "table_deleted_ratio": round(overall, 4), "heavy_files": len(heavy)}
        if not heavy:
            return [self.ok(f"{len(with_dv)} file(s) carry deletion vectors, none above {th['delete_ratio_warn']:.0%} deleted", measured)]
        return [self.finding(
            FindingStatus.FAIL, f"{len(heavy)} file(s) have at least {th['delete_ratio_warn']:.0%} of their rows deleted", node="deletion vectors",
            severity=Severity.HIGH if overall >= th["delete_ratio_high"] else Severity.MEDIUM, measured=measured,
            evidence=[f"{f.path}: {f.dv.cardinality} of {f.num_records} rows ({(f.deleted_ratio or 0):.0%})" for f in heavy[:10] if f.dv], files=[f.path for f in heavy],
            why="Deleted rows still occupy storage and must be filtered at read time until the files are rewritten.",
            impact="Reads scan data that is then discarded, and metadata grows with every vector.",
            rec="Rewrite the affected files with REORG TABLE ... APPLY (PURGE) or OPTIMIZE.")]


class DeletionVectorIntegrity(_DeltaDiag):
    id, title, category = "DELTA-014", "Deletion vector integrity", "delete"
    default_severity = Severity.CRITICAL
    health_dimension = "delete"
    needs_storage = True

    def run(self, ctx):
        h: DeltaTableHandle = ctx.handle
        files = _files(ctx)
        with_dv = sorted((f for f in files if f.dv), key=lambda f: -(f.dv.cardinality if f.dv else 0))
        invalid = [f for f in files if f.dv_error]
        if not with_dv and not invalid:
            return [self.na("No active file has a deletion vector")]
        sample = with_dv[: ctx.thresholds["delta_dv_integrity_sample"]]
        corrupt: list[str] = [f"{f.path}: descriptor invalid - {f.dv_error}" for f in invalid]
        unreadable: list[str] = []
        for f in sample:
            if ctx.cancel:
                ctx.cancel()
            try:
                dec = h.read_dv(f)
            except OtfLensError as exc:
                unreadable.append(f"{f.path}: {exc.message}")
                continue
            except Exception as exc:  # noqa: BLE001 - e.g. missing object
                unreadable.append(f"{f.path}: {type(exc).__name__}")
                continue
            if not dec.healthy:
                problems = []
                if dec.crc_valid is False:
                    problems.append("checksum mismatch")
                if not dec.cardinality_matches:
                    problems.append(f"{dec.cardinality} rows decoded, descriptor says {f.dv.cardinality if f.dv else '?'}")
                if dec.max_row_index_matches is False:
                    problems.append("a row index exceeds maxRowIndex")
                if f.num_records is not None and dec.max_position is not None and dec.max_position >= f.num_records:
                    problems.append("a deleted row index is beyond the file's row count")
                corrupt.append(f"{f.path}: {', '.join(problems)}")
        measured = {"checked": len(sample), "total_with_vectors": len(with_dv), "invalid_descriptors": len(invalid), "corrupt": len(corrupt), "unreadable": len(unreadable)}
        out = []
        if corrupt:
            out.append(self.finding(FindingStatus.FAIL, f"{len(corrupt)} deletion vector(s) are inconsistent", suffix="corrupt", node="deletion vectors", evidence=corrupt[:10], measured=measured,
                                    why="A deletion vector that disagrees with its descriptor or checksum cannot be trusted to hide the right rows.",
                                    impact="Engines may reject the file, or return rows that were deleted.",
                                    rec="Restore the table to a version before the commit that wrote the vector and report the writer's version."))
        if unreadable:
            out.append(self.finding(FindingStatus.FAIL, f"{len(unreadable)} deletion vector(s) cannot be read", suffix="unreadable", severity=Severity.HIGH, node="deletion vectors",
                                    evidence=unreadable[:10], measured=measured,
                                    why="The descriptor points at a bitmap file that is missing, outside authorised storage, or unreadable.",
                                    impact="Reads of the affected data files fail.", rec="Check that the files exist and that this connection may read them."))
        if not out:
            suffix = "" if len(sample) == len(with_dv) else f" (sample of {len(sample)} largest)"
            out.append(self.ok(f"{len(sample)} deletion vector(s) decoded and verified{suffix}", measured))
        return out


# ======================================================================== statistics
class MissingStats(_DeltaDiag):
    id, title, category = "DELTA-015", "File statistics", "statistics"
    default_severity = Severity.MEDIUM
    health_dimension = "statistics"

    def run(self, ctx):
        files = _files(ctx)
        if not files:
            return [self.na("The table has no active files")]
        missing = [f for f in files if f.stats is None and not f.stats_invalid]
        invalid = [f for f in files if f.stats_invalid]
        ratio = len(missing) / len(files)
        measured = {"files": len(files), "without_stats": len(missing), "invalid_stats": len(invalid), "ratio": round(ratio, 4)}
        out = []
        if invalid:
            out.append(self.finding(FindingStatus.FAIL, f"{len(invalid)} file(s) have unreadable statistics", suffix="invalid", severity=Severity.HIGH, node="files", measured=measured,
                                    files=[f.path for f in invalid], evidence=[f.path for f in invalid[:10]],
                                    why="Malformed statistics are ignored by readers and break data skipping for those files.",
                                    impact="No file skipping for the affected files.", rec="Recompute statistics with ANALYZE or rewrite the files."))
        if ratio >= ctx.thresholds["stats_missing_ratio_warn"]:
            out.append(self.finding(FindingStatus.FAIL, f"{ratio:.0%} of files ({len(missing)} of {len(files)}) have no statistics", suffix="missing", node="files", measured=measured,
                                    files=[f.path for f in missing], evidence=[f.path for f in missing[:10]],
                                    why="Min/max values and null counts let engines skip files that cannot match a filter.",
                                    impact="Full scans of these files, and no row counts for metadata-only queries.",
                                    rec="Check that the writer collects statistics (delta.dataSkippingNumIndexedCols) and recompute them for existing files."))
        return out or [self.ok("Files carry statistics", measured)]


ALL_DELTA_DIAGNOSTICS: list[type[_DeltaDiag]] = [
    LogCheckpointing, ReferencedFilesExist, ExternalFiles, RetentionConfig, UnreferencedFiles, SmallFiles, OversizedFiles, PartitionSkewCheck,
    OverPartitioning, UnbalancedSizes, TinyCommitBursts, VacuumBacklog, DeletionVectorRatio, DeletionVectorIntegrity, MissingStats,
]


# ======================================================================== engine
def run_delta_diagnostics(handle: DeltaTableHandle, storage: AuthorizedStorage | None, *, version: str | int | None = None, thresholds: dict[str, Any] | None = None,
                          scoring: dict[str, Any] | None = None, include_storage: bool = True, progress: Callable[[float, str], None] | None = None,
                          cancel: Callable[[], None] | None = None) -> DiagnosticReport:
    t0 = time.perf_counter()
    v = handle.resolve_version(version)
    th = {**DELTA_THRESHOLDS, **(thresholds or {})}
    files = list(handle.state_at(v)[0].values())
    is_latest = v == handle.latest_version
    listing: ObjectListing | None = None
    storage_info: dict[str, Any] | None = None
    if include_storage and storage is not None and is_latest:
        if progress:
            progress(0.1, "Listing table objects")
        listing = list_table_objects(handle, storage)
        storage_info = storage_comparison(handle, storage, listing=listing, grace_hours=th["orphan_grace_hours"])
    analysis = {"files": files, "storage": storage_info, "listing": listing, "version": v}
    findings: list[DiagnosticFinding] = []
    ran: list[str] = []
    dims: dict[str, str] = {}
    diags = [cls() for cls in ALL_DELTA_DIAGNOSTICS]
    for i, d in enumerate(diags):
        if cancel:
            cancel()
        dims[d.id] = d.health_dimension
        if progress:
            progress(0.2 + 0.8 * i / len(diags), f"Running {d.id}")
        if d.needs_storage and (storage is None or not include_storage or not is_latest):
            reason = "Storage checks run only for the latest version" if not is_latest else "Storage access is required for this check"
            findings.append(d.skip(reason))
            continue
        ctx = DiagnosticContext(handle=handle, storage=storage, thresholds=th, analysis=analysis, cancel=cancel)
        try:
            res = list(d.run(ctx))
        except Exception as exc:  # noqa: BLE001 - a crashing check must not hide the others; it is reported, never swallowed
            log.exception("delta diagnostic %s crashed", d.id)
            res = [d.skip(f"Check could not complete: {type(exc).__name__}: {getattr(exc, 'message', str(exc))[:300]}")]
        findings.extend(res)
        ran.append(d.id)
    health = compute_health(findings, dims, scoring)
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    findings.sort(key=lambda f: (0 if f.status == FindingStatus.FAIL else 1, order[f.severity.value], f.finding_id))
    if progress:
        progress(1.0, "Diagnostics complete")
    return DiagnosticReport(findings=findings, health=health, ran=ran, duration_ms=int((time.perf_counter() - t0) * 1000), snapshot_id=str(v),
                            generated_at_ms=int(time.time() * 1000), storage_comparison=storage_info)
