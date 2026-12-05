"""Table assistant: answers questions about a table from its *actual* metadata.

Default mode ("rules") needs no external service: the question is routed to an intent handler that runs the same services as
the UI (snapshot diff, diagnostics, planners, analytics ...) and phrases the measured facts. Optional mode ("llm"): if an
administrator configures an OpenAI-compatible endpoint (OTFLENS_LLM_ENDPOINT), the same facts - redacted - are sent to it to
be phrased more naturally; the model is instructed to use only those facts. Nothing is sent anywhere unless that is configured.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from otflens.errors import OtfLensError
from otflens.formats.iceberg.metadata import SnapshotMeta
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.secure import redact
from otflens.services import analytics, planners, sqlgen, storage_tree
from otflens.services.analysis import DEFAULT_THRESHOLDS, partition_skew, snapshot_aggregates
from otflens.services.diff import snapshot_diff
from otflens.services.llm import LlmClient, llm_configured, make_client

MAX_QUESTION = 1000


# ------------------------------------------------------------------ formatting
def _b(n: float | int | None) -> str:
    if n is None:
        return "n/a"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def _n(n: int | float | None) -> str:
    return "n/a" if n is None else f"{int(n):,}"


def _t(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M UTC") if ms else "n/a"


def _signed(n: int) -> str:
    return f"+{n:,}" if n > 0 else f"{n:,}"


def _dur(ms: int) -> str:
    s = abs(ms) // 1000
    if s < 120:
        return f"{s}s"
    if s < 7200:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s // 3600} h"
    return f"{s // 86400} days"


def _part(p: dict[str, Any]) -> str:
    return ", ".join(f"{k}={v}" for k, v in p.items()) or "(unpartitioned)"


def _writer(s: SnapshotMeta) -> str | None:
    sm = s.summary
    eng = sm.get("engine-name") or sm.get("app-id") or sm.get("added-by")
    if not eng:
        return None
    return f"{eng} {sm['engine-version']}" if sm.get("engine-version") and "engine-name" in sm else eng


# ------------------------------------------------------------------ context & results
@dataclass
class AssistantContext:
    handle: IcebergTableHandle
    message: str
    snapshot_id: str | None = None
    history: list[dict[str, str]] = field(default_factory=list)
    diagnostics: Callable[[bool], dict[str, Any]] | None = None
    thresholds: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))
    resolve: Callable[[str], str] | None = None
    llm: LlmClient | None = None

    @property
    def md(self):
        return self.handle.md

    @property
    def text(self) -> str:
        return self.message.lower()


@dataclass
class Result:
    intent: str
    text: str
    facts: dict[str, Any] = field(default_factory=dict)
    sources: list[dict[str, str]] = field(default_factory=list)
    followups: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


def _src(label: str, path: str) -> dict[str, str]:
    return {"label": label, "path": path}


# ------------------------------------------------------------------ snapshot references in free text
def _earliest(md) -> SnapshotMeta | None:
    return min(md.snapshots, key=lambda s: (s.timestamp_ms, s.snapshot_id)) if md.snapshots else None


def find_snapshots(ctx: AssistantContext) -> list[SnapshotMeta]:
    """Snapshots mentioned in the question (ids, branch/tag names, 'first', 'latest'), in order of appearance."""
    md, text = ctx.md, ctx.message
    found: list[tuple[int, SnapshotMeta]] = []
    for m in re.finditer(r"\d{6,}", text):
        s = md.snapshot(int(m.group()))
        if s:
            found.append((m.start(), s))
    for name, ref in md.refs.items():
        if len(name) < 3:
            continue
        if name == "main":
            rx = re.compile(r"\bmain (?:branch|ref)\b|\b(?:branch|ref) main\b", re.I)
        else:
            rx = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", re.I)
        hit = rx.search(text)
        snap = md.snapshot(ref.get("snapshot-id"))
        if hit and snap:
            found.append((hit.start(), snap))
    for m in re.finditer(r"\b(first|oldest|initial|earliest)\b(?:\s+(?:snapshot|commit|version))?", text, re.I):
        e = _earliest(md)
        if e:
            found.append((m.start(), e))
    cur = md.current_snapshot
    pair_words = re.search(r"\b(between|and|vs|versus|since|compare|to)\b", ctx.text)
    for m in re.finditer(r"\b(latest|newest|current|last)\b\s+(snapshot|commit|version)|\b(latest|newest|current|last)\b", text, re.I):
        explicit = m.group(2) is not None
        if cur and (explicit or pair_words):
            found.append((m.start(), cur))
    found.sort(key=lambda x: x[0])
    out: list[SnapshotMeta] = []
    for _, s in found:
        if all(s.snapshot_id != o.snapshot_id for o in out):
            out.append(s)
    return out


# ------------------------------------------------------------------ handlers
def _diff_pair(ctx: AssistantContext, snaps: list[SnapshotMeta]) -> tuple[SnapshotMeta | None, SnapshotMeta | None, list[str]]:
    md = ctx.md
    cur = md.current_snapshot
    notes: list[str] = []
    if len(snaps) >= 2:
        a, b = sorted(snaps[:2], key=lambda s: (s.timestamp_ms, s.snapshot_id))
        return a, b, notes
    base: SnapshotMeta | None
    if len(snaps) == 1:
        base = snaps[0]
        if re.search(r"\b(since|after)\b", ctx.text) and cur and base.snapshot_id != cur.snapshot_id:
            notes.append(f"Compared snapshot {base.snapshot_id} with the current snapshot {cur.snapshot_id} because you asked what changed since it.")
            return base, cur, notes
    elif ctx.snapshot_id and md.snapshot(ctx.snapshot_id):
        base = md.snapshot(ctx.snapshot_id)
        notes.append(f"No snapshot was named, so I used the snapshot selected in the UI ({ctx.snapshot_id}).")
    else:
        base = cur
        if base:
            notes.append("No snapshot was named, so I used the current snapshot.")
    if base is None:
        return None, None, ["The table has no snapshots."]
    parent = md.snapshot(base.parent_snapshot_id)
    if parent is None:
        notes.append("This snapshot has no parent in the retained metadata (first commit, or its parent was expired)." if base.parent_snapshot_id is None
                     else f"Its parent {base.parent_snapshot_id} was expired, so there is nothing retained to compare with.")
        return None, base, notes
    notes.append(f"Compared with its parent snapshot {parent.snapshot_id}.")
    return parent, base, notes


def _h_diff(ctx: AssistantContext, snaps: list[SnapshotMeta]) -> Result:
    a, b, notes = _diff_pair(ctx, snaps)
    if b is None:
        return Result("diff", "I can't compare snapshots because this table has no snapshots.", assumptions=notes)
    if a is None:
        sm = b.summary
        text = (f"**Snapshot {b.snapshot_id}** ({_t(b.timestamp_ms)}) is the earliest retained snapshot, so there is no earlier state to diff against.\n\n"
                f"It records `{sm.get('operation', 'unknown')}`" + (f" by `{_writer(b)}`" if _writer(b) else "") + f" with {_n(b.summary_int('total-data-files'))} data files, "
                f"{_n(b.summary_int('total-records'))} rows and {_b(b.summary_int('total-files-size'))} in total.")
        return Result("diff", text, {"snapshot": {"id": str(b.snapshot_id), "summary": sm}}, [_src("Snapshot details", f"/snapshots/{b.snapshot_id}")], assumptions=notes)
    d = snapshot_diff(ctx.handle, str(a.snapshot_id), str(b.snapshot_id), limit=500)
    t = d.totals
    anc = [s.snapshot_id for s in ctx.md.ancestry(b.snapshot_id)]
    lines = [f"### Snapshot {a.snapshot_id} → {b.snapshot_id}"]
    rel = ""
    if a.snapshot_id in anc:
        steps = anc.index(a.snapshot_id)
        rel = f" ({steps} commit{'s' if steps != 1 else ''} later on the same lineage)"
    else:
        rel = " (these snapshots are on different lineages/branches)"
    w = _writer(b)
    lines.append(f"- **{b.snapshot_id}** was committed {_t(b.timestamp_ms)}, {_dur(b.timestamp_ms - a.timestamp_ms)} after {a.snapshot_id}{rel}; operation `{b.summary.get('operation', 'unknown')}`"
                 + (f", written by `{w}`." if w else "."))
    added_rows, added_bytes = sum(f.record_count or 0 for f in d.added_files), sum(f.size_bytes or 0 for f in d.added_files)
    removed_rows, removed_bytes = sum(f.record_count or 0 for f in d.removed_files), sum(f.size_bytes or 0 for f in d.removed_files)
    approx = "≥ " if d.truncated else ""
    lines.append(f"- **Data files:** {_signed(t['added_data_files'])} added ({approx}{_n(added_rows)} rows, {approx}{_b(added_bytes)}), "
                 f"{t['removed_data_files']:,} removed ({approx}{_n(removed_rows)} rows, {approx}{_b(removed_bytes)}).")
    if t["added_delete_files"] or t["removed_delete_files"]:
        kinds = Counter(f.file_type.value for f in d.added_delete_files)
        lines.append(f"- **Delete files:** {t['added_delete_files']} added" + (f" ({', '.join(f'{v} {k}' for k, v in kinds.items())})" if kinds else "") + f", {t['removed_delete_files']} removed.")
    lines.append(f"- **Rows:** {_n(t['records_from'])} → {_n(t['records_to'])} ({_signed(d.record_delta)}).  **Size:** {_b(t['bytes_from'])} → {_b(t['bytes_to'])} ({'+' if d.bytes_delta >= 0 else '-'}{_b(abs(d.bytes_delta))}).")
    if d.schema_changes:
        lines.append("- **Schema changes:** " + "; ".join(
            f"{c.change} `{c.new_name or c.old_name}`" + (f" (was `{c.old_name}`)" if c.change == "renamed" else "") + (f" {c.old_type} → {c.new_type}" if c.change == "retyped" else "")
            for c in d.schema_changes[:8]) + ".")
    if d.spec_changed:
        lines.append(f"- **Partition spec changed:** files now use specs {t['partition_specs_to']} (before: {t['partition_specs_from']}).")
    parts = Counter(_part(f.partition) for f in d.added_files)
    if parts:
        top = ", ".join(f"`{k}` ({v})" for k, v in parts.most_common(4))
        lines.append(f"- **Partitions receiving new files:** {top}" + (" …" if len(parts) > 4 else "") + ".")
    if d.replaced_files:
        lines.append("- **Rewritten partitions:** " + ", ".join(f"`{r['partition']}` ({r['removed_files']} → {r['added_files']} files)" for r in d.replaced_files[:4]) + ".")
    if not (t["added_data_files"] or t["removed_data_files"] or t["added_delete_files"] or t["removed_delete_files"] or d.schema_changes):
        lines.append("- No file-level or schema differences were found between these two snapshots.")
    other = {k: v for k, v in d.summary_changes.items() if k in ("added-position-deletes", "added-equality-deletes", "deleted-records", "changed-partition-count")}
    if other:
        lines.append("- Summary counters that changed: " + ", ".join(f"`{k}` {v['from'] if v['from'] is not None else '—'}→{v['to'] if v['to'] is not None else '—'}" for k, v in other.items()) + ".")
    facts = {"from": str(a.snapshot_id), "to": str(b.snapshot_id), "totals": t, "record_delta": d.record_delta, "bytes_delta": d.bytes_delta,
             "schema_changes": [c.model_dump() for c in d.schema_changes[:10]], "spec_changed": d.spec_changed, "operation": b.summary.get("operation"),
             "writer": w, "added_file_examples": [f.path for f in d.added_files[:5]], "removed_file_examples": [f.path for f in d.removed_files[:5]],
             "partitions_with_new_files": dict(parts.most_common(8)), "truncated": d.truncated}
    return Result("diff", "\n".join(lines), facts,
                  [_src("Compare these snapshots", f"/compare?from={a.snapshot_id}&to={b.snapshot_id}"), _src("Commit graph", "/snapshots")],
                  ["Why did the file count change?", "Show the schema history", "Is the table healthy?"], notes)


def _h_overview(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    t = h.table()
    cur = md.current_snapshot
    agg = snapshot_aggregates(h, md.current_snapshot_id, ctx.thresholds) if cur else None
    cap = t.capabilities
    lines = [f"**{t.name}** is an Apache Iceberg **format v{md.format_version}** table at `{md.location}`.",
             f"- {len(md.snapshots)} snapshot(s), {len(md.schemas)} schema version(s), {len(md.specs)} partition spec(s); last updated {_t(md.last_updated_ms)}."]
    if agg and not agg.get("empty"):
        d = agg["data"]
        dels = sum(v["files"] for v in agg["deletes"].values())
        lines.append(f"- Current snapshot `{cur.snapshot_id}`: {_n(d['files'])} data files, {_n(d['records'])} rows, {_b(d['bytes'])} (average file {_b(d['avg_size'])}); {dels} delete file(s); {sum(m['n'] for m in agg['manifests'])} manifest(s).")
    if cap:
        feats = [n for n, on in (("equality deletes", cap.uses_equality_deletes), ("position deletes", cap.uses_position_deletes), ("deletion vectors", cap.uses_deletion_vectors),
                                 ("partition evolution", cap.has_partition_evolution), ("schema evolution", cap.has_schema_evolution), ("branches/tags", cap.has_branches_or_tags)) if on]
        if feats:
            lines.append("- Features in use: " + ", ".join(feats) + ".")
    facts = {"name": t.name, "format_version": md.format_version, "snapshots": len(md.snapshots), "properties": dict(list(md.properties.items())[:15]),
             "current": agg["data"] if agg and not agg.get("empty") else None}
    return Result("overview", "\n".join(lines), facts, [_src("Table overview", "")], ["What changed in the latest snapshot?", "Is the table healthy?", "Are there small files?"])


def _h_snapshots(ctx: AssistantContext) -> Result:
    md = ctx.md
    vs = ctx.handle.list_versions()
    if not vs:
        return Result("snapshots", "The table has no snapshots yet.")
    act = analytics.commit_activity(ctx.handle)
    ops = ", ".join(f"{o['operation']} ×{o['commits']}" for o in act["operations"][:5])
    refs = [f"{r.name} ({r.kind})" for r in md.ref_list()]
    lines = [f"The table has **{len(vs)} snapshots** from {_t(vs[0].timestamp_ms)} to {_t(vs[-1].timestamp_ms)}.",
             f"- Operations: {ops}.", f"- Refs: {', '.join(refs) or 'none'}.",
             f"- Latest: `{vs[-1].version_id}` (`{vs[-1].operation}`), {_n(vs[-1].total_records)} rows in total."]
    return Result("snapshots", "\n".join(lines), {"count": len(vs), "operations": act["operations"], "refs": refs, "latest": vs[-1].model_dump(mode="json")},
                  [_src("Snapshots & commit graph", "/snapshots")], ["What changed in the latest snapshot?", "Who writes to this table?", "Which snapshots could be expired?"])


def _h_schema(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    changes = h.schema_history()
    cur = md.current_schema
    cols = len(cur.flat()) if cur else 0
    if not changes:
        return Result("schema", f"The schema has not changed: there is {len(md.schemas)} schema version with {cols} columns (field ids are stable).", {"schemas": len(md.schemas)},
                      [_src("Schemas", "/schemas")])
    lines = [f"The schema evolved across **{len(md.schemas)} versions**; the current one has {cols} columns. Changes (tracked by stable field id):"]
    for c in changes[:12]:
        when = f" in snapshot `{c.version_id}` ({_t(c.timestamp_ms)})" if c.version_id else ""
        if c.change == "renamed":
            lines.append(f"- field {c.field_id}: **renamed** `{c.old_name}` → `{c.new_name}`{when}")
        elif c.change == "retyped":
            lines.append(f"- field {c.field_id} `{c.new_name}`: **type** {c.old_type} → {c.new_type}{when}")
        elif c.change == "added":
            lines.append(f"- field {c.field_id}: **added** `{c.new_name}` ({c.new_type}){when}")
        elif c.change == "dropped":
            lines.append(f"- field {c.field_id}: **dropped** `{c.old_name}`{when}")
        else:
            lines.append(f"- field {c.field_id} `{c.new_name or c.old_name}`: {c.change}{when}")
    if len(changes) > 12:
        lines.append(f"- … and {len(changes) - 12} more.")
    return Result("schema", "\n".join(lines), {"changes": [c.model_dump() for c in changes[:20]], "schemas": len(md.schemas)}, [_src("Schema evolution", "/schemas")],
                  ["Did the partitioning change too?", "What changed in the latest snapshot?"])


def _h_partitions(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    agg = snapshot_aggregates(h, md.current_snapshot_id, ctx.thresholds) if md.current_snapshot_id is not None else None
    specs = [f"spec {s.spec_id}: " + (", ".join(f"{f.transform}({f.name})" for f in s.fields) or "unpartitioned") + (" (default)" if s.spec_id == md.default_spec_id else "") for s in md.specs]
    lines = ["Partition specs: " + "; ".join(specs) + "."]
    facts: dict[str, Any] = {"specs": specs}
    if agg and not agg.get("empty"):
        parts = sorted([p for p in agg["partitions"] if p["k"]], key=lambda p: -p["bytes"])
        if parts:
            lines.append(f"The current snapshot spans **{len(parts)} partitions**; the largest are " + ", ".join(f"`{p['k']}` ({_b(p['bytes'])}, {p['files']} files)" for p in parts[:4]) + ".")
        sk = partition_skew(parts, 4)
        if sk:
            lines.append(f"Skew: the biggest partition is {sk['ratio']:.1f}× the median partition size.")
            facts["skew"] = sk
        if len(agg["spec_distribution"]) > 1:
            lines.append("Files are spread over several partition specs: " + ", ".join(f"spec {r['spec_id']}: {r['files']} files" for r in agg["spec_distribution"]) + ".")
        facts["partitions"] = parts[:10]
    return Result("partitions", "\n".join(lines), facts, [_src("Partition specs", "/schemas"), _src("Partition analytics", "/analytics")], ["Is any partition skewed?", "Are there small files?"])


def _health_lines(rep: dict[str, Any], limit: int = 5) -> tuple[list[str], dict[str, Any]]:
    h = rep["health"]
    fails = [f for f in rep["findings"] if f["status"] == "fail"]
    lines = [f"Overall health score **{h['overall'] if h['overall'] is not None else 'n/a'}/100** — " + ", ".join(
        f"{k} {v['score'] if v['score'] is not None else 'n/a'}" for k, v in h["dimensions"].items()) + "."]
    if not fails:
        lines.append("No failed checks. (Checks that are not applicable or could not run are not counted against the score.)")
    for f in fails[:limit]:
        lines.append(f"- **[{f['severity']}] {f['finding_id']}** {f['description']}" + (f" → *{f['recommendation']}*" if f.get("recommendation") else ""))
    if len(fails) > limit:
        lines.append(f"- … {len(fails) - limit} more finding(s) on the Diagnostics page.")
    skipped = sum(1 for f in rep["findings"] if f["status"] in ("not_applicable", "skipped"))
    facts = {"overall": h["overall"], "dimensions": {k: v["score"] for k, v in h["dimensions"].items()}, "failed": [{k: f[k] for k in ("finding_id", "severity", "description", "measured", "recommendation")} for f in fails[:10]], "not_run": skipped}
    return lines, facts


def _h_health(ctx: AssistantContext) -> Result:
    if ctx.diagnostics is None:
        return Result("health", "Diagnostics are not available in this context.")
    rep = ctx.diagnostics(False)
    lines, facts = _health_lines(rep)
    return Result("health", "\n".join(lines), facts, [_src("Diagnostics", "/diagnostics")], ["Are there orphan or missing files?", "Are there small files?", "What would compaction do?"])


def _h_orphans(ctx: AssistantContext) -> Result:
    h = ctx.handle
    info = storage_tree.ensure_paths(h, h.storage, max_objects=200_000)
    s = storage_tree.summary(h)
    if not s["listed"]:
        why = (getattr(h, "paths_info", {}) or {}).get("listing_error") or "storage listing is not permitted or failed"
        return Result("orphans", f"I could not list the table's storage ({why}), so orphan and missing files cannot be determined. Metadata-based checks still work.",
                      {"listed": False}, [_src("Storage explorer", "/storage")])
    by = s["by_role"]
    orphan, missing = by.get("orphan", {"files": 0, "bytes": 0}), by.get("missing", {"files": 0, "bytes": 0})
    idx = h.ensure_index()
    lines = [f"Storage comparison (metadata vs. actual objects): **{orphan['files']} orphan file(s)** ({_b(orphan['bytes'])}) and **{missing['files']} missing file(s)** referenced by metadata."]
    ex_o = [r["path"] for r in idx.rows("SELECT path FROM paths WHERE role='orphan' LIMIT 5")]
    ex_m = [r["path"] for r in idx.rows("SELECT path FROM paths WHERE role='missing' LIMIT 5")]
    if ex_m:
        lines.append("- Missing (referenced but not in storage): " + ", ".join(f"`{p.rsplit('/', 1)[-1]}`" for p in ex_m))
    if ex_o:
        lines.append("- Orphans (in storage, referenced by nothing): " + ", ".join(f"`{p.rsplit('/', 1)[-1]}`" for p in ex_o))
    hist = by.get("historical", {"files": 0})
    lines.append(f"- {hist['files']} file(s) are *historical*: only older snapshots still reference them, so they are **not** orphans.")
    if info.get("listing_truncated"):
        lines.append("- The listing was capped at 200,000 objects; results are partial.")
    if not orphan["files"] and not missing["files"]:
        lines.append("Everything referenced exists and nothing unreferenced was found.")
    return Result("orphans", "\n".join(lines), {"by_role": {k: {"files": v["files"], "bytes": v["bytes"]} for k, v in by.items()}, "orphan_examples": ex_o, "missing_examples": ex_m},
                  [_src("Storage explorer", "/storage"), _src("Diagnostics", "/diagnostics")], ["Is the table healthy?"])


def _h_small(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    if md.current_snapshot_id is None:
        return Result("small_files", "The table has no data yet.")
    agg = snapshot_aggregates(h, md.current_snapshot_id, ctx.thresholds)
    d = agg["data"]
    ratio = d["small_files"] / d["files"] if d["files"] else 0
    plan = planners.plan_compaction(h)
    lines = [f"**{_n(d['small_files'])} of {_n(d['files'])} data files ({ratio:.0%})** are smaller than {_b(agg['small_file_bytes'])}; average file size is {_b(d['avg_size'])} against a target of {_b(agg['target_file_bytes'])}.",
             f"- Compaction simulation (nothing is rewritten): {plan['partitions_to_compact']} partition(s) would be compacted, turning {_n(plan['eligible_files'])} eligible files into about {_n(plan['estimated_output_files'])}"
             f" (table total {_n(plan['total_data_files'])} → {_n(plan['file_count_after'])} files)."]
    return Result("small_files", "\n".join(lines), {"small_files": d["small_files"], "files": d["files"], "avg_size": d["avg_size"], "compaction": {k: plan[k] for k in ("eligible_files", "estimated_output_files", "file_count_after", "partitions_to_compact")}},
                  [_src("Compaction planner", "/planner"), _src("File size analytics", "/analytics")], ["How skewed are the partitions?", "Is the table healthy?"])


def _h_deletes(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    if md.format_version < 2:
        return Result("deletes", "Format version 1 tables have no delete files; row-level changes rewrite whole data files.")
    if md.current_snapshot_id is None:
        return Result("deletes", "The table has no data yet.")
    agg = snapshot_aggregates(h, md.current_snapshot_id, ctx.thresholds)
    if not agg["deletes"]:
        return Result("deletes", "The current snapshot has **no delete files**: deletes (if any) were applied by rewriting data files.", {}, [_src("Files", "/files?content_type=position_delete&content_type=equality_delete")])
    impact = planners.analyze_delete_impact(h, h.storage, limit=3)
    lines = ["Delete files in the current snapshot: " + ", ".join(f"**{v['files']} {k.replace('_', ' ')}** ({_n(v['records'])} rows marked deleted)" for k, v in agg["deletes"].items()) + ".",
             f"{impact['total_data_files_with_deletes']} data file(s) are affected."]
    for r in impact["ranked_files"][:3]:
        lines.append(f"- `{r['path'].rsplit('/', 1)[-1]}`: {r['known_deleted_rows']} known deleted rows" + (f" ({r['known_deleted_fraction']:.0%} of the file)" if r["known_deleted_fraction"] else "") + (f", {r['equality_delete_files']} equality delete file(s) apply" if r["equality_delete_files"] else ""))
    return Result("deletes", "\n".join(lines), {"deletes": agg["deletes"], "top": impact["ranked_files"][:3]}, [_src("Delete impact", "/planner"), _src("Delete files", "/files?content_type=position_delete&content_type=equality_delete&content_type=deletion_vector")],
                  ["What would compaction do?", "Is the table healthy?"])


def _h_writers(ctx: AssistantContext) -> Result:
    act = analytics.commit_activity(ctx.handle)
    if not act["total_commits"]:
        return Result("writers", "There are no commits to analyse.")
    lines = [f"{act['total_commits']} commits by writer (taken from snapshot summary fields such as `app-id` / `engine-name`):"]
    lines += [f"- `{w['writer']}`: {w['commits']} commit(s)" for w in act["writers"][:6]]
    return Result("writers", "\n".join(lines), {"writers": act["writers"], "operations": act["operations"]}, [_src("Commit activity", "/analytics")], ["Are there bursts of tiny commits?", "What changed in the latest snapshot?"])


def _h_retention(ctx: AssistantContext) -> Result:
    plan = planners.plan_retention(ctx.handle, {})
    r = plan["rules_applied"]
    exp = plan["expire"]
    lines = [f"Using the table's own retention settings (keep ≥ {r['min_snapshots_to_keep']} snapshots, max age {_dur(r['max_snapshot_age_ms'])}), **{len(exp)} of {plan['total_snapshots']} snapshots** would expire."]
    if exp:
        fa = plan["files_affected"]
        lines.append(f"- That would free about **{_b(plan['estimated_bytes_freed'])}** ({fa['data_and_delete_files']} data/delete files, {fa['manifests']} manifests); {plan['files_still_referenced_by_retained_snapshots']} files stay because retained snapshots use them.")
    if plan["expired_refs"]:
        lines.append("- Refs past their max age: " + ", ".join(f"`{e['ref']}`" for e in plan["expired_refs"]))
    lines.append("This is a simulation; OTF Lens never expires anything.")
    return Result("retention", "\n".join(lines), {k: plan[k] for k in ("rules_applied", "total_snapshots", "estimated_bytes_freed", "files_affected", "expired_refs")}, [_src("Retention planner", "/planner")], ["Show the commit history"])


def _h_size(ctx: AssistantContext) -> Result:
    h, md = ctx.handle, ctx.md
    if md.current_snapshot_id is None:
        return Result("size", "The table has no data yet.")
    agg = snapshot_aggregates(h, md.current_snapshot_id, ctx.thresholds)
    d = agg["data"]
    g = [x for x in analytics.growth(h)["series"] if x["total_bytes"] is not None]
    lines = [f"The current snapshot holds **{_b(d['bytes'])}** in {_n(d['files'])} data files ({_n(d['records'])} rows); the largest file is {_b(d['max_size'])}."]
    if len(g) >= 2:
        lines.append(f"- Growth recorded in snapshot summaries: {_b(g[0]['total_bytes'])} ({_t(g[0]['timestamp_ms'])}) → {_b(g[-1]['total_bytes'])} ({_t(g[-1]['timestamp_ms'])}).")
    parts = sorted([p for p in agg["partitions"] if p["k"]], key=lambda p: -p["bytes"])[:3]
    if parts:
        lines.append("- Largest partitions: " + ", ".join(f"`{p['k']}` {_b(p['bytes'])}" for p in parts) + ".")
    return Result("size", "\n".join(lines), {"data": d, "growth": g[-5:], "top_partitions": parts}, [_src("Analytics", "/analytics"), _src("Storage explorer", "/storage")], ["Are there orphan files?", "Are there small files?"])


def _h_sql(ctx: AssistantContext, snaps: list[SnapshotMeta]) -> Result:
    h = ctx.handle
    engine = next((e for e in ("trino", "teradata", "spark") if e in ctx.text), "spark")
    sid = str(snaps[0].snapshot_id) if snaps else ctx.snapshot_id
    out = sqlgen.generate(h.table(), h.list_versions(), engine, snapshot_id=sid,
                          catalog="<DATALAKE_NAME>" if engine == "teradata" else "iceberg",
                          features=["read_snapshot" if sid else "read_table", "metadata_snapshots"])
    blocks = [s for s in out["snippets"] if s.get("available") and s.get("text")]
    if not blocks:
        return Result("sql", f"There is no verified SQL template for {engine} for this request. Syntax is never invented; templates can be added by an administrator.", {}, [_src("SQL generator", "/sql")])
    text = f"Here is {out['engine_label']} SQL generated from this table's metadata:\n\n" + "\n\n".join(f"```sql\n{b['text']}\n```" for b in blocks)
    if engine == "teradata":
        text += "\n\nReplace `<DATALAKE_NAME>` with your actual Teradata datalake name."
    if out["warnings"]:
        text += "\n\n" + "\n".join(f"> {w}" for w in out["warnings"][:2])
    return Result("sql", text, {"engine": engine, "snapshot": sid}, [_src("SQL generator", "/sql")])


def _h_help(ctx: AssistantContext) -> Result:
    text = ("I answer questions from this table's real metadata. Try:\n"
            "- *What changed in the latest snapshot?* / *What changed between 1234567 and 7654321?* / *What changed since the first snapshot?*\n"
            "- *Is the table healthy?* · *Are there orphan or missing files?* · *Are there small files?*\n"
            "- *How did the schema evolve?* · *Which partitions are biggest?* · *Who writes to this table?*\n"
            "- *Which snapshots could be expired?* · *How do I query snapshot 1234567 in Trino?*")
    return Result("help", text, {}, [], ["What changed in the latest snapshot?", "Is the table healthy?", "Give me an overview"])


INTENT_PATTERNS: list[tuple[str, str]] = [
    ("sql", r"\b(sql|select|time[- ]travel|how (do|can|to) i (read|query|select))\b|\bquery (the )?(table|snapshot)"),
    ("orphans", r"orphan|unreferenced|stray|missing file|files? (is|are) missing|leftover|dangling"),
    ("health", r"\b(health|healthy|problems?|issues?|wrong|diagnos\w*|findings?|score|risks?|warnings?|broken)\b"),
    ("small_files", r"small[- ]files?|compact\w*|fragment\w*|tiny files?"),
    ("deletes", r"delete files?|deletion vectors?|tombstone|merge-on-read|position deletes?|equality deletes?|\bdeletes\b"),
    ("schema", r"\bschema\b|\bcolumns?\b|renam\w+|dropped|type change|evolution|\bfields?\b"),
    ("partitions", r"partition|skew|bucket"),
    ("writers", r"\bwho\b|writers?|engines?|\bspark\b|\bflink\b|\btrino\b|app[- ]?id|committed by|ingest\w*"),
    ("retention", r"retention|expire|expiration|clean ?up|old snapshots|stale"),
    ("diff", r"what (has |have )?(changed|happened)|\bchanges?\b|\bdiff\w*|differ\w*|compare|comparison|between|\bsince\b|what was (added|removed)|new (files|data)|latest (snapshot|commit)|last (snapshot|commit)"),
    ("size", r"\bsize\b|storage|space|\bbytes\b|\bgb\b|\bmb\b|\bbig\b|large|growing|growth|how much"),
    ("snapshots", r"snapshots?|history|commits?|branch\w*|\btags?\b|\brefs?\b"),
    ("overview", r"overview|summar\w*|describe|tell me about|what is this|about this table|explain|^\s*(hi|hello)\b"),
]


def route(ctx: AssistantContext) -> Result:
    snaps = find_snapshots(ctx)
    text = ctx.text
    if re.search(INTENT_PATTERNS[0][1], text):
        return _h_sql(ctx, snaps)
    if snaps:  # an explicit snapshot reference means "tell me about / compare these"
        return _h_diff(ctx, snaps)
    handlers: dict[str, Callable[[AssistantContext], Result]] = {
        "orphans": _h_orphans, "health": _h_health, "small_files": _h_small, "deletes": _h_deletes, "schema": _h_schema, "partitions": _h_partitions,
        "writers": _h_writers, "retention": _h_retention, "diff": lambda c: _h_diff(c, []), "size": _h_size, "snapshots": _h_snapshots, "overview": _h_overview,
    }
    for name, rx in INTENT_PATTERNS[1:]:
        if re.search(rx, text):
            return handlers[name](ctx)
    return _h_help(ctx)


# ------------------------------------------------------------------ entry point
def llm_enabled() -> bool:
    return llm_configured()


def _rules_answer(ctx: AssistantContext) -> dict[str, Any]:
    res = route(ctx)
    return {"answer": res.text, "mode": "rules", "intent": res.intent, "sources": res.sources, "followups": res.followups, "assumptions": res.assumptions,
            "facts": redact(json.loads(json.dumps(res.facts, default=str))), "tool_trace": []}


def ask(ctx: AssistantContext) -> dict[str, Any]:
    """Language-model agent when one is configured (tool calling over this table's metadata), otherwise - or if the model is
    unavailable - the deterministic rule-based answer. A model failure is reported, never hidden."""
    ctx.message = ctx.message.strip()[:MAX_QUESTION]
    llm_error: str | None = None
    if ctx.llm is not None or llm_enabled():
        try:
            from otflens.services import assistant_agent

            client = ctx.llm or make_client(ctx.resolve)
            ag = assistant_agent.run_agent(ctx, client)
            return {"answer": ag["answer"], "mode": "llm", "provider": client.provider, "model": client.model, "intent": "agent", "sources": ag["sources"],
                    "followups": ag["followups"][:4], "assumptions": ag["assumptions"], "tool_trace": ag["tool_trace"],
                    "facts": redact(json.loads(json.dumps(ag["facts"], default=str)))}
        except OtfLensError as exc:
            llm_error = f"The language model could not be used: {exc.message}" + (f" - {exc.hint}" if exc.hint else "") + ". Showing the rule-based answer."
        except Exception as exc:  # noqa: BLE001 - logged; the grounded rule-based answer is returned instead
            logging.getLogger(__name__).exception("assistant LLM failure")
            llm_error = f"The language model failed unexpectedly ({type(exc).__name__}). Showing the rule-based answer."
    out = _rules_answer(ctx)
    if llm_error:
        out["llm_error"] = llm_error
    return out
