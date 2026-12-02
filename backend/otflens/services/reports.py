"""Self-contained HTML reports (works offline: inline CSS/SVG, no external assets) and PDF reports."""

from __future__ import annotations

import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from otflens import __version__
from otflens.formats.iceberg.plugin import IcebergTableHandle
from otflens.services import analytics, storage_tree
from otflens.services.analysis import snapshot_aggregates

_env = Environment(loader=FileSystemLoader(str(Path(__file__).parent.parent / "templates")), autoescape=select_autoescape(["html"]))


def _ts(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S") if ms else ""


def build_report_data(handle: IcebergTableHandle, *, diagnostics: dict[str, Any] | None = None, comparisons: list[dict[str, str]] | None = None,
                      generated_by: str | None = None, thresholds: dict[str, Any] | None = None, include_storage: bool = True) -> dict[str, Any]:
    md = handle.md
    t = handle.table()
    cur = md.current_snapshot
    agg = snapshot_aggregates(handle, md.current_snapshot_id, thresholds)
    data = agg.get("data", {})
    overview = {
        "Table": t.ident, "Format": f"Apache Iceberg v{md.format_version}", "Table UUID": md.table_uuid, "Location": md.location,
        "Metadata file": md.metadata_location, "Current snapshot": str(md.current_snapshot_id) if md.current_snapshot_id is not None else "none",
        "Current schema id": md.current_schema_id, "Default partition spec id": md.default_spec_id, "Default sort order id": md.default_sort_order_id,
        "Snapshots": len(md.snapshots), "Data files": data.get("files"), "Delete files": sum(v["files"] for v in agg.get("deletes", {}).values()),
        "Manifests": sum(m["n"] for m in agg.get("manifests", [])), "Total records": data.get("records"), "Total bytes": data.get("bytes"),
        "Last updated (UTC)": _ts(md.last_updated_ms),
    }
    structure = {
        "counts": {"Schemas": len(md.schemas), "Partition specs": len(md.specs), "Sort orders": len(md.sort_orders), "Refs": len(md.refs),
                   "Snapshots": len(md.snapshots), "Metadata log entries": len(md.metadata_log), "Statistics files": len(md.statistics)},
        "schemas": [{"schema_id": s.schema_id, "current": s.schema_id == md.current_schema_id,
                     "fields": [{"id": fid, "name": p, "type": f.type, "required": f.required} for fid, (p, f) in sorted(s.flat().items())]} for s in md.schemas],
        "specs": [{"spec_id": s.spec_id, "default": s.spec_id == md.default_spec_id, "fields": [f"{f.transform}({f.name})" for f in s.fields]} for s in md.specs],
        "refs": [r.model_dump() for r in md.ref_list()],
    }
    versions = handle.list_versions()
    shown = versions[-100:]
    snapshots = [{"id": v.version_id, "time": _ts(v.timestamp_ms), "operation": v.operation, "added_records": v.added_records, "total_records": v.total_records,
                  "total_bytes": v.total_bytes} for v in reversed(shown)]
    storage = None
    if include_storage:
        idx = handle.index()
        if idx.is_built() and idx.scalar("SELECT v FROM meta WHERE k='paths_built_at'") is not None:
            s = storage_tree.summary(handle)
            storage = {"by_role": s["by_role"], "outside": s["outside_location_examples"], "listed": s["listed"]}
    hist = agg.get("size_histogram", [])
    mx = max([h["files"] for h in hist] or [1]) or 1
    analytics_data = {
        "histogram": [{**h, "width": int(h["files"] / mx * 400)} for h in hist], "growth": analytics.growth(handle)["series"][-100:],
        "operations": analytics.commit_activity(handle)["operations"],
    }
    diag = None
    if diagnostics:
        fails = [f for f in diagnostics["findings"] if f["status"] == "fail"]
        diag = {**diagnostics, "not_run": sum(1 for f in diagnostics["findings"] if f["status"] in ("not_applicable", "skipped")), "failed": len(fails)}
    return {
        "version": __version__, "generated_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"), "generated_by": generated_by, "table": t, "overview": overview,
        "structure": structure, "snapshots": snapshots, "snapshots_truncated": len(versions) > len(shown), "storage": storage, "storage_scanned": storage is not None,
        "diagnostics": diag, "analytics": analytics_data, "comparisons": comparisons or [],
        "evidence": {"snapshots": [{"id": s.snapshot_id, "manifest_list": s.manifest_list} for s in md.snapshots[-20:]]},
        "current_snapshot": cur.snapshot_id if cur else None,
    }


def render_html(data: dict[str, Any]) -> str:
    return _env.get_template("report.html").render(d=data)


