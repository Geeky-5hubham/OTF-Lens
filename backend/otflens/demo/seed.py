"""Demo data: generates real Iceberg tables (V1/V2/V3) plus failure scenarios and registers an isolated demo connection.

Run:  python -m otflens.demo.seed [--force]
Local mode writes to OTFLENS_DEMO_WAREHOUSE; with OTFLENS_DEMO_S3_ENDPOINT it writes to MinIO/S3-compatible storage.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
from sqlalchemy import select

from otflens.config import get_settings
from otflens.db.models import Connection
from otflens.db.session import init_db, session_scope
from otflens.demo.fixtures import DataFileSpec, IcebergFixtureTable, LocalWriter, S3Writer, Writer, days
from otflens.formats.iceberg.transforms import bucket
from otflens.storage.paths import local_to_uri

log = logging.getLogger("otflens.demo")
MARKER = ".otflens-demo"
DEMO_CONNECTION_NAME = "OTF Lens Demo (sample data)"

SALES_SCHEMA = [
    {"id": 1, "name": "order_id", "required": True, "type": "long"},
    {"id": 2, "name": "region", "required": False, "type": "string"},
    {"id": 3, "name": "amount", "required": False, "type": "double"},
    {"id": 4, "name": "order_date", "required": False, "type": "date"},
    {"id": 5, "name": "status", "required": False, "type": "string"},
]


def _rows(start: int, n: int, region: str, d: date, status: str = "NEW", amount_name: str = "amount", extra: dict[str, Any] | None = None) -> pa.Table:
    cols: dict[str, Any] = {
        "order_id": pa.array(range(start, start + n), pa.int64()), "region": pa.array([region] * n),
        amount_name: pa.array([round(10 + (i % 97) * 1.37, 2) for i in range(n)]), "order_date": pa.array([d] * n, pa.date32()),
        "status": pa.array([status] * n),
    }
    for k, v in (extra or {}).items():
        cols[k] = pa.array([v] * n)
    return pa.table(cols)


def _ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def build_sales_orders(w: Writer, wh: str, base: datetime) -> list[str]:
    """V2, partition + schema evolution, position & equality deletes, branch/tag, statistics file."""
    t = IcebergFixtureTable(w, f"{wh}/sales/orders", SALES_SCHEMA, format_version=2, name="orders", start_ms=_ms(base),
                            partition_fields=[{"name": "region", "transform": "identity", "source-id": 2, "field-id": 1000}],
                            properties={"write.target-file-size-bytes": "134217728", "history.expire.min-snapshots-to-keep": "3", "owner": "data-eng"},
                            sort_fields=[{"source-id": 4, "transform": "identity", "direction": "asc", "null-order": "nulls-first"}])
    s1 = t.commit("append", add=[DataFileSpec(_rows(1, 400, r, date(2026, 10, 20)), {"region": r}) for r in ("EU", "US", "APAC")], app_id="spark-3.5.1", ts_ms=_ms(base))
    t.commit("append", add=[DataFileSpec(_rows(1000, 300, "EU", date(2026, 10, 21)), {"region": "EU"}), DataFileSpec(_rows(1400, 900, "US", date(2026, 10, 21)), {"region": "US"})],
             app_id="spark-3.5.1", ts_ms=_ms(base + timedelta(days=1)))
    t.add_ref("audit-2026-10", "tag", s1)
    # schema evolution: rename amount->total, add channel (field id 6), widen nothing
    fields = [dict(f) for f in SALES_SCHEMA]
    fields[2] = {**fields[2], "name": "total"}
    fields.append({"id": 6, "name": "channel", "required": False, "type": "string"})
    t.set_schema(fields)
    # partition evolution: add day(order_date)
    t.set_spec([{"name": "region", "transform": "identity", "source-id": 2, "field-id": 1000}, {"name": "order_date_day", "transform": "day", "source-id": 4, "field-id": 1001}])
    t.commit("append", add=[DataFileSpec(_rows(3000, 250, "EU", date(2026, 11, 2), amount_name="total", extra={"channel": "web"}),
                                         {"region": "EU", "order_date_day": days(date(2026, 11, 2))}),
                            DataFileSpec(_rows(3250, 250, "US", date(2026, 11, 2), amount_name="total", extra={"channel": "mobile"}),
                                         {"region": "US", "order_date_day": days(date(2026, 11, 2))})], app_id="flink-1.19", ts_ms=_ms(base + timedelta(days=13)))
    live = t.live_data_files()
    target = live[0]["file_path"]
    t.commit("delete", add_deletes=[t.write_position_deletes({target: [3, 7, 11, 42, 99]}, spec_id=0, partition={"region": "EU"}),
                                    t.write_equality_deletes({"order_id": [1405, 1406]}, spec_id=0, partition={"region": "US"})],
             app_id="spark-3.5.1", ts_ms=_ms(base + timedelta(days=14)))
    victim = live[1]["file_path"]
    t.commit("overwrite", remove=[victim], add=[DataFileSpec(_rows(5000, 100, "US", date(2026, 11, 3), amount_name="total", extra={"channel": "web"}),
                                                              {"region": "US", "order_date_day": days(date(2026, 11, 3))})], app_id="spark-3.5.1", ts_ms=_ms(base + timedelta(days=15)))
    t.add_ref("staging", "branch", t.snapshots[1]["snapshot-id"], max_ref_age_ms=7 * 86_400_000)
    t.write_statistics(column_ids=[1, 2])
    return [t.location]


def build_events_stream(w: Writer, wh: str, base: datetime) -> list[str]:
    """V2 streaming ingestion: dozens of tiny commits, no column metrics from one writer -> layout and statistics findings."""
    schema = [{"id": 1, "name": "event_id", "required": True, "type": "long"}, {"id": 2, "name": "device", "required": False, "type": "string"},
              {"id": 3, "name": "event_date", "required": False, "type": "date"}, {"id": 4, "name": "payload_size", "required": False, "type": "int"}]
    t = IcebergFixtureTable(w, f"{wh}/telemetry/events_stream", schema, format_version=2, name="events_stream", start_ms=_ms(base),
                            partition_fields=[{"name": "event_date", "transform": "identity", "source-id": 3, "field-id": 1000}])
    ts = _ms(base)
    n = 0
    for i in range(40):
        d = date(2026, 11, 1 + (i // 14))
        tbl = pa.table({"event_id": pa.array(range(n, n + 20), pa.int64()), "device": pa.array([f"dev-{i % 5}"] * 20), "event_date": pa.array([d] * 20, pa.date32()),
                        "payload_size": pa.array([100 + i] * 20, pa.int32())})
        n += 20
        ts += 120_000
        t.commit("append", add=[DataFileSpec(tbl, {"event_date": days(d)}, omit_stats=(i % 3 == 0))], app_id="flink-streaming-job-7", ts_ms=ts)
    return [t.location]


def build_customers_v3(w: Writer, wh: str, base: datetime) -> list[str]:
    """V3: deletion vectors, row lineage, bucket partitioning."""
    schema = [{"id": 1, "name": "customer_id", "required": True, "type": "long"}, {"id": 2, "name": "email", "required": False, "type": "string"},
              {"id": 3, "name": "segment", "required": False, "type": "string"}, {"id": 4, "name": "created", "required": False, "type": "date"}]
    t = IcebergFixtureTable(w, f"{wh}/crm/customers", schema, format_version=3, name="customers", start_ms=_ms(base),
                            partition_fields=[{"name": "customer_id_bucket", "transform": "bucket[4]", "source-id": 1, "field-id": 1000}])
    by_bucket: dict[int, list[int]] = {}
    for cid in range(1, 801):
        by_bucket.setdefault(bucket(cid, "long", 4) or 0, []).append(cid)
    specs = []
    for b, ids in sorted(by_bucket.items()):
        tbl = pa.table({"customer_id": pa.array(ids, pa.int64()), "email": pa.array([f"user{i}@example.com" for i in ids]),
                        "segment": pa.array(["smb" if i % 3 else "enterprise" for i in ids]), "created": pa.array([date(2026, 1, 1)] * len(ids), pa.date32())})
        specs.append(DataFileSpec(tbl, {"customer_id_bucket": b}))
    t.commit("append", add=specs, app_id="trino-448", ts_ms=_ms(base))
    live = t.live_data_files()
    dvs = t.write_deletion_vectors({live[0]["file_path"]: list(range(0, 60, 2))}, partition=live[0]["partition"])
    dvs += t.write_deletion_vectors({live[1]["file_path"]: [0, 1, 2]}, partition=live[1]["partition"])
    t.commit("delete", add_deletes=dvs, app_id="spark-4.0", ts_ms=_ms(base + timedelta(days=3)))
    return [t.location]


def build_legacy_v1(w: Writer, wh: str, base: datetime) -> list[str]:
    schema = [{"id": 1, "name": "ts", "required": False, "type": "timestamp"}, {"id": 2, "name": "url", "required": False, "type": "string"},
              {"id": 3, "name": "bytes", "required": False, "type": "long"}]
    t = IcebergFixtureTable(w, f"{wh}/legacy/web_logs", schema, format_version=1, name="web_logs", start_ms=_ms(base), metadata_style="hadoop")
    for i in range(3):
        n = 50
        tbl = pa.table({"ts": pa.array([datetime(2026, 9, 1 + i, 12, 0, k % 60) for k in range(n)], pa.timestamp("us")),
                        "url": pa.array([f"/page/{k % 7}" for k in range(n)]), "bytes": pa.array([512 + k for k in range(n)], pa.int64())})
        t.commit("append", add=[DataFileSpec(tbl)], app_id="legacy-etl", ts_ms=_ms(base + timedelta(days=i)))
    return [t.location]


def build_broken(w: Writer, wh: str, base: datetime) -> list[str]:
    """Failure scenarios: orphan files, a missing live data file and a missing historical manifest."""
    t = IcebergFixtureTable(w, f"{wh}/ops/needs_attention", SALES_SCHEMA, format_version=2, name="needs_attention", start_ms=_ms(base),
                            partition_fields=[{"name": "region", "transform": "identity", "source-id": 2, "field-id": 1000}])
    for i, r in enumerate(("EU", "US", "APAC")):
        t.commit("append", add=[DataFileSpec(_rows(i * 100, 100, r, date(2026, 11, 1)), {"region": r})], app_id="spark-3.4", ts_ms=_ms(base + timedelta(hours=i)))
    victim = t.live_data_files()[0]["file_path"]
    removed = t.live_data_files()[1]["file_path"]
    t.commit("delete", remove=[removed], ts_ms=_ms(base + timedelta(hours=5)))
    t.add_orphan("data/orphan-write-failed-0001.parquet", b"PAR1" + b"\x00" * 4096 + b"PAR1")
    t.add_orphan("data/region=EU/orphan-0002.parquet", b"PAR1" + b"\x00" * 1024 + b"PAR1")
    t.remove_physical(victim)  # live data file vanished
    return [t.location]


BUILDERS = (build_sales_orders, build_events_stream, build_customers_v3, build_legacy_v1, build_broken)


def _s3_client(s):
    import boto3
    from botocore.config import Config

    return boto3.client("s3", endpoint_url=s.demo_s3_endpoint, aws_access_key_id=s.demo_s3_access_key, aws_secret_access_key=s.demo_s3_secret_key,
                        region_name="us-east-1", config=Config(s3={"addressing_style": "path"}))


def _writer_and_warehouse(force: bool) -> tuple[Writer, str, bool]:
    s = get_settings()
    if s.demo_s3_endpoint:
        client = _s3_client(s)
        try:
            client.head_bucket(Bucket=s.demo_s3_bucket)
        except Exception:  # noqa: BLE001 - create the bucket when missing
            client.create_bucket(Bucket=s.demo_s3_bucket)
        existing = client.list_objects_v2(Bucket=s.demo_s3_bucket, Prefix=MARKER, MaxKeys=1).get("KeyCount", 0) > 0
        if existing and force:
            for page in client.get_paginator("list_objects_v2").paginate(Bucket=s.demo_s3_bucket):
                objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                if objs:
                    client.delete_objects(Bucket=s.demo_s3_bucket, Delete={"Objects": objs})
            existing = False
        return S3Writer(client), f"s3://{s.demo_s3_bucket}", existing
    root = Path(s.demo_warehouse).resolve()
    existing = (root / MARKER).exists()
    if existing and force:
        import shutil

        shutil.rmtree(root)
        existing = False
    root.mkdir(parents=True, exist_ok=True)
    return LocalWriter(), local_to_uri(str(root)), existing


def generate(force: bool = False) -> dict[str, Any]:
    w, wh, existing = _writer_and_warehouse(force)
    if existing:
        return {"warehouse": wh, "created": False, "tables": []}
    base = datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(days=20)
    tables: list[str] = []
    for b in BUILDERS:
        tables += b(w, wh, base)
    w.write(f"{wh}/{MARKER}", datetime.now(UTC).isoformat().encode())
    return {"warehouse": wh, "created": True, "tables": tables}


def ensure_demo_connection() -> int:
    """Create (or update) the isolated demo connection. Demo data never mixes with user connections: it is flagged is_demo."""
    s = get_settings()
    init_db()
    if s.demo_s3_endpoint:
        storage_type, storage_cfg = "minio", {"endpoint_url": s.demo_s3_endpoint, "region": "us-east-1", "path_style": True,
                                              "access_key_id_ref": "env://OTFLENS_DEMO_S3_ACCESS_KEY", "secret_access_key_ref": "env://OTFLENS_DEMO_S3_SECRET_KEY"}
        warehouse = f"s3://{s.demo_s3_bucket}"
    else:
        storage_type, storage_cfg = "local", {"root": str(Path(s.demo_warehouse).resolve())}
        warehouse = local_to_uri(str(Path(s.demo_warehouse).resolve()))
    with session_scope() as db:
        row = db.scalar(select(Connection).where(Connection.is_demo.is_(True)))
        if row is None:
            row = Connection(name=DEMO_CONNECTION_NAME, description="Generated sample Iceberg tables - Demo Mode only", is_demo=True, shared=True, owner_id=None)
            db.add(row)
        row.catalog_type, row.catalog_config = "filesystem", {"warehouse": warehouse}
        row.storage_type, row.storage_config, row.allowed_prefixes = storage_type, storage_cfg, [warehouse]
        db.flush()
        return row.id


def verify(warehouse: str) -> list[str]:
    """Load every demo table through the real plugin and assert expected structure. Returns problems (empty = OK)."""
    from otflens.plugins.base import get_registry
    from otflens.services.connections import build_authorized_storage, build_catalog, to_profile
    from otflens.services.resolver import resolver_for

    problems: list[str] = []
    with session_scope() as db:
        row = db.scalar(select(Connection).where(Connection.is_demo.is_(True)))
        if row is None:
            return ["demo connection missing"]
        p = to_profile(row)
        resolve = resolver_for(db)
    storage = build_authorized_storage(p, resolve)
    cat = build_catalog(p, resolve, storage)
    assert cat is not None
    expected = {"sales.orders": 2, "telemetry.events_stream": 2, "crm.customers": 3, "legacy.web_logs": 1, "ops.needs_attention": 2}
    plugin = get_registry().formats[next(iter(get_registry().formats))]
    found = {}
    for ns in cat.list_namespaces():
        for e in cat.list_tables(ns):
            found[e.ident] = e
    for ident, ver in expected.items():
        e = found.get(ident)
        if e is None:
            problems.append(f"{ident}: not discovered by the catalog")
            continue
        h = plugin.load_table(storage, e.metadata_location.rsplit("/metadata/", 1)[0], metadata_location=e.metadata_location, ident=ident)
        if h.md.format_version != ver:
            problems.append(f"{ident}: expected format v{ver}, found v{h.md.format_version}")
        if not h.md.snapshots:
            problems.append(f"{ident}: has no snapshots")
        else:
            n = sum(1 for _ in h.list_files())
            if n == 0:
                problems.append(f"{ident}: current snapshot lists no files")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate OTF Lens demo data")
    parser.add_argument("--force", action="store_true", help="delete and regenerate the demo warehouse")
    parser.add_argument("--no-verify", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level="INFO", format="%(message)s")
    s = get_settings()
    s.demo_mode = True
    res = generate(args.force)
    print(("Created" if res["created"] else "Already present:"), res["warehouse"])
    for t in res["tables"]:
        print("  table:", t)
    cid = ensure_demo_connection()
    print("Demo connection id:", cid)
    if not args.no_verify:
        problems = verify(res["warehouse"])
        if problems:
            print("VERIFICATION FAILED:\n  " + "\n  ".join(problems))
            return 1
        print("Verified: all demo tables load and list files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