def render_pdf(data: dict[str, Any]) -> bytes:
    from reportlab.graphics.charts.barcharts import HorizontalBarChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
                            title=f"OTF Lens report - {data['table'].name}", author="OTF Lens")
    story: list[Any] = []

    def esc(x: Any) -> str:
        return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def tbl(rows: list[list[Any]], widths: list[float] | None = None, header: bool = True) -> Table:
        t = Table([[Paragraph(esc(c), small) for c in r] for r in rows], colWidths=widths, repeatRows=1 if header else 0)
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9") if header else colors.white)]))
        return t

    story += [Paragraph(f"OTF Lens report: {esc(data['table'].name)}", styles["Title"]),
              Paragraph(f"Generated {data['generated_at']} UTC &middot; OTF Lens {data['version']} &middot; derived from table metadata; estimates are labelled.", small),
              Spacer(1, 6 * mm), Paragraph("1. Table overview", styles["Heading2"])]
    story.append(tbl([[k, v] for k, v in data["overview"].items()], [45 * mm, 135 * mm], header=False))
    story += [Paragraph("2. Metadata structure", styles["Heading2"]), tbl([[k, v] for k, v in data["structure"]["counts"].items()], [60 * mm, 40 * mm], header=False)]
    for s in data["structure"]["schemas"][-3:]:
        story += [Spacer(1, 3 * mm), Paragraph(f"Schema {s['schema_id']}{' (current)' if s['current'] else ''}", styles["Heading4"]),
                  tbl([["Field id", "Name", "Type", "Required"]] + [[f["id"], f["name"], f["type"], f["required"]] for f in s["fields"]], [20 * mm, 70 * mm, 60 * mm, 25 * mm])]
    story += [Paragraph("3. Snapshot history", styles["Heading2"]),
              tbl([["Snapshot", "Time (UTC)", "Operation", "Added rec.", "Total rec.", "Total bytes"]] +
                  [[s["id"], s["time"], s["operation"], s["added_records"], s["total_records"], s["total_bytes"]] for s in data["snapshots"][:60]])]
    story.append(Paragraph("4. Storage layout", styles["Heading2"]))
    if data["storage"]:
        story.append(tbl([["Classification", "Files", "Bytes"]] + [[r, v["files"], v["bytes"]] for r, v in data["storage"]["by_role"].items()], [70 * mm, 40 * mm, 60 * mm]))
    else:
        story.append(Paragraph("Storage comparison was not run for this report.", small))
    story.append(PageBreak())
    story.append(Paragraph("5. Diagnostics", styles["Heading2"]))
    d = data["diagnostics"]
    if d:
        h = d["health"]
        story.append(tbl([["Overall", *h["dimensions"].keys()], [h["overall"] if h["overall"] is not None else "n/a", *[v["score"] if v["score"] is not None else "n/a" for v in h["dimensions"].values()]]]))
        story.append(Paragraph(esc(h["methodology"]["summary"]), small))
        for f in [f for f in d["findings"] if f["status"] == "fail"]:
            story += [Spacer(1, 2 * mm), Paragraph(f"<b>[{f['severity'].upper()}] {esc(f['finding_id'])}</b> {esc(f['description'])}", small)]
            for label, key in (("Why it matters", "why_it_matters"), ("Impact", "impact"), ("Recommendation", "recommendation")):
                if f.get(key):
                    story.append(Paragraph(f"<b>{label}:</b> {esc(f[key])}", small))
            if f.get("evidence"):
                story.append(Paragraph("<b>Evidence:</b> " + esc("; ".join(f["evidence"][:5])), small))
    else:
        story.append(Paragraph("Diagnostics were not run for this report.", small))
    story.append(Paragraph("6. Analytics", styles["Heading2"]))
    hist = data["analytics"]["histogram"]
    if hist:
        drawing = Drawing(400, 160)
        chart = HorizontalBarChart()
        chart.x, chart.y, chart.width, chart.height = 90, 10, 280, 140
        chart.data = [[h["files"] for h in hist]]
        chart.categoryAxis.categoryNames = [h["bucket"] for h in hist]
        chart.categoryAxis.labels.fontSize = 7
        chart.valueAxis.labels.fontSize = 7
        chart.bars[0].fillColor = colors.HexColor("#2563eb")
        drawing.add(chart)
        story += [Paragraph("Data-file size distribution (files per bucket)", styles["Heading4"]), drawing]
    story.append(tbl([["Operation", "Commits"]] + [[o["operation"], o["commits"]] for o in data["analytics"]["operations"]], [70 * mm, 30 * mm]))
    if data["comparisons"]:
        story.append(Paragraph("7. Comparisons", styles["Heading2"]))
        for c in data["comparisons"]:
            story += [Paragraph(f"<b>{esc(c['title'])}</b>", small), Paragraph(esc(c["body"])[:3000].replace("\n", "<br/>"), small)]
    story += [Paragraph("Evidence references", styles["Heading2"]), Paragraph(f"Metadata file: {esc(data['overview']['Metadata file'])}", small)]
    for s in data["evidence"]["snapshots"]:
        story.append(Paragraph(f"Snapshot {s['id']} &rarr; {esc(s['manifest_list'])}", small))
    doc.build(story)
    return buf.getvalue()
